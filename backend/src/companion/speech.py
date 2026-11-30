import io
import wave
from collections.abc import AsyncIterator
from typing import Protocol

import httpx2
import openai
from openai import AsyncOpenAI

from companion.config import SttConfig, TtsConfig

CHUNK_BYTES = 4800


class SpeechError(Exception):
    """A speech to text or text to speech request failed."""


class Transcriber(Protocol):
    async def transcribe(self, pcm: bytes, sample_rate: int) -> str: ...


class Synthesizer(Protocol):
    sample_rate: int

    def synthesize(self, text: str) -> AsyncIterator[bytes]: ...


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
        self.sample_rate = config.sample_rate

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        """Stream raw PCM16 for text in chunks that always hold whole samples."""
        pending = b""
        client = _client(self._base_url, self._api_key, self._timeout)
        try:
            async with client.audio.speech.with_streaming_response.create(
                model=self._model,
                voice=self._voice,
                input=text,
                response_format="pcm",
                speed=self._speed if self._speed is not None else openai.omit,
            ) as response:
                async for data in response.iter_bytes(CHUNK_BYTES):
                    pending += data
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
