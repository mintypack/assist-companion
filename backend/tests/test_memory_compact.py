import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from companion.memory import MemoryStore
from companion.memory_compact import compact_memory, parse_entries

FULL = "".join(f"- fact number {i} about the owner\n" for i in range(3))  # 96 characters


class CompactLLM:
    def __init__(self, answer: str | Exception, before: Callable[[], object] | None = None) -> None:
        self.answer = answer
        self.before = before
        self.calls: list[list[dict[str, Any]]] = []

    async def complete(self, messages: list[dict[str, Any]]) -> str:
        self.calls.append(messages)
        if self.before is not None:
            self.before()
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class HangingLLM:
    async def complete(self, messages: list[dict[str, Any]]) -> str:
        await asyncio.sleep(10)
        return "- never"


def full_store(tmp_path: Path, cap: int = 100, content: str = FULL) -> MemoryStore:
    (tmp_path / "USER.md").write_text(content)
    return MemoryStore(tmp_path, cap, 100)


def user(tmp_path: Path) -> str:
    return (tmp_path / "USER.md").read_text()


def test_full_file_fixture_is_at_ninety_six_percent() -> None:
    assert len(FULL) == 96


@pytest.mark.anyio
async def test_full_file_is_compacted_and_backed_up(tmp_path):
    store = full_store(tmp_path)
    llm = CompactLLM("- fact 0 about the owner\n- facts 1 and 2 too")
    assert await compact_memory(store, llm, 5) == ["user"]
    assert user(tmp_path) == "- fact 0 about the owner\n- facts 1 and 2 too\n"
    assert (tmp_path / "USER.md.bak").read_text() == FULL


@pytest.mark.anyio
async def test_file_below_ninety_percent_is_not_sent(tmp_path):
    store = full_store(tmp_path, content="- short\n")
    llm = CompactLLM("- x")
    assert await compact_memory(store, llm, 5) == []
    assert llm.calls == []


@pytest.mark.anyio
async def test_instruction_names_target(tmp_path):
    store = full_store(tmp_path)
    llm = CompactLLM("- x")
    await compact_memory(store, llm, 5)
    system, content = llm.calls[0]
    assert system["role"] == "system" and "70 characters" in system["content"]
    assert content == {"role": "user", "content": FULL}


@pytest.mark.anyio
async def test_fenced_answer_is_accepted(tmp_path):
    store = full_store(tmp_path)
    llm = CompactLLM("```\n- one fact about the owner\n\n- two facts\n```")
    assert await compact_memory(store, llm, 5) == ["user"]
    assert user(tmp_path) == "- one fact about the owner\n- two facts\n"


@pytest.mark.anyio
async def test_non_entry_line_rejects_answer(tmp_path):
    store = full_store(tmp_path)
    assert await compact_memory(store, CompactLLM("# Memory\n- one"), 5) == []
    assert user(tmp_path) == FULL
    assert not (tmp_path / "USER.md.bak").exists()


@pytest.mark.anyio
@pytest.mark.parametrize("answer", ["- " + "x" * 93, "- " + "x" * 120])
async def test_answer_over_cap_or_not_shorter_is_rejected(tmp_path, answer):
    store = full_store(tmp_path)
    assert await compact_memory(store, CompactLLM(answer), 5) == []
    assert user(tmp_path) == FULL


@pytest.mark.anyio
async def test_file_changed_meanwhile_is_left(tmp_path):
    store = full_store(tmp_path, cap=200, content=FULL + "- more " + "y" * 80 + "\n")
    merged = "- merged facts about the owner, " + "z" * 50
    llm = CompactLLM(merged, before=lambda: store.add("user", "new fact"))
    assert await compact_memory(store, llm, 5) == []
    assert user(tmp_path).endswith("- new fact\n")
    assert not (tmp_path / "USER.md.bak").exists()


@pytest.mark.anyio
async def test_model_error_leaves_file(tmp_path):
    store = full_store(tmp_path)
    assert await compact_memory(store, CompactLLM(RuntimeError("down")), 5) == []
    assert user(tmp_path) == FULL


@pytest.mark.anyio
async def test_model_timeout_leaves_file(tmp_path):
    store = full_store(tmp_path)
    assert await compact_memory(store, HangingLLM(), 0.01) == []
    assert user(tmp_path) == FULL


@pytest.mark.anyio
async def test_cap_lowered_below_size_still_compacts(tmp_path):
    store = full_store(tmp_path, cap=60)
    llm = CompactLLM("- all three facts about the owner")
    assert await compact_memory(store, llm, 5) == ["user"]
    assert user(tmp_path) == "- all three facts about the owner\n"
    assert "42 characters" in llm.calls[0][0]["content"]


def test_parse_entries_normalizes_and_rejects() -> None:
    assert parse_entries("-   a  b \n\n- c") == ["a b", "c"]
    assert parse_entries("```markdown\n- a\n```") == ["a"]
    assert parse_entries("") is None
    assert parse_entries("```\n```") is None
    assert parse_entries("- a\nnote") is None
    assert parse_entries("- ") is None


@pytest.mark.anyio
async def test_answer_far_below_target_is_rejected(tmp_path, caplog):
    store = full_store(tmp_path)
    assert await compact_memory(store, CompactLLM("- the owner"), 5) == []
    assert user(tmp_path) == FULL
    assert not (tmp_path / "USER.md.bak").exists()
    assert "too short" in caplog.text


@pytest.mark.anyio
async def test_file_with_non_entry_lines_is_not_compacted(tmp_path, caplog):
    content = "# Owner\n" + FULL
    store = full_store(tmp_path, cap=110, content=content)
    llm = CompactLLM("- fact 0 about the owner\n- facts 1 and 2 too")
    assert await compact_memory(store, llm, 5) == []
    assert llm.calls == []
    assert user(tmp_path) == content
    assert "lines that are not entries" in caplog.text
