# Append-Only Event Store

A small HTTP service that stores events in an append-only log file and reads
them back by ID — even after a restart — using a byte-offset index.

---

## Setup

### Requirements

- Python 3.10+

### Install and start

```bash
# Clone the repo and enter the directory
cd event-store

# Create and activate a virtual environment
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Start the server
uvicorn main:app --reload --port 8000
```

On first start you will see:

```
[store] No log file found — starting fresh.
INFO:     Uvicorn running on http://127.0.0.1:8000
```

After a restart with existing data:

```
[store] Recovered 4 event(s) from 'events.log'.
INFO:     Uvicorn running on http://127.0.0.1:8000
```

---

### curl commands

**POST /events** — write an event (any JSON body)

```bash
curl -s -X POST http://localhost:8000/events \
  -H "Content-Type: application/json" \
  -d '{"type": "user_signup", "email": "tofunmi@test.com"}' | python3 -m json.tool
```

Response (201):

```json
{
  "id": "a3f1c2d4-...",
  "createdAt": "2025-05-31T10:22:01.123456+00:00",
  "type": "user_signup",
  "email": "tofunmi@test.com"
}
```

**GET /events/:id** — read an event by ID

```bash
curl -s http://localhost:8000/events/a3f1c2d4-... | python3 -m json.tool
```

Returns the full event, or 404 if the ID does not exist.

**GET /stats** — log file statistics

```bash
curl -s http://localhost:8000/stats | python3 -m json.tool
```

Response:

```json
{
  "total": 4,
  "bytes": 612
}
```

---

### Restart test

```bash
# 1. Write a few events and note their IDs
curl -s -X POST http://localhost:8000/events \
  -H "Content-Type: application/json" \
  -d '{"type": "order_placed", "item": "keyboard"}'

# 2. Stop the server
#    Ctrl+C

# 3. Restart
uvicorn main:app --reload --port 8000
# You should see: [store] Recovered N event(s) from 'events.log'.

# 4. Read the IDs you noted — they still work
curl -s http://localhost:8000/events/<id-from-step-1>
```

---

## Architecture

### Components

```
  Client
    |
    | HTTP
    v
  FastAPI (main.py)
    |
    | calls
    v
  EventStore (store.py)
    |
    |--- WRITE path --> events.log  (append-only file on disk)
    |                       |
    |                       | offset + length tracked per event
    |                       v
    |--- READ path  --> in-memory index  { id -> { offset, length } }
                            |
                            | seek directly to byte position
                            v
                        events.log  (read exactly N bytes)
```

---

### POST /events — write flow

```
Client sends POST /events  { "type": "signup" }
        |
        v
main.py: stamps id (UUID v4) and createdAt, builds full event dict
        |
        v
store.append(event)
        |
        |-- encode event as UTF-8 bytes: data = json.dumps(event).encode()
        |
        |-- acquire asyncio.Lock  (prevents concurrent offset collisions)
        |
        |-- open events.log in append-binary mode ("ab")
        |       |
        |       |-- seek(0, 2)  →  offset = current end of file  e.g. 0
        |       |-- write(data)  →  bytes land at position 0..N
        |       |-- flush + fsync  →  bytes are on disk
        |
        |-- index["<uuid>"] = { offset: 0, length: len(data) }
        |
        |-- release lock
        |
        v
Return 201 with full event
```

---

### GET /events/:id — read flow

```
Client sends GET /events/a3f1c2d4-...
        |
        v
store.get("a3f1c2d4-...")
        |
        |-- look up index["a3f1c2d4-..."]
        |       found: { offset: 0, length: 83 }
        |       not found: return None  →  404
        |
        |-- open events.log in read-binary mode ("rb")
        |       |
        |       |-- seek(0)      →  jump to byte 0
        |       |-- read(83)     →  read exactly 83 bytes
        |                           (no scanning, no reading the whole file)
        |
        |-- decode bytes as UTF-8, parse JSON
        |
        v
Return 200 with event
```

---

### Recovery on startup — index rebuild

```
Server starts
        |
        v
store._recover()
        |
        |-- open events.log in read-binary mode
        |
        |-- running_offset = 0
        |
        |-- for each raw_line in file:
        |       length = len(raw_line)          ← byte count including \n
        |       event  = json.loads(raw_line)
        |       index[event["id"]] = { offset: running_offset, length }
        |       running_offset += length
        |
        v
print("[store] Recovered N event(s) from 'events.log'.")
        |
        v
Server is ready — index is identical to what it was before the stop
```

---

