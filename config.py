"""Shared settings for the YunQi Coffee AWS Context demo."""

from __future__ import annotations

import json
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

# AWS Context is GA in us-east-1, us-west-2 and eu-west-1.
REGION = os.getenv("DEMO_REGION") or os.getenv("AWS_REGION", "us-west-2")
# Always the "default" profile locally, even if AWS_PROFILE is exported in the shell.
# Override with DEMO_AWS_PROFILE. The AgentCore Runtime sets it to "" to use the execution role.
PROFILE = os.getenv("DEMO_AWS_PROFILE", "default") or None

# Resource naming. Everything the demo creates carries this prefix and the tag below.
PREFIX = os.getenv("DEMO_PREFIX", "yunqi-ctx-demo")
GLUE_DB = os.getenv("DEMO_GLUE_DB", "yunqi_coffee_dw")
TAGS = {"project": PREFIX, "created-by": "aws-context-demo"}

# Strands model (Amazon Bedrock inference profile).
MODEL_ID = os.getenv("BEDROCK_MODEL_ID", "global.amazon.ergo-1.0")

# "Today" as the agent sees it. The demo data ends on 2026-11-30, so relative questions such as
# "上个月" or "本财年到目前为止" are pinned to the day after, and the reference answers stay valid.
DEMO_TODAY = os.getenv("DEMO_TODAY", "2026-12-01")

# Hosted AWS Context MCP server (one per Region, serves every agent context).
MCP_ENDPOINT = f"https://context-mcp.{REGION}.api.aws/mcp"
MCP_SERVICE = "context-mcp"

DATA_DIR = ROOT / "data"            # generated output (git-ignored)
TABLES_DIR = DATA_DIR / "tables"
DOCS_OUT_DIR = DATA_DIR / "docs"
CONTEXT_OUT_DIR = DATA_DIR / "context"
SEED_DIR = ROOT / "seed"
STATE_FILE = ROOT / ".state.json"   # IDs of the resources setup_context.py created


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False, default=str))
