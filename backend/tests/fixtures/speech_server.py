import asyncio
import struct
import threading
from dataclasses import dataclass, field

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route


@dataclass
class SpeechState:
    transcript: str = ""
    uploads: list[bytes] = field(default_factory=list[bytes])
    fields: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    inputs: list[str] = field(default_factory=list[str])
    formats: list[str] = field(default_factory=list[str])
    wav_rate: int = 24000
    # Inputs containing SLOW pause between chunks until this event is set
    slow: threading.Event = field(default_factory=threading.Event)


def wav_header(rate: int) -> bytes:
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)
    return (
        b"RIFF"
        + struct.pack("<I", 0xFFFFFFFF)
        + b"WAVEfmt "
        + struct.pack("<I", len(fmt))
        + fmt
        + b"data"
        + struct.pack("<I", 0xFFFFFFFF)
    )


def create_app(state: SpeechState) -> Starlette:
    """Build a fake OpenAI-compatible speech app that records what it receives."""

    async def transcriptions(request: Request) -> Response:
        form = await request.form()
        upload = form["file"]
        assert not isinstance(upload, str)
        state.uploads.append(await upload.read())
        state.fields.append({key: value for key, value in form.items() if isinstance(value, str)})
        return JSONResponse({"text": state.transcript})

    async def speech(request: Request) -> Response:
        body = await request.json()
        text: str = body["input"]
        state.inputs.append(text)
        state.formats.append(body.get("response_format", ""))
        if "FAIL" in text:
            return JSONResponse({"error": {"message": "synthesis failed"}}, status_code=500)
        chunk = b"\x00" * (len(text) * 480 // 4)

        async def stream():
            # A streaming WAV header with an unknown data size, then the PCM in chunks
            yield wav_header(state.wav_rate)
            for _ in range(4):
                if "SLOW" in text:
                    await asyncio.to_thread(state.slow.wait)
                yield chunk
                if "DROP" in text:
                    # Fail after one chunk so the connection closes mid-body
                    raise ConnectionAbortedError

        return StreamingResponse(stream(), media_type="application/octet-stream")

    return Starlette(
        routes=[
            Route("/v1/audio/transcriptions", transcriptions, methods=["POST"]),
            Route("/v1/audio/speech", speech, methods=["POST"]),
        ]
    )