### What events.log looks like on disk

```
byte  0: {"id":"a3f1...","createdAt":"2025-...","type":"signup"}\n   83 bytes
byte 83: {"id":"b7c2...","createdAt":"2025-...","type":"login"}\n    79 bytes
byte162: {"id":"c9d3...","createdAt":"2025-...","type":"purchase"}\n 91 bytes
...
```

Each line is exactly one event. Nothing is ever modified or deleted.

---

## Core concepts

### Why append-only is safer than overwriting

When a program updates a file in place — seeking back to position 40 and
writing new bytes — it creates a window of danger. If the process crashes
or loses power halfway through the write, the file on disk is half the old
data and half the new. The record is corrupted and unreadable. You cannot
tell how much of the write completed.

An append-only log eliminates that window. Every write goes to the end of
the file. If the process crashes mid-write, the partial record lands at the
tail. On recovery, the startup code reads line by line and skips any line
that is not valid JSON — the incomplete record is simply ignored. Every
record that was fully written before the crash is intact and recoverable.

This is the same principle used by databases (the WAL — write-ahead log),
message brokers (Kafka's commit log), and filesystems (journaling). The log
is always the source of truth. State is derived from it, never the other way
around.

### Why an index makes reads fast

The naive way to read an event by ID would be to open the file, scan it
line by line, parse each JSON object, and check if the `id` field matches.
That is O(n) — as the log grows, reads get slower.

The index turns every read into O(1). When an event is written, the store
records exactly where in the file it landed: the byte offset from the start
of the file and how many bytes it occupies. To read it back, the code seeks
directly to that position and reads exactly that many bytes. The file does
not need to be scanned at all. A file with 10 events and a file with
10 million events both respond to a GET in the same time.

The trade-off is that the index lives in memory and is rebuilt on every
restart. For this service, rebuilding is fast — it is a single sequential
pass through the file, which is the fastest operation a disk can do.

---

## Recovery screenshot

![Recovery screenshot](image-1.png)

---

## What I struggled with

The hardest part was getting the byte offset calculation right. My first instinct was to use `len(line)` on the string to track how far into the file each event landed, but this broke for any event containing non-ASCII characters. A single character like `é` or `ï` is one character but two bytes in UTF-8, so the offset I stored was wrong and `seek()` would land in the middle of the wrong record. Once I understood the difference between character length and byte length and switched to measuring `len(data)` on the already-encoded bytes, everything lined up correctly.

The other thing that took time to understand was why the `asyncio.Lock` was necessary at all. Since `seek(0, 2)` and `write()` are both synchronous calls with no `await` between them, I initially thought there was no way two coroutines could interleave there. The lock is still needed because it makes the atomicity explicit and protects against any future change that introduces an `await` inside the critical section without realising the consequence.

---

## What I learned

Before this project I had never thought about files below the level of "read" and "write". Working with byte offsets and `seek()` changed that. A file on disk is just a sequence of numbered bytes, and once you have a position and a length you can jump directly to any record without reading anything else. 

I also learned what append-only actually means in practice, not just as a phrase. The key insight is that a crash can only damage the record that was being written at the moment it happened. Every record before that is untouched because nothing ever goes back and modifies old data. The newline at the end of a line is effectively a commit marker — if it is there, the record is valid.

On the Python side, understanding the difference between `asyncio.Lock` and `threading.Lock` was useful. FastAPI runs on an event loop, not threads, so the async version is required. Using the threading version would block the entire event loop instead of just pausing the one coroutine that needs to wait.

---

## Resources consulted
> I used claude to give a simple explanation on why lock is a better option over threading here.
> I also used google to check on how to read and append bytes in python using `open()`


---

## Why this made me a better backend developer

Before this project, I had used Kafka and heard about PostgreSQL's write-ahead log without really understanding why they were designed the way they are. Now I do. Kafka's entire storage model is an append-only commit log — exactly what I built here, just at a much larger scale. Every message is appended to the end of a partition file and never modified. Consumers track their position using offsets — the same byte-offset concept I implemented in my index. PostgreSQL writes every change to a WAL before touching the actual table data, so that if the database crashes mid-operation it can replay the log on restart and get back to a consistent state. That is precisely what `_recover()` does in this project.

What this gave me is not just knowledge of a pattern — it is the ability to look at a production system like Kafka, PostgreSQL, or Loki and understand the core design decision behind it. I have built the smallest possible version of it from scratch. That changes how I read documentation, how I think about data durability, and how I would approach designing any system where losing data is not acceptable.
