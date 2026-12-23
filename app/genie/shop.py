"""Genie's connection to Twiggy: a normal MCP client with the user's own token, like any other assistant."""
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from ..config import get_settings


class Shop:
    def __init__(self, mcp_app, token: str):
        self.url = get_settings().mcp_url
        self._http = httpx2.AsyncClient(
            transport=None if self.url else httpx2.ASGITransport(app=mcp_app),  # same protocol, without a network hop
            headers={"Authorization": f"Bearer {token}"}, timeout=httpx2.Timeout(30.0),
        )

    async def __aenter__(self) -> "Shop":
        await self._http.__aenter__()
        self._client = Client(streamable_http_client(self.url or "http://twiggy.internal/mcp", http_client=self._http))
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.__aexit__(*exc)
        await self._http.__aexit__(*exc)

    async def tools(self) -> list[dict]:
        """Tool definitions straight from the MCP server, in the format the LLM expects."""
        listed = await self._client.list_tools()
        return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                  "parameters": t.input_schema}} for t in listed.tools]

    async def call(self, name: str, arguments: dict) -> dict:
        """Return the tool's data, or {"error": ...}. Never raises: a lost reply is reported as exactly that."""
        try:
            result = await self._client.call_tool(name, arguments)
        except Exception as error:
            return {"error": {"code": "NO_REPLY", "message": f"{name} did not answer ({type(error).__name__}). It may or may not "
                              "have worked. Check view_cart or track_order before trying again."}}
        if result.structured_content is not None:
            return result.structured_content
        text = " ".join(getattr(c, "text", "") for c in result.content)
        return {"error": {"code": "BAD_INPUT", "message": text}} if result.is_error else {"text": text}
