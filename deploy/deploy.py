"""Deploy (or update) the web UI: private EC2 behind a CloudFront VPC origin.

  1. Zip the app (agent.py, config.py, seed/, web/, pyproject.toml, uv.lock) to S3.
  2. Create/update the CloudFormation stack (deploy/web.yaml).
  3. Phase 2: allow port 8080 only from the CloudFront-VPCOrigins-Service-SG that CloudFront
     creates in the VPC with the VPC origin.
  4. On updates, reinstall the bundle on the instance through SSM, then health-check.

Usage:  uv run python deploy/deploy.py [--password abc123]
Requires setup_context.py to have run (reads .state.json).
"""

from __future__ import annotations

import argparse
import io
import secrets
import sys
import time
import zipfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import MODEL_ID, PROFILE, REGION, ROOT, TAGS, load_state, save_state  # noqa: E402

STACK = "yunqi-ctx-demo-web"
APP_KEY = "app/yunqi-web.zip"
BUNDLE = ["agent.py", "config.py", "pyproject.toml", "uv.lock", ".python-version", "seed/__init__.py",
          "seed/schema.py", "web/app.py", "web/static/index.html", "web/static/marked.min.js", "web/static/purify.min.js", "web/static/questions.json"]

# Files placed at a different path inside the bundle (kept in one place in the repo).
EXTRA_FILES = {"docs/architecture.png": "web/static/architecture.png"}

session = boto3.Session(profile_name=PROFILE, region_name=REGION)
cfn = session.client("cloudformation")
ec2 = session.client("ec2")
ssm = session.client("ssm")
s3 = session.client("s3")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def upload_bundle(bucket: str) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in BUNDLE:
            z.write(ROOT / rel, rel)
        for src, dest in EXTRA_FILES.items():
            z.write(ROOT / src, dest)
    s3.put_object(Bucket=bucket, Key=APP_KEY, Body=buf.getvalue())
    log(f"Uploaded app bundle ({len(buf.getvalue()) // 1024} KB) to s3://{bucket}/{APP_KEY}")


def stack_status() -> str | None:
    try:
        return cfn.describe_stacks(StackName=STACK)["Stacks"][0]["StackStatus"]
    except ClientError as e:
        if "does not exist" in str(e):
            return None
        raise


def outputs() -> dict:
    return {o["OutputKey"]: o["OutputValue"] for o in cfn.describe_stacks(StackName=STACK)["Stacks"][0]["Outputs"]}


def deploy_stack(params: dict) -> bool:
    """Create or update; returns True if the stack changed."""
    template = (ROOT / "deploy" / "web.yaml").read_text()
    p = [{"ParameterKey": k, "ParameterValue": v} for k, v in params.items()]
    tags = [{"Key": k, "Value": v} for k, v in TAGS.items()]
    if stack_status() is None:
        log(f"Creating stack {STACK} (NAT, EC2, CloudFront: ~10 minutes) ...")
        cfn.create_stack(StackName=STACK, TemplateBody=template, Parameters=p, Capabilities=["CAPABILITY_IAM"], Tags=tags)
        cfn.get_waiter("stack_create_complete").wait(StackName=STACK, WaiterConfig={"Delay": 20, "MaxAttempts": 120})
        return True
    try:
        log(f"Updating stack {STACK} ...")
        cfn.update_stack(StackName=STACK, TemplateBody=template, Parameters=p, Capabilities=["CAPABILITY_IAM"], Tags=tags)
    except ClientError as e:
        if "No updates are to be performed" in str(e):
            log("  stack already up to date")
            return False
        raise
    cfn.get_waiter("stack_update_complete").wait(StackName=STACK, WaiterConfig={"Delay": 20, "MaxAttempts": 120})
    return True


