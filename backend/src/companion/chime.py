"""The custom wake chime: one short audio file in the data directory, shared by all tablets."""

import dataclasses
import hashlib
import io
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mutagen
from mutagen.mp3 import MP3
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE

from companion.atomic import write_atomic

MAX_BYTES = 1_000_000
MAX_SECONDS = 2.0
NAME_LIMIT = 100
INFO_FILE = "chime.json"
# File extension stored for each accepted audio type
EXTENSIONS: dict[type, str] = {WAVE: "wav", MP3: "mp3", OggVorbis: "ogg", OggOpus: "ogg"}
AUDIO_FILES = {f"chime.{ext}" for ext in EXTENSIONS.values()}
TOO_BIG = "The file is over 1 MB."
NOT_AUDIO = "Use a WAV, MP3 or OGG file."


class ChimeError(ValueError):
    """An uploaded chime that cannot be used; the message is shown on the settings page."""


@dataclass(frozen=True)
class Chime:
    file: str  # audio file name in the data directory
    name: str  # name of the uploaded file, for display
    seconds: float
    version: str  # start of the file's SHA-256, changes with every new file

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def check_audio(data: bytes) -> tuple[str, float]:
    """Return the file extension and length of a usable chime, or raise ChimeError."""
    if not data:
        raise ChimeError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise ChimeError(TOO_BIG)
    try:
        audio = mutagen.File(io.BytesIO(data))
    except Exception:
        # Any parser failure on the uploaded bytes means the file is not usable audio
        audio = None
    ext = EXTENSIONS.get(type(audio))
    if audio is None or ext is None:
        raise ChimeError(NOT_AUDIO)
    seconds = float(audio.info.length)
    if seconds <= 0:
        raise ChimeError("The file holds no sound.")
    if seconds > MAX_SECONDS:
        # Round up so a 2.04 s file does not read as 2.0 s
        shown = math.ceil(seconds * 10) / 10
        raise ChimeError(f"The sound is {shown:.1f} s long, the limit is 2 s.")
    return ext, seconds


def display_name(name: str, ext: str) -> str:
    """The uploaded file's base name without control characters, or a default."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch for ch in base if ch.isprintable()).strip()
    return cleaned[:NAME_LIMIT] or f"chime.{ext}"


def save_chime(data_dir: Path, data: bytes, name: str) -> Chime:
    """Check and store an uploaded chime, replacing any earlier one."""
    ext, seconds = check_audio(data)
    chime = Chime(
        file=f"chime.{ext}",
        name=display_name(name, ext),
        seconds=round(seconds, 3),
        version=hashlib.sha256(data).hexdigest()[:16],
    )
    write_atomic(data_dir / chime.file, data)
    write_atomic(data_dir / INFO_FILE, json.dumps(chime.to_json(), indent=2))
    for other in AUDIO_FILES - {chime.file}:
        (data_dir / other).unlink(missing_ok=True)
    return chime


def current_chime(data_dir: Path) -> Chime | None:
    """The stored chime, or None when there is none or its files are missing or broken."""
    try:
        info = json.loads((data_dir / INFO_FILE).read_text(encoding="utf-8"))
        chime = Chime(
            file=str(info["file"]),
            name=str(info["name"]),
            seconds=float(info["seconds"]),
            version=str(info["version"]),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None
    # Only the chime's own file names are served, whatever the info file says
    if chime.file not in AUDIO_FILES or not (data_dir / chime.file).is_file():
        return None
    return chime


def remove_chime(data_dir: Path) -> None:
    """Delete the stored chime, so tablets go back to the built-in tone."""
    (data_dir / INFO_FILE).unlink(missing_ok=True)
    for file in AUDIO_FILES:
        (data_dir / file).unlink(missing_ok=True)
