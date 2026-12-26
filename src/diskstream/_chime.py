"""Short, optional completion sound. No audio service is required."""

import io
import math
import struct
import subprocess
import sys
import tempfile
import threading
import wave
from functools import lru_cache
from pathlib import Path

_playing = threading.Lock()


@lru_cache(maxsize=1)
def waveform() -> bytes:
    """Two overlapping glass-like resonances, 480 ms, peak below -24 dBFS."""
    rate = 24000
    pcm = bytearray()
    for i in range(rate * 480 // 1000):
        t = i / rate
        sample = 0.0
        for delay, frequency, level in ((0, 698, 1050), (0.082, 1047, 720)):
            age = t - delay
            if age >= 0:
                phase = math.tau * frequency * age
                envelope = (1 - math.exp(-230 * age)) * math.exp(-11 * age)
                sample += level * envelope * (math.sin(phase) + 0.12 * math.sin(2.71 * phase))
        pcm.extend(struct.pack("<h", round(sample * min(1, (0.48 - t) / 0.04))))
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(pcm)
    return out.getvalue()


def _play():
    try:
        if sys.platform == "win32":
            import winsound
            winsound.PlaySound(waveform(), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
            return
        players = ("afplay",) if sys.platform == "darwin" else ("paplay", "pw-play", "aplay")
        for player in players:
            path = Path("/usr/bin") / player
            if not path.is_file():
                continue
            with tempfile.TemporaryDirectory() as folder:
                clip = Path(folder) / "chime.wav"
                clip.write_bytes(waveform())
                result = subprocess.run([str(path), str(clip)], timeout=2, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if result.returncode == 0:
                    return
    except (ImportError, OSError, RuntimeError, subprocess.SubprocessError):
        pass
    finally:
        _playing.release()


def play():
    """Never block the UI or stack notifications."""
    if _playing.acquire(blocking=False):
        try:
            threading.Thread(target=_play, daemon=True).start()
        except RuntimeError:
            _playing.release()
