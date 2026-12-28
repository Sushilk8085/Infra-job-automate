"""Minimal private ledger for jobs already offered; no descriptions or credentials."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
from datetime import datetime, timezone

def _time(value: str) -> datetime:
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("Ledger timestamps must have a timezone")
    return t.astimezone(timezone.utc)

def job_key(item: dict) -> str:
    source = str(item.get("source") or "").strip().lower()
    job_id = str(item.get("job_id") or "").strip()
    if not source or not job_id:
        raise ValueError("A stable source and job ID are required")
    return hashlib.sha256(json.dumps([source, job_id], separators=(",", ":")).encode()).hexdigest()

def read_state(path: Path) -> dict:
    # Missing, corrupt or unknown history is not an empty history.
    data = json.loads(path.read_text(encoding="utf-8"))
    if type(data) is not dict or data.get("version") != 1 or type(data.get("initialized")) is not bool or type(data.get("jobs")) is not dict:
        raise ValueError("Invalid ledger")
    if set(data) - {"version", "initialized", "jobs", "pending"}:
        raise ValueError("Unexpected ledger fields")
    if "pending" in data and (not isinstance(data["pending"], str) or len(data["pending"]) != 64 or any(c not in "0123456789abcdef" for c in data["pending"])):
        raise ValueError("Invalid pending digest marker")
    for key, times in data["jobs"].items():
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key) or set(times) != {"first_seen", "last_seen"}:
            raise ValueError("Invalid ledger record")
        if _time(times["first_seen"]) > _time(times["last_seen"]):
            raise ValueError("Invalid ledger dates")
    if data["initialized"] != bool(data["jobs"]):
        raise ValueError("Inconsistent ledger baseline")
    return data

def update_history(path: Path, rows: list[dict], now: datetime):
    """Return classified current rows and candidate state, without publishing it."""
    if now.tzinfo is None:
        raise ValueError("Timestamp needs timezone")
    state = read_state(path)
    stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    initial = not state["initialized"]
    newly_seen, current = [], []
    unique = set()
    for item in rows:
        key = job_key(item)
        if key in unique:
            continue
        unique.add(key)
        record = state["jobs"].get(key)
        is_new = record is None and not initial
        if record is None:
            record = {"first_seen": stamp, "last_seen": stamp}
        else:
            record = {**record, "last_seen": max(_time(record["last_seen"]), _time(stamp)).isoformat(timespec="seconds")}
        state["jobs"][key] = record
        row = {**item, **record}
        current.append(row)
        if is_new:
            newly_seen.append(row)
    # An empty initial scrape is not a successful baseline.
    if rows:
        state["initialized"] = True
    return newly_seen, current, state, initial

def persist_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(state, f, sort_keys=True, separators=(",", ":"))
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    read_state(path)  # fail closed if invalid
