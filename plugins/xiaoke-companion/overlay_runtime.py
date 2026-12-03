"""Tie the guest portrait to the lifetime of Cage's MCP service."""

import ctypes
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading


BASE = Path(__file__).resolve().parent
STATE = Path.home() / ".local/state/cage-xiaoke"
# Cage's default Claude Desktop has its own display, separate from the browser.
RUNTIME = Path("/run/cage-desktop")


class OverlayRuntime:
    def __init__(self):
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.preference = STATE / "overlay-enabled.json"
        self.changed = threading.Event()
        self.stopping = False
        self.phase = "starting"
        self.thread = threading.Thread(target=self.watch, daemon=True)
        self.thread.start()

    def desired(self):
        try:
            return json.loads(self.preference.read_text()) is not False
        except (OSError, ValueError):
            return True

    def set_enabled(self, enabled):
        with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False) as handle:
            json.dump(enabled, handle)
        os.replace(handle.name, self.preference)
        self.changed.set()

    def status(self):
        return {"enabled": self.desired(), "state": self.phase}

    def watch(self):
        child = None
        try:
            with (STATE / "overlay.lock").open("a") as lock:
                while not self.stopping:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        self.phase = "another-service"
                        self.changed.wait(1)
                        self.changed.clear()
                while not self.stopping:
                    delay = 1
                    if child and child.poll() is not None:
                        if child.returncode == 0 and self.desired():
                            self.set_enabled(False)  # Hidden from the portrait's menu.
                        child = None
                        delay = 3
                    if not self.desired():
                        if child:
                            self.stop_child(child)
                            child = None
                        self.phase = "hidden"
                    elif not (RUNTIME / "vnc.sock").is_socket():
                        self.phase = "waiting-desktop"
                    elif child is None:
                        environment = dict(os.environ, DISPLAY=":78", XAUTHORITY=str(RUNTIME / "Xauthority"),
                                           XDG_RUNTIME_DIR=str(RUNTIME), PULSE_SERVER="unix:/run/cage-audio/native",
                                           PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
                        # Inherit stderr so Cage's normal plugin log receives diagnostics.
                        child = subprocess.Popen(
                            [sys.executable, "-B", str(BASE / "overlay_runtime.py"), str(os.getpid())],
                            env=environment, cwd=BASE, stdin=subprocess.DEVNULL, stdout=sys.stderr)
                        self.phase = "starting"
                    else:
                        self.phase = "running"
                    self.changed.wait(delay)
                    self.changed.clear()
        except OSError as error:
            self.phase = "error"
            print(f"Could not start Cage portrait: {error}", file=sys.stderr, flush=True)
        finally:
            if child:
                self.stop_child(child)

    @staticmethod
    def stop_child(child):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()

    def close(self):
        self.stopping = True
        self.changed.set()
        self.thread.join(timeout=3)


if __name__ == "__main__":
    # Cage can terminate the plugin without sending stdin EOF. Linux drops the
    # portrait in that case as well, even when a workspace is switched abruptly.
    parent = int(sys.argv[1])
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent:
        sys.exit(1)
    os.execv(sys.executable, [sys.executable, "-B", str(BASE / "overlay.py"), "--desktop-id", "default"])
