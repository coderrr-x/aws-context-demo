"""Provision the YunQi Coffee agent context in AWS Context.

Steps (each one records what it created in .state.json, so a re-run resumes):
  1. Generate data and render the documents/context assets (if missing).
  2. S3 bucket + Parquet upload; Glue database and 11 tables.
  3. IAM roles: Glue ingestion, Glue data access, KB execution, KB ingestion, KB data access.
  4. Amazon Bedrock managed knowledge base with a custom (inline) data source.
  5. AWS Context connections (Glue Data Catalog, knowledge base) and the agent context.
  6. Ingest the 9 business documents into the knowledge base (pushed on to AWS Context).
  7. Wait until the Glue tables appear in the context graph.
  8. Validate the verified queries with ExecuteSql, then import them and the data dictionary.
  9. Write the retrieval instructions.

Usage:  uv run python setup_context.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid

import boto3
from botocore.exceptions import ClientError

from config import (
    CONTEXT_OUT_DIR, DATA_DIR, DOCS_OUT_DIR, GLUE_DB, PREFIX, PROFILE, REGION, ROOT, TABLES_DIR, TAGS,
    load_state, save_state,
)
from seed.schema import TABLES

session = boto3.Session(profile_name=PROFILE, region_name=REGION)
ACCOUNT = session.client("sts").get_caller_identity()["Account"]
s3 = session.client("s3")
glue = session.client("glue")
iam = session.client("iam")
bedrock_agent = session.client("bedrock-agent")
ctx = session.client("context")

BUCKET = f"{PREFIX}-{ACCOUNT}-{REGION}"
CATALOG_ARN = f"arn:aws:glue:{REGION}:{ACCOUNT}:catalog"
ROLE_PATH = "/service-role/"
ROLES = {
    "glue_ingestion": "YunqiCtxDemo-GlueIngestion",
    "glue_data_access": "YunqiCtxDemo-GlueDataAccess",
    "kb_execution": "YunqiCtxDemo-KbExecution",
    "kb_ingestion": "YunqiCtxDemo-KbIngestion",
    "kb_data_access": "YunqiCtxDemo-KbDataAccess",
}
MANAGED_ONTOLOGY = lambda name: f"arn:aws:context:{REGION}::ontology/{name}"  # noqa: E731

state = load_state()
state.update({"account": ACCOUNT, "region": REGION, "bucket": BUCKET, "glue_db": GLUE_DB})


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def wait(desc: str, fn, ok, fail=lambda v: False, timeout=1800, every=10):
    """Poll fn() until ok(value). Raises on fail(value) or timeout."""
    start = time.time()
    last = None
    while True:
        value = fn()
        if ok(value):
            return value
        if fail(value):
            raise RuntimeError(f"{desc} failed: {value}")
        if value != last:
            log(f"  waiting for {desc}: {value}")
            last = value
        if time.time() - start > timeout:
            raise TimeoutError(f"{desc} timed out after {timeout}s (last: {value})")
        time.sleep(every)


# --------------------------------------------------------------------------------------
# 1. Local data
# --------------------------------------------------------------------------------------
def ensure_local_data():
    if not (TABLES_DIR / "fct_order" / "data.parquet").exists():
        log("Generating synthetic data ...")
        subprocess.run([sys.executable, "-m", "seed.generate"], cwd=ROOT, check=True)
    log("Rendering documents and context assets ...")
    subprocess.run([sys.executable, "-m", "seed.render", "--account", ACCOUNT, "--region", REGION], cwd=ROOT, check=True)


# --------------------------------------------------------------------------------------
# 2. S3 + Glue
# --------------------------------------------------------------------------------------
def ensure_bucket_and_tables():
    try:
        s3.head_bucket(Bucket=BUCKET)
    except ClientError:
        log(f"Creating bucket s3://{BUCKET}")
        kwargs = {} if REGION == "us-east-1" else {"CreateBucketConfiguration": {"LocationConstraint": REGION}}
        s3.create_bucket(Bucket=BUCKET, **kwargs)
        s3.put_public_access_block(Bucket=BUCKET, PublicAccessBlockConfiguration={
            "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True})
        s3.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in TAGS.items()]})
    for t in TABLES:
        s3.upload_file(str(TABLES_DIR / t.name / "data.parquet"), BUCKET, f"warehouse/{t.name}/data.parquet")
    log(f"Uploaded {len(TABLES)} Parquet tables to s3://{BUCKET}/warehouse/")

    try:
        glue.create_database(DatabaseInput={
            "Name": GLUE_DB,
            "Description": "云栖咖啡（YunQi Coffee）数据仓库：门店、商品、会员、订单、退款、库存、目标与 NPS。Demo data for AWS Context.",
        }, Tags=TAGS)
        log(f"Created Glue database {GLUE_DB}")
    except glue.exceptions.AlreadyExistsException:
        pass
    for t in TABLES:
        table_input = {
            "Name": t.name,
            "Description": f"{t.description} 粒度：{t.grain}。",
            "TableType": "EXTERNAL_TABLE",
            "Parameters": {"classification": "parquet", "EXTERNAL": "TRUE"},
            "StorageDescriptor": {
                "Columns": [{"Name": c.name, "Type": c.glue_type, "Comment": c.comment} for c in t.columns],
                "Location": f"s3://{BUCKET}/warehouse/{t.name}/",
                "InputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
                "OutputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat",
                "SerdeInfo": {"SerializationLibrary": "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"},
            },
        }
        try:
            glue.create_table(DatabaseName=GLUE_DB, TableInput=table_input)
        except glue.exceptions.AlreadyExistsException:
            glue.update_table(DatabaseName=GLUE_DB, TableInput=table_input)
    log(f"Registered {len(TABLES)} Glue tables in {GLUE_DB}")


# --------------------------------------------------------------------------------------
# 3. IAM
# --------------------------------------------------------------------------------------
def ensure_role(key: str, trust: dict, policy: dict) -> str:
    name = ROLES[key]
    try:
        arn = iam.get_role(RoleName=name)["Role"]["Arn"]
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=json.dumps(trust))
    except iam.exceptions.NoSuchEntityException:
        arn = iam.create_role(
            RoleName=name, Path=ROLE_PATH, AssumeRolePolicyDocument=json.dumps(trust),
            Description=f"{PREFIX}: {key.replace('_', ' ')} role for AWS Context demo",
            Tags=[{"Key": k, "Value": v} for k, v in TAGS.items()],
        )["Role"]["Arn"]
        log(f"Created IAM role {name}")
    iam.put_role_policy(RoleName=name, PolicyName="permissions", PolicyDocument=json.dumps(policy))
    state.setdefault("roles", {})[key] = arn
    return arn


def service_trust(service: str, source_arn: str, actions=("sts:AssumeRole",)) -> dict:
    return {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Principal": {"Service": service}, "Action": list(actions),
        "Condition": {"StringEquals": {"aws:SourceAccount": ACCOUNT}, "ArnLike": {"aws:SourceArn": source_arn}},
    }]}


def ensure_glue_and_kb_execution_roles():
    ensure_role(
        "glue_ingestion",
        service_trust("glue.amazonaws.com", [CATALOG_ARN, f"{CATALOG_ARN}/*"]),
        {"Version": "2012-10-17", "Statement": [
            {"Sid": "IngestFromGlueDataCatalog", "Effect": "Allow", "Action": "context:IngestAgentContext", "Resource": "*",
             "Condition": {"ArnLike": {"context:SourceArn": [CATALOG_ARN, f"{CATALOG_ARN}/*"]},
                           "StringEquals": {"aws:ResourceAccount": "${aws:PrincipalAccount}"}}},
            {"Sid": "SendGlueMetadata", "Effect": "Allow", "Action": "glue:SendMetadata", "Resource": CATALOG_ARN},
        ]},
    )
    ensure_role(
        "glue_data_access",
        service_trust("context.amazonaws.com", f"arn:aws:context:{REGION}:{ACCOUNT}:*", ("sts:AssumeRole", "sts:SetContext")),
        {"Version": "2012-10-17", "Statement": [
            {"Sid": "ReadGlueTables", "Effect": "Allow",
             "Action": ["glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables", "glue:GetPartition", "glue:GetPartitions"],
             "Resource": [CATALOG_ARN, f"arn:aws:glue:{REGION}:{ACCOUNT}:database/{GLUE_DB}",
                          f"arn:aws:glue:{REGION}:{ACCOUNT}:table/{GLUE_DB}/*"]},
            {"Sid": "ReadTableData", "Effect": "Allow", "Action": ["s3:GetObject", "s3:ListBucket"],
             "Resource": [f"arn:aws:s3:::{BUCKET}", f"arn:aws:s3:::{BUCKET}/warehouse/*"],
             "Condition": {"StringEquals": {"aws:ResourceAccount": ACCOUNT}}},
            {"Sid": "GetLakeFormationDataAccess", "Effect": "Allow", "Action": "lakeformation:GetDataAccess", "Resource": "*"},
        ]},
    )
    ensure_role(
        "kb_execution",
        service_trust("bedrock.amazonaws.com", f"arn:aws:bedrock:{REGION}:{ACCOUNT}:knowledge-base/*"),
        {"Version": "2012-10-17", "Statement": [
            {"Sid": "CloudWatchMetrics", "Effect": "Allow", "Action": "cloudwatch:PutMetricData", "Resource": "*",
             "Condition": {"StringEquals": {"cloudwatch:namespace": "AWS/Bedrock/KnowledgeBases"}}},
        ]},
    )
    save_state(state)


def ensure_kb_roles(kb_arn: str):
    ensure_role(
        "kb_ingestion",
        service_trust("bedrock.amazonaws.com", kb_arn),
        {"Version": "2012-10-17", "Statement": [
            {"Sid": "IngestFromKnowledgeBase", "Effect": "Allow", "Action": "context:IngestAgentContext", "Resource": "*",
             "Condition": {"ArnEquals": {"context:SourceArn": kb_arn},
                           "StringEquals": {"aws:ResourceAccount": "${aws:PrincipalAccount}"}}},
            {"Sid": "SendKnowledgeBaseEntities", "Effect": "Allow", "Action": "bedrock:SendKnowledgeBaseEntities", "Resource": kb_arn},
        ]},
    )
    ensure_role(
        "kb_data_access",
        service_trust("context.amazonaws.com", f"arn:aws:context:{REGION}:{ACCOUNT}:*", ("sts:AssumeRole", "sts:SetContext")),
        {"Version": "2012-10-17", "Statement": [
            {"Sid": "RetrieveFromKnowledgeBase", "Effect": "Allow",
             "Action": ["bedrock:Retrieve", "bedrock:GetDocumentContent", "bedrock:GetKnowledgeBase"], "Resource": kb_arn},
        ]},
    )
    save_state(state)


# --------------------------------------------------------------------------------------
# 4. Managed knowledge base
# --------------------------------------------------------------------------------------
def ensure_knowledge_base():
    if "kb_id" not in state:
        log("Creating Bedrock managed knowledge base ...")
        time.sleep(10)  # let the new execution role propagate
        kb = bedrock_agent.create_knowledge_base(
            clientToken=str(uuid.uuid4()),
            name=f"{PREFIX}-docs",
            description="云栖咖啡业务文档：指标口径、会员规则、退款政策、营销活动、门店事件、SOP、FAQ、季度经营回顾。",
            roleArn=state["roles"]["kb_execution"],
            knowledgeBaseConfiguration={"type": "MANAGED", "managedKnowledgeBaseConfiguration": {"embeddingModelType": "MANAGED"}},
            tags=TAGS,
        )["knowledgeBase"]
        state.update(kb_id=kb["knowledgeBaseId"], kb_arn=kb["knowledgeBaseArn"])
        save_state(state)
    wait("knowledge base ACTIVE",
         lambda: bedrock_agent.get_knowledge_base(knowledgeBaseId=state["kb_id"])["knowledgeBase"]["status"],
         lambda s: s == "ACTIVE", lambda s: s == "FAILED", every=5)
    if "kb_data_source_id" not in state:
        ds = bedrock_agent.create_data_source(
            knowledgeBaseId=state["kb_id"],
            name="business-docs",
            description="Inline Markdown documents pushed by setup_context.py",
            dataSourceConfiguration={
                "type": "MANAGED_KNOWLEDGE_BASE_CONNECTOR",
                "managedKnowledgeBaseConnectorConfiguration": {
                    "connectorParameters": {"type": "CUSTOM", "filterConfiguration": {"maxFileSizeInMegaBytes": "50"},
                                            "aclEnabled": False, "version": "1"},
                },
            },
            dataDeletionPolicy="DELETE",
        )["dataSource"]
        state["kb_data_source_id"] = ds["dataSourceId"]
        save_state(state)
    wait("knowledge base data source AVAILABLE",
         lambda: bedrock_agent.get_data_source(knowledgeBaseId=state["kb_id"], dataSourceId=state["kb_data_source_id"])["dataSource"]["status"],
         lambda s: s == "AVAILABLE", lambda s: s == "DELETE_UNSUCCESSFUL", every=5)
    log(f"Knowledge base {state['kb_id']} ready")


# --------------------------------------------------------------------------------------
# 5. AWS Context connections and agent context
# --------------------------------------------------------------------------------------
def create_connection(key: str, **kwargs) -> str:
    if key in state:
        return state[key]
    for attempt in range(6):  # new IAM roles can take a few seconds to become usable
        try:
            conn = ctx.create_connection(clientToken=str(uuid.uuid4()), tags=TAGS, **kwargs)
            break
        except ClientError as e:
            if attempt < 5 and e.response["Error"]["Code"] in ("ValidationException", "AccessDeniedException") \
                    and "role" in str(e).lower():
                log(f"  retrying connection create ({e.response['Error']['Message'][:120]})")
                time.sleep(10)
                continue
            raise
    state[key] = conn["id"]
    save_state(state)
    log(f"Created connection {kwargs['name']} ({conn['id']})")
    return conn["id"]


def ensure_context():
    glue_conn = create_connection(
        "glue_connection_id",
        name="yunqi-glue-catalog",
        dataSource={"type": "GLUE_DATA_CATALOG", "location": {"arn": CATALOG_ARN}},
        scope={"selectors": [{"path": [{"level": "glueService", "id": "GLUE"}, {"level": "glueDatabase", "id": GLUE_DB}]}]},
        accessConfig={"iamRole": {"roleArn": state["roles"]["glue_data_access"]}},
        ingestionConfig={"roleArn": state["roles"]["glue_ingestion"]},
    )
    kb_conn = create_connection(
        "kb_connection_id",
        name="yunqi-business-docs",
        dataSource={"type": "BEDROCK_KNOWLEDGE_BASE", "location": {"arn": state["kb_arn"]}},
        accessConfig={"iamRole": {"roleArn": state["roles"]["kb_data_access"]}},
        ingestionConfig={"roleArn": state["roles"]["kb_ingestion"]},
    )
    for cid in (glue_conn, kb_conn):
        wait(f"connection {cid} ACTIVE", lambda c=cid: ctx.get_connection(connectionId=c)["status"],
             lambda s: s == "ACTIVE", lambda s: s == "FAILED", every=5)

    if "agent_context_id" not in state:
        ac = ctx.create_agent_context(
            clientToken=str(uuid.uuid4()),
            name="yunqi-coffee-context",
            description="云栖咖啡经营分析上下文：数据仓库 yunqi_coffee_dw + 业务文档知识库。",
            connectionMappings=[
                {"connectionId": glue_conn, "ontologyMappings": [{"ontologyId": MANAGED_ONTOLOGY("data")}],
                 "pathSegments": [{"level": "glueDatabase", "id": GLUE_DB}]},
                {"connectionId": kb_conn, "ontologyMappings": [{"ontologyId": MANAGED_ONTOLOGY("enterprise")},
                                                               {"ontologyId": MANAGED_ONTOLOGY("business-process")}]},
            ],
            tags=TAGS,
        )
        state.update(agent_context_id=ac["id"], agent_context_arn=ac["arn"])
        save_state(state)
        log(f"Created agent context {ac['id']}")
    wait("agent context ACTIVE", lambda: ctx.get_agent_context(agentContextId=state["agent_context_id"])["status"],
         lambda s: s == "ACTIVE", lambda s: s == "FAILED")


# --------------------------------------------------------------------------------------
# 6. Documents
# --------------------------------------------------------------------------------------
def ingest_documents():
    docs = sorted(DOCS_OUT_DIR.glob("*.md"))
    payload = [{
        "content": {
            "dataSourceType": "CUSTOM",
            "custom": {
                "customDocumentIdentifier": {"id": f"docs/{p.name}"},
                "sourceType": "IN_LINE",
                "inlineContent": {"type": "TEXT", "textContent": {"data": p.read_text()}},
            },
        },
    } for p in docs]
    bedrock_agent.ingest_knowledge_base_documents(
        knowledgeBaseId=state["kb_id"], dataSourceId=state["kb_data_source_id"], documents=payload)
    log(f"Submitted {len(payload)} documents to the knowledge base")

    def statuses():
        r = bedrock_agent.get_knowledge_base_documents(
            knowledgeBaseId=state["kb_id"], dataSourceId=state["kb_data_source_id"],
            documentIdentifiers=[{"dataSourceType": "CUSTOM", "custom": {"id": f"docs/{p.name}"}} for p in docs])
        return tuple(sorted({d["status"] for d in r["documentDetails"]}))

    wait("documents INDEXED", statuses, lambda s: s == ("INDEXED",), lambda s: "FAILED" in s, timeout=1200)


# --------------------------------------------------------------------------------------
# 7. Graph readiness
# --------------------------------------------------------------------------------------
def tables_in_graph() -> list[str]:
    """Names of this demo's Glue tables that already exist as TABLE nodes in the graph."""
    r = ctx.search_agent_context(
        agentContextId=state["agent_context_id"], query=f"{GLUE_DB} tables", searchType="AUTO", maxResults=50,
        filter={"andAll": [
            {"equalTo": {"key": "nodeType", "value": {"stringValue": "AWS::CONTEXT::TABLE"}}},
            {"equalTo": {"key": "databaseName", "value": {"stringValue": GLUE_DB}}},
        ]},
    )
    return sorted(i["properties"]["tableName"]["stringValue"] for i in r["items"] if "tableName" in (i.get("properties") or {}))


