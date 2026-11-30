import io
import struct
import wave

import pytest
from conftest import free_port, serve_speech
from fixtures.speech_server import SpeechState

from companion.config import SttConfig, TtsConfig
from companion.speech import (
    OpenAISynthesizer,
    OpenAITranscriber,
    SpeechError,
    WavReader,
    pcm_to_wav,
)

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


def wav_with_list_chunk(pcm: bytes, rate: int) -> bytes:
    """A WAV whose data chunk follows a LIST chunk and declares a streaming size."""
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)
    info = b"INFOISFT\x04\x00\x00\x00test"
    body = (
        b"WAVE"
        + b"fmt "
        + struct.pack("<I", len(fmt))
        + fmt
        + b"LIST"
        + struct.pack("<I", len(info))
        + info
        + b"data"
        + struct.pack("<I", 0xFFFFFFFF)
        + pcm
    )
    return b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + body


def feed_all(reader: WavReader, data: bytes, step: int) -> bytes:
    return b"".join(reader.feed(data[i : i + step]) for i in range(0, len(data), step))


@pytest.mark.parametrize("step", [1, 7, 10_000])
def test_wav_reader_strips_header(step: int) -> None:
    pcm = bytes(range(200))
    reader = WavReader()
    assert feed_all(reader, pcm_to_wav(pcm, 22050), step) == pcm
    assert reader.sample_rate == 22050


def test_wav_reader_skips_other_chunks() -> None:
    pcm = b"\x01\x02" * 50
    reader = WavReader()
    assert feed_all(reader, wav_with_list_chunk(pcm, 44100), 5) == pcm
    assert reader.sample_rate == 44100


def stereo_wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(b"\x00" * 16)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"ID3\x04" + b"\x00" * 60, "did not return a WAV"),
        (stereo_wav(), "mono 16-bit PCM"),
    ],
)
def test_wav_reader_rejects_unsupported_audio(data: bytes, message: str) -> None:
    with pytest.raises(SpeechError, match=message):
        WavReader().feed(data)


def test_wav_reader_rejects_missing_data_chunk() -> None:
    junk = b"JUNK" + struct.pack("<I", 9000) + b"\x00" * 9000
    with pytest.raises(SpeechError, match="no audio data"):
        WavReader().feed(b"RIFF\xff\xff\xff\xffWAVE" + junk)


async def test_synthesize_requests_wav_and_reads_its_rate() -> None:
    state = SpeechState(wav_rate=22050)
    with serve_speech(state) as url:
        synthesizer = OpenAISynthesizer(tts_config(url), KEY, "af")
        chunks = [chunk async for chunk in synthesizer.synthesize("Hi.")]
    assert sum(len(chunk) for chunk in chunks) == 3 * 480
    assert all(len(chunk) % 2 == 0 for chunk in chunks)
    assert synthesizer.sample_rate == 22050
    assert state.inputs == ["Hi."]
    assert state.formats == ["wav"]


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
