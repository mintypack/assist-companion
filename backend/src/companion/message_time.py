"""The "Sent" line that gives each user message the owner's local time."""

import re
from datetime import datetime

_STAMP = re.compile(r"Sent [A-Z][a-z]{2} \d{4}-\d{2}-\d{2} \d{2}:\d{2}\n")


def stamp(text: str, local: datetime) -> str:
    """Put a line with the local weekday, date and time before text."""
    return f"Sent {local:%a %Y-%m-%d %H:%M}\n{text}"


def is_stamped(text: str) -> bool:
    return _STAMP.match(text) is not None


def strip_stamp(text: str) -> str:
    """Return text without its Sent line; text without one is returned unchanged."""
    found = _STAMP.match(text)
    return text[found.end() :] if found else text
