import re
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from companion.runtime import RuntimeHolder

NOT_BUILT = "Stage page not built. Run npm run build in avatar/."
CHARACTER_ID = re.compile(r"[A-Za-z0-9_-]+")


def serve_file(base: Path, relative: str) -> Response | None:
    """Return the regular file at relative inside base, or None when absent or outside base."""
    root = base.resolve()
    try:
        target = (root / relative).resolve()
    except ValueError:
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return FileResponse(target)


def stage_router(holder: RuntimeHolder) -> APIRouter:
    router = APIRouter()

    def stage_file(relative: str) -> Response:
        response = serve_file(holder.paths.stage, relative)
        if response is None:
            return PlainTextResponse(NOT_BUILT if relative == "index.html" else "Not found", 404)
        return response

    @router.get("/stage")
    async def stage_index() -> Response:
        return stage_file("index.html")

    @router.get("/stage/{path:path}")
    async def stage_path(path: str) -> Response:
        return stage_file(path or "index.html")

    @router.get("/characters/{character_id}/avatar/{path:path}")
    async def avatar_file(character_id: str, path: str) -> Response:
        if not CHARACTER_ID.fullmatch(character_id):
            return PlainTextResponse("Not found", 404)
        base = holder.paths.characters / character_id / "avatar"
        return serve_file(base, path) or PlainTextResponse("Not found", 404)

    @router.get("/api/stage/character")
    async def stage_character() -> Response:
        runtime = holder.current
        if runtime.sessions is None:
            reason = runtime.error or "unknown error"
            return JSONResponse({"error": f"Backend is not configured: {reason}"}, 503)
        character = runtime.sessions.character
        avatar = None
        if character.avatar is not None:
            avatar = character.avatar.model_dump()
            key = "sheet" if character.avatar.kind == "sprites" else "model"
            avatar[key] = f"/characters/{character.id}/avatar/{avatar[key]}"
        return JSONResponse(
            {
                "id": character.id,
                "name": character.name,
                "emotions": list(character.emotions),
                "avatar": avatar,
            }
        )

    return router
