import asyncio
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
    # Inputs containing SLOW pause between chunks until this event is set
    slow: threading.Event = field(default_factory=threading.Event)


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
        if "FAIL" in text:
            return JSONResponse({"error": {"message": "synthesis failed"}}, status_code=500)
        chunk = b"\x00" * (len(text) * 480 // 4)

        async def stream():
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
