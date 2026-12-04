"""YunQi Coffee analyst agent: Strands Agents + the AWS Context MCP server.

The agent signs MCP requests in-process with SigV4 (mcp-proxy-for-aws) and calls the hosted
AWS Context MCP server for the Region. Business rules are NOT in this prompt: the agent learns
them from the agent context (data dictionary, documents, verified queries, retrieval
instructions) at run time.

Usage:
  uv run python agent.py                 # interactive chat
  uv run python agent.py -q "上个月各大区销售额是多少？"
  uv run python agent.py --demo          # run the showcase questions
  uv run python agent.py --demo --no-context   # same questions, SQL only, no business context
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import boto3
from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client
from strands import Agent
from strands.models import BedrockModel
from strands.tools.mcp import MCPClient

from config import DEMO_TODAY, GLUE_DB, MCP_ENDPOINT, MCP_SERVICE, MODEL_ID, PROFILE, REGION, load_state
from seed.schema import TABLES

DEMO_QUESTIONS = [
    "2026 年 11 月各大区的销售额分别是多少？哪个大区最好？",
    "2025 年 1 月全公司的销售额是多少？",
    "本财年到目前为止，公司营收是多少？",
    "上个月有多少活跃会员？复购率是多少？",
    "第三季度同店销售增长是多少？华南为什么比其他大区差？",
    "哪些门店的烘焙报损是红灯？按公司规定应该怎么处理？",
    "深圳南山科技园店最近怎么了？请用数据说明。",
]

CONTEXT_TOOLS = [
    "context___AgenticRetrieve",
    "context___SearchAgentContext",
    "context___TraverseAgentContext",
    "context___ExecuteSql",
    "context___GetAgentContext",
]


def table_arn(account: str, name: str) -> str:
    return f"arn:aws:glue:{REGION}:{account}:table/{GLUE_DB}/{name}"


def system_prompt(agent_context_id: str, connection_id: str, account: str, with_context: bool) -> str:
    arns = "\n".join(f"- {t.name}: {table_arn(account, t.name)}" for t in TABLES)
    common = f"""你是云栖咖啡（YunQi Coffee）的数据分析助手，用中文回答经营问题。今天是 {DEMO_TODAY}（数据截至 2026-11-30）。

调用 AWS Context 工具时固定使用：
- agentContextId: {agent_context_id}
- ExecuteSql 的 connectionId: {connection_id}
- Glue 数据库 {GLUE_DB} 的表 ARN：
{arns}

ExecuteSql 规则：一条 SELECT/WITH 语句；表名写成带双引号的完整表 ARN，例如 FROM "{table_arn(account, 'fct_order')}" AS o；
所有列名加双引号；query 参数格式为 {{"sql": {{"statement": "...", "tables": [{{"glueTableArn": "<arn>"}}]}}}}，tables 列出语句用到的全部表。
"""
    if not with_context:
        return common + "\n直接根据表名和列名写 SQL 回答问题。只能使用 ExecuteSql 工具。回答时给出数字和你用的计算方法。"
    return common + """
工作方法：
1. 先理解业务口径。用户提到的指标、术语、时间范围（例如「销售额」「活跃会员」「本财年」「同店增长」「红灯门店」）
   都可能有公司特定定义。先用 context___AgenticRetrieve（把用户问题作为 USER 消息传入，maxIterations 建议 8–15）
   或 context___SearchAgentContext（searchType=AUTO）查找口径、数据字典、已验证查询和相关业务文档。
