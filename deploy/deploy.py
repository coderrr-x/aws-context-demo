"""Deploy (or update) the agent on Amazon Bedrock AgentCore Runtime and the web UI.

  1. Build the agent code bundle for the runtime (Linux ARM64, Python 3.13) and upload it to S3.
     The key contains a content hash, so changed code produces a new runtime version.
  2. Create or update the CloudFormation stack (deploy/stack.yaml): Cognito user pool,
     AgentCore Runtime with a Cognito JWT authorizer, S3 + CloudFront for the static UI.
  3. Create the login user and set its password.
  4. Publish the static UI with a config.json that points it at Cognito and the runtime.
  5. Smoke-test: sign in, invoke the runtime and read the first streamed events.

Usage:  uv run python deploy/deploy.py [--password abc123]
Requires setup_context.py to have run (reads .state.json).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import mimetypes
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from importlib import metadata
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DATA_DIR, MODEL_ID, PROFILE, REGION, ROOT, TAGS, load_state, save_state  # noqa: E402

STACK = "yunqi-ctx-demo-app"
USERNAME = "demo"
# Agent code shipped to the runtime (paths relative to the repo root).
AGENT_FILES = ["runtime/app.py", "agent.py", "config.py", "seed/__init__.py", "seed/schema.py"]
# Third-party packages for the runtime, pinned to the versions installed locally.
RUNTIME_PACKAGES = ["strands-agents", "mcp-proxy-for-aws", "bedrock-agentcore", "python-dotenv", "boto3"]
# Static site: repo path -> key in the site bucket.
SITE_FILES = {
    "web/static/index.html": "index.html",
    "web/static/marked.min.js": "static/marked.min.js",
    "web/static/purify.min.js": "static/purify.min.js",
    "web/static/questions.json": "static/questions.json",
    "docs/architecture.png": "static/architecture.png",
}

session = boto3.Session(profile_name=PROFILE, region_name=REGION)
cfn = session.client("cloudformation")
s3 = session.client("s3")
cognito = session.client("cognito-idp")
cloudfront = session.client("cloudfront")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# --------------------------------------------------------------------------------------
# 1. Agent bundle
# --------------------------------------------------------------------------------------
def build_bundle() -> tuple[bytes, str]:
    pins = [f"{p}=={metadata.version(p)}" for p in RUNTIME_PACKAGES]
    deps_hash = hashlib.sha256("\n".join(pins).encode()).hexdigest()[:12]
    deps_dir = DATA_DIR / "build" / f"deps-{deps_hash}"
    if not deps_dir.exists():
        log(f"Installing runtime dependencies for linux/arm64 ({', '.join(pins)}) ...")
        tmp = deps_dir.with_suffix(".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        subprocess.run(["uv", "pip", "install", "--quiet", "--target", str(tmp), "--python-version", "3.13",
                        "--python-platform", "aarch64-manylinux2014", "--only-binary", ":all:", *pins], check=True)
        tmp.rename(deps_dir)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(deps_dir.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                z.write(path, path.relative_to(deps_dir).as_posix())
        for rel in AGENT_FILES:
            z.write(ROOT / rel, rel)
    code_hash = hashlib.sha256(deps_hash.encode() + b"".join((ROOT / r).read_bytes() for r in AGENT_FILES)).hexdigest()[:12]
    return buf.getvalue(), code_hash


# --------------------------------------------------------------------------------------
# 2. Stack
# --------------------------------------------------------------------------------------
def stack_status() -> str | None:
    try:
        return cfn.describe_stacks(StackName=STACK)["Stacks"][0]["StackStatus"]
    except ClientError as e:
        if "does not exist" in str(e):
            return None
        raise


def outputs() -> dict:
    return {o["OutputKey"]: o["OutputValue"] for o in cfn.describe_stacks(StackName=STACK)["Stacks"][0]["Outputs"]}


def deploy_stack(params: dict) -> None:
    template = (ROOT / "deploy" / "stack.yaml").read_text()
    p = [{"ParameterKey": k, "ParameterValue": v} for k, v in params.items()]
    tags = [{"Key": k, "Value": v} for k, v in TAGS.items()]
    if stack_status() is None:
        log(f"Creating stack {STACK} (Cognito, AgentCore Runtime, S3, CloudFront: ~5 minutes) ...")
        cfn.create_stack(StackName=STACK, TemplateBody=template, Parameters=p, Capabilities=["CAPABILITY_IAM"], Tags=tags)
        waiter = "stack_create_complete"
    else:
        try:
            log(f"Updating stack {STACK} ...")
            cfn.update_stack(StackName=STACK, TemplateBody=template, Parameters=p, Capabilities=["CAPABILITY_IAM"], Tags=tags)
        except ClientError as e:
            if "No updates are to be performed" in str(e):
                log("  stack already up to date")
                return
            raise
        waiter = "stack_update_complete"
    try:
        cfn.get_waiter(waiter).wait(StackName=STACK, WaiterConfig={"Delay": 15, "MaxAttempts": 160})
    except Exception:
        events = cfn.describe_stack_events(StackName=STACK)["StackEvents"]
        for ev in [e for e in events if e["ResourceStatus"].endswith("FAILED")][:5]:
            log(f"  {ev['LogicalResourceId']}: {ev.get('ResourceStatusReason', '')}")
        raise


# --------------------------------------------------------------------------------------
# 3. Login user
# --------------------------------------------------------------------------------------
def ensure_user(pool_id: str, password: str) -> None:
    try:
        cognito.admin_create_user(UserPoolId=pool_id, Username=USERNAME, MessageAction="SUPPRESS")
        log(f"Created login user '{USERNAME}'")
    except cognito.exceptions.UsernameExistsException:
        pass
    cognito.admin_set_user_password(UserPoolId=pool_id, Username=USERNAME, Password=password, Permanent=True)


# --------------------------------------------------------------------------------------
# 4. Static site
# --------------------------------------------------------------------------------------
def publish_site(bucket: str, site_config: dict, distribution_id: str) -> None:
    files = {key: (ROOT / src).read_bytes() for src, key in SITE_FILES.items()}
    files["config.json"] = json.dumps(site_config, indent=2).encode()
    for key, body in files.items():
        ctype = mimetypes.guess_type(key)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "application/javascript", "text/javascript"):
            ctype += "; charset=utf-8"
        cache = "public, max-age=3600" if key.startswith("static/") and key.endswith((".js", ".png")) else "no-cache"
        s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType=ctype, CacheControl=cache)
    cloudfront.create_invalidation(DistributionId=distribution_id, InvalidationBatch={
        "Paths": {"Quantity": 1, "Items": ["/*"]}, "CallerReference": str(uuid.uuid4())})
    log(f"Published {len(files)} files to s3://{bucket} and invalidated CloudFront")


# --------------------------------------------------------------------------------------
# 5. Smoke test
# --------------------------------------------------------------------------------------
def smoke_test(client_id: str, password: str, runtime_arn: str) -> None:
    tok = cognito.initiate_auth(ClientId=client_id, AuthFlow="USER_PASSWORD_AUTH",
                                AuthParameters={"USERNAME": USERNAME, "PASSWORD": password})["AuthenticationResult"]["AccessToken"]
    url = (f"https://bedrock-agentcore.{REGION}.amazonaws.com/runtimes/"
           f"{urllib.parse.quote(runtime_arn, safe='')}/invocations?qualifier=DEFAULT")
    req = urllib.request.Request(url, method="POST", data=json.dumps({"message": "用一句话说明你能做什么", "mode": "context"}).encode(),
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                                          "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": f"smoke-test-{uuid.uuid4()}"})
    events = []
    with urllib.request.urlopen(req, timeout=300) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if line.startswith("data: "):
                ev = json.loads(line[6:])
                events.append(ev.get("type") or "error")
                if ev.get("type") in ("done", "error") or "error" in ev:
                    if ev.get("type") != "done":
                        raise RuntimeError(f"runtime returned an error: {ev}")
                    break
    log(f"Smoke test OK: {len(events)} events ({', '.join(dict.fromkeys(events))})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--password", default=None, help="login password (default: keep current, initially abc123)")
    ap.add_argument("--skip-smoke-test", action="store_true")
    args = ap.parse_args()

    state = load_state()
    if "agent_context_id" not in state:
        sys.exit("Run setup_context.py first.")
    app = state.setdefault("app", {})
    if args.password:
        app["password"] = args.password
    app.setdefault("password", "abc123")
    save_state(state)

    bundle, code_hash = build_bundle()
    code_key = f"runtime/yunqi-agent-{code_hash}.zip"
    s3.put_object(Bucket=state["bucket"], Key=code_key, Body=bundle)
    log(f"Uploaded agent bundle ({len(bundle) // 1024 // 1024} MB) to s3://{state['bucket']}/{code_key}")

    deploy_stack({"CodeBucket": state["bucket"], "CodeKey": code_key, "AgentContextId": state["agent_context_id"],
                  "GlueConnectionId": state["glue_connection_id"], "ModelId": MODEL_ID})
    out = outputs()
    ensure_user(out["UserPoolId"], app["password"])
    publish_site(out["SiteBucket"], {"region": REGION, "userPoolClientId": out["UserPoolClientId"], "username": USERNAME,
                                     "runtimeArn": out["RuntimeArn"]}, out["DistributionId"])
    app.update(url=out["Url"], runtime_arn=out["RuntimeArn"], runtime_id=out["RuntimeId"],
               site_bucket=out["SiteBucket"], distribution_id=out["DistributionId"], user_pool_id=out["UserPoolId"])
    save_state(state)
    if not args.skip_smoke_test:
        smoke_test(out["UserPoolClientId"], app["password"], out["RuntimeArn"])
    log(f"Done. Open {out['Url']}  (password: {app['password']})")


if __name__ == "__main__":
    main()
