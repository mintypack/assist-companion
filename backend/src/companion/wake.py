import re
from functools import cache
from pathlib import Path
from typing import Annotated

import sentencepiece
from pydantic import AfterValidator

MAX_PHRASES = 5
MAX_WORDS = 4

_MODEL_DIR = Path(__file__).parent / "wake_model"
_WORD_RE = re.compile(r"^[a-z']+$")

MODEL_RELEASE = (_MODEL_DIR / "RELEASE").read_text(encoding="utf-8").strip()


def normalize_phrase(value: str) -> str:
    """Lowercase a wake phrase and collapse spaces; allow 1 to 4 words of a-z and apostrophes."""
    words = value.lower().split()
    if not 1 <= len(words) <= MAX_WORDS:
        raise ValueError(f"must be 1 to {MAX_WORDS} words")
    if not all(_WORD_RE.match(word) for word in words):
        raise ValueError("may only contain the letters a to z and apostrophes")
    return " ".join(words)


WakePhrase = Annotated[str, AfterValidator(normalize_phrase)]


def check_phrases(values: list[str]) -> list[str]:
    if len(values) > MAX_PHRASES:
        raise ValueError(f"at most {MAX_PHRASES} wake phrases")
    if len(set(values)) != len(values):
        raise ValueError("wake phrases must not repeat")
    return values


@cache
def _processor() -> sentencepiece.SentencePieceProcessor:
    return sentencepiece.SentencePieceProcessor(model_file=str(_MODEL_DIR / "bpe.model"))


def to_tokens(phrase: str) -> str:
    """Return the phrase as the space-separated BPE pieces the keyword spotter expects."""
    pieces: list[str] = _processor().encode(phrase.upper(), out_type=str)  # pyright: ignore[reportAssignmentType]
    return " ".join(pieces)
