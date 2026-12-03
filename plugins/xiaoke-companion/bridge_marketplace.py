"""Publish the bundled session bridge as an optional, local Claude Code marketplace."""

import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import tempfile


HERE = Path(__file__).resolve().parent
MARK = b"xiaoke-companion local marketplace v1\n"
BRIDGE_FILES = ("LICENSE", "hooks/hooks.json", "hooks/register.js", "tests/bridge.test.ts", "types/index.d.ts")


def directory(path, user_parent=False):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o002:
        raise ValueError("unexpected marketplace directory")
    if info.st_mode & 0o020:
        # Debian creates ~/.local and ~/.local/share with umask 002 and a
        # private group named after the user. Keep their existing permissions.
        user = pwd.getpwuid(os.getuid())
        group = grp.getgrgid(info.st_gid)
        if not user_parent or group.gr_gid != user.pw_gid or group.gr_name != user.pw_name or set(group.gr_mem) - {user.pw_name}:
            raise ValueError("shared marketplace directory")


def regular_bytes(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
            raise ValueError("unexpected marketplace file")
        return handle.read(1024 * 1024 + 1)


def payload():
    manifests = HERE / "bridge-manifests"
    source = HERE / "claude-marketplace" / "claude-plugin"
    files = {relative: regular_bytes(source / relative) for relative in BRIDGE_FILES}
    files[".claude-plugin/plugin.json"] = regular_bytes(manifests / "plugin.json")
    template = regular_bytes(manifests / "marketplace.json")
    digest = hashlib.sha256(template)
    for relative, data in sorted(files.items()):
        digest.update(relative.encode() + b"\0" + hashlib.sha256(data).digest())
    version = digest.hexdigest()
    catalog = json.loads(template)
    catalog["plugins"][0]["source"] = "./versions/" + version + "/claude-plugin"
    return version, files, (json.dumps(catalog, ensure_ascii=False, indent=2) + "\n").encode()


def prepare_marketplace():
    version, files, catalog = payload()
    # A stable, real catalog directory lets a registered source follow future
    # releases. Version directories remain available for existing installations.
    base = Path.home()
    for part in (".local", "share", "cage-xiaoke"):
        base = base / part
        base.mkdir(mode=0o700, exist_ok=True)
        directory(base, user_parent=True)
    lock = os.open(base / ".bridge-export.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(lock, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("unexpected marketplace lock")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root = base / "claude-marketplace"
        with tempfile.TemporaryDirectory(dir=base, prefix=".bridge-stage-") as temporary:
            stage = Path(temporary)
            fresh = not os.path.lexists(root)
            work = stage / "marketplace" if fresh else root
            if fresh:
                work.mkdir(mode=0o700)
                (work / ".xiaoke-managed").write_bytes(MARK)
                (work / ".claude-plugin").mkdir(mode=0o700)
                (work / "versions").mkdir(mode=0o700)
            else:
                directory(work)
                if regular_bytes(work / ".xiaoke-managed") != MARK:
                    raise ValueError("unmanaged marketplace")
            metadata = work / ".claude-plugin"
            versions = work / "versions"
            directory(metadata)
            directory(versions)
            active = metadata / "marketplace.json"
            if not fresh:
                old = regular_bytes(active)
                old_catalog = json.loads(old)
                old_entries = old_catalog.get("plugins") if isinstance(old_catalog, dict) else None
                previous = old_entries[0].get("source") if isinstance(old_entries, list) and old_entries and isinstance(old_entries[0], dict) else ""
                match = re.fullmatch(r"\./versions/([a-f0-9]{64})/claude-plugin", previous) if isinstance(previous, str) else None
                if not match:
                    raise ValueError("custom marketplace catalog")
                last_version = versions / match[1]
                directory(last_version)
                if regular_bytes(last_version / ".published-catalog") != old:
                    raise ValueError("locally edited marketplace catalog")
            target = versions / version
            if os.path.lexists(target):
                directory(target)
                if regular_bytes(target / ".published-catalog") != catalog:
                    raise ValueError("unexpected local bridge version")
                prefix = target / "claude-plugin"
                directory(prefix)
                for relative, data in files.items():
                    parent = (prefix / relative).parent
                    if parent != prefix:
                        directory(parent)
                    if regular_bytes(prefix / relative) != data:
                        raise ValueError("locally edited bridge files")
            else:
                pending = stage / "version"
                pending.mkdir(mode=0o700)
                (pending / "claude-plugin").mkdir(mode=0o700)
                for relative, data in files.items():
                    file = pending / "claude-plugin" / relative
                    file.parent.mkdir(mode=0o700, exist_ok=True)
                    file.write_bytes(data)
                (pending / ".published-catalog").write_bytes(catalog)
                pending.rename(target)
            if fresh or old != catalog:
                replacement = stage / "catalog.json"
                replacement.write_bytes(catalog)
                os.replace(replacement, active)
            if fresh:
                work.rename(root)
    return root
