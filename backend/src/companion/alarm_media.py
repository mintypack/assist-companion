"""Ring sounds and videos: files in data/alarm-media, one picked at random when an alarm rings."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from companion.atomic import write_atomic

MEDIA_EXTENSIONS = {".mp3", ".ogg", ".wav", ".m4a", ".mp4", ".webm"}
VIDEO_EXTENSIONS = {".mp4", ".webm"}
MAX_BYTES = 50 * 1024 * 1024
FOLDER = "alarm-media"
NAME_LIMIT = 100
TOO_BIG = "The file is over 50 MB."
BAD_TYPE = "Use an MP3, OGG, WAV, M4A, MP4 or WEBM file."
UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]")


class MediaError(ValueError):
    """A ring file that cannot be stored or removed; the message is shown on the settings page."""


@dataclass(frozen=True)
class MediaFile:
    name: str
    size: int
    kind: Literal["audio", "video"]


def media_folder(data_dir: Path) -> Path:
    return data_dir / FOLDER


def media_kind(name: str) -> Literal["audio", "video"]:
    return "video" if Path(name).suffix.lower() in VIDEO_EXTENSIONS else "audio"


def media_url(name: str) -> str:
    """The path the stage and the settings page fetch a ring file from."""
    return "/alarm-media/" + quote(name, safe="")


def list_media(data_dir: Path) -> list[MediaFile]:
    """The usable ring files sorted by name; links that lead outside the folder are skipped."""
    folder = media_folder(data_dir)
    try:
        root = folder.resolve()
        entries = sorted(folder.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    found: list[MediaFile] = []
    for path in entries:
        if path.suffix.lower() not in MEDIA_EXTENSIONS:
            continue
        try:
            if not path.resolve().is_relative_to(root) or not path.is_file():
                continue
            size = path.stat().st_size
        except (OSError, RuntimeError):
            continue
        found.append(MediaFile(path.name, size, media_kind(path.name)))
    return found


def clean_name(name: str) -> str:
    """The uploaded file name reduced to letters, digits, dot, dash and underscore."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = UNSAFE_CHARS.sub("-", base).lstrip(".")
    suffix = Path(cleaned).suffix
    if suffix.lower() not in MEDIA_EXTENSIONS:
        raise MediaError(BAD_TYPE)
    if len(cleaned) > NAME_LIMIT:
        raise MediaError(f"The file name is over {NAME_LIMIT} characters.")
    return cleaned[: -len(suffix)] + suffix.lower()


def free_name(folder: Path, name: str) -> str:
    """name, or name with -2, -3, ... before the extension when the folder already has it."""
    path = Path(name)
    candidate = name
    number = 2
    while (folder / candidate).exists() or (folder / candidate).is_symlink():
        candidate = f"{path.stem}-{number}{path.suffix}"
        number += 1
    return candidate


def save_media(data_dir: Path, data: bytes | bytearray, name: str) -> MediaFile:
    """Store an uploaded ring file under a safe, unused name."""
    cleaned = clean_name(name)
    if not data:
        raise MediaError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise MediaError(TOO_BIG)
    folder = media_folder(data_dir)
    stored = free_name(folder, cleaned)
    write_atomic(folder / stored, data)
    return MediaFile(stored, len(data), media_kind(stored))


def remove_media(data_dir: Path, name: str) -> None:
    """Delete one listed ring file."""
    if name not in {item.name for item in list_media(data_dir)}:
        raise MediaError("No such file.")
    (media_folder(data_dir) / name).unlink()