def touch_glue_tables():
    """Re-save each table. Glue pushes metadata to AWS Context on catalog change events, so
    tables created before the agent context existed are re-sent this way."""
    for t in glue.get_tables(DatabaseName=GLUE_DB)["TableList"]:
        ti = {k: t[k] for k in ("Name", "Description", "TableType", "Parameters", "StorageDescriptor") if k in t}
        ti["Parameters"] = {**ti.get("Parameters", {}), "context_sync_at": str(int(time.time()))}
        glue.update_table(DatabaseName=GLUE_DB, TableInput=ti)


def wait_for_graph():
    touch_glue_tables()

    def seen():
        try:
            return len(tables_in_graph())
        except ClientError as e:
            return f"search error: {e.response['Error']['Code']}"

    wait("Glue tables in the context graph", seen, lambda n: n == len(TABLES), timeout=1800, every=20)
    log(f"All {len(TABLES)} Glue tables are in the context graph")


# --------------------------------------------------------------------------------------
# 8. Verified queries + data dictionary
# --------------------------------------------------------------------------------------
def validate_queries() -> list[dict]:
    queries = json.loads((CONTEXT_OUT_DIR / "verified_queries.json").read_text())
    good = []
    for i, q in enumerate(queries, start=1):
        for attempt in range(3):
            try:
                r = ctx.execute_sql(agentContextId=state["agent_context_id"], connectionId=state["glue_connection_id"],
                                    query={"sql": {"statement": q["sql"], "tables": [{"glueTableArn": a} for a in q["tables"]]}})
                first = r["rows"][0]["values"] if r["rows"] else []
                preview = [next(iter(v.values())) for v in first]
                log(f"  Q{i:02d} ok, {len(r['rows'])} rows, first row {preview}")
                good.append(q)
                break
            except ClientError as e:
                code = e.response["Error"]["Code"]
                if code in ("ThrottlingException", "ServiceQuotaExceededException") and attempt < 2:
                    time.sleep(5)
                    continue
                log(f"  Q{i:02d} FAILED ({code}): {e.response['Error']['Message'][:300]}")
                break
    return good


