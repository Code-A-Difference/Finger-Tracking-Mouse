"""Short, soft sounds for a click, and for losing and finding the person.

The tones are made here rather than shipped, and played with what each system
already has, so nothing is added to the download. A sound that can't play is
skipped: it must never get in the way of the pointer.
"""

from __future__ import annotations

import array
import logging
import math
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

log = logging.getLogger(__name__)
RATE = 22050
# (pitch in Hz, length in seconds), one after another: down for lost, up for found
TONES = {"click": ((880, 0.05),), "lost": ((523, 0.13), (392, 0.2)), "found": ((392, 0.13), (523, 0.2))}


def wav_file(name: str, folder: Path | None = None) -> Path:
    folder = folder or Path(tempfile.gettempdir()) / "finger-mouse-ui"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.wav"
    if path.exists():
        return path
    samples = array.array("h")
    for pitch, seconds in TONES[name]:
        n = int(RATE * seconds)
        for i in range(n):
            # eased in and out, so it starts and ends without a pop
            samples.append(int(7000 * math.sin(math.pi * i / n) * math.sin(2 * math.pi * pitch * i / RATE)))
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples.tobytes())
    return path


def play(name: str) -> None:
    """Start the sound and return at once."""
    try:
        path = str(wav_file(name))
        if sys.platform == "win32":
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            return
        player = next((p for p in ("afplay", "paplay", "aplay") if shutil.which(p)), None)
        if player:
            subprocess.Popen([player, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:  # noqa: BLE001 - a missing sound is never worth stopping for
        log.debug("Sound %s didn't play: %s", name, exc)