2. 再写 SQL。优先参考检索到的已验证查询写法，按口径过滤和换算，用 context___ExecuteSql 取数。不要凭空猜测口径。
3. 需要解释原因时，检索门店事件记录、政策和 SOP 等文档，把数据和文档结合起来。
4. 回答结构：结论 → 关键数字（表格）→ 使用的口径和数据来源 → 需要注意的事件或数据问题。金额以元或万元展示。
"""


def make_callback():
    state = {"t": time.time()}

    def handler(**kwargs):
        if "data" in kwargs:
            print(kwargs["data"], end="", flush=True)
        msg = kwargs.get("message")  # emitted once per completed message; shows the tool calls it made
        if msg and msg.get("role") == "assistant":
            for block in msg.get("content", []):
                tu = block.get("toolUse")
                if tu:
                    args = tu.get("input") or {}
                    summary = describe_tool_call(tu["name"], args)
                    print(f"\n\033[36m  ↳ {tu['name'].replace('context___', '')}: {summary}\033[0m", flush=True)
        if kwargs.get("result") is not None:
            print(f"\n\033[2m  ({time.time() - state['t']:.0f}s)\033[0m")

    return handler


def describe_tool_call(name: str, args: dict) -> str:
    if name.endswith("ExecuteSql"):
        sql = (args.get("query") or {}).get("sql", {}).get("statement", "")
        return " ".join(sql.split())[:220] + ("…" if len(sql) > 220 else "")
    if name.endswith("AgenticRetrieve"):
        msgs = args.get("messages") or []
        return (msgs[-1].get("content", "") if msgs else "")[:160]
    if name.endswith("SearchAgentContext"):
        return f"{args.get('query', '')!s} [{args.get('searchType', '')}]"
    if name.endswith("TraverseAgentContext"):
        return str(args.get("nodeId", ""))[:160]
    return json.dumps(args, ensure_ascii=False)[:160]


def runtime_ids() -> tuple[str | None, str | None, str | None]:
    """agent context ID, Glue connection ID, account: from env (server) or .state.json (local)."""
    state = load_state()
    return (os.getenv("AGENT_CONTEXT_ID") or state.get("agent_context_id"),
            os.getenv("GLUE_CONNECTION_ID") or state.get("glue_connection_id"),
            os.getenv("AWS_ACCOUNT_ID") or state.get("account"))


def list_all_tools(mcp: MCPClient) -> list:
    tools = mcp.list_tools_sync()
    page = tools
    while page.pagination_token:  # the server pages tools/list; the first page holds only 4 tools
        page = mcp.list_tools_sync(pagination_token=page.pagination_token)
        tools.extend(page)
    return list(tools)


def create_agent(tools, agent_context_id, connection_id, account, with_context=True, callback_handler=None) -> Agent:
    return Agent(
        model=BedrockModel(model_id=MODEL_ID, boto_session=boto3.Session(profile_name=PROFILE, region_name=REGION)),
        system_prompt=system_prompt(agent_context_id, connection_id, account, with_context),
        tools=tools,
        callback_handler=callback_handler,
    )


def build_mcp_client(with_context: bool) -> MCPClient:
    allowed = CONTEXT_TOOLS if with_context else ["context___ExecuteSql"]
    return MCPClient(
        lambda: aws_iam_streamablehttp_client(
            endpoint=MCP_ENDPOINT,
            aws_service=MCP_SERVICE,
            aws_region=REGION,
            aws_profile=PROFILE,
            timeout=360,  # agentic retrieval can take up to ~100s, streams up to 300s
        ),
        startup_timeout=60,
        tool_filters={"allowed": allowed},
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-q", "--question", help="ask one question and exit")
    ap.add_argument("--demo", action="store_true", help="run the showcase questions")
    ap.add_argument("--no-context", action="store_true", help="baseline: only ExecuteSql, no business context")
    args = ap.parse_args()

    agent_context_id, connection_id, account = runtime_ids()
    if not (agent_context_id and connection_id and account):
        sys.exit("No agent context found. Run `uv run python setup_context.py` first.")

    with_context = not args.no_context
    mcp = build_mcp_client(with_context)
    with mcp:
        tools = list_all_tools(mcp)
        print(f"Model {MODEL_ID} | agent context {agent_context_id} | tools: "
              + ", ".join(t.tool_name.replace("context___", "") for t in tools))

        def new_agent() -> Agent:
            return create_agent(tools, agent_context_id, connection_id, account, with_context, make_callback())

        if args.question or args.demo:
            questions = [args.question] if args.question else DEMO_QUESTIONS
            for i, q in enumerate(questions, start=1):
                print(f"\n\033[1;33m[{i}/{len(questions)}] {q}\033[0m")
                new_agent()(q)  # fresh conversation per question
            return

        agent = new_agent()
        print("输入问题开始对话（exit 退出，/new 新对话）。示例：" + DEMO_QUESTIONS[0])
        while True:
            try:
                q = input("\n\033[1;33m你> \033[0m").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not q:
                continue
            if q in ("exit", "quit"):
                break
            if q == "/new":
                agent = new_agent()
                continue
            agent(q)


if __name__ == "__main__":
    main()
