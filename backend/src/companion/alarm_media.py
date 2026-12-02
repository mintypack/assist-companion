"""Media folders: ring sounds and videos in alarm-media, reminder pictures in reminder-media."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from companion.atomic import write_atomic

IMAGE_EXTENSIONS = frozenset({".gif", ".webp", ".png", ".jpg", ".jpeg"})
MAX_BYTES = 50 * 1024 * 1024
NAME_LIMIT = 100
TOO_BIG = "The file is over 50 MB."
UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]")


@dataclass(frozen=True)
class MediaFolder:
    """One folder under the data directory with the file types it accepts."""

    folder: str
    extensions: frozenset[str]
    videos: frozenset[str]
    bad_type: str


ALARM = MediaFolder(
    "alarm-media",
    frozenset({".mp3", ".ogg", ".wav", ".m4a", ".mp4", ".webm"}),
    frozenset({".mp4", ".webm"}),
    "Use an MP3, OGG, WAV, M4A, MP4 or WEBM file.",
)
REMINDER = MediaFolder(
    "reminder-media",
    frozenset({".gif", ".webp", ".png", ".jpg", ".jpeg", ".mp4", ".webm"}),
    frozenset({".mp4", ".webm"}),
    "Use a GIF, WEBP, PNG, JPG, MP4 or WEBM file.",
)


class MediaError(ValueError):
    """A media file that cannot be stored or removed; the message is shown on the settings page."""


@dataclass(frozen=True)
class MediaFile:
    name: str
    size: int
    kind: Literal["audio", "video", "image"]


def media_folder(kind: MediaFolder, data_dir: Path) -> Path:
    return data_dir / kind.folder


def media_kind(kind: MediaFolder, name: str) -> Literal["audio", "video", "image"]:
    suffix = Path(name).suffix.lower()
    if suffix in kind.videos:
        return "video"
    return "image" if suffix in IMAGE_EXTENSIONS else "audio"


def media_url(kind: MediaFolder, name: str) -> str:
    """The path the stage and the settings page fetch a file of this folder from."""
    return f"/{kind.folder}/" + quote(name, safe="")


def list_media(kind: MediaFolder, data_dir: Path) -> list[MediaFile]:
    """The usable files sorted by name; links that lead outside the folder are skipped."""
    folder = media_folder(kind, data_dir)
    try:
        root = folder.resolve()
        entries = sorted(folder.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    found: list[MediaFile] = []
    for path in entries:
        if path.suffix.lower() not in kind.extensions:
            continue
        try:
            if not path.resolve().is_relative_to(root) or not path.is_file():
                continue
            size = path.stat().st_size
        except (OSError, RuntimeError):
            continue
        found.append(MediaFile(path.name, size, media_kind(kind, path.name)))
    return found


def clean_name(kind: MediaFolder, name: str) -> str:
    """The uploaded file name reduced to letters, digits, dot, dash and underscore."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = UNSAFE_CHARS.sub("-", base).lstrip(".")
    suffix = Path(cleaned).suffix
    if suffix.lower() not in kind.extensions:
        raise MediaError(kind.bad_type)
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


def save_media(kind: MediaFolder, data_dir: Path, data: bytes | bytearray, name: str) -> MediaFile:
    """Store an uploaded file under a safe, unused name."""
    cleaned = clean_name(kind, name)
    if not data:
        raise MediaError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise MediaError(TOO_BIG)
    folder = media_folder(kind, data_dir)
    stored = free_name(folder, cleaned)
    write_atomic(folder / stored, data)
    return MediaFile(stored, len(data), media_kind(kind, stored))


def remove_media(kind: MediaFolder, data_dir: Path, name: str) -> None:
    """Delete one listed file."""
    if name not in {item.name for item in list_media(kind, data_dir)}:
        raise MediaError("No such file.")
    (media_folder(kind, data_dir) / name).unlink()
