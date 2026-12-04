"""Delete everything setup_context.py created (read from .state.json).

Order: app stack (AgentCore Runtime, Cognito, CloudFront) -> agent context -> connections ->
knowledge base -> IAM roles -> Glue -> S3.

Usage:  uv run python teardown.py          # asks for confirmation
        uv run python teardown.py --yes
"""

from __future__ import annotations

import argparse
import time

import boto3
from botocore.exceptions import ClientError

from config import PROFILE, STATE_FILE, load_state


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def gone(fn) -> bool:
    try:
        fn()
        return False
    except ClientError as e:
        return e.response["Error"]["Code"] in ("ResourceNotFoundException", "NoSuchEntity", "NoSuchBucket", "404")


def wait_gone(desc: str, fn, timeout=900):
    start = time.time()
    while not gone(fn):
        if time.time() - start > timeout:
            raise TimeoutError(desc)
        time.sleep(10)
    log(f"  {desc} deleted")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()

    st = load_state()
    if not st:
        print("Nothing to delete (.state.json not found).")
        return
    print("This deletes, in account", st["account"], "region", st["region"] + ":")
    for k in ("agent_context_id", "glue_connection_id", "kb_connection_id", "kb_id"):
        if k in st:
            print(f"  {k}: {st[k]}")
    print("  IAM roles:", ", ".join(a.split("/")[-1] for a in st.get("roles", {}).values()))
    print(f"  Glue database {st['glue_db']} and its tables, S3 bucket s3://{st['bucket']} and all objects")
    if not args.yes and input("Type 'delete' to continue: ").strip() != "delete":
        print("Aborted.")
        return

    session = boto3.Session(profile_name=PROFILE, region_name=st["region"])
    ctx = session.client("context")
    ba = session.client("bedrock-agent")
    iam = session.client("iam")
    glue = session.client("glue")
    s3 = session.resource("s3")

    # App stack first: AgentCore Runtime, Cognito, S3 site bucket, CloudFront (~5-15 minutes).
    cfn = session.client("cloudformation")
    logs = session.client("logs")
    app_stack = "yunqi-ctx-demo-app"
    if not gone(lambda: cfn.describe_stacks(StackName=app_stack)) and \
            cfn.describe_stacks(StackName=app_stack)["Stacks"][0]["StackStatus"] != "DELETE_COMPLETE":
        out = {o["OutputKey"]: o["OutputValue"] for o in cfn.describe_stacks(StackName=app_stack)["Stacks"][0].get("Outputs", [])}
        if out.get("SiteBucket"):
            try:  # CloudFormation can't delete a bucket that still has objects
                s3.Bucket(out["SiteBucket"]).objects.all().delete()
            except ClientError as e:
                if e.response["Error"]["Code"] != "NoSuchBucket":
                    raise
        log(f"Deleting stack {app_stack} ...")
        cfn.delete_stack(StackName=app_stack)
        cfn.get_waiter("stack_delete_complete").wait(StackName=app_stack, WaiterConfig={"Delay": 20, "MaxAttempts": 120})
        log(f"  stack {app_stack} deleted")
        # The runtime writes logs to groups that CloudFormation doesn't own.
        if out.get("RuntimeId"):
            prefix = f"/aws/bedrock-agentcore/runtimes/{out['RuntimeId']}"
            for page in logs.get_paginator("describe_log_groups").paginate(logGroupNamePrefix=prefix):
                for g in page["logGroups"]:
                    logs.delete_log_group(logGroupName=g["logGroupName"])
                    log(f"  log group {g['logGroupName']} deleted")

    if "agent_context_id" in st:
        ac = st["agent_context_id"]
        if not gone(lambda: ctx.get_agent_context(agentContextId=ac)):
            ctx.delete_agent_context(agentContextId=ac)
        wait_gone(f"agent context {ac}", lambda: ctx.get_agent_context(agentContextId=ac))

    for key in ("glue_connection_id", "kb_connection_id"):
        cid = st.get(key)
        if cid and not gone(lambda c=cid: ctx.get_connection(connectionId=c)):
            ctx.delete_connection(connectionId=cid)
            wait_gone(f"connection {cid}", lambda c=cid: ctx.get_connection(connectionId=c))

    if "kb_id" in st:
        kb = st["kb_id"]
        if "kb_data_source_id" in st and not gone(lambda: ba.get_data_source(knowledgeBaseId=kb, dataSourceId=st["kb_data_source_id"])):
            ba.delete_data_source(knowledgeBaseId=kb, dataSourceId=st["kb_data_source_id"])
            wait_gone("knowledge base data source", lambda: ba.get_data_source(knowledgeBaseId=kb, dataSourceId=st["kb_data_source_id"]))
        if not gone(lambda: ba.get_knowledge_base(knowledgeBaseId=kb)):
            ba.delete_knowledge_base(knowledgeBaseId=kb)
            wait_gone(f"knowledge base {kb}", lambda: ba.get_knowledge_base(knowledgeBaseId=kb))

    for arn in st.get("roles", {}).values():
        name = arn.split("/")[-1]
        try:
            for p in iam.list_role_policies(RoleName=name)["PolicyNames"]:
                iam.delete_role_policy(RoleName=name, PolicyName=p)
            iam.delete_role(RoleName=name)
            log(f"  IAM role {name} deleted")
        except iam.exceptions.NoSuchEntityException:
            pass

    try:
        for t in glue.get_tables(DatabaseName=st["glue_db"])["TableList"]:
            glue.delete_table(DatabaseName=st["glue_db"], Name=t["Name"])
        glue.delete_database(Name=st["glue_db"])
        log(f"  Glue database {st['glue_db']} deleted")
    except glue.exceptions.EntityNotFoundException:
        pass

    bucket = s3.Bucket(st["bucket"])
    try:
        bucket.objects.all().delete()
        bucket.delete()
        log(f"  bucket {st['bucket']} deleted")
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchBucket":
            raise

    STATE_FILE.rename(STATE_FILE.with_suffix(".deleted.json"))
    log("Teardown complete.")


if __name__ == "__main__":
    main()
