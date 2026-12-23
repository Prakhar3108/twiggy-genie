"""Tests run against a real server over HTTP, using the official MCP client. Set TEST_DATABASE_URL to use Postgres."""
import asyncio
import os
import socket
import tempfile
import threading
import time
from pathlib import Path

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{Path(tempfile.mkdtemp()) / 'test.db'}"
os.environ["OPENAI_API_KEY"] = ""
os.environ["JWT_SECRET"] = "test-secret-that-is-long-enough-for-hs256"

import httpx2  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

from app.db import session_scope  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def base_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(5)


class Person:
    """A user with a token, acting through MCP like Claude or Cursor would."""

    def __init__(self, base_url: str, **profile):
        self.base_url = base_url
        reply = httpx2.post(f"{base_url}/api/eval/token", json={"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile})
        assert reply.status_code == 200, reply.text
        self.token = reply.json()["token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    async def _session(self, calls):
        async with httpx2.AsyncClient(headers=self.headers, timeout=30) as http:
            async with Client(streamable_http_client(f"{self.base_url}/mcp", http_client=http)) as client:
                return await asyncio.gather(*(client.call_tool(name, args) for name, args in calls))

    def tool(self, name: str, **args):
        """Returns (data, error code or None)."""
        result = asyncio.run(self._session([(name, args)]))[0]
        data = result.structured_content or {"error": {"code": "SCHEMA", "message": result.content[0].text}}
        assert result.is_error == ("error" in data)
        return data, data["error"]["code"] if result.is_error else None

    def parallel(self, *calls):
        return [r.structured_content for r in asyncio.run(self._session(calls))]

    def ok(self, name: str, **args) -> dict:
        data, code = self.tool(name, **args)
        assert code is None, data
        return data

    def api(self, method: str, path: str, **kwargs):
        return httpx2.request(method, f"{self.base_url}/api{path}", headers=self.headers, timeout=30, **kwargs)


@pytest.fixture
def person(base_url):
    return lambda **profile: Person(base_url, **profile)


@pytest.fixture
def change():
    """Change a row for one test, then put it back. Stands in for a restaurant editing its menu."""
    undo = []

    def _change(model, key, **values):
        with session_scope() as db:
            row = db.get(model, key)
            undo.append((model, key, {k: getattr(row, k) for k in values}))
            for k, v in values.items():
                setattr(row, k, v)

    yield _change
    for model, key, old in reversed(undo):
        with session_scope() as db:
            for k, v in old.items():
                setattr(db.get(model, key), k, v)
