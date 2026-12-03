"""Delete everything setup_context.py created (read from .state.json).

Order: agent context -> connections -> knowledge base -> IAM roles -> Glue -> S3.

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

    # Web UI stack first (EC2, VPC, NAT, CloudFront). CloudFront distribution deletion takes ~5-15 minutes.
    cfn = session.client("cloudformation")
    ec2 = session.client("ec2")
    web_stack = "yunqi-ctx-demo-web"
    if not gone(lambda: cfn.describe_stacks(StackName=web_stack)) and \
            cfn.describe_stacks(StackName=web_stack)["Stacks"][0]["StackStatus"] != "DELETE_COMPLETE":
        vpc_id = next((o["OutputValue"] for o in cfn.describe_stacks(StackName=web_stack)["Stacks"][0].get("Outputs", [])
                       if o["OutputKey"] == "VpcId"), None)
        for attempt in range(2):
            log(f"Deleting stack {web_stack} ...")
            cfn.delete_stack(StackName=web_stack)
            try:
                cfn.get_waiter("stack_delete_complete").wait(StackName=web_stack, WaiterConfig={"Delay": 20, "MaxAttempts": 120})
                log(f"  stack {web_stack} deleted")
                break
            except Exception:  # noqa: BLE001
                # CloudFront leaves its CloudFront-VPCOrigins-Service-SG in the VPC; delete it and retry.
                if vpc_id and attempt == 0:
                    for sg in ec2.describe_security_groups(Filters=[{"Name": "vpc-id", "Values": [vpc_id]},
                                                                    {"Name": "group-name", "Values": ["CloudFront-VPCOrigins-Service-SG"]}])["SecurityGroups"]:
                        log(f"  removing leftover {sg['GroupId']} (CloudFront-VPCOrigins-Service-SG)")
                        ec2.delete_security_group(GroupId=sg["GroupId"])
                    continue
                raise
        s3.Object(st["bucket"], "app/yunqi-web.zip").delete()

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
