"""「需要你」: a run that waits for the player calls them.

A call is an ordinary notification whose title is ``CALL_TITLE``: the tool
that shows it to the player also plays a short sound and keeps a small card
on screen until the player says 知道了 or the run goes on by itself.

The volume (0 = no sound) and whether the sound/card shows are kept in
configs/player_call.json.  When ``assets/sounds/player_call.wav`` is missing,
:func:`chime_wav` synthesizes a clean two/three-note chime with stdlib
``wave`` + ``math`` so the call still sounds.
"""

from __future__ import annotations

import array
import io
import json
import logging
import math
from pathlib import Path
import sys
import tempfile
import wave

from yes_nk.compat.safe_json import write_text_atomic

logger = logging.getLogger(__name__)

CALL_TITLE = "需要你操作"
ROOT = Path(__file__).resolve().parents[2]
SOUND = ROOT / "assets" / "sounds" / "player_call.wav"
SETTINGS_FILE = ROOT / "configs" / "player_call.json"
VOLUME_KEY = "volume"
CARD_KEY = "card"
SOUND_KEY = "sound"
STALL_KEY = "stall_seconds"
# 30 s to 2 min; a battle stays at 3 minutes.
STALL_DEFAULT, STALL_MIN, STALL_MAX = 60, 30, 120
DEFAULT_VOLUME = 80

# Synthesized chime: a short C-E-G arpeggio with a soft attack and exp decay.
SAMPLE_RATE = 44100
CHIME_NOTES = ((1046.50, 0.00, 0.28), (1318.51, 0.11, 0.30), (1567.98, 0.22, 0.32))
CHIME_DURATION_SECONDS = 0.56


def _read() -> dict:
    try:
        saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _save(**values) -> None:
    saved = _read()
    saved.update(values)
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(SETTINGS_FILE, json.dumps(saved))
    except OSError as exc:
        logger.warning(f"player call: setting not saved ({exc})")


def volume() -> int:
    """0..100; 0 is no sound."""
    try:
        return max(0, min(100, int(_read().get(VOLUME_KEY, DEFAULT_VOLUME))))
    except (TypeError, ValueError):
        return DEFAULT_VOLUME


def set_volume(value: int) -> None:
    _save(**{VOLUME_KEY: max(0, min(100, int(value)))})


def stall_seconds() -> int:
    try:
        value = int(_read().get(STALL_KEY, STALL_DEFAULT))
    except (TypeError, ValueError):
        return STALL_DEFAULT
    return max(STALL_MIN, min(STALL_MAX, value))


def set_stall_seconds(value: int) -> None:
    _save(**{STALL_KEY: max(STALL_MIN, min(STALL_MAX, int(value)))})


def sound_on() -> bool:
    return bool(_read().get(SOUND_KEY, True))


def set_sound_on(on: bool) -> None:
    _save(**{SOUND_KEY: bool(on)})


def card_on() -> bool:
    return bool(_read().get(CARD_KEY, True))


def set_card_on(on: bool) -> None:
    _save(**{CARD_KEY: bool(on)})


def is_call(title) -> bool:
    return str(title or "") == CALL_TITLE


def chime_wav(level: int = 100, sample_rate: int = SAMPLE_RATE) -> bytes:
    """A clean synthesized chime as 16-bit mono PCM WAV bytes.

    Generated in memory with the stdlib ``wave`` + ``math`` modules, scaled
    by ``(level/100)**2`` like the slider's volume curve.
    """
    level = max(0, min(100, int(level)))
    gain = (level / 100.0) ** 2
    count = int(CHIME_DURATION_SECONDS * sample_rate)
    samples = [0.0] * count
    for frequency, start, length in CHIME_NOTES:
        first = int(start * sample_rate)
        last = min(count, first + int(length * sample_rate))
        for index in range(first, last):
            t = (index - first) / sample_rate
            attack = min(1.0, t / 0.005)
            envelope = attack * math.exp(-t * 9.0)
            samples[index] += 0.30 * envelope * math.sin(2.0 * math.pi * frequency * t)
    # Global fade-out to avoid a click at the end.
    fade = max(1, int(0.02 * sample_rate))
    for index in range(max(0, count - fade), count):
        samples[index] *= (count - index) / fade
    pcm = array.array("h")
    for value in samples:
        scaled = int(round(value * gain * 32767.0))
        pcm.append(max(-32768, min(32767, scaled)))
    if sys.byteorder != "little":
        pcm.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(pcm.tobytes())
    return out.getvalue()


