from collections.abc import Iterable
from dataclasses import dataclass

MIN_SEGMENT_CHARS = 12
MAX_SEGMENT_CHARS = 200
MAX_TAG_CHARS = 24

CARD_CUE = "card"
NEUTRAL = "neutral"
TAG_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz_-")
SENTENCE_TERMINATORS = ".!?"
CLOSING_PUNCTUATION = ".,!?;:)"


@dataclass(frozen=True)
class Segment:
    text: str
    emotion: str
    cards: int


@dataclass(frozen=True)
class Chunk:
    text: str
    segments: list[Segment]


class SpeechChunker:
    """Strips cue tags from a streamed reply and splits it into speech segments.

    The segment buffer keeps whitespace collapsed (newlines are kept as a single
    marker so they can end a sentence). Cues are stored as (offset, name) pairs
    into that buffer.

    Removing a cue also removes one adjacent space: the space after it, or else
    the space before it when punctuation or the end of the text follows. Trailing
    whitespace of a delta is held back until the next one, since it may be that space.
    """

    def __init__(self, emotions: Iterable[str]) -> None:
        self._emotions = frozenset(emotions)
        self._held = ""
        self._buffer = ""
        self._cues: list[tuple[int, str]] = []
        self._emotion = NEUTRAL
        self._emitted = False
        self._after_cue = False
        self._held_space = ""

    def feed(self, delta: str) -> Chunk:
        out: list[str] = []
        for char in delta:
            self._accept(char, out)
        # A cue may start in the next delta, so trailing whitespace waits for it
        while out and out[-1].isspace():
            self._held_space = out.pop() + self._held_space
        return Chunk("".join(out), self._drain(final=False))

    def finish(self) -> Chunk:
        out: list[str] = []
        self._release_held(out)
        if self._after_cue:
            self._after_cue = False
            self._drop_space_before_cue(out)
        out.append(self._held_space)
        self._held_space = ""
        return Chunk("".join(out), self._drain(final=True))

    def _accept(self, char: str, out: list[str]) -> None:
        if self._held:
            if char == "]":
                name = self._held[1:]
                if name == CARD_CUE or name in self._emotions:
                    self._held = ""
                    self._cues.append((len(self._buffer), name))
                    self._after_cue = True
                else:
                    self._held += char
                    self._release_held(out)
                return
            if char in TAG_CHARS:
                self._held += char
                if len(self._held) > MAX_TAG_CHARS:
                    self._release_held(out)
                return
            self._release_held(out)
        if char == "[":
            self._held = "["
            return
        self._add_text(char, out)

    def _release_held(self, out: list[str]) -> None:
        held = self._held
        self._held = ""
        for char in held:
            self._add_text(char, out)

    def _drop_space_before_cue(self, out: list[str]) -> None:
        """Remove the space written just before the last cue, from the output and the buffer."""
        if self._held_space.endswith(" "):
            self._held_space = self._held_space[:-1]
        elif out and out[-1] == " ":
            out.pop()
        if self._buffer.endswith(" "):
            self._buffer = self._buffer[:-1]
            end = len(self._buffer)
            self._cues = [(min(pos, end), name) for pos, name in self._cues]

    def _add_text(self, char: str, out: list[str]) -> None:
        if self._after_cue:
            self._after_cue = False
            if char == " ":
                return
            if char in CLOSING_PUNCTUATION:
                self._drop_space_before_cue(out)
        if self._held_space:
            out.append(self._held_space)
            self._held_space = ""
        out.append(char)
        if not char.isspace():
            self._buffer += char
            return
        if not self._buffer:
            return
        marker = "\n" if char == "\n" else " "
        if self._buffer[-1] == " " and marker == "\n":
            self._buffer = self._buffer[:-1] + marker
        elif not self._buffer[-1].isspace():
            self._buffer += marker

    def _drain(self, final: bool) -> list[Segment]:
        segments: list[Segment] = []
        while self._buffer or (final and self._cues):
            cut = self._find_cut(final)
            if cut is None:
                break
            take_all_cues = final and cut == len(self._buffer)
            segment = self._take(cut, take_all_cues)
            if segment is not None:
                segments.append(segment)
        return segments

    def _find_cut(self, final: bool) -> int | None:
        cut = self._sentence_cut()
        if cut is None:
            if not final and len(self._buffer.rstrip()) <= MAX_SEGMENT_CHARS:
                return None
            cut = len(self._buffer)
        if len(self._text(cut)) > MAX_SEGMENT_CHARS:
            cut = self._split_point()
        return cut

    def _sentence_cut(self) -> int | None:
        """Return the end of the first complete sentence that may be emitted."""
        buffer = self._buffer
        for i, char in enumerate(buffer):
            ends_sentence = char == "\n" or (
                char in SENTENCE_TERMINATORS and i + 1 < len(buffer) and buffer[i + 1] in " \n"
            )
            if not ends_sentence:
                continue
            cut = i + 1
            if not self._emitted or len(self._text(cut)) >= MIN_SEGMENT_CHARS:
                return cut
        return None

    def _split_point(self) -> int:
        """Return where to cut an over-long buffer: after a comma, else at a space."""
        window = self._buffer[: MAX_SEGMENT_CHARS + 1]
        comma = window.rfind(", ")
        if comma > 0:
            return comma + 1
        space = max(window.rfind(" "), window.rfind("\n"))
        return space if space > 0 else MAX_SEGMENT_CHARS

    def _text(self, cut: int) -> str:
        return self._buffer[:cut].replace("\n", " ").strip()

    def _take(self, cut: int, take_all_cues: bool) -> Segment | None:
        text = self._text(cut)
        taken = [name for pos, name in self._cues if take_all_cues or pos < cut]
        kept = [(pos, name) for pos, name in self._cues if not (take_all_cues or pos < cut)]

        rest = self._buffer[cut:]
        trimmed = rest.lstrip(" \n")
        shift = cut + len(rest) - len(trimmed)
        self._buffer = trimmed
        self._cues = [(max(0, pos - shift), name) for pos, name in kept]

        emotions = [name for name in taken if name != CARD_CUE]
        if emotions:
            self._emotion = emotions[-1]
        cards = len(taken) - len(emotions)
        if not text and not cards:
            return None
        self._emitted = True
        return Segment(text, self._emotion, cards)
