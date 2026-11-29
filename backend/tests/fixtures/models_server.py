from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route


def create_app(
    seen_auth: list[str | None], status: int = 200, body: str | None = None
) -> Starlette:
    """Build a fake OpenAI-compatible app; the Authorization header of each request is recorded."""

    async def models(request: Request) -> Response:
        seen_auth.append(request.headers.get("authorization"))
        if body is not None:
            return Response(body, status_code=status, media_type="text/html")
        if status != 200:
            return JSONResponse(
                {"error": {"message": f"bad key {request.headers.get('authorization')}"}},
                status_code=status,
            )
        return JSONResponse({"object": "list", "data": [{"id": "b"}, {"id": "A"}]})

    return Starlette(routes=[Route("/v1/models", models)])
