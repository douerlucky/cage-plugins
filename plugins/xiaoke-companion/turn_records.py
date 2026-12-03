"""A local, bounded journal of the bridge's content-free turn summaries."""

from contextlib import closing, contextmanager
from datetime import datetime
import json
import math
import os
import re
import sqlite3
import stat
import threading
import time


SESSION_ID = re.compile(r"[0-9a-f]{32}")
EVENT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TOKEN_KEYS = ("tokens", "inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens")
RETAIN = 2000
DATABASE = "turn-history.sqlite3"


def instant(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value if value.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def amount(value, ceiling=2**53 - 1):
    return value if type(value) in (int, float) and 0 <= value <= ceiling and math.isfinite(value) else None


def public_event(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not EVENT_ID.fullmatch(raw["id"]):
        return None
    if raw.get("kind") not in ("success", "failure") or not instant(raw.get("at")):
        return None
    result = {k: raw[k] for k in ("id", "at", "kind")}
    usage = raw.get("usage")
    if not isinstance(usage, dict):
        return result
    clean = {k: amount(usage[k]) if type(usage.get(k)) is int else None for k in TOKEN_KEYS}
    parts = [clean[k] for k in TOKEN_KEYS[1:]]
    if all(v is not None for v in parts) and clean["tokens"] != sum(parts):
        clean["tokens"] = None
    clean["sessionCostDeltaUsd"] = amount(usage.get("sessionCostDeltaUsd"))
    reference = usage.get("referenceApiUsd")
    low = amount(reference.get("min")) if isinstance(reference, dict) else None
    high = amount(reference.get("max")) if isinstance(reference, dict) else None
    clean["referenceApiUsd"] = {"min": low, "max": high} if low is not None and high is not None and low <= high else None
    deltas = usage.get("quotaDelta")
    clean["quotaDelta"] = {k: amount(deltas.get(k), 100) if isinstance(deltas, dict) else None
                          for k in ("fiveHour", "sevenDay")}
    readings = usage.get("quotaReadings")
    ages = usage.get("quotaBaselineAgeSeconds")
    clean["quotaReadings"] = {}
    clean["quotaBaselineAgeSeconds"] = {}
    for key, delta in clean["quotaDelta"].items():
        raw_reading = readings.get(key) if isinstance(readings, dict) else None
        reading = None
        if isinstance(raw_reading, dict) and raw_reading.get("baselineSource") in ("session", "desktop-cache"):
            before = amount(raw_reading.get("beforeRemainingPercent"), 100)
            after = amount(raw_reading.get("afterRemainingPercent"), 100)
            if before is not None and after is not None:
                reading = {"beforeRemainingPercent": before, "afterRemainingPercent": after,
                           "baselineSource": raw_reading["baselineSource"]}
                if after > before or (delta is not None and abs(before - after - delta) > 0.051):
                    clean["quotaDelta"][key] = None
        clean["quotaReadings"][key] = reading
        age = ages.get(key) if isinstance(ages, dict) else None
        cache_baseline = reading["baselineSource"] == "desktop-cache" if reading else delta is not None
        clean["quotaBaselineAgeSeconds"][key] = age if cache_baseline and type(age) is int and 0 <= age <= 90 else None
    result["usage"] = clean
    return result


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError("invalid turn history directory")
    if stat.S_IMODE(info.st_mode) != 0o700:
        path.chmod(0o700)


def regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1


def read_inbox(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(fd)
            if not regular(info) or not 0 < info.st_size <= 8192:
                return None
            os.fchmod(fd, 0o600)
            row = json.loads(handle.read(8193))
        if not isinstance(row, dict) or not isinstance(row.get("sessionId"), str) or not SESSION_ID.fullmatch(row["sessionId"]):
            return None
        event = public_event(row.get("event"))
        if event and event["id"] == path.stem:
            return row["sessionId"], event, info
    except (ValueError, UnicodeError, OSError, RecursionError):
        pass  # An SDK write may still be in progress. Retry on the next pass.
    return None


def writable_database(state):
    path = state / DATABASE
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not regular(os.fstat(fd)):
            raise OSError("invalid turn history database")
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    return sqlite3.connect(path, timeout=1)


def archive_once(state):
    private_dir(state)
    inbox = state / "inbox"
    private_dir(inbox)
    pending = []
    for path in inbox.iterdir():
        if path.suffix != ".json" or not EVENT_ID.fullmatch(path.stem):
            continue
        row = read_inbox(path)
        if row:
            pending.append((path, *row))
            if len(pending) == 64:
                break
    if not pending:
        return 0
    with closing(writable_database(state)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS turns (
            event_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, ended_at REAL NOT NULL, data TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS turns_by_time ON turns(ended_at DESC, event_id DESC)")
        for _, sid, event, _ in pending:
            db.execute("INSERT OR IGNORE INTO turns VALUES(?,?,?,?)", (
                event["id"], sid, instant(event["at"]).timestamp(),
                json.dumps(event, separators=(",", ":"), allow_nan=False)))
        db.execute("""DELETE FROM turns WHERE event_id IN (
            SELECT event_id FROM turns ORDER BY ended_at DESC,event_id DESC LIMIT -1 OFFSET ?
        )""", (RETAIN,))
    # Only acknowledge files after the whole transaction commits. A crash in
    # this gap is harmless because the public event UUID is the primary key.
    for path, _, _, original in pending:
        try:
            current = path.lstat()
            if ((current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) ==
                    (original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns)):
                path.unlink()
        except FileNotFoundError:
            pass
    return len(pending)


@contextmanager
def read_database(state):
    path = state / DATABASE
    try:
        if not regular(path.lstat()):
            raise OSError("invalid turn history database")
    except FileNotFoundError:
        yield None
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.4)) as db:
        db.execute("BEGIN")
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turns'").fetchone()
        yield db if exists else None


def read_recent(db, limit, session=None):
    if db is None:
        return []
    where, parameters = (" WHERE session_id = ?", (session, limit)) if session else ("", (limit,))
    rows = db.execute("SELECT session_id,data FROM turns" + where +
                      " ORDER BY ended_at DESC,event_id DESC LIMIT ?", parameters)
    result = []
    for sid, data in rows:
        event = public_event(json.loads(data))
        if event and isinstance(sid, str) and SESSION_ID.fullmatch(sid):
            result.append({"sessionId": sid, "event": event})
    return result


def recent_turns(state, limit=12, session=None):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("记录条数须为 1 至 100 的整数。")
    if session is not None and (not isinstance(session, str) or not SESSION_ID.fullmatch(session)):
        raise ValueError("会话编号无效。")
    with read_database(state) as db:
        return read_recent(db, limit, session)


def history_overview(state, now=None):
    now = time.time() if now is None else now
    # Resolve midnight in Cage's local timezone, including its DST offset at
    # midnight. The longer period is exactly 168 hours before the observation.
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0, fold=0).timestamp()
    week = now - 7 * 24 * 3600
    totals = {key: {"tokens": 0, "readings": 0, "turns": 0} for key in ("today", "week")}
    with read_database(state) as db:
        recent = read_recent(db, 12)
        if db is None:
            return totals, recent, False
        count, oldest = db.execute("SELECT count(*),min(ended_at) FROM turns").fetchone()
        capped = count >= RETAIN and oldest >= week
        for at, data in db.execute("SELECT ended_at,data FROM turns WHERE ended_at BETWEEN ? AND ?", (week, now)):
            event = public_event(json.loads(data))
            if not event:
                continue
            tokens = (event.get("usage") or {}).get("tokens")
            for period in ("week", "today") if at >= today else ("week",):
                total = totals[period]
                total["turns"] += 1
                if tokens is not None:
                    total["tokens"] += tokens
                    total["readings"] += 1
    return totals, recent, capped


class TurnRecorder:
    def __init__(self, state):
        self.state = state
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.run, name="xiaoke-turn-history", daemon=True)
        self.worker.start()

    def run(self):
        while not self.stop.is_set():
            try:
                drained = archive_once(self.state)
            except (OSError, sqlite3.Error, OverflowError):
                drained = 0
            self.stop.wait(0.05 if drained == 64 else 1.5)

    def close(self):
        self.stop.set()
        self.worker.join(2)
