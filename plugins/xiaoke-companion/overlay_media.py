"""Portrait frames and short event sounds for the Cage Desktop overlay."""

from array import array
from functools import lru_cache
import math
from pathlib import Path
import random
import subprocess
import sys
import threading
import time

from PIL import Image


def _smooth(value):
    t = max(0.0, min(1.0, value))
    return t * t * (3 - 2 * t)


class Portrait:
    """Return immutable-by-convention RGBA frames at monotonic times in seconds."""

    def __init__(self, art_dir: Path, width: int):
        if width < 1:
            raise ValueError("Portrait width must be positive")
        art_dir = Path(art_dir)
        size = (width, max(1, round(width * 420 / 512)))
        self.faces = {}
        for name in ("idle", "happy", "shy", "dizzy", "cry"):
            with Image.open(art_dir / (name + ".png")) as src:
                self.faces[name] = src.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
        self.blink_frames = [self.faces["idle"]]
        with Image.open(art_dir / "idle.png") as base, Image.open(art_dir / "eyelids.png") as atlas:
            if base.size != (512, 420) or atlas.size != (12 * 236, 99):
                raise ValueError("Eyelid strip and idle pose must use the same sheet layout")
            for i in range(12):
                pose = base.convert("RGBA")
                tile = atlas.crop((i * 236, 0, (i + 1) * 236, 99)).convert("RGBA")
                pose.alpha_composite(tile, dest=(113, 176))
                self.blink_frames.append(pose.resize(size, Image.Resampling.LANCZOS))
        self.name = "idle"
        self.blink_at = None
        self.transition = None
        self.blends = {}

    def set_face(self, face: str, now: float):
        if face not in self.faces:
            raise ValueError("Unknown portrait expression")
        if face == self.name:
            return
        # Freeze the frame that is actually visible if the expression changes
        # mid-blink or mid-transition. Blend premultiplied colors at the edges.
        source = self.frame(now).convert("RGBa")
        self.name = face
        self.transition = (now, source, self.faces[face].convert("RGBa"))
        self.blends.clear()
        self.blink_at = None

    def frame(self, now: float) -> Image.Image:
        if self.transition is not None:
            start, source, target = self.transition
            phase = min(1.0, max(0.0, (now - start) / 0.165))
            if phase < 1:
                step = int(_smooth(phase) * 24 + 0.5)
                if step not in self.blends:
                    self.blends[step] = Image.blend(source, target, step / 24).convert("RGBA")
                return self.blends[step]
            self.transition = None
            self.blends.clear()
        if self.name == "idle":
            if self.blink_at is None:
                self.blink_at = now + random.uniform(3.4, 5.8)
            elapsed = now - self.blink_at
            if elapsed >= 0.338:
                self.blink_at = now + random.uniform(3.4, 5.8)
            elif elapsed >= 0:
                closed = _smooth(elapsed / 0.120) - _smooth((elapsed - 0.158) / 0.180)
                return self.blink_frames[int(12 * closed + 0.5)]
        return self.faces[self.name]

    def animated(self, now: float) -> bool:
        return (self.transition is not None or
                (self.name == "idle" and self.blink_at is not None and now >= self.blink_at))


_SOUNDS = {
    "success": tuple((hz, hz, i * 0.104, 0.24, 1.0) for i, hz in enumerate((660, 830.61, 987.77))),
    "failure": tuple((hz, hz, i * 0.104, 0.24, 1.0) for i, hz in enumerate((523.25, 392))),
}
_PEAK_LEVEL = {"success": 0.17, "failure": 0.15}


@lru_cache(maxsize=4)
def _pcm(kind):
    rate = 24000
    notes = _SOUNDS[kind]
    samples = [0.0] * (1 + math.ceil(rate * max(offset + length for _, _, offset, length, _ in notes)))
    for start_hz, end_hz, offset, length, weight in notes:
        phase = 0.0
        first = round(offset * rate)
        for frame in range(round(length * rate)):
            t = frame / rate
            attack = min(t / 0.004, 1.0)
            release = min((length - t) / 0.018, 1.0)
            envelope = attack * math.exp(-2.6 * t / length) * release
            tone = math.sin(phase)
            samples[first + frame] += weight * tone * envelope
            phase += 2 * math.pi * start_hz * (end_hz / start_hz) ** (t / length) / rate
    scale = 32767 * _PEAK_LEVEL[kind] / max(map(abs, samples))
    pcm = array("h", (round(v * scale) for v in samples))
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm.tobytes()


def _play(kind):
    try:
        subprocess.run(
            ["pacat", "--playback", "--raw", "--server=unix:/run/cage-audio/native",
             "--device=cage_output", "--format=s16le", "--channels=1", "--rate=24000",
             "--client-name=Cage Xiaoke", "--stream-name=Xiaoke"],
            input=_pcm(kind), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


class TouchSounds:
    """Play the press and release clips independently of turn cues."""

    audio_dir = Path(__file__).resolve().parent / "view" / "audio"

    def __init__(self):
        self.lock = threading.Lock()
        self.players = []
        self.timer = None
        self.generation = 0
        self.pressed_at = None

    def _start(self, kind):
        path = self.audio_dir / (kind + ".wav")
        try:
            # Match the web preview's 0.35 linear gain on Pulse's cubic scale.
            volume = round(65536 * 0.35 ** (1 / 3))
            player = subprocess.Popen(
                ["paplay", "--server=unix:/run/cage-audio/native", "--device=cage_output",
                 "--latency-msec=20", "--client-name=Cage Xiaoke", "--stream-name=Xiaoke " + kind,
                 "--volume=" + str(volume), str(path)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return
        self.players.append(player)
        threading.Thread(target=player.wait, daemon=True).start()

    def _cancel(self):
        self.generation += 1
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.pressed_at = None
        for player in self.players:
            if player.poll() is None:
                try:
                    player.terminate()
                except ProcessLookupError:
                    pass
        self.players.clear()

    def handle(self, kind):
        with self.lock:
            if kind in ("press", "cancel"):
                self._cancel()
            if kind == "press":
                self._start("press")
                self.pressed_at = time.monotonic()
            elif kind == "release" and self.pressed_at is not None:
                # Quick taps overlap the last 40 ms of the 10,497-frame press clip.
                delay = max(0.0, self.pressed_at + 10497 / 44100 - 0.040 - time.monotonic())
                self.pressed_at = None
                self.timer = threading.Timer(delay, self._release, (self.generation,))
                self.timer.daemon = True
                self.timer.start()

    def _release(self, generation):
        with self.lock:
            if generation == self.generation:
                self.timer = None
                self._start("release")


_touch = TouchSounds()


def chime(kind: str):
    if kind in ("press", "release", "cancel"):
        _touch.handle(kind)
    elif kind in _SOUNDS:
        threading.Thread(target=_play, args=(kind,), daemon=True).start()
