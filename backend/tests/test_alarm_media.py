from pathlib import Path

import pytest

from companion import alarm_media
from companion.alarm_media import (
    ALARM,
    REMINDER,
    MediaError,
    MediaFile,
    list_media,
    media_url,
    remove_media,
    save_media,
)


def folder(data: Path) -> Path:
    path = data / "alarm-media"
    path.mkdir(parents=True, exist_ok=True)
    return path


def test_list_filters_and_sorts(tmp_path: Path) -> None:
    media = folder(tmp_path)
    (media / "b.mp4").write_bytes(b"12")
    (media / "A.MP3").write_bytes(b"1")
    (media / "notes.txt").write_text("skip")
    (media / "dir.ogg").mkdir()
    assert list_media(ALARM, tmp_path) == [
        MediaFile("A.MP3", 1, "audio"),
        MediaFile("b.mp4", 2, "video"),
    ]


def test_list_missing_folder_is_empty(tmp_path: Path) -> None:
    assert list_media(ALARM, tmp_path) == []


def test_list_skips_links_outside_the_folder(tmp_path: Path) -> None:
    media = folder(tmp_path)
    outside = tmp_path / "secret.mp3"
    outside.write_bytes(b"x")
    (media / "link.mp3").symlink_to(outside)
    (media / "real.mp3").write_bytes(b"y")
    (media / "inner.mp3").symlink_to(media / "real.mp3")
    assert [item.name for item in list_media(ALARM, tmp_path)] == ["inner.mp3", "real.mp3"]


def test_save_sanitizes_name(tmp_path: Path) -> None:
    saved = save_media(ALARM, tmp_path, b"abc", "../../.my song (1)#.MP3")
    assert saved == MediaFile("my-song--1--.mp3", 3, "audio")
    assert (tmp_path / "alarm-media" / "my-song--1--.mp3").read_bytes() == b"abc"


def test_save_dedupes_names(tmp_path: Path) -> None:
    names = [save_media(ALARM, tmp_path, b"a", "ring.mp3").name for _ in range(3)]
    assert names == ["ring.mp3", "ring-2.mp3", "ring-3.mp3"]


@pytest.mark.parametrize(
    "name", ["ring.txt", "ring", ".mp3", "...mp3", "dir/.ogg", "a" * 97 + ".mp3"]
)
def test_save_rejects_bad_names(tmp_path: Path, name: str) -> None:
    with pytest.raises(MediaError):
        save_media(ALARM, tmp_path, b"a", name)
    assert list_media(ALARM, tmp_path) == []


def test_save_rejects_empty_and_oversize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(MediaError):
        save_media(ALARM, tmp_path, b"", "a.mp3")
    monkeypatch.setattr(alarm_media, "MAX_BYTES", 3)
    with pytest.raises(MediaError, match="50 MB"):
        save_media(ALARM, tmp_path, b"1234", "a.mp3")
    assert save_media(ALARM, tmp_path, b"123", "a.mp3").size == 3


def test_remove(tmp_path: Path) -> None:
    save_media(ALARM, tmp_path, b"a", "a.mp3")
    remove_media(ALARM, tmp_path, "a.mp3")
    assert list_media(ALARM, tmp_path) == []
    for name in ("a.mp3", "../x.mp3", ""):
        with pytest.raises(MediaError):
            remove_media(ALARM, tmp_path, name)


def test_remove_ignores_files_outside_the_folder(tmp_path: Path) -> None:
    folder(tmp_path)
    (tmp_path / "keep.mp3").write_bytes(b"x")
    with pytest.raises(MediaError):
        remove_media(ALARM, tmp_path, "../keep.mp3")
    assert (tmp_path / "keep.mp3").exists()


def test_url_is_percent_encoded() -> None:
    assert media_url(ALARM, "a b#1.mp3") == "/alarm-media/a%20b%231.mp3"


def test_save_accepts_bytearray_and_a_name_of_100_characters(tmp_path: Path) -> None:
    saved = save_media(ALARM, tmp_path, bytearray(b"abc"), "a" * 96 + ".mp3")
    assert saved.size == 3
    assert len(saved.name) == 100


def test_reminder_folder_accepts_pictures_and_video(tmp_path: Path) -> None:
    saved = [save_media(REMINDER, tmp_path, b"x", name) for name in ("a.gif", "b.png", "c.mp4")]
    assert [item.kind for item in saved] == ["image", "image", "video"]
    assert (tmp_path / "reminder-media" / "a.gif").read_bytes() == b"x"
    with pytest.raises(MediaError, match="GIF, WEBP, PNG, JPG, MP4 or WEBM"):
        save_media(REMINDER, tmp_path, b"x", "d.mp3")
    assert media_url(REMINDER, "a b.gif") == "/reminder-media/a%20b.gif"


def test_folders_are_separate(tmp_path: Path) -> None:
    save_media(REMINDER, tmp_path, b"x", "a.mp4")
    assert list_media(ALARM, tmp_path) == []
    with pytest.raises(MediaError):
        remove_media(ALARM, tmp_path, "a.mp4")
    assert [item.name for item in list_media(REMINDER, tmp_path)] == ["a.mp4"]