def start_task(key: str, description: str, input_configuration: dict):
    if key not in state:
        for attempt in range(20):
            task = ctx.start_task(agentContextId=state["agent_context_id"], clientToken=str(uuid.uuid4()),
                                  description=description, inputConfiguration=input_configuration)
            final = wait(f"task {task['id']}", lambda: ctx.get_task(agentContextId=state["agent_context_id"], taskId=task["id"])["status"],
                         lambda s: s in ("COMPLETED", "FAILED", "CANCELLED"), timeout=1800, every=15)
            detail = ctx.get_task(agentContextId=state["agent_context_id"], taskId=task["id"])
            if final == "FAILED" and detail.get("statusReasonCode") == "GRAPH_NOT_ACTIVE" and attempt < 19:
                log("  graph not active yet, retrying in 60s")
                time.sleep(60)
                continue
            break
        state[key] = task["id"]
        save_state(state)
    detail = ctx.get_task(agentContextId=state["agent_context_id"], taskId=state[key])
    log(f"{description}: {detail['status']} {detail.get('statusReasonCode', '')} {detail.get('statusMessage', '')} "
        f"stats={detail.get('statistics')}")


def import_context_assets():
    good = validate_queries()
    from seed.verified_queries import to_sql_document
    sql_doc = to_sql_document(good)
    (CONTEXT_OUT_DIR / "verified_queries.sql").write_text(sql_doc)
    start_task("task_dictionary", "导入云栖咖啡数据字典", {"importDataDictionary": {"documents": [
        {"name": "yunqi_data_dictionary.yaml", "contentType": "YAML",
         "content": (CONTEXT_OUT_DIR / "data_dictionary.yaml").read_bytes()}]}})
    start_task("task_queries", f"导入 {len(good)} 条已验证查询", {"importVerifiedQueries": {"documents": [
        {"name": "yunqi_verified_queries.sql", "contentType": "SQL", "content": sql_doc.encode()}]}})


