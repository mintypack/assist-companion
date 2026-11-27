import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MemoryFile = Literal["user", "memory"]

FILE_NAMES: dict[str, str] = {"user": "USER.md", "memory": "MEMORY.md"}
ENTRY_PREFIX = "- "


@dataclass(frozen=True)
class MemorySnapshot:
    user: str
    memory: str


def is_entry(line: str) -> bool:
    return line.startswith(ENTRY_PREFIX)


def entry_text(line: str) -> str:
    return line[len(ENTRY_PREFIX) :]


class MemoryStore:
    def __init__(self, memory_dir: Path, user_max_chars: int, memory_max_chars: int) -> None:
        self._dir = memory_dir
        self._caps = {"user": user_max_chars, "memory": memory_max_chars}

    def snapshot(self) -> MemorySnapshot:
        return MemorySnapshot(user=self._read("user"), memory=self._read("memory"))

    def add(self, file: MemoryFile, text: str) -> str:
        text = " ".join(text.split())
        if not text:
            return "Error: text is empty"
        lines = self._lines(file)
        lines.append(ENTRY_PREFIX + text)
        return self._commit(file, lines, "Saved.")

    def replace(self, file: MemoryFile, old: str, new: str) -> str:
        new = " ".join(new.split())
        if not new:
            return "Error: text is empty"
        lines = self._lines(file)
        index = self._find_entry(lines, old)
        if isinstance(index, str):
            return index
        lines[index] = ENTRY_PREFIX + new
        return self._commit(file, lines, "Replaced.")

    def remove(self, file: MemoryFile, old: str) -> str:
        lines = self._lines(file)
        index = self._find_entry(lines, old)
        if isinstance(index, str):
            return index
        del lines[index]
        return self._commit(file, lines, "Removed.")

    def _path(self, file: str) -> Path:
        return self._dir / FILE_NAMES[file]

    def _read(self, file: str) -> str:
        try:
            return self._path(file).read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def _lines(self, file: str) -> list[str]:
        return self._read(file).splitlines()

    def _find_entry(self, lines: list[str], old: str) -> int | str:
        if not old:
            return "Error: old is empty"
        matches = [i for i, line in enumerate(lines) if is_entry(line) and old in entry_text(line)]
        if not matches:
            return f"Error: no entry contains '{old}'"
        if len(matches) > 1:
            return f"Error: '{old}' matches {len(matches)} entries, be more specific"
        return matches[0]

    def _commit(self, file: str, lines: list[str], success: str) -> str:
        content = "\n".join(lines) + "\n" if lines else ""
        cap = self._caps[file]
        if len(content) > cap:
            return (
                f"Error: {file} would be {len(content)} chars, cap is {cap}. "
                "Merge or remove entries first."
            )
        self._write(self._path(file), content)
        return success

    def _write(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
