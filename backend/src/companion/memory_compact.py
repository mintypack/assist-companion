import asyncio
import logging
from typing import Any, Protocol

from companion.memory import ENTRY_PREFIX, FILE_NAMES, MemoryFile, MemoryStore, is_entry

logger = logging.getLogger(__name__)


class Completer(Protocol):
    async def complete(self, messages: list[dict[str, Any]]) -> str: ...


# Share of the cap a compacted file aims for
TARGET_SHARE = 0.7
# A result under this share of the cap dropped too much to trust; the old file is kept
MIN_SHARE = 0.35
FENCE = "```"

INSTRUCTION = (
    "You keep a memory file of short entries for a personal assistant. Rewrite it to be "
    "shorter: merge entries that say the same thing, drop entries that are stale or "
    "superseded by newer ones, and keep every lasting fact. Answer with the entries only, "
    "one per line, each starting with '- ', {target} characters or fewer in total."
)


def parse_entries(answer: str) -> list[str] | None:
    """Return the entry texts of a model answer, or None when it is not only entries."""
    lines = [line.strip() for line in answer.strip().splitlines()]
    if len(lines) >= 2 and lines[0].startswith(FENCE) and lines[-1] == FENCE:
        lines = lines[1:-1]
    entries: list[str] = []
    for line in lines:
        if not line:
            continue
        if not is_entry(line):
            return None
        text = " ".join(line[len(ENTRY_PREFIX) :].split())
        if not text:
            return None
        entries.append(text)
    return entries or None


async def _compact_one(
    store: MemoryStore, llm: Completer, file: MemoryFile, timeout_s: float
) -> bool:
    name = FILE_NAMES[file]
    before = store.read(file)
    if any(line.strip() and not is_entry(line) for line in before.splitlines()):
        # Headings or notes added by hand would be lost, since only entries come back
        logger.warning("Not compacting %s: it has lines that are not entries", name)
        return False
    _, cap = store.fullness(file)
    messages = [
        {"role": "system", "content": INSTRUCTION.format(target=int(TARGET_SHARE * cap))},
        {"role": "user", "content": before},
    ]
    try:
        async with asyncio.timeout(timeout_s):
            answer = await llm.complete(messages)
    except TimeoutError:
        logger.warning("Compacting %s timed out after %gs", name, timeout_s)
        return False
    except Exception:
        logger.exception("Compacting %s failed", name)
        return False
    entries = parse_entries(answer)
    if entries is None:
        logger.warning("Compacting %s gave an answer that is not only entries", name)
        return False
    after = "".join(f"{ENTRY_PREFIX}{text}\n" for text in entries)
    if len(after) > cap or len(after) >= len(before):
        logger.warning(
            "Compacting %s gave %d characters, file has %d, cap is %d",
            name,
            len(after),
            len(before),
            cap,
        )
        return False
    if len(after) < MIN_SHARE * cap:
        logger.warning(
            "Compacting %s gave %d characters, too short for a cap of %d", name, len(after), cap
        )
        return False
    if not store.write_compacted(file, before, after):
        logger.info("%s changed while compacting; trying again at the next session end", name)
        return False
    logger.info("Compacted %s from %d to %d characters", name, len(before), len(after))
    return True


async def compact_memory(store: MemoryStore, llm: Completer, timeout_s: float) -> list[MemoryFile]:
    """Compact every nearly full memory file with one model call each; return those rewritten."""
    compacted: list[MemoryFile] = []
    files: tuple[MemoryFile, ...] = ("user", "memory")
    for file in files:
        if store.is_full(file) and await _compact_one(store, llm, file, timeout_s):
            compacted.append(file)
    return compacted
