from companion.character import Character

_TOOL_SEARCH_HINT = (
    "Call tool_search with keywords or select:name1,name2 to load one of these before using it."
)


def _join(sections: list[str]) -> str:
    return "\n\n".join(section for section in sections if section)


def build_prompt_sections(
    character: Character,
    user_memory: str,
    assistant_memory: str,
    summaries: list[str],
    deferred_index: str,
    session_note: str,
) -> dict[str, str]:
    """Split the system prompt into persona, memory, and summaries; empty parts are "".

    The summaries part also holds the other-tools index and the session note, which follow
    the recent conversations in the prompt.
    """
    memory = []
    if user_memory.strip():
        memory.append(f"## About the owner\n{user_memory.strip()}")
    if assistant_memory.strip():
        memory.append(f"## Your notes\n{assistant_memory.strip()}")
    rest = []
    if summaries:
        bullets = "\n".join(f"- {s}" for s in summaries)
        rest.append(f"## Recent conversations\n{bullets}")
    if deferred_index.strip():
        rest.append(f"## Other tools\n{deferred_index.strip()}\n{_TOOL_SEARCH_HINT}")
    if session_note.strip():
        rest.append(f"## Earlier in this session\n{session_note.strip()}")
    return {
        "system": character.persona.strip(),
        "memory": _join(memory),
        "summaries": _join(rest),
    }


def build_system_prompt(
    character: Character,
    user_memory: str,
    assistant_memory: str,
    summaries: list[str],
    deferred_index: str,
    session_note: str,
) -> str:
    """Join the non-empty sections, most stable first, to maximise prompt cache hits."""
    sections = build_prompt_sections(
        character, user_memory, assistant_memory, summaries, deferred_index, session_note
    )
    return _join(list(sections.values()))
