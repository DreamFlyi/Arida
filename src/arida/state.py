from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from .errors import AridaError


def json_value(value):
    if isinstance(value, bytes):
        return {"encoding": "base64", "data": base64.b64encode(value).decode("ascii")}
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    return value


class Events:
    """Bounded, thread-safe journal with independent consumer cursors."""

    def __init__(self, capacity=4000, byte_limit=8 * 1024 * 1024):
        self.capacity, self.byte_limit = capacity, byte_limit
        self.items = deque()
        self.sequence = 0
        self.size = 0
        self.lock = threading.Lock()

    def put(self, kind: str, data, source: str = ""):
        with self.lock:
            self.sequence += 1
            item = {
                "cursor": self.sequence,
                "time": time.time(),
                "kind": kind,
                "source": source,
                "data": json_value(data),
            }
            size = len(json.dumps(item, ensure_ascii=True).encode())
            if size > self.byte_limit // 2:
                item["data"] = {"truncated": True, "original_bytes": size}
                size = len(json.dumps(item).encode())
            self.items.append((item, size))
            self.size += size
            while len(self.items) > self.capacity or self.size > self.byte_limit:
                self.size -= self.items.popleft()[1]

    def read(self, cursor=0, limit=100, source=""):
        with self.lock:
            oldest = self.items[0][0]["cursor"] if self.items else self.sequence + 1
            matches = [
                x
                for x, _ in self.items
                if x["cursor"] > cursor and (not source or x["source"] == source)
            ]
            selected = matches[:limit]
            next_cursor = selected[-1]["cursor"] if len(matches) > limit else self.sequence
            return {
                "events": selected,
                "next_cursor": max(cursor, next_cursor),
                "dropped": max(0, oldest - cursor - 1),
            }


class Store:
    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.db = sqlite3.connect(root / "state.sqlite3")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS records "
            "(kind TEXT, id TEXT, value TEXT, PRIMARY KEY(kind,id))"
        )
        for task in self.list("task"):
            if task["status"] in ("queued", "running", "cancelling"):
                task.update(
                    status="interrupted",
                    error={
                        "code": "RESULT_UNKNOWN",
                        "message": "Service stopped before the task completed",
                    },
                )
                self.put("task", task["id"], task)

    def put(self, kind, key, value):
        self.db.execute(
            "INSERT OR REPLACE INTO records VALUES (?,?,?)", (kind, key, json.dumps(value))
        )
        self.db.commit()

    def get(self, kind, key):
        row = self.db.execute(
            "SELECT value FROM records WHERE kind=? AND id=?", (kind, key)
        ).fetchone()
        if not row:
            raise AridaError("NOT_FOUND", f"Unknown {kind}: {key}")
        return json.loads(row[0])

    def list(self, kind):
        return [
            json.loads(row[0])
            for row in self.db.execute(
                "SELECT value FROM records WHERE kind=? ORDER BY rowid DESC", (kind,)
            )
        ]

    def artifact_path(self, suffix: str) -> tuple[str, Path]:
        key = uuid.uuid4().hex
        path = self.root / "artifacts" / f"{key}{suffix}"
        path.parent.mkdir(exist_ok=True)
        return key, path

    def artifact(self, key, path: Path, mime: str, **extra):
        value = {
            "id": key,
            "path": str(path.resolve()),
            "size": path.stat().st_size,
            "mime_type": mime,
            "uri": f"arida://artifacts/{key}",
            **extra,
        }
        self.put("artifact", key, value)
        return value

    def close(self):
        self.db.close()


class Tasks:
    def __init__(self, store: Store, events: Events, max_tasks=32):
        self.store, self.events, self.max_tasks = store, events, max_tasks
        self.running: dict[str, asyncio.Task] = {}

    def start(self, name: str, operation, device_id=""):
        if len(self.running) >= self.max_tasks:
            raise AridaError("RESOURCE_BUSY", "Concurrent task limit reached")
        key = uuid.uuid4().hex
        record = {
            "id": key,
            "name": name,
            "device_id": device_id,
            "status": "queued",
            "created_at": time.time(),
        }
        self.store.put("task", key, record)

        async def execute():
            record.update(status="running", started_at=time.time())
            self.store.put("task", key, record)
            try:
                record["result"] = await operation()
                record["status"] = "succeeded"
            except asyncio.CancelledError:
                record.update(
                    status="cancelled",
                    error={
                        "code": "CANCELLED",
                        "message": "Local operation cancelled; inspect remote state",
                    },
                )
            except Exception as exc:
                record.update(
                    status="failed",
                    error=exc.as_dict()
                    if isinstance(exc, AridaError)
                    else {"code": "OPERATION_FAILED", "message": str(exc)},
                )
            finally:
                record["finished_at"] = time.time()
                self.store.put("task", key, json_value(record))
                self.events.put("task.finished", {"id": key, "status": record["status"]})
                self.running.pop(key, None)

        self.running[key] = asyncio.create_task(execute(), name=f"arida-{name}-{key}")
        return dict(record)

    async def cancel(self, key):
        task = self.running.get(key)
        if task:
            # Let a newly queued task enter its cleanup-protected body first.
            await asyncio.sleep(0)
            task.cancel()
            await task
        return self.store.get("task", key)

    async def close(self):
        await asyncio.sleep(0)
        jobs = list(self.running.values())
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
