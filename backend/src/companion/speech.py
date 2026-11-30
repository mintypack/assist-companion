import io
import struct
import wave
from collections.abc import AsyncIterator
from typing import Protocol

import httpx2
import openai
from openai import AsyncOpenAI

from companion.config import SttConfig, TtsConfig

CHUNK_BYTES = 4800
DEFAULT_SAMPLE_RATE = 24000
WAV_PCM = 1
MAX_WAV_HEADER_BYTES = 8192


class SpeechError(Exception):
    """A speech to text or text to speech request failed."""


class Transcriber(Protocol):
    async def transcribe(self, pcm: bytes, sample_rate: int) -> str: ...


class Synthesizer(Protocol):
    # Sample rate of the audio from the latest synthesize call, known once its first chunk arrives
    sample_rate: int

    def synthesize(self, text: str) -> AsyncIterator[bytes]: ...


class WavReader:
    """Strip a streamed WAV header and return the PCM that follows it.

    Accepts mono 16-bit PCM only. The data chunk's size is ignored, since streaming
    servers often write a placeholder, so everything after its header is audio.
    """

    def __init__(self) -> None:
        self._header = b""
        self._in_data = False
        self.sample_rate: int | None = None

    def feed(self, data: bytes) -> bytes:
        if self._in_data:
            return data
        self._header += data
        if len(self._header) >= 12 and (
            self._header[:4] != b"RIFF" or self._header[8:12] != b"WAVE"
        ):
            raise SpeechError("the server did not return a WAV file")
        offset = 12
        while len(self._header) >= offset + 8:
            chunk_id = self._header[offset : offset + 4]
            size = struct.unpack("<I", self._header[offset + 4 : offset + 8])[0]
            body = offset + 8
            if chunk_id == b"data":
                if self.sample_rate is None:
                    raise SpeechError("the WAV audio has no format chunk")
                self._in_data = True
                pcm = self._header[body:]
                self._header = b""
                return pcm
            if body + size > MAX_WAV_HEADER_BYTES:
                raise SpeechError("the WAV audio has no audio data")
            if len(self._header) < body + size:
                break
            if chunk_id == b"fmt ":
                self._read_format(self._header[body : body + size])
            # Chunks are padded to an even size
            offset = body + size + size % 2
        return b""

    def _read_format(self, fmt: bytes) -> None:
        if len(fmt) < 16:
            raise SpeechError("the WAV format chunk is too short")
        encoding, channels, rate, _, _, bits = struct.unpack("<HHIIHH", fmt[:16])
        if encoding != WAV_PCM or channels != 1 or bits != 16:
            raise SpeechError(
                f"the WAV audio must be mono 16-bit PCM, got {channels} channels "
                f"of {bits}-bit audio (format {encoding})"
            )
        self.sample_rate = rate


def pcm_to_wav(pcm: bytes, sample_rate: int) -> bytes:
    """Wrap mono 16-bit PCM in a WAV container."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return buffer.getvalue()


def _client(base_url: str, api_key: str, timeout: float) -> AsyncOpenAI:
    return AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=timeout, max_retries=0)


def _speech_error(error: openai.OpenAIError) -> SpeechError:
    if isinstance(error, openai.APIStatusError):
        return SpeechError(f"HTTP {error.status_code}: {error.message}")
    if isinstance(error, openai.APITimeoutError):
        return SpeechError("request timed out")
    if isinstance(error, openai.APIConnectionError):
        return SpeechError("could not connect to the server")
    return SpeechError(str(error))


class OpenAITranscriber:
    def __init__(
        self,
        config: SttConfig,
        api_key: str,
        timeout: float = 30,
    ):
        self._base_url = config.base_url
        self._api_key = api_key or "unused"
        self._timeout = timeout
        self._model = config.model
        self._language = config.language

    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        wav = pcm_to_wav(pcm, sample_rate)
        client = _client(self._base_url, self._api_key, self._timeout)
        try:
            result = await client.audio.transcriptions.create(
                file=("speech.wav", wav), model=self._model, language=self._language
            )
        except openai.OpenAIError as error:
            raise _speech_error(error) from error
        finally:
            await client.close()
        return result.text.strip()


class OpenAISynthesizer:
    def __init__(
        self,
        config: TtsConfig,
        api_key: str,
        voice: str,
        timeout: float = 30,
    ):
        self._base_url = config.base_url
        self._api_key = api_key or "unused"
        self._timeout = timeout
        self._model = config.model
        self._voice = voice
        self._speed = config.speed
        self.sample_rate = DEFAULT_SAMPLE_RATE

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        """Stream PCM16 for text in chunks that always hold whole samples.

        WAV is requested because every common engine supports it, unlike raw PCM;
        its header gives the sample rate and is stripped from the stream.
        """
        pending = b""
        reader = WavReader()
        client = _client(self._base_url, self._api_key, self._timeout)
        try:
            async with client.audio.speech.with_streaming_response.create(
                model=self._model,
                voice=self._voice,
                input=text,
                response_format="wav",
                speed=self._speed if self._speed is not None else openai.omit,
            ) as response:
                async for data in response.iter_bytes(CHUNK_BYTES):
                    pending += reader.feed(data)
                    if reader.sample_rate is not None:
                        self.sample_rate = reader.sample_rate
                    whole = len(pending) - len(pending) % 2
                    if whole:
                        yield pending[:whole]
                        pending = pending[whole:]
            # A trailing odd byte is not a whole sample and is dropped
        except openai.OpenAIError as error:
            raise _speech_error(error) from error
        except httpx2.HTTPError as error:
            raise SpeechError(f"audio stream failed: {type(error).__name__}") from error
        finally:
            await client.close()
