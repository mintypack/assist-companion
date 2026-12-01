import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fakes import FakeClient, FakeSynthesizer

from companion.cards import CardBoard
from companion.cues import Segment
from companion.speech import SpeechError
from companion.voice import SpeechOut

pytestmark = pytest.mark.anyio

LIST = {"items": [{"text": "one"}]}


class BlockingSynthesizer:
    def __init__(self) -> None:
        self.sample_rate = 24000
        self.started = asyncio.Event()
        self.closed = False

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        try:
            self.started.set()
            await asyncio.Event().wait()
            yield b""
        finally:
            self.closed = True


def segment_msg(
    id: int, text: str, audio: bool, cards: list[str] | None = None, sample_rate: int = 22050
) -> tuple[str, dict[str, Any]]:
    return (
        "json",
        {
            "type": "segment",
            "id": id,
            "text": text,
            "emotion": "neutral",
            "cards": cards or [],
            "sample_rate": sample_rate,
            "audio": audio,
        },
    )


def end_msg(id: int) -> tuple[str, dict[str, Any]]:
    return ("json", {"type": "segment_end", "id": id})


async def test_segments_in_order_with_audio() -> None:
    client = FakeClient()
    synthesizer = FakeSynthesizer(
        {"First one.": [b"ab" * 10, b"cd" * 5], "Second.": [b"ef" * 3]},
        delays={"First one.": 0.05},
    )
    times = iter([7.0, 8.0, 9.0])
    out = SpeechOut(client, synthesizer, CardBoard(), clock=lambda: next(times))
    await out.put(Segment("First one.", "neutral", 0))
    await out.put(Segment("Second.", "neutral", 0))
    await out.finish()
    assert client.entries == [
        segment_msg(1, "First one.", True),
        ("bytes", 20),
        ("bytes", 10),
        end_msg(1),
        segment_msg(2, "Second.", True),
        ("bytes", 6),
        end_msg(2),
    ]
    assert out.first_audio_at == 7.0
    assert synthesizer.calls == ["First one.", "Second."]


async def test_tts_failure_sends_caption_only() -> None:
    client = FakeClient()
    synthesizer = FakeSynthesizer({"Broken.": [SpeechError("HTTP 500")]})
    out = SpeechOut(client, synthesizer, CardBoard())
    await out.put(Segment("Broken.", "neutral", 0))
    await out.finish()
    assert client.entries == [segment_msg(1, "Broken.", False), end_msg(1)]
    assert out.first_audio_at is None


async def test_failure_after_first_chunk_ends_segment_early() -> None:
    client = FakeClient()
    synthesizer = FakeSynthesizer(
        {"Cut off.": [b"ab", SpeechError("audio stream failed")], "Next.": [b"cd"]}
    )
    out = SpeechOut(client, synthesizer, CardBoard())
    await out.put(Segment("Cut off.", "neutral", 0))
    await out.put(Segment("Next.", "neutral", 0))
    await out.finish()
    assert client.entries == [
        segment_msg(1, "Cut off.", True),
        ("bytes", 2),
        end_msg(1),
        segment_msg(2, "Next.", True),
        ("bytes", 2),
        end_msg(2),
    ]


async def test_unexpected_synthesis_error_sends_caption_only(caplog) -> None:
    client = FakeClient()
    synthesizer = FakeSynthesizer({"Private words.": [ValueError("bug")]})
    out = SpeechOut(client, synthesizer, CardBoard())
    with caplog.at_level(logging.ERROR):
        await out.put(Segment("Private words.", "neutral", 0))
        await out.finish()
    assert client.entries == [segment_msg(1, "Private words.", False), end_msg(1)]
    [record] = [r for r in caplog.records if r.exc_info]
    assert "Private words." not in record.getMessage()


async def test_empty_text_is_not_synthesized() -> None:
    client = FakeClient()
    synthesizer = FakeSynthesizer({})
    out = SpeechOut(client, synthesizer, CardBoard())
    await out.put(Segment("", "joy", 0))
    await out.finish()
    assert synthesizer.calls == []
    assert client.entries[0][1]["audio"] is False


async def test_no_synthesizer() -> None:
    client = FakeClient()
    out = SpeechOut(client, None, CardBoard())
    await out.put(Segment("One.", "neutral", 0))
    await out.put(Segment("Two.", "neutral", 0))
    await out.finish()
    assert client.entries == [
        segment_msg(1, "One.", False, sample_rate=24000),
        end_msg(1),
        segment_msg(2, "Two.", False, sample_rate=24000),
        end_msg(2),
    ]


