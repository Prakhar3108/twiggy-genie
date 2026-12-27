import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers

from .api import router
from .config import get_settings
from .db import session_scope
from .errors import Refusal
from .mcp_server import build_mcp, mcp_asgi
from .group import forget_expired
from .ordering import advance_all
from .seed import init_db

STATIC = Path(__file__).parent / "static"
log = logging.getLogger("twiggy")
FRESH = {"Cache-Control": "no-cache"}  # browsers may keep a copy, but must ask first if it is still current
PAGE_HEADERS = {"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'", **FRESH}
STATUS_CODES = {"NOT_FOUND": 404, "NOT_IN_CART": 404, "BAD_INPUT": 422}


class FreshFiles(StaticFiles):
    """Without this, a browser mixed a new page with an old style sheet after an update."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.update(FRESH)
        return response


async def simulator() -> None:
    """Moves orders along every few seconds. Reads do the same, so nothing breaks if this is not running."""
    def tick():
        with session_scope() as db:
            advance_all(db)
            forget_expired(db)

    while True:
        await asyncio.sleep(5)
        try:
            await anyio.to_thread.run_sync(tick)
        except Exception:
            log.exception("simulator tick failed")


def create_app() -> FastAPI:
    mcp = build_mcp()
    mcp_app = mcp_asgi(mcp)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await anyio.to_thread.run_sync(init_db)
        ticker = asyncio.create_task(simulator())
        async with mcp.session_manager.run():
            yield
        ticker.cancel()

    app = FastAPI(title="Twiggy Commerce API", lifespan=lifespan)
    app.state.mcp_app = mcp_app
    # Browser-based MCP clients need CORS. No cookies are used, so any origin is safe: the token is the key.
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                       expose_headers=["Mcp-Session-Id", "WWW-Authenticate"])

    @app.exception_handler(Refusal)
    async def refused(_: Request, refusal: Refusal) -> JSONResponse:
        return JSONResponse({"error": refusal.as_dict()}, status_code=STATUS_CODES.get(refusal.code, 409))

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "model": get_settings().openai_model}

    app.include_router(router)
    from .genie.routes import router as genie_router

    app.include_router(genie_router)

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers=PAGE_HEADERS)

    @app.get("/g/{code}", include_in_schema=False)
    def group_page(code: str) -> FileResponse:
        return FileResponse(STATIC / "group.html", headers={**PAGE_HEADERS, "Referrer-Policy": "no-referrer"})

    app.mount("/static", FreshFiles(directory=STATIC), name="static")

    async def mcp_or_not_found(scope, receive, send) -> None:
        """People who mistype an address get a page. Programs, MCP clients among them, keep the plain 404."""
        if scope["type"] == "http" and scope["method"] == "GET" and not scope["path"].startswith("/mcp") \
                and "text/html" in Headers(scope=scope).get("accept", ""):
            await FileResponse(STATIC / "404.html", status_code=404, headers=PAGE_HEADERS)(scope, receive, send)
        else:
            await mcp_app(scope, receive, send)

    app.mount("/", mcp_or_not_found)  # serves exactly /mcp; must stay last because it matches everything
    return app


app = create_app()
