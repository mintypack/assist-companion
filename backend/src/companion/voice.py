import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, Protocol

from companion.cards import CardBoard
from companion.cues import NEUTRAL, Segment
from companion.speech import DEFAULT_SAMPLE_RATE, SpeechError, Synthesizer

logger = logging.getLogger(__name__)


class Client(Protocol):
    stage: bool
    app: bool
    camera: bool

    async def send(self, message: dict[str, Any]) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...


class SpeechOut:
    """Synthesizes a turn's segments one at a time and sends them to one device.

    A single worker task drains the queue, so segments, their audio, and their
    ends reach the device in order without interleaving.
    """

    def __init__(
        self,
        device: Client,
        synthesizer: Synthesizer | None,
        board: CardBoard,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._device = device
        self._synthesizer = synthesizer
        self._board = board
        self._clock = clock
        self._queue: asyncio.Queue[Segment | None] = asyncio.Queue()
        self._finishing = False
        self._next_id = 1
        self._announced = 0
        self.first_audio_at: float | None = None
        # Seconds of audio sent to the device; caption-only segments add nothing
        self.audio_seconds = 0.0
        self.gone = False
        self._worker = asyncio.create_task(self._run())

    @property
    def announced(self) -> int:
        """Number of segments the device was told about, captions included."""
        return self._announced

    async def put(self, segment: Segment) -> None:
        await self._queue.put(segment)

    async def finish(self) -> None:
        self._finishing = True
        await self._queue.put(None)
        await asyncio.wait({self._worker})

    async def aclose(self) -> None:
        self._worker.cancel()
        await asyncio.wait({self._worker})

    async def _run(self) -> None:
        try:
            while True:
                segment = await self._queue.get()
                if segment is None:
                    await self._send_trailing_cards()
                    return
                if not self.gone:
                    await self._speak(segment)
        except Exception:
            logger.exception("speech output stopped")

    def _reveal(self, segment: Segment) -> list[str]:
        """Reveal the segment's cards, or every remaining card for the turn's last segment.

        Once finishing, the queue ends with the end marker, so a queue holding only
        that marker means this segment is the last one.
        """
        if self._finishing and self._queue.qsize() == 1:
            return self._board.reveal_all()
        return self._board.reveal(segment.cards)

    async def _send_trailing_cards(self) -> None:
        if self.gone:
            return
        cards = self._board.reveal_all()
        if not cards:
            return
        segment_id = self._take_id()
        if await self._announce(segment_id, "", NEUTRAL, cards, audio=False):
            await self._send({"type": "segment_end", "id": segment_id})

    async def _speak(self, segment: Segment) -> None:
        stream: AsyncIterator[bytes] | None = None
        try:
            first: bytes | None = None
            if self._synthesizer is not None and segment.text:
                stream = self._synthesizer.synthesize(segment.text)
                first = await self._first_chunk(stream)
            segment_id = self._take_id()
            cards = self._reveal(segment)
            audio = first is not None
            if not await self._announce(segment_id, segment.text, segment.emotion, cards, audio):
                return
            if stream is not None and first is not None:
                if not await self._stream_audio(stream, first):
                    return
            await self._send({"type": "segment_end", "id": segment_id})
        finally:
            if stream is not None:
                close = getattr(stream, "aclose", None)
                if close is not None:
                    await close()

    async def _first_chunk(self, stream: AsyncIterator[bytes]) -> bytes | None:
        """Return the first audio chunk, or None when synthesis gives no audio."""
        try:
            return await anext(stream)
        except StopAsyncIteration:
            return None
        except SpeechError as error:
            logger.info("speech synthesis failed, sending caption only: %s", error)
            return None
        except Exception:
            logger.exception("speech synthesis failed, sending caption only")
            return None

    async def _stream_audio(self, stream: AsyncIterator[bytes], first: bytes) -> bool:
        """Send the segment's audio; return False once the device is gone."""
        if not await self._send_audio(first):
            return False
        try:
            async for chunk in stream:
                if not await self._send_audio(chunk):
                    return False
        except SpeechError as error:
            logger.info("speech synthesis stopped mid segment: %s", error)
        except Exception:
            logger.exception("speech synthesis stopped mid segment")
        return True

    async def _announce(
        self, segment_id: int, text: str, emotion: str, cards: list[str], audio: bool
    ) -> bool:
        sent = await self._send(
            {
                "type": "segment",
                "id": segment_id,
                "text": text,
                "emotion": emotion,
                "cards": cards,
                "sample_rate": self._sample_rate(),
                "audio": audio,
            }
        )
        if sent:
            self._announced += 1
        return sent

    def _sample_rate(self) -> int:
        # Read per segment, since a synthesizer learns the rate from each response's audio
        if self._synthesizer is None:
            return DEFAULT_SAMPLE_RATE
        return self._synthesizer.sample_rate

    def _take_id(self) -> int:
        segment_id = self._next_id
        self._next_id += 1
        return segment_id

    async def _send(self, message: dict[str, Any]) -> bool:
        try:
            await self._device.send(message)
        except Exception as error:
            self._mark_gone(error)
            return False
        return True

    async def _send_audio(self, data: bytes) -> bool:
        try:
            await self._device.send_bytes(data)
        except Exception as error:
            self._mark_gone(error)
            return False
        if self.first_audio_at is None:
            self.first_audio_at = self._clock()
        # 16-bit mono PCM: two bytes per sample
        self.audio_seconds += len(data) / 2 / self._sample_rate()
        return True

    def unplayed_seconds(self, now: float) -> float:
        """Estimated seconds of sent audio the device has not played yet at now.

        Playback is taken to start with the first audio and run without gaps.
        """
        if self.first_audio_at is None:
            return 0.0
        return max(self.audio_seconds - (now - self.first_audio_at), 0.0)

    def _mark_gone(self, error: Exception) -> None:
        self.gone = True
        logger.info("device is gone, dropping speech: %s", type(error).__name__)