def cloudfront_sg(vpc_id: str) -> str | None:
    r = ec2.describe_security_groups(Filters=[{"Name": "vpc-id", "Values": [vpc_id]},
                                              {"Name": "group-name", "Values": ["CloudFront-VPCOrigins-Service-SG"]}])
    return r["SecurityGroups"][0]["GroupId"] if r["SecurityGroups"] else None


def run_on_instance(instance_id: str, commands: list[str], timeout=900) -> str:
    cmd = ssm.send_command(InstanceIds=[instance_id], DocumentName="AWS-RunShellScript",
                           Parameters={"commands": commands, "executionTimeout": [str(timeout)]})["Command"]["CommandId"]
    while True:
        time.sleep(5)
        try:
            inv = ssm.get_command_invocation(CommandId=cmd, InstanceId=instance_id)
        except ClientError:
            continue
        if inv["Status"] not in ("Pending", "InProgress", "Delayed"):
            if inv["Status"] != "Success":
                raise RuntimeError(f"SSM command failed: {inv['Status']}\n{inv['StandardErrorContent'][-2000:]}")
            return inv["StandardOutputContent"]


def wait_ssm_online(instance_id: str):
    for _ in range(60):
        r = ssm.describe_instance_information(Filters=[{"Key": "InstanceIds", "Values": [instance_id]}])
        if r["InstanceInformationList"] and r["InstanceInformationList"][0]["PingStatus"] == "Online":
            return
        time.sleep(10)
    raise TimeoutError("instance never came online in SSM")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--password", default=None, help="login password (default: keep current, initially abc123)")
    args = ap.parse_args()

    state = load_state()
    if "agent_context_id" not in state:
        sys.exit("Run setup_context.py first.")
    web = state.setdefault("web", {})
    web.setdefault("origin_verify", secrets.token_urlsafe(32))
    web.setdefault("session_secret", secrets.token_urlsafe(32))
    if args.password:
        web["password"] = args.password
    web.setdefault("password", "abc123")
    if "image_id" not in web:
        web["image_id"] = ssm.get_parameter(Name="/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64")["Parameter"]["Value"]
    save_state(state)

    upload_bundle(state["bucket"])
    existed = stack_status() is not None
    params = {
        "ImageId": web["image_id"], "AppBucket": state["bucket"], "AppKey": APP_KEY,
        "AgentContextId": state["agent_context_id"], "GlueConnectionId": state["glue_connection_id"],
        "ModelId": MODEL_ID, "AppPassword": web["password"], "OriginVerify": web["origin_verify"],
        "SessionSecret": web["session_secret"], "CloudFrontSgId": web.get("cloudfront_sg", ""),
    }
    deploy_stack(params)
    out = outputs()

    sg = cloudfront_sg(out["VpcId"])
    if sg and web.get("cloudfront_sg") != sg:
        log(f"Phase 2: allow 8080 from {sg} (CloudFront-VPCOrigins-Service-SG)")
        web["cloudfront_sg"] = sg
        save_state(state)
        params["CloudFrontSgId"] = sg
        deploy_stack(params)
    elif not sg:
        log("WARNING: CloudFront-VPCOrigins-Service-SG not found yet; re-run deploy.py in a few minutes")

    iid = out["InstanceId"]
    wait_ssm_online(iid)
    if existed:
        log("Reinstalling the app bundle on the instance ...")
        run_on_instance(iid, ["/usr/local/bin/yunqi-update"])
    log("Waiting for the app to become healthy ...")
    health = run_on_instance(iid, [
        "for i in $(seq 1 90); do curl -sf -m 3 http://127.0.0.1:8080/healthz && exit 0; sleep 5; done; "
        "journalctl -u yunqi --no-pager | tail -50; tail -50 /var/log/cloud-init-output.log; exit 1"])
    log(f"  healthz: {health.strip()}")

    web.update(url=out["Url"], instance_id=iid, distribution_id=out["DistributionId"])
    save_state(state)
    log(f"Done. Open {out['Url']}  (password: {web['password']})")


if __name__ == "__main__":
    main()
