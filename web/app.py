"""Web UI for the YunQi Coffee analyst agent (FastAPI + Server-Sent Events).

Runs the same Strands agent as agent.py. Login is a single shared password (APP_PASSWORD,
compared server-side) that issues an HMAC-signed, HttpOnly session cookie. Behind CloudFront
the app also requires the secret X-Origin-Verify header that CloudFront adds, so the origin
can't be used directly even from inside the VPC.

Run locally:  uv run uvicorn web.app:app --port 8080
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from agent import build_mcp_client, create_agent, describe_tool_call, list_all_tools, runtime_ids
from config import MODEL_ID

log = logging.getLogger("yunqi.web")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

STATIC = Path(__file__).with_name("static")
PASSWORD = os.getenv("APP_PASSWORD", "abc123")
SESSION_SECRET = (os.getenv("SESSION_SECRET") or secrets.token_hex(32)).encode()
ORIGIN_VERIFY = os.getenv("ORIGIN_VERIFY", "")       # set when deployed behind CloudFront
SECURE_COOKIE = os.getenv("SECURE_COOKIE", "1" if ORIGIN_VERIFY else "0") == "1"
COOKIE = "yq_session"
SESSION_TTL = 12 * 3600
MAX_CONVERSATIONS = 200
HEARTBEAT_SECONDS = 10                               # keeps CloudFront's origin read timeout from firing

app = FastAPI(title="YunQi Coffee analyst", docs_url=None, redoc_url=None, openapi_url=None)
state: dict = {}
conversations: "OrderedDict[str, tuple]" = OrderedDict()   # conv_id -> (agent, lock, last_used)


# --------------------------------------------------------------------------------------
# Startup: one MCP connection shared by all conversations
# --------------------------------------------------------------------------------------
@app.on_event("startup")
def startup():
    ac, conn, account = runtime_ids()
    if not (ac and conn and account):
        raise RuntimeError("AGENT_CONTEXT_ID, GLUE_CONNECTION_ID and AWS_ACCOUNT_ID must be set")
    mcp = build_mcp_client(with_context=True)
    mcp.start()
    tools = list_all_tools(mcp)
    # Baseline ("no context") agent: same model and data, but only ExecuteSql and the table names.
    baseline = [t for t in tools if t.tool_name == "context___ExecuteSql"]
    state.update(mcp=mcp, tools=tools, baseline_tools=baseline, ids=(ac, conn, account))
    log.info("MCP ready: %d tools (%d for baseline), agent context %s", len(tools), len(baseline), ac)


@app.on_event("shutdown")
def shutdown():
    with contextlib.suppress(Exception):
        state["mcp"].stop(None, None, None)


# --------------------------------------------------------------------------------------
# Security: origin header + session cookie
# --------------------------------------------------------------------------------------
@app.middleware("http")
async def origin_guard(request: Request, call_next):
    if ORIGIN_VERIFY and request.url.path != "/healthz":
        if not hmac.compare_digest(request.headers.get("x-origin-verify", ""), ORIGIN_VERIFY):
            return JSONResponse({"error": "forbidden"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    return response


def sign(payload: str) -> str:
    return hmac.new(SESSION_SECRET, payload.encode(), hashlib.sha256).hexdigest()


def make_session() -> str:
    payload = f"{int(time.time()) + SESSION_TTL}.{secrets.token_hex(8)}"
    return f"{payload}.{sign(payload)}"


def authed(request: Request) -> bool:
    token = request.cookies.get(COOKIE, "")
    payload, _, mac = token.rpartition(".")
    if not payload or not hmac.compare_digest(sign(payload), mac):
        return False
    return int(payload.split(".")[0]) > time.time()


# --------------------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------------------
@app.get("/healthz")
def healthz():
    return {"ok": "mcp" in state}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/static/{name}")
def static(name: str):
    path = (STATIC / name).resolve()
    if path.parent != STATIC.resolve() or not path.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    cache = "no-cache" if path.suffix == ".json" else "public, max-age=3600"
    return FileResponse(path, headers={"Cache-Control": cache})


@app.get("/api/me")
def me(request: Request):
    return {"authenticated": authed(request), "model": MODEL_ID}


@app.post("/api/login")
async def login(request: Request):
    body = await request.json()
    if not hmac.compare_digest(str(body.get("password", "")).encode(), PASSWORD.encode()):
        await asyncio.sleep(1.0)                      # slow down guessing
        return JSONResponse({"error": "密码错误"}, status_code=401)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, make_session(), max_age=SESSION_TTL, httponly=True, secure=SECURE_COOKIE, samesite="strict")
    return resp


@app.post("/api/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


def get_conversation(conv_id: str, mode: str):
    now = time.time()
    for cid in [c for c, (_, _, t) in conversations.items() if now - t > SESSION_TTL]:
        conversations.pop(cid, None)
    key = f"{conv_id}:{mode}"
    if key not in conversations:
        ac, conn, account = state["ids"]
        with_context = mode == "context"
        tools = state["tools"] if with_context else state["baseline_tools"]
        conversations[key] = (create_agent(tools, ac, conn, account, with_context=with_context), asyncio.Lock(), now)
        while len(conversations) > MAX_CONVERSATIONS:
            conversations.popitem(last=False)
    agent, lock, _ = conversations[key]
    conversations[key] = (agent, lock, now)
    conversations.move_to_end(key)
    return agent, lock


def sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@app.post("/api/chat")
async def chat(request: Request):
    if not authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    message = str(body.get("message", "")).strip()[:4000]
    conv_id = str(body.get("conversation_id") or uuid.uuid4())[:64]
    mode = "baseline" if body.get("mode") == "baseline" else "context"
    if not message:
        return JSONResponse({"error": "empty message"}, status_code=400)
    agent, lock = get_conversation(conv_id, mode)

    async def produce(queue: asyncio.Queue):
        started = time.time()
        tool_calls = 0
        try:
            async with lock:
                async for ev in agent.stream_async(message):
                    if "data" in ev and ev["data"]:
                        await queue.put({"type": "text", "text": ev["data"]})
                    msg = ev.get("message")
                    if msg and msg.get("role") == "assistant":
                        for block in msg.get("content", []):
                            tu = block.get("toolUse")
                            if tu:
                                tool_calls += 1
                                args = tu.get("input") or {}
                                ev_tool = {"type": "tool", "name": tu["name"].replace("context___", ""),
                                           "summary": describe_tool_call(tu["name"], args)}
                                if tu["name"].endswith("ExecuteSql"):
                                    ev_tool["sql"] = ((args.get("query") or {}).get("sql") or {}).get("statement", "")
                                await queue.put(ev_tool)
                        await queue.put({"type": "turn_end"})
            await queue.put({"type": "done", "elapsed": round(time.time() - started, 1), "tool_calls": tool_calls})
            log.info("chat mode=%s tools=%d elapsed=%.1fs", mode, tool_calls, time.time() - started)
        except Exception as e:  # noqa: BLE001 - surface any agent failure to the UI
            log.exception("chat failed")
            await queue.put({"type": "error", "message": f"{type(e).__name__}: {str(e)[:300]}"})
        finally:
            await queue.put(None)

    async def stream():
        queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(produce(queue))
        yield sse({"type": "start", "conversation_id": conv_id, "mode": mode})
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if item is None:
                    break
                yield sse(item)
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