# --------------------------------------------------------------------------------------
# 9. Retrieval instructions
# --------------------------------------------------------------------------------------
def write_retrieval_instructions():
    text = (CONTEXT_OUT_DIR / "retrieval_instructions.md").read_text()
    r = ctx.create_change_set(
        agentContextId=state["agent_context_id"], clientToken=str(uuid.uuid4()),
        operations=[{"update": {
            "entity": {"nodeId": "https://ontology.context.aws.dev/retrievalInstruction:default"},
            "properties": {
                "nodeType": {"stringValue": "AWS::CONTEXT::RETRIEVAL_INSTRUCTION"},
                "retrievalInstructionId": {"stringValue": "default"},
                "retrievalInstructionText": {"stringValue": text},
            },
        }}],
    )
    state["retrieval_instructions_change_set"] = r["id"]
    save_state(state)
    log(f"Retrieval instructions change set {r['id']}: {r['status']}")


def write_env():
    env = ROOT / ".env"
    lines = [l for l in (env.read_text().splitlines() if env.exists() else [])
             if not l.startswith(("AGENT_CONTEXT_ID=", "GLUE_CONNECTION_ID=", "AWS_REGION="))]
    lines += [f"AWS_REGION={REGION}", f"AGENT_CONTEXT_ID={state['agent_context_id']}",
              f"GLUE_CONNECTION_ID={state['glue_connection_id']}"]
    env.write_text("\n".join(lines) + "\n")


def main():
    log(f"Account {ACCOUNT}, region {REGION}")
    ensure_local_data()
    ensure_bucket_and_tables()
    ensure_glue_and_kb_execution_roles()
    ensure_knowledge_base()
    ensure_kb_roles(state["kb_arn"])
    time.sleep(10)  # IAM propagation for the new roles
    ensure_context()
    if not state.get("docs_ingested"):
        ingest_documents()
        state["docs_ingested"] = True
        save_state(state)
    wait_for_graph()
    import_context_assets()
    if "retrieval_instructions_change_set" not in state:
        write_retrieval_instructions()
    write_env()
    log("Done. Next: uv run python agent.py")
    print(json.dumps({k: state[k] for k in ("agent_context_id", "glue_connection_id", "kb_connection_id", "kb_id")}, indent=2))


if __name__ == "__main__":
    main()
