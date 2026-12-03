"""Account quota for Cage's default Desktop display. No model prompt is sent."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
import time
from turn_records import private_dir


SCOPE = "/run/cage-desktop/account-scope"
IDENTITY = "/run/cage-desktop/account.json"
PROFILES = Path.home() / ".local/share/cage/claude-accounts"
HELPER = "/usr/local/bin/cage-claude-account"
METER = Path.home() / ".local/state/cage-xiaoke/default-account-meter.json"
INTERVAL = 60


def _read_runtime(path, limit):
    try:
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(path, flags), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return b""
            data = handle.read(limit + 1)
        return data if len(data) <= limit else b""
    except OSError:
        return b""


def _scope():
    # Read only the official ephemeral desktop identity summary, never login
    # storage. Match Cage's subject() calculation, without returning the email.
    data = _read_runtime(SCOPE, 1024)
    binding = None
    try:
        fields = data.splitlines()[0].split()
        if len(fields) == 4:
            code, subject = (value.decode("ascii") for value in fields[2:])
            if re.fullmatch(r"default|[a-f0-9]{24}", code) and re.fullmatch(r"[a-f0-9]{64}", subject):
                binding = code, subject
    except (IndexError, UnicodeError):
        pass
    data = _read_runtime(IDENTITY, 16384)
    if not data:
        return binding
    try:
        info = json.loads(data)
        if not isinstance(info, dict) or info.get("logged_in") is not True:
            return None
        email = info.get("email")
        org = info.get("organization") or ""
        if not isinstance(email, str) or not email.strip() or not isinstance(org, str):
            return None
        key = email.strip().lower() + "\n" + org.strip()
        subject = hashlib.sha256(key.encode()).hexdigest()
        if binding:
            return binding if binding[1] == subject else None
        return None, subject
    except (ValueError, UnicodeError, RecursionError):
        return None


def _invoke(*arguments):
    try:
        proc = subprocess.run([HELPER, *arguments], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=17 if arguments[0] == "usage" else 4)
        if proc.returncode == 0 and len(proc.stdout) <= 131072:
            result = json.loads(proc.stdout)
            if isinstance(result, dict):
                return result
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        pass
    return {}


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def _identity_mtime():
    try:
        info = os.stat(IDENTITY, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode) and info.st_size:
            return info.st_mtime_ns // 1_000_000
    except OSError:
        pass
    return None


def _publish_meter(scope, before, summary):
    if before is None or summary is None:
        return
    snapshot = {"accountMtimeMs": before, "fiveHour": summary["fiveHour"], "sevenDay": summary["sevenDay"]}
    tmp = None
    try:
        private_dir(METER.parent)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=METER.parent, delete=False) as file:
            tmp = Path(file.name)
            json.dump(snapshot, file, separators=(",", ":"))
        if _scope() == scope and before == _identity_mtime():
            os.replace(tmp, METER)
    except OSError:
        pass
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _summary(raw, subject, live_since=None):
    if not isinstance(raw, dict) or raw.get("identity") != subject:
        return None
    now = time.time()
    result = {"fiveHour": None, "sevenDay": None}
    timestamps = []
    for field, name in (("five_hour", "fiveHour"), ("seven_day", "sevenDay")):
        meter = raw.get(field)
        if not isinstance(meter, dict):
            continue
        used, reset = meter.get("used_percentage"), meter.get("resets_at")
        seen = meter.get("observed_at", raw.get("observed_at"))
        if (type(used) not in (int, float) or not 0 <= used <= 100
                or type(reset) is not int or (reset != 0 and reset <= now)
                or type(seen) is not int or not 0 < seen <= now):
            continue
        try:
            result[name] = {"remainingPercent": round(100 - used, 1),
                            "resetsAt": _iso(reset) if reset else None, "observedAt": _iso(seen)}
        except (OverflowError, ValueError, OSError):
            continue
        timestamps.append(seen)
    if not timestamps:
        return None
    oldest = min(timestamps)
    result["quotaAt"] = _iso(oldest)
    current = live_since is not None and oldest >= live_since and now - live_since < INTERVAL
    result["source"] = "desktop-account-live" if current else "desktop-account-cache"
    return result


class DesktopQuota:
    """peek() returns safe display fields; refresh() queues a throttled official check."""

    def __init__(self, profile_hint=None):
        self._hint = profile_hint if isinstance(profile_hint, str) and re.fullmatch(
            r"default|[0-9a-f]{24}", profile_hint) else None
        self._lock = threading.Lock()
        self._scope = None
        self._generation = 0
        self._worker = False
        self._want_live = False
        self._next_live = 0
        self._next_cache = 0
        self._raw = None
        self._verified_code = None
        self._live_since = None
        self._mismatch = False

    def _update(self, request_live):
        with self._lock:
            scope = _scope()
            if scope != self._scope:
                self._scope = scope
                self._generation += 1
                self._raw = self._live_since = None
                self._verified_code = None
                self._worker = self._want_live = self._mismatch = False
                self._next_live = self._next_cache = 0
            if scope is None:
                return None
            now = time.monotonic()
            if request_live and now >= self._next_live:
                self._want_live = True
                self._next_live = now + INTERVAL
            if not self._worker and (self._want_live or now >= self._next_cache):
                self._worker = True
                self._next_cache = now + INTERVAL
                threading.Thread(target=self._load, args=(scope, self._generation, self._verified_code),
                                 daemon=True).start()
            return _summary(self._raw, scope[1], self._live_since)

    def peek(self):
        return self._update(False)

    def refresh(self):
        return self._update(True)

    def _load(self, scope, generation, previously_verified):
        code, subject = scope
        before = _identity_mtime()
        if code is None:
            # 'quotas' returns summaries for the requested profiles. Directory
            # names alone never establish which account the Desktop is using.
            try:
                names = sorted(p.name for p in PROFILES.iterdir() if re.fullmatch(r"[a-f0-9]{24}", p.name))
            except OSError:
                names = []
            caches = _invoke("quotas", "default", *names)
            matches = [name for name in ["default", *names] if _summary(caches.get(name), subject)]
            code = self._hint if self._hint in matches else max(
                matches, key=lambda name: caches[name].get("observed_at", 0),
                default=previously_verified or self._hint)
            cached = caches.get(code)
        else:
            cached = _invoke("quotas", code).get(code)
        with self._lock:
            if generation != self._generation or scope != _scope():
                if generation == self._generation:
                    self._worker = False
                return
            summary = _summary(cached, subject)
            if not self._mismatch and summary:
                self._raw = cached
                self._verified_code = code
                _publish_meter(scope, before, summary)
            if not self._want_live or not code:
                self._want_live = False
                self._worker = False
                return
            self._want_live = False
        started = int(time.time())
        before = _identity_mtime()
        reading = _invoke("usage", code, subject)
        with self._lock:
            if generation != self._generation:
                return
            self._worker = False
            if scope != _scope():
                return
            status = reading.get("usage_status")
            if status in ("identity_changed", "not_applicable"):
                self._mismatch = True
                self._raw = self._live_since = None
                self._verified_code = None
                _publish_meter(scope, before, {"fiveHour": None, "sevenDay": None})
                return
            quota = reading.get("quota")
            summary = _summary(quota, subject)
            if status in ("reported", "partial", "cached") and summary:
                self._mismatch = False
                self._raw = quota
                self._verified_code = code
                self._live_since = started if status in ("reported", "partial") else None
                _publish_meter(scope, before, summary)
