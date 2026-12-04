from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from companion.atomic import write_atomic

MemoryFile = Literal["user", "memory"]

FILE_NAMES: dict[str, str] = {"user": "USER.md", "memory": "MEMORY.md"}
ENTRY_PREFIX = "- "
# Share of the cap at which a file counts as nearly full
FULL_SHARE = 0.9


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

    def read(self, file: MemoryFile) -> str:
        return self._read(file)

    def write_compacted(self, file: MemoryFile, before: str, after: str) -> bool:
        """Replace the file with a compacted version, keeping the old one as a backup.

        Nothing is written when the file no longer holds before, such as when an entry
        was saved while the compacted version was being made.
        """
        if self._read(file) != before:
            return False
        path = self._path(file)
        write_atomic(path.with_name(f"{path.name}.bak"), before)
        write_atomic(path, after)
        return True

    def fullness(self, file: MemoryFile) -> tuple[int, int]:
        """Return the file's length in characters and its cap."""
        return len(self._read(file)), self._caps[file]

    def is_full(self, file: MemoryFile) -> bool:
        length, cap = self.fullness(file)
        return length >= FULL_SHARE * cap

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
        # A change that does not grow the file is allowed, so a file over a lowered cap can shrink
        if len(content) > max(cap, len(self._read(file))):
            return (
                f"Error: {file} would be {len(content)} chars, cap is {cap}. "
                "Merge or remove entries first."
            )
        write_atomic(self._path(file), content)
        # A removal only shrinks the file, so it never needs the nearly-full note
        if success == "Removed." or len(content) < FULL_SHARE * cap:
            return success
        return (
            f"{success} {FILE_NAMES[file]} is now {round(100 * len(content) / cap)}% full "
            f"({len(content)} of {cap} characters). Merge or drop entries before adding more."
        )
