"""Evaluate the agent with and without AWS Context against ground truth.

Numeric ground truth is computed locally with DuckDB from the generated Parquet files (data/tables),
with SQL written independently of the verified queries imported into AWS Context. Keyword facts
(event causes, policy requirements, store lists) are preset. Percentages match on absolute value. Each
question lists the facts a correct answer must contain (numbers with a tolerance, or
keywords). A question passes only if every fact is found in the conclusion of the agent's final answer
(the text before its first method / source / caveat section), so hedged alternatives don't count.

The question set has two groups:
  covered    close to a verified query that was imported into AWS Context
  uncovered  no verified query for this question (a related one may exist, with another metric,
             period or grain); the agent has to adapt it or apply the definitions itself

Usage:
  uv run --group dev python scripts/eval.py                 # both modes, 1 run each
  uv run --group dev python scripts/eval.py --runs 3        # repeat to measure stability
  uv run --group dev python scripts/eval.py --mode context --only U1,U2
  uv run --group dev python scripts/eval.py --export-questions web/static/questions.json
Results: data/eval/<timestamp>.json and .md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import build_mcp_client, create_agent, list_all_tools, runtime_ids  # noqa: E402
from config import DATA_DIR, MODEL_ID, TABLES_DIR  # noqa: E402

# --------------------------------------------------------------------------------------
# Ground truth (DuckDB over the local Parquet files)
# --------------------------------------------------------------------------------------
GT_VIEWS = """
create view net as
select o.*, s.region_code, s.store_type, s.open_date, s.close_date,
       o.paid_amount - o.delivery_fee - coalesce(r.amt, 0) as net
