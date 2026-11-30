import io
import wave

import pytest
from conftest import free_port, serve_speech
from fixtures.speech_server import SpeechState

from companion.config import SttConfig, TtsConfig
from companion.speech import OpenAISynthesizer, OpenAITranscriber, SpeechError, pcm_to_wav

pytestmark = pytest.mark.anyio

KEY = "sk-secret-key"


def stt_config(base_url: str) -> SttConfig:
    return SttConfig(base_url=base_url, model="stt-model")


def tts_config(base_url: str) -> TtsConfig:
    return TtsConfig(base_url=base_url, model="tts-model", voice="af")


def test_pcm_to_wav_header() -> None:
    pcm = bytes(range(100)) * 2
    with wave.open(io.BytesIO(pcm_to_wav(pcm, 16000))) as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16000
        assert wav.readframes(wav.getnframes()) == pcm


async def test_transcribe_against_fake() -> None:
    state = SpeechState(transcript=" hello there \n")
    with serve_speech(state) as url:
        text = await OpenAITranscriber(stt_config(url), KEY).transcribe(b"\x00\x00" * 800, 16000)
    assert text == "hello there"
    with wave.open(io.BytesIO(state.uploads[0])) as wav:
        assert wav.getframerate() == 16000
        assert wav.getnframes() == 800
    assert state.fields[0]["language"] == "en"
    assert state.fields[0]["model"] == "stt-model"


async def test_synthesize_streams_even_chunks() -> None:
    state = SpeechState()
    with serve_speech(state) as url:
        synthesizer = OpenAISynthesizer(tts_config(url), KEY, "af")
        chunks = [chunk async for chunk in synthesizer.synthesize("Hi.")]
    assert sum(len(chunk) for chunk in chunks) == 3 * 480
    assert all(len(chunk) % 2 == 0 for chunk in chunks)
    assert state.inputs == ["Hi."]


async def test_synthesize_failure_is_speech_error() -> None:
    with serve_speech(SpeechState()) as url:
        synthesizer = OpenAISynthesizer(tts_config(url), KEY, "af")
        with pytest.raises(SpeechError) as raised:
            [chunk async for chunk in synthesizer.synthesize("FAIL")]
    assert "500" in str(raised.value)
    assert KEY not in str(raised.value)


async def test_transcribe_unreachable_is_speech_error() -> None:
    config = stt_config(f"http://127.0.0.1:{free_port()}/v1")
    with pytest.raises(SpeechError) as raised:
        await OpenAITranscriber(config, KEY).transcribe(b"\x00\x00", 16000)
    assert KEY not in str(raised.value)


async def test_synthesize_dropped_stream_is_speech_error() -> None:
    with serve_speech(SpeechState()) as url:
        synthesizer = OpenAISynthesizer(tts_config(url), KEY, "af")
        with pytest.raises(SpeechError) as raised:
            [chunk async for chunk in synthesizer.synthesize("DROP")]
    assert KEY not in str(raised.value)
