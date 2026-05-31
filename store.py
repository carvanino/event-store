"""
Append-only event store.

On-disk format  : one UTF-8 JSON object per line in events.log
In-memory index : { event_id -> { offset: int, length: int } }

Reads seek directly to (offset, length) — no file scanning.
Writes are serialised with an asyncio.Lock so the offset captured
by seek(0, 2) is always the true start of the new record.
"""

import asyncio
import json
import os
from typing import Optional


LOG_FILE = "events.log"


class EventStore:
    def __init__(self, log_path: str = LOG_FILE):
        self.log_path = log_path
        # id -> {"offset": int, "length": int}
        self.index: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._recover()


    def _recover(self) -> None:
        """
        Stream the log file line by line, tracking the byte offset of each
        line, and rebuild the in-memory index.  Called once at startup.
        """
        if not os.path.exists(self.log_path):
            print("[store] No log file found — starting fresh.")
            return

        count = 0
        offset = 0

        with open(self.log_path, "rb") as f:
            for raw_line in f:
                length = len(raw_line)          # bytes, including the \n
                try:
                    event = json.loads(raw_line.decode("utf-8").strip())
                    if "id" in event:
                        self.index[event["id"]] = {
                            "offset": offset,
                            "length": length,
                        }
                        count += 1
                except (json.JSONDecodeError, UnicodeDecodeError):
                    pass                        # skip any corrupted lines
                offset += length

        print(f"[store] Recovered {count} event(s) from '{self.log_path}'.")



    async def append(self, event: dict) -> dict:
        """
        Encode the event as UTF-8 JSON + newline, append to the log,
        record (offset, length) in the index.

        The asyncio.Lock ensures that seek(0, 2) and write() are never
        interleaved with a concurrent append, so the captured offset is
        always accurate.
        """
        line = json.dumps(event, ensure_ascii=False) + "\n"
        data = line.encode("utf-8")

        async with self._lock:
            with open(self.log_path, "ab") as f:
                # seek(0, 2) → seek 0 bytes from the end → returns file size
                offset = f.seek(0, 2)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())

            self.index[event["id"]] = {
                "offset": offset,
                "length": len(data),
            }

        return event


    def get(self, event_id: str) -> Optional[dict]:
        """
        Look up the index, seek directly to the right byte range, read
        exactly `length` bytes, decode and return the event.
        Returns None if the ID is not in the index.
        """
        entry = self.index.get(event_id)
        if entry is None:
            return None

        with open(self.log_path, "rb") as f:
            f.seek(entry["offset"])
            raw = f.read(entry["length"])

        return json.loads(raw.decode("utf-8").strip())


    def stats(self) -> dict:
        """
        """
        total = len(self.index)
        size = os.path.getsize(self.log_path) if os.path.exists(self.log_path) else 0
        return {"total": total, "bytes": size}
