import stat
from pathlib import Path

import pytest

from companion.atomic import write_atomic


def entries(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def test_writes_content_and_creates_parent(tmp_path):
    path = tmp_path / "nested" / "file.txt"
    write_atomic(path, "one\r\ntwo\n")
    assert path.read_bytes() == b"one\r\ntwo\n"
    assert entries(path.parent) == ["file.txt"]


def test_replaces_existing_file(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("old")
    write_atomic(path, "new")
    assert path.read_text() == "new"
    assert entries(tmp_path) == ["file.txt"]


def test_failed_replace_keeps_old_file_and_removes_temp(tmp_path, monkeypatch):
    path = tmp_path / "file.txt"
    path.write_text("old")

    def broken_replace(src: str, dst: Path) -> None:
        assert Path(src).name.startswith(".file.txt.")
        raise OSError("disk full")

    monkeypatch.setattr("companion.atomic.os.replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        write_atomic(path, "new")
    assert path.read_text() == "old"
    assert entries(tmp_path) == ["file.txt"]


def test_mode_is_applied(tmp_path):
    path = tmp_path / "file.txt"
    write_atomic(path, "x", mode=0o640)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    write_atomic(path, "y", mode=0o600)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
