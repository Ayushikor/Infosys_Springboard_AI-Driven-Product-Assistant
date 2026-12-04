"""Thread-safe, per-analysis model activity events for live UI updates."""
from __future__ import annotations
import asyncio
import json
import queue
import threading
import time
from contextvars import ContextVar
from collections import defaultdict, deque

_current_run_id: ContextVar[str | None] = ContextVar("model_activity_run_id", default=None)
_lock = threading.RLock()
_queues: dict[str, list[queue.Queue]] = defaultdict(list)
_history: dict[str, deque] = defaultdict(lambda: deque(maxlen=500))
_terminal: set[str] = set()

def set_run_id(run_id: str | None):
    return _current_run_id.set(run_id)

def reset_run_id(token):
    _current_run_id.reset(token)

def current_run_id() -> str | None:
    return _current_run_id.get()

def publish(event: str, **data):
    run_id = current_run_id()
    if not run_id:
        return
    payload = {"event": event, "run_id": run_id, "timestamp": time.time(), **data}
    with _lock:
        _history[run_id].append(payload)
        subscribers = list(_queues.get(run_id, []))
        if event in {"analysis_completed", "analysis_failed"}:
            _terminal.add(run_id)
    for q in subscribers:
        try: q.put_nowait(payload)
        except queue.Full: pass

def subscribe(run_id: str):
    q = queue.Queue(maxsize=300)
    with _lock:
        history = list(_history.get(run_id, []))
        done = run_id in _terminal
        _queues[run_id].append(q)
    return q, history, done

def unsubscribe(run_id: str, q):
    with _lock:
        if q in _queues.get(run_id, []): _queues[run_id].remove(q)

def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"
