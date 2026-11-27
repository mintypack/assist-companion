from companion.character import Character

_TOOL_SEARCH_HINT = (
    "Call tool_search with keywords or select:name1,name2 to load one of these before using it."
)


def build_system_prompt(
    character: Character,
    user_memory: str,
    assistant_memory: str,
    summaries: list[str],
    deferred_index: str,
    session_note: str,
) -> str:
    """Join the non-empty sections, most stable first, to maximise prompt cache hits."""
    sections = [character.persona.strip()]
    if user_memory.strip():
        sections.append(f"## About the owner\n{user_memory.strip()}")
    if assistant_memory.strip():
        sections.append(f"## Your notes\n{assistant_memory.strip()}")
    if summaries:
        bullets = "\n".join(f"- {s}" for s in summaries)
        sections.append(f"## Recent conversations\n{bullets}")
    if deferred_index.strip():
        sections.append(f"## Other tools\n{deferred_index.strip()}\n{_TOOL_SEARCH_HINT}")
    if session_note.strip():
        sections.append(f"## Earlier in this session\n{session_note.strip()}")
    return "\n\n".join(sections)