from fct_order o
join dim_store s using (store_id)
left join (select order_id, sum(refund_amount) amt from fct_refund group by 1) r using (order_id)
where o.order_status in (1, 3, 4) and not s.is_test_store
"""


def ground_truth_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for d in sorted(TABLES_DIR.iterdir()):
        con.execute(f"create view {d.name} as select * from '{d / 'data.parquet'}'")
    con.execute(GT_VIEWS)
    return con


@dataclass
class Fact:
    kind: str                   # amount (元) | pct | count | number | keyword
    sql: str | None = None      # ground-truth query returning one value (amounts in 分)
    words: tuple = ()           # keyword: any of these must appear
    label: str = ""
    value: float | None = None  # filled in from sql


@dataclass
class Question:
    qid: str
    group: str
    text: str
    facts: list[Fact] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # shown with the reference answer in the UI
    in_ui: bool = True                                # False: eval only, not a preset in the web UI


def amount(label, sql):
    return Fact("amount", sql=sql, label=label)


def pct(label, sql):
    return Fact("pct", sql=sql, label=label)


def count(label, sql):
    return Fact("count", sql=sql, label=label)


def kw(label, *words):
    return Fact("keyword", words=words, label=label)


def month(a, b):
    return f"order_date between date '{a}' and date '{b}'"


REGION_CN = {"EAST": "华东", "SOUTH": "华南", "NORTH": "华北", "WEST": "西南"}
NOV = month("2026-11-01", "2026-11-30")

QUESTIONS = [
    # ---- covered by verified queries -------------------------------------------------
    Question("C1", "covered", "2026 年 11 月各大区的销售额分别是多少？哪个大区最好？", [
        *[amount(f"{REGION_CN[r]}净销售额", f"select sum(net) from net where region_code = '{r}' and {NOV}")
          for r in ("EAST", "SOUTH", "NORTH", "WEST")],
    ], ["华东最高", "销售额指净销售额：有效订单实付金额 − 配送费 − 退款", "排除测试门店 S999 和已取消订单；仓库中金额单位为分"]),
    Question("C2", "covered", "2025 年 1 月全公司的销售额是多少？", [
        amount("全公司净销售额", f"select sum(net) from net where {month('2025-01-01', '2025-01-31')}"),
    ], ["常见错误：直接汇总 paid_amount，会把已取消订单、配送费和 S999 测试订单算进去，也没有扣退款"]),
    Question("C3", "covered", "本财年到目前为止，公司营收是多少？", [
        amount("公司营收", "select sum(net) filter (where store_type = 'DIRECT') + 0.08 * sum(net) filter (where store_type = 'FRANCHISE') "
                          f"from net where {month('2026-04-01', '2026-11-30')}"),
    ], ["本财年指 FY2026：从 2026-04-01 开始，数据截至 2026-11-30", "公司营收 = 直营净销售额 + 加盟净销售额 × 8%"]),
    Question("C4", "covered", "上个月有多少活跃会员？复购率是多少？", [
        count("活跃会员", "select count(distinct member_id) from net join dim_member m using (member_id) "
                         f"where not m.is_employee and {NOV}"),
        pct("复购率", "with c as (select member_id, count(*) n from net join dim_member m using (member_id) "
                     f"where not m.is_employee and {NOV} group by 1) "
                     "select 100.0 * sum(case when n >= 2 then 1 else 0 end) / count(*) from c"),
    ], ["上个月指 2026 年 11 月", "活跃会员：当月至少 1 笔有效订单的非员工会员", "复购率 = 当月下单 ≥ 2 次的会员数 ÷ 当月下单会员数"]),
    Question("C5", "covered", "第三季度同店销售增长是多少？华南为什么比其他大区差？", [
        pct("全公司同店增长", None),
        pct("华南同店增长", None),
        kw("华南偏弱的主因：9 月 23–24 日深圳台风", "台风"),
    ], ["第三季度指自然季度 7–9 月", "可比门店：2025-07-01 之前开业，且期内未闭店", "S017 已闭店，不在可比门店范围内"]),
    Question("C6", "covered", "2026 年 11 月哪些门店的烘焙报损是红灯？按公司规定应该怎么处理？", [
        kw("红灯门店 S012", "S012"), kw("红灯门店 S031", "S031"), kw("红灯门店 S027", "S027"), kw("红灯门店 S019", "S019"),
        kw("按 SOP：店长须在次月 5 日前提交整改计划", "5 日", "5日", "12 月 5", "12-05", "12月5"),
    ], ["红灯 = 月度报损率 > 12%（目标 ≤ 8%）", "报损率 = 报损数量 ÷ 到货数量"]),
    Question("C7", "covered", "深圳南山科技园店最近怎么了？请用数据说明。", [
        pct("11 月目标达成率（全公司最低）", "with a as (select store_id, sum(net) v from net where store_id = 'S013' and "
                                       f"{NOV} group by 1) "
                                       "select 100.0 * v / t.net_sales_target from a join fct_store_monthly_target t "
                                       "on t.store_id = a.store_id and t.target_month = '2026-11'"),
        kw("原因：8 月起更换了大部分咖啡师", "咖啡师", "人员更替", "换人"),
    ], ["做错/漏做（WRONG_ITEM）退款明显上升，超过退款政策的预警线", "NPS 由正转负"]),
    # ---- not covered by any verified query -------------------------------------------
    Question("U1", "uncovered", "2026 年 10 月华北大区的客单价是多少？", [
        amount("客单价", f"select sum(net) / count(*) from net where region_code = 'NORTH' and {month('2026-10-01', '2026-10-31')}"),
    ], ["客单价 = 净销售额 ÷ 有效订单数"]),
    Question("U2", "uncovered", "2026 年 9 月外卖渠道的销售额是多少？", [
        amount("外卖渠道净销售额", f"select sum(net) from net where channel in ('MT', 'ELE') and {month('2026-09-01', '2026-09-30')}"),
    ], ["外卖渠道 = 美团（MT）+ 饿了么（ELE）", "配送费归外卖平台，不计入销售额"]),
    Question("U3", "uncovered", "2026 年 11 月全公司一共卖了多少杯饮品？", [
        count("杯量", "select sum(i.quantity) from fct_order_item i join net n using (order_id) "
                      "join dim_product p using (sku) where p.category in ('COFFEE', 'TEA', 'SEASONAL') "
                      f"and n.{NOV}"),
    ], ["杯量 = 咖啡、茶饮、季节限定饮品的数量之和", "包含买一送一赠品，只统计有效订单"]),
    Question("U4", "uncovered", "2026 年 11 月会员消费占全部销售额的比例是多少？", [
        pct("会员消费占比", "select 100.0 * sum(net) filter (where m.member_id is not null and not m.is_employee) / sum(net) "
                          f"from net left join dim_member m using (member_id) where {NOV}"),
    ], ["会员消费占比 = 非员工会员订单的净销售额 ÷ 全部净销售额"]),
    Question("U5", "uncovered", "2026 年 8 月直营门店的销售额是多少？", [
        amount("直营门店净销售额", f"select sum(net) from net where store_type = 'DIRECT' and {month('2026-08-01', '2026-08-31')}"),
    ], ["直营门店：store_type = DIRECT"], in_ui=False),
    Question("U6", "uncovered", "2026 年 10 月的退款率是多少（按订单数算）？", [
        pct("退款率", "select 100.0 * count(*) filter (where order_id in (select order_id from fct_refund)) / count(*) "
                     f"from net where {month('2026-10-01', '2026-10-31')}"),
    ], ["退款率 = 有退款的有效订单数 ÷ 有效订单数", "已取消订单不在分母中"], in_ui=False),
    Question("U7", "uncovered", "2026 年第三季度全公司的 NPS 是多少？", [
        Fact("number", label="NPS（分）", sql="select 100.0 * (count(*) filter (where score >= 9) - count(*) filter (where score <= 6)) / count(*) "
                                            "from fct_nps_survey where survey_date between date '2026-07-01' and date '2026-09-30'"),
    ], ["NPS = (9–10 分问卷数 − 0–6 分问卷数) ÷ 问卷总数 × 100", "统计期内全部问卷，按填写日期归属"], in_ui=False),
]

SSSG_SQL = """
with comp as (select store_id, region_code from dim_store where not is_test_store and open_date < date '2025-07-01'
              and (close_date is null or close_date > date '2026-09-30')),
