from companion.character import Character

_TOOL_SEARCH_HINT = (
    "Call tool_search with keywords or select:name1,name2 to load one of these before using it."
)


def _voice_block(emotions: tuple[str, ...]) -> str:
    lines = ["## Speaking", "Your replies are spoken aloud by a character on a screen."]
    if emotions:
        tags = " ".join(f"[{name}]" for name in emotions)
        lines.append(
            "To show a feeling, put one of these tags right before the sentence it belongs to: "
            f"{tags}. Use them only when the feeling is clear."
        )
    lines.append(
        "To show a table or list, call show_card, then write [card] in the sentence that "
        "mentions it. Describe the card briefly in speech; never read a table or list aloud "
        "item by item."
    )
    return "\n".join(lines)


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
    """Split the system prompt into its sections, in prompt order; empty sections are ""."""
    memory = []
    if user_memory.strip():
        memory.append(f"## About the owner\n{user_memory.strip()}")
    if assistant_memory.strip():
        memory.append(f"## Your notes\n{assistant_memory.strip()}")
    recent = ""
    if summaries:
        bullets = "\n".join(f"- {s}" for s in summaries)
        recent = f"## Recent conversations\n{bullets}"
    tool_index = ""
    if deferred_index.strip():
        tool_index = f"## Other tools\n{deferred_index.strip()}\n{_TOOL_SEARCH_HINT}"
    note = ""
    if session_note.strip():
        note = f"## Earlier in this session\n{session_note.strip()}"
    return {
        "system": _join([character.persona.strip(), _voice_block(character.emotions)]),
        "memory": _join(memory),
        "summaries": recent,
        "tool_index": tool_index,
        "session_note": note,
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
