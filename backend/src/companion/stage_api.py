import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from companion.alarm_media import ALARM, REMINDER, MediaFolder, list_media, media_url
from companion.chime import current_chime
from companion.runtime import RuntimeHolder
from companion.wake import to_tokens

# Lets browsers keep a copy but check it with the server before each use
REVALIDATE = "no-cache"
NOT_BUILT = "Stage page not built. Run npm run build in avatar/."
CHARACTER_ID = re.compile(r"[A-Za-z0-9_-]+")


def serve_file(base: Path, relative: str, request: Request) -> Response | None:
    """Return the regular file at relative inside base, or None when absent or outside base.

    A request whose If-None-Match holds the file's current ETag gets an empty 304.
    """
    root = base.resolve()
    try:
        target = (root / relative).resolve()
    except ValueError:
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    # Passing the stat result makes the ETag available before the response is sent
    response = FileResponse(target, stat_result=target.stat())
    etag = response.headers["etag"]
    sent = request.headers.get("if-none-match", "")
    if etag in (tag.strip() for tag in sent.split(",")):
        return Response(status_code=304, headers={"etag": etag})
    return response


def stage_router(holder: RuntimeHolder) -> APIRouter:
    router = APIRouter()

    def stage_file(relative: str, request: Request) -> Response:
        response = serve_file(holder.paths.stage, relative, request)
        if response is None:
            return PlainTextResponse(NOT_BUILT if relative == "index.html" else "Not found", 404)
        # Built assets have hashed names; anything else keeps its URL across builds
        if not relative.startswith("assets/"):
            response.headers["Cache-Control"] = REVALIDATE
        return response

    @router.get("/stage")
    async def stage_index(request: Request) -> Response:
        return stage_file("index.html", request)

    @router.get("/stage/{path:path}")
    async def stage_path(path: str, request: Request) -> Response:
        return stage_file(path or "index.html", request)

    @router.get("/characters/{character_id}/avatar/{path:path}")
    async def avatar_file(character_id: str, path: str, request: Request) -> Response:
        if not CHARACTER_ID.fullmatch(character_id):
            return PlainTextResponse("Not found", 404)
        base = holder.paths.characters / character_id / "avatar"
        response = serve_file(base, path, request)
        if response is None:
            return PlainTextResponse("Not found", 404)
        # Pack files keep their names when edited
        response.headers["Cache-Control"] = REVALIDATE
        return response

    @router.get("/chime")
    async def chime_file(request: Request) -> Response:
        chime = current_chime(holder.paths.data)
        response = serve_file(holder.paths.data, chime.file, request) if chime else None
        if response is None:
            return PlainTextResponse("Not found", 404)
        # The file keeps its name when a new chime replaces it
        response.headers["Cache-Control"] = REVALIDATE
        return response

    @router.get("/media/art/{key}")
    async def media_art(key: str) -> Response:
        media = holder.current.media
        art = await media.art(key) if media is not None else None
        if art is None:
            return PlainTextResponse("Not found", 404)
        data, content_type = art
        return Response(
            data,
            media_type=content_type,
            headers={
                "Cache-Control": "max-age=86400",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    def add_media_routes(kind: MediaFolder) -> None:
        @router.get(f"/api/stage/{kind.folder}")
        async def media_list() -> dict[str, list[str]]:
            names = [item.name for item in list_media(kind, holder.paths.data)]
            return {"files": [media_url(kind, name) for name in names]}

        @router.get(f"/{kind.folder}/{{name}}")
        async def media_file(name: str, request: Request) -> Response:
            # Only media is served, never a page or script copied into the folder by hand
            if Path(name).suffix.lower() not in kind.extensions:
                return PlainTextResponse("Not found", 404)
            response = serve_file(holder.paths.data / kind.folder, name, request)
            if response is None:
                return PlainTextResponse("Not found", 404)
            response.headers["Cache-Control"] = REVALIDATE
            return response

    add_media_routes(ALARM)
    add_media_routes(REMINDER)

    @router.get("/api/stage/character")
    async def stage_character() -> Response:
        runtime = holder.current
        if runtime.sessions is None or runtime.config is None:
            reason = runtime.error or "unknown error"
            return JSONResponse({"error": f"Backend is not configured: {reason}"}, 503)
        character = runtime.sessions.character
        avatar = None
        if character.avatar is not None:
            avatar = character.avatar.model_dump()
            base = f"/characters/{character.id}/avatar/"
            key = "sheet" if character.avatar.kind == "sprites" else "model"
            avatar[key] = base + avatar[key]
            if character.avatar.kind == "vrm":
                for group in ("states", "emotions"):
                    for action in avatar[group].values():
                        if action["animation"] is not None:
                            action["animation"] = base + action["animation"]
        chime = current_chime(holder.paths.data)
        return JSONResponse(
            {
                "id": character.id,
                "name": character.name,
                "emotions": list(character.emotions),
                "avatar": avatar,
                "wake": [
                    {"text": phrase, "tokens": to_tokens(phrase)}
                    for phrase in character.wake_phrases
                ],
                "chime": {"url": "/chime", "version": chime.version} if chime else None,
            }
        )

    return router
