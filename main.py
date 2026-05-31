import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from store import EventStore

store = EventStore()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # store._recover() already ran at construction time (sync, before the
    # event loop starts) — nothing extra needed here
    yield


app = FastAPI(title="Append-Only Event Store", lifespan=lifespan)



@app.post("/events", status_code=201)
async def create_event(request: Request) -> dict:
    """
    Accept any JSON body, stamp it with a UUID v4 id and an ISO-8601
    createdAt timestamp, append to the log, return the full event.
    """
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Request body must be valid JSON.")

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON body must be an object.")

    event = {
        "id": str(uuid.uuid4()),
        "createdAt": datetime.now(timezone.utc).isoformat(),
        **body,
    }
    await store.append(event)
    return event



@app.get("/events/{event_id}")
async def get_event(event_id: str) -> dict:
    """
    Look up the in-memory index, seek directly to the byte range in the
    log, return the event.  Returns 404 if the ID is not in the index.
    """
    event = store.get(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail=f"Event '{event_id}' not found.")
    return event



@app.get("/stats")
async def get_stats() -> dict:
    """Return the total number of events and the log file size in bytes."""
    return store.stats()