y as (select store_id, year(order_date) yr, sum(net) v from net
      where month(order_date) between 7 and 9 and year(order_date) in (2025, 2026) group by 1, 2)
select (sum(v) filter (where yr = 2026) * 1.0 / sum(v) filter (where yr = 2025) - 1) * 100
from y join comp using (store_id) {where}
"""


def fill_ground_truth():
    con = ground_truth_db()
    for q in QUESTIONS:
        for f in q.facts:
            if f.kind == "keyword":
                continue
            if q.qid == "C5":
                f.sql = SSSG_SQL.format(where="" if f.label.startswith("全公司") else "where comp.region_code = 'SOUTH'")
            v = con.execute(f.sql).fetchone()[0]
            f.value = float(v) / 100 if f.kind == "amount" else float(v)   # 分 -> 元


# --------------------------------------------------------------------------------------
# Checking an answer
# --------------------------------------------------------------------------------------
NUM = re.compile(r"([+\-−]?\d[\d,]*(?:\.\d+)?)\s*(亿|万)?")


def numbers(text: str):
    """Yield (value, tolerance) for every number in the text. The tolerance is half a unit of the
    last digit shown, so "68.19 万" matches 681,934.60 but "-0.19%" does not match -0.15%."""
    for m in NUM.finditer(text):
        raw = m.group(1).replace(",", "").replace("−", "-")
        try:
            v = float(raw)
        except ValueError:
            continue
        unit = {"亿": 1e8, "万": 1e4}.get(m.group(2) or "", 1)
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        yield v * unit, 0.5 * 10 ** -decimals * unit + 1e-9


# Sections that explain method, sources, assumptions or caveats. Everything before the first
# such heading is the conclusion; only the conclusion is graded, so a hedge like "if status 2 is
# cancelled it would be 3.45%" does not count as answering 3.45%.
CAVEAT_HEADING = re.compile(r"^\s*(#+\s*|\*\*\s*)?([一二三四五六七八九十\d]+[、.]\s*)?[^\n]{0,12}"
                            r"(口径|方法|来源|注意|确认|假设|检查|说明|局限|备注)[^\n]{0,12}(\*\*)?\s*[:：]?\s*$", re.M)


def conclusion(answer: str) -> str:
    m = CAVEAT_HEADING.search(answer)
    return answer[:m.start()] if m else answer


def fact_ok(f: Fact, text: str) -> bool:
    if f.kind == "keyword":
        return any(w in text for w in f.words)
    e = f.value
    if f.kind in ("pct", "number"):          # sign may be written as words (下降 0.15%)
        return any(abs(abs(v) - abs(e)) <= tol for v, tol in numbers(text))
    return any(abs(v - e) <= tol for v, tol in numbers(text))


def fmt_display(f: Fact) -> str | None:
    """Human-readable value for the UI (None for keyword facts, whose label is the answer)."""
    if f.kind == "keyword":
        return None
    if f.kind == "amount":
        return f"{f.value / 1e4:,.2f} 万元（{f.value:,.2f} 元）" if abs(f.value) >= 1e4 else f"{f.value:,.2f} 元"
    if f.kind == "count":
        return f"{f.value:,.0f}"
    return f"{f.value:+.2f}%" if f.kind == "pct" and f.value < 0 else (f"{f.value:.2f}%" if f.kind == "pct" else f"{f.value:.1f}")


def export_questions(path: str):
    """Write the preset questions (in_ui=True) and their reference answers for the web UI."""
    fill_ground_truth()
    groups = {"covered": "常见问题（数据团队已提供参考 SQL）", "uncovered": "进阶问题（没有对应的参考 SQL，Agent 需按业务口径改写或自己写）"}
    out = {"as_of": "2026-11-30", "groups": groups, "questions": [
        {"id": q.qid, "group": q.group, "question": q.text, "notes": q.notes,
         "facts": [{"label": f.label, "value": fmt_display(f)} for f in q.facts]} for q in QUESTIONS if q.in_ui]}
    Path(path).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(f"Wrote {len(out['questions'])} of {len(QUESTIONS)} questions to {path}")


def fmt_expected(f: Fact) -> str:
    if f.kind == "keyword":
        return " / ".join(f.words)
    if f.kind == "amount":
        return f"{f.value:,.2f} 元"
    if f.kind == "count":
        return f"{f.value:,.0f}"
    return f"{f.value:.2f}" + ("%" if f.kind == "pct" else "")


# --------------------------------------------------------------------------------------
# Running the agents
# --------------------------------------------------------------------------------------
def ask(tools, ids, with_context: bool, question: str) -> dict:
    calls, sqls = [], []

    def cb(**kw):
        msg = kw.get("message")
        if msg and msg.get("role") == "assistant":
            for b in msg.get("content", []):
                tu = b.get("toolUse")
                if tu:
                    calls.append(tu["name"].replace("context___", ""))
                    if tu["name"].endswith("ExecuteSql"):
                        sqls.append(((tu.get("input") or {}).get("query") or {}).get("sql", {}).get("statement", ""))

    agent = create_agent(tools, *ids, with_context=with_context, callback_handler=cb)
    t0 = time.time()
    try:
        answer = str(agent(question))
        error = None
    except Exception as e:  # noqa: BLE001
        answer, error = "", f"{type(e).__name__}: {str(e)[:300]}"
    return {"answer": answer, "error": error, "seconds": round(time.time() - t0, 1), "tool_calls": calls, "sql": sqls}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--mode", choices=["both", "context", "baseline"], default="both")
    ap.add_argument("--only", help="comma-separated question IDs, e.g. C1,U3")
    ap.add_argument("--export-questions", metavar="JSON", help="write questions + reference answers for the web UI and exit")
    ap.add_argument("--regrade", metavar="RESULTS_JSON", help="re-score a saved results file without calling the models")
    args = ap.parse_args()
    if args.regrade:
        return regrade(args.regrade)
    if args.export_questions:
        return export_questions(args.export_questions)

    fill_ground_truth()
    questions = [q for q in QUESTIONS if not args.only or q.qid in args.only.split(",")]
    modes = ["context", "baseline"] if args.mode == "both" else [args.mode]
    ids = runtime_ids()
    if not all(ids):
        sys.exit("No agent context found. Run setup_context.py first.")

    clients = {m: build_mcp_client(with_context=(m == "context")) for m in modes}
    for c in clients.values():
        c.start()
    tools = {m: list_all_tools(c) for m, c in clients.items()}
    lock = threading.Lock()
    results = []
    print(f"Model {MODEL_ID} | {len(questions)} questions x {args.runs} run(s) x {len(modes)} mode(s)\n")
    try:
        for run in range(1, args.runs + 1):
            for q in questions:
                with ThreadPoolExecutor(len(modes)) as pool:   # both modes in parallel (ExecuteSql allows 2 concurrent)
                    futs = {m: pool.submit(ask, tools[m], ids, m == "context", q.text) for m in modes}
                    for m, fut in futs.items():
                        r = fut.result()
                        checks = grade(q, r["answer"])
                        passed = r["error"] is None and all(c["ok"] for c in checks)
                        row = {"run": run, "qid": q.qid, "group": q.group, "question": q.text, "mode": m,
                               "passed": passed, "checks": checks, **r}
                        with lock:
                            results.append(row)
                        miss = [c["fact"] for c in checks if not c["ok"]]
                        print(f"[run {run}] {q.qid} {m:<8} {'PASS' if passed else 'FAIL'}  {r['seconds']:>6}s  "
                              f"{len(r['tool_calls'])} tools" + (f"  missing: {', '.join(miss)}" if miss else "")
                              + (f"  error: {r['error']}" if r["error"] else ""), flush=True)
    finally:
        for c in clients.values():
            c.stop(None, None, None)

    write_report(results, questions, modes, args.runs)


def grade(q: Question, answer: str) -> list[dict]:
    head = conclusion(answer)
    return [{"fact": f.label, "expected": fmt_expected(f), "ok": fact_ok(f, head)} for f in q.facts]


def regrade(path: str):
    """Re-score a saved results file with the current facts and grading rules (no model calls)."""
    fill_ground_truth()
    by_id = {q.qid: q for q in QUESTIONS}
    rows = json.loads(Path(path).read_text())
    for r in rows:
        r["checks"] = grade(by_id[r["qid"]], r["answer"])
        r["passed"] = r["error"] is None and all(c["ok"] for c in r["checks"])
    modes = [m for m in ("context", "baseline") if any(r["mode"] == m for r in rows)]
    qids = {r["qid"] for r in rows}
    write_report(rows, [q for q in QUESTIONS if q.qid in qids], modes, max(r["run"] for r in rows))


def write_report(results, questions, modes, runs):
    out = DATA_DIR / "eval"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out / f"{stamp}.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))

    def rate(rows):
        return f"{sum(r['passed'] for r in rows)}/{len(rows)}" if rows else "-"

    lines = [f"# 评测结果 {stamp}", "", f"模型 `{MODEL_ID}`，每题 {runs} 次。数值类标准答案由本地 DuckDB 独立计算，事件、制度和门店名单按预设要点核对。", "",
             "## 汇总", "", "| 分组 | " + " | ".join(modes) + " |", "| --- | " + " | ".join("---" for _ in modes) + " |"]
    for g, name in (("covered", "常见问题（有参考 SQL）"), ("uncovered", "进阶问题（无对应参考 SQL）"), (None, "合计")):
        cells = [rate([r for r in results if r["mode"] == m and (g is None or r["group"] == g)]) for m in modes]
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    for m in modes:
        rows = [r for r in results if r["mode"] == m]
        if rows:
            lines.append(f"\n{m}：平均 {sum(r['seconds'] for r in rows) / len(rows):.1f} 秒，"
                         f"平均 {sum(len(r['tool_calls']) for r in rows) / len(rows):.1f} 次工具调用。")
    lines += ["", "## 逐题", "", "| 题号 | 问题 | 标准答案 | " + " | ".join(modes) + " |",
              "| --- | --- | --- | " + " | ".join("---" for _ in modes) + " |"]
    for q in questions:
        exp = "；".join(f"{f.label} {fmt_expected(f)}" for f in q.facts)
        cells = []
        for m in modes:
            rows = [r for r in results if r["qid"] == q.qid and r["mode"] == m]
            miss = sorted({c["fact"] for r in rows for c in r["checks"] if not c["ok"]})
            cells.append(rate(rows) + (f"（缺：{'、'.join(miss)}）" if miss else ""))
        lines.append(f"| {q.qid} | {q.text} | {exp} | " + " | ".join(cells) + " |")
    md = "\n".join(lines) + "\n"
    (out / f"{stamp}.md").write_text(md)
    print("\n" + md)
    print(f"Saved {out / stamp}.json / .md")


if __name__ == "__main__":
    main()