def _scale_wav(source: Path, level: int, target: Path) -> Path:
    with wave.open(str(source), "rb") as reader:
        params = reader.getparams()
        frames = reader.readframes(reader.getnframes())
    if params.sampwidth != 2:
        return source
    gain = (level / 100.0) ** 2
    samples = array.array("h")
    samples.frombytes(frames)
    if sys.byteorder != "little":
        samples.byteswap()
    scaled = array.array(
        "h",
        (max(-32768, min(32767, int(round(value * gain)))) for value in samples),
    )
    if sys.byteorder != "little":
        scaled.byteswap()
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as writer:
        writer.setparams(params)
        writer.writeframes(scaled.tobytes())
    return target


def sound_at(level: int, folder: Path | None = None) -> Path | None:
    """The sound at ``level`` (0..100) as its own file; synthesized when the
    bundled wav is missing.  Windows plays a file without waiting only from
    disk, and has no volume of its own for it."""
    level = max(0, min(100, int(level)))
    if SOUND.is_file() and level >= 100:
        return SOUND
    folder = Path(tempfile.gettempdir()) if folder is None else Path(folder)
    try:
        if SOUND.is_file():
            target = folder / f"yes-nk-player-call-{level}.wav"
            if target.is_file() and target.stat().st_mtime >= SOUND.stat().st_mtime:
                return target
            return _scale_wav(SOUND, level, target)
        target = folder / f"yes-nk-player-call-synth-{level}.wav"
        if target.is_file() and target.stat().st_size > 44:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(chime_wav(level))
        return target
    except Exception as exc:
        logger.info(f"player call: sound at {level} not made ({exc}), fallback")
        return None


def call(task, message: str) -> None:
    """The run waits for the player: log it and call them."""
    warn = getattr(task, "log_warning", None)
    if callable(warn):
        warn(message)
    notify = getattr(task, "notification", None)
    if callable(notify):
        try:
            notify(message, title=CALL_TITLE, tray=True)
            return
        except TypeError:
            try:
                notify(message, title=CALL_TITLE)
                return
            except Exception:
                pass
        except Exception:
            pass
    if callable(warn):
        try:
            warn(message, notify=True)
        except Exception:
            pass


def play_sound(level: int | None = None) -> bool:
    """The call's sound at the set volume, without waiting for it; the Windows
    beep when the file cannot be played.  False when neither went (or the
    volume is 0, or the sound is off).  ``level`` given = 试听 at that volume."""
    if level is None and not sound_on():
        return False
    level = volume() if level is None else max(0, min(100, int(level)))
    if level <= 0 or sys.platform != "win32":
        return False
    try:
        import winsound
    except ImportError:
        return False
    try:
        sound = sound_at(level)
        if sound is not None and sound.is_file():
            winsound.PlaySound(
                str(sound),
                winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
            return True
    except RuntimeError as exc:  # no sound device, a broken file
        logger.info(f"player call: sound file not played ({exc}), Windows beep instead")
    try:
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        return True
    except RuntimeError as exc:
        logger.info(f"player call: no sound ({exc})")
        return False


__all__ = [
    "CALL_TITLE",
    "CARD_KEY",
    "DEFAULT_VOLUME",
    "SETTINGS_FILE",
    "SOUND",
    "SOUND_KEY",
    "STALL_DEFAULT",
    "STALL_KEY",
    "call",
    "card_on",
    "chime_wav",
    "is_call",
    "play_sound",
    "set_card_on",
    "set_sound_on",
    "set_stall_seconds",
    "set_volume",
    "sound_at",
    "sound_on",
    "stall_seconds",
    "volume",
]
