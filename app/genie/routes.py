import asyncio
import copy
import json
from collections import defaultdict

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..api import SignedIn, profile_view
from ..config import get_settings
from ..db import session_scope
from ..models import ChatThread, User
from ..security import RateLimiter, issue_token
from . import agent

router = APIRouter(prefix="/api/chat")
chat_limit = RateLimiter(limit=30, seconds=60)  # every message costs money
_busy: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    thread_id: str | None = None


def _open_thread(user: User, thread_id: str | None) -> tuple[str, dict]:
    with session_scope() as db:
        thread = db.get(ChatThread, thread_id) if thread_id else None
        if thread_id and (thread is None or thread.user_id != user.id):
            raise HTTPException(404, "No such chat")
        if thread is None:
            thread = ChatThread(user_id=user.id, state=agent.fresh_memory())
            db.add(thread)
            db.flush()
        return thread.id, copy.deepcopy(thread.state)


def _save(thread_id: str, memory: dict) -> None:
    with session_scope() as db:
        db.get(ChatThread, thread_id).state = copy.deepcopy(memory)


@router.post("")
async def send(body: Message, user: SignedIn, request: Request) -> StreamingResponse:
    """Send one message; the reply streams back as SSE: tokens, tool calls, cart, preview, order, done."""
    if not chat_limit.allow(user.id):
        raise HTTPException(429, "Too many messages. Wait a minute.")
    if not get_settings().openai_api_key and getattr(request.app.state, "llm", None) is None:
        raise HTTPException(503, "Genie needs OPENAI_API_KEY. The API and the MCP server work without it.")
    thread_id, _ = await anyio.to_thread.run_sync(_open_thread, user, body.thread_id)

    async def stream():
        yield f"data: {json.dumps({'type': 'thread', 'thread_id': thread_id})}\n\n"
        async with _busy[thread_id]:  # one message at a time per chat
            _, memory = await anyio.to_thread.run_sync(_open_thread, user, thread_id)
            events = agent.chat(request.app.state.mcp_app, issue_token(user, days=0.02), profile_view(user), memory, body.text,
                                llm=getattr(request.app.state, "llm", None))
            async for event in events:
                if event["type"] == "done":  # save before telling the page, so a fast "yes" finds its preview
                    await anyio.to_thread.run_sync(_save, thread_id, memory)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