class RateFromAudioSynthesizer:
    """Learns its sample rate from the audio, as a WAV-reading synthesizer does."""

    def __init__(self) -> None:
        self.sample_rate = 24000

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        self.sample_rate = 44100
        yield b"\x00\x00"


async def test_segment_uses_rate_known_after_first_chunk() -> None:
    client = FakeClient()
    out = SpeechOut(client, RateFromAudioSynthesizer(), CardBoard())
    await out.put(Segment("One.", "neutral", 0))
    await out.finish()
    assert client.entries[0] == segment_msg(1, "One.", True, sample_rate=44100)


async def test_card_reveal_and_last_segment_reveals_rest() -> None:
    board = CardBoard()
    board.add("list", "First", None, LIST)
    board.add("list", "Second", None, LIST)
    client = FakeClient()
    out = SpeechOut(client, None, board)
    await out.put(Segment("Here is one.", "neutral", 1))
    await out.put(Segment("And that is all.", "neutral", 0))
    await out.finish()
    segments = [msg for kind, msg in client.entries if msg["type"] == "segment"]
    assert [segment["cards"] for segment in segments] == [["c1"], ["c2"]]


async def test_trailing_card_only_segment() -> None:
    board = CardBoard()
    board.add("list", "First", None, LIST)
    client = FakeClient()
    out = SpeechOut(client, None, board)
    await out.finish()
    assert client.entries == [
        segment_msg(1, "", False, cards=["c1"], sample_rate=24000),
        end_msg(1),
    ]


async def test_segment_ids_keep_increasing() -> None:
    board = CardBoard()
    client = FakeClient()
    out = SpeechOut(client, None, board)
    await out.put(Segment("One.", "neutral", 0))
    await asyncio.sleep(0.01)
    board.add("list", "Late", None, LIST)
    await out.finish()
    ids = [msg["id"] for kind, msg in client.entries if msg["type"] == "segment"]
    assert ids == [1, 2]
    assert client.entries[-2] == segment_msg(2, "", False, cards=["c1"], sample_rate=24000)


async def test_device_gone_stops_synthesis() -> None:
    client = FakeClient(fail=True)
    synthesizer = FakeSynthesizer({"One.": [b"ab"], "Two.": [b"cd"], "Three.": [b"ef"]})
    out = SpeechOut(client, synthesizer, CardBoard())
    await out.put(Segment("One.", "neutral", 0))
    await out.put(Segment("Two.", "neutral", 0))
    await out.put(Segment("Three.", "neutral", 0))
    await asyncio.wait_for(out.finish(), 1)
    assert out.gone is True
    assert synthesizer.calls == ["One."]
    assert client.entries == []


async def test_aclose_cancels_running_synthesis() -> None:
    synthesizer = BlockingSynthesizer()
    out = SpeechOut(FakeClient(), synthesizer, CardBoard())
    await out.put(Segment("Never spoken.", "neutral", 0))
    await asyncio.wait_for(synthesizer.started.wait(), 1)
    await asyncio.wait_for(out.aclose(), 1)
    assert synthesizer.closed is True
    await asyncio.wait_for(out.aclose(), 1)
    await asyncio.wait_for(out.finish(), 1)


async def test_announced_counts_segments_sent_to_device() -> None:
    out = SpeechOut(FakeClient(), None, CardBoard())
    assert out.announced == 0
    await out.put(Segment("One.", "neutral", 0))
    await out.put(Segment("Two.", "neutral", 0))
    await out.finish()
    assert out.announced == 2


async def test_announced_counts_trailing_card_segment() -> None:
    board = CardBoard()
    board.add("list", "First", None, LIST)
    out = SpeechOut(FakeClient(), None, board)
    await out.finish()
    assert out.announced == 1


async def test_announced_skips_segments_the_device_missed() -> None:
    out = SpeechOut(FakeClient(fail=True), None, CardBoard())
    await out.put(Segment("One.", "neutral", 0))
    await out.finish()
    assert out.announced == 0


async def test_audio_seconds_counts_sent_audio_and_not_captions() -> None:
    # 22050 Hz, 16-bit mono: 44100 bytes are one second
    synthesizer = FakeSynthesizer(
        {"One.": [b"\x00" * 44100, b"\x00" * 22050], "Two.": [b"\x00" * 88200], "Three.": []}
    )
    out = SpeechOut(FakeClient(), synthesizer, CardBoard())
    assert out.audio_seconds == 0
    await out.put(Segment("One.", "neutral", 0))
    await out.put(Segment("Two.", "neutral", 0))
    await out.put(Segment("Three.", "neutral", 0))
    await out.finish()
    assert out.audio_seconds == pytest.approx(3.5)
