"""AgentCore Runtime entrypoint for the YunQi Coffee analyst agent.

The browser calls this runtime directly (HTTP protocol, Cognito JWT authorizer) with
  {"message": "...", "mode": "context" | "baseline"}
and the runtime streams Server-Sent Events back:
  {"type": "start" | "text" | "tool" | "done" | "error", ...}

AgentCore routes each runtime session ID to its own microVM, so per-session conversation
history lives in process memory here. The browser uses separate session IDs for the two modes.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from pathlib import Path

# The runtime starts this file as a script, so add the bundle root (agent.py, config.py, seed/).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bedrock_agentcore.runtime import BedrockAgentCoreApp  # noqa: E402

from agent import build_mcp_client, create_agent, describe_tool_call, list_all_tools, runtime_ids  # noqa: E402

log = logging.getLogger("yunqi.runtime")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = BedrockAgentCoreApp()

_lock = threading.Lock()
_state: dict = {}           # mode -> (mcp client, tools)
_agents: dict = {}          # (session id, mode) -> (agent, asyncio.Lock)


def tools_for(mode: str):
    """One MCP connection per mode, opened on first use and reused for the session's lifetime."""
    with _lock:
        if mode not in _state:
            mcp = build_mcp_client(with_context=(mode == "context"))
            mcp.start()
            _state[mode] = (mcp, list_all_tools(mcp))
            log.info("MCP ready for %s: %d tools", mode, len(_state[mode][1]))
        return _state[mode][1]


def agent_for(session_id: str, mode: str):
    key = (session_id, mode)
    if key not in _agents:
        ac, conn, account = runtime_ids()
        _agents[key] = (create_agent(tools_for(mode), ac, conn, account, with_context=(mode == "context")), asyncio.Lock())
    return _agents[key]


@app.entrypoint
async def invoke(payload, context):
    message = str((payload or {}).get("message", "")).strip()[:4000]
    mode = "baseline" if (payload or {}).get("mode") == "baseline" else "context"
    session_id = getattr(context, "session_id", None) or "default"
    yield {"type": "start", "mode": mode}
    if not message:
        yield {"type": "error", "message": "empty message"}
        return

    started, tool_calls = time.time(), 0
    try:
        agent, lock = await asyncio.to_thread(agent_for, session_id, mode)
        async with lock:
            async for ev in agent.stream_async(message):
                if ev.get("data"):
                    yield {"type": "text", "text": ev["data"]}
                msg = ev.get("message")
                if msg and msg.get("role") == "assistant":
                    for block in msg.get("content", []):
                        tu = block.get("toolUse")
                        if not tu:
                            continue
                        tool_calls += 1
                        args = tu.get("input") or {}
                        out = {"type": "tool", "name": tu["name"].replace("context___", ""),
                               "summary": describe_tool_call(tu["name"], args)}
                        if tu["name"].endswith("ExecuteSql"):
                            out["sql"] = ((args.get("query") or {}).get("sql") or {}).get("statement", "")
                        yield out
                    yield {"type": "turn_end"}
        elapsed = round(time.time() - started, 1)
        log.info("chat mode=%s tools=%d elapsed=%.1fs", mode, tool_calls, elapsed)
        yield {"type": "done", "elapsed": elapsed, "tool_calls": tool_calls}
    except Exception as e:  # noqa: BLE001 - surface any agent failure to the UI
        log.exception("chat failed")
        yield {"type": "error", "message": f"{type(e).__name__}: {str(e)[:300]}"}


if __name__ == "__main__":
    app.run()
