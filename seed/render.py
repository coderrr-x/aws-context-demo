"""Render the knowledge-base documents and context assets from the generated data.

Outputs:
  data/docs/*.md                       documents ingested into the Bedrock managed knowledge base
  data/context/data_dictionary.yaml    imported with StartTask(importDataDictionary)
  data/context/verified_queries.sql    imported with StartTask(importVerifiedQueries)
  data/context/retrieval_instructions.md  written to the agent context with CreateChangeSet

Usage:  uv run python -m seed.render --account 111122223333 --region us-west-2
"""

from __future__ import annotations

import argparse
import json
import shutil

import yaml

from config import CONTEXT_OUT_DIR, DATA_DIR, DOCS_OUT_DIR, GLUE_DB, REGION, SEED_DIR
from seed.schema import build_data_dictionary
from seed.verified_queries import render as render_queries
from seed.verified_queries import to_sql_document

REGION_NAMES = {"EAST": "华东", "SOUTH": "华南", "NORTH": "华北", "WEST": "西南"}
CHANNEL_NAMES = {"POS": "门店收银", "MP": "微信小程序", "APP": "云栖 App", "MT": "美团外卖", "ELE": "饿了么外卖"}

RETRIEVAL_INSTRUCTIONS = """# 云栖咖啡数据问答规则
- 用提问的语言回答；中文问题用中文回答。
- 指标口径以《经营指标口径手册 v3.2》为准，与其他资料冲突时以口径手册为准。
- 数据仓库中所有金额单位是分，回答时换算成元（两位小数）或万元。
- 计算任何销售指标都要排除测试门店 S999 和已取消订单（order_status = 2）。
- 没有特别说明时，销售额、营业额、流水都指净销售额：有效订单的 paid_amount 减 delivery_fee，再减去退款。
- 会员指标必须排除员工账号（dim_member.is_employee = true）。
- 数据截至 2026-11-30。本财年指 FY2026，从 2026-04-01 开始。
- 结果受 2026-03-15 华南 POS 故障、2026-09-23 至 24 日深圳台风、S017 闭店或新店开业影响时，要提醒用户。
- 写 SQL 时参考已验证查询的写法：表名用带双引号的 Glue 表 ARN，列名都加双引号。
- 按月分组用 SUBSTRING(CAST(日期列 AS VARCHAR), 1, 7)，不要用 TO_CHAR 格式模板。
- 说明答案使用的口径和来源。数据里找不到答案时直接说明，不要猜测。
"""


def money(v: float) -> str:
    return f"{v / 10000:,.1f} 万元"


def pct(a: float, b: float) -> str:
    return f"{(a / b - 1) * 100:+.1f}%"


def render_review(stats: dict) -> str:
    r26, r25 = stats["q3_2026_net_sales_by_region_yuan"], stats["q3_2025_net_sales_by_region_yuan"]
    t26, t25 = stats["q3_2026_total_net_sales_yuan"], stats["q3_2025_total_net_sales_yuan"]
    ch = stats["q3_2026_channel_net_sales_yuan"]
    total_ch = sum(ch.values())
    region_rows = "\n".join(
        f"| {REGION_NAMES[k]}（{k}） | {money(r26[k])} | {money(r25[k])} | {pct(r26[k], r25[k])} |" for k in r26
    )
    channel_rows = "\n".join(f"| {CHANNEL_NAMES[k]}（{k}） | {money(v)} | {v / total_ch * 100:.1f}% |" for k, v in ch.items())
    return f"""# 2026 年第三季度经营回顾（管理层会议材料）

> 编制：财务部经营分析组。统计期 2026-07-01 至 2026-09-30。口径遵循《经营指标口径手册 v3.2》：净销售额已排除测试门店 S999、取消订单、配送费和退款，含直营与加盟门店。

## 一、核心结论

1. 第三季度全公司净销售额 **{money(t26)}**，同比 {pct(t26, t25)}；有效订单 {stats['q3_2026_valid_orders']:,} 笔。
2. 可比门店（{len(stats['q3_2026_comparable_stores'])} 家）同店销售增长（SSSG）**{stats['q3_2026_sssg_pct']:+.2f}%**。
3. 华北和西南增长最快，主要来自新店（北京亦庄得来速 S025 于 7 月 1 日开业，成都高新店 S028 已过爬坡期）。
4. 华南基本持平：深圳 9 月 23–24 日受台风影响，华南可比门店同店增长略低于 0；剔除两年同期的台风日后约为 +0.8%。广州天河城店（S017）6 月 30 日闭店，不在可比门店范围内，但拉低了华南大区的总销售额。
5. 9 月 8 日上市的桂花拿铁再次成为当月销量第一的饮品。

## 二、分大区净销售额

| 大区 | 2026 Q3 | 2025 Q3 | 同比 |
| --- | --- | --- | --- |
{region_rows}

## 三、渠道结构（2026 Q3 净销售额）

| 渠道 | 净销售额 | 占比 |
| --- | --- | --- |
{channel_rows}

App 3.0（4 月 1 日上线）之后，App 渠道占比持续提升，部分订单从小程序迁移到 App。

## 四、需要关注的问题

- **深圳南山科技园店（S013）**：8 月起咖啡师大面积更替，做错/漏做（WRONG_ITEM）退款约为上半年的 5 倍，NPS 明显下滑，11 月目标达成率在全公司垫底。华南大区已安排专项培训。
- **烘焙报损**：深圳福田 CBD 店（S012）报损率持续高于 12% 的红灯线，成都太古里（S027）和重庆观音桥（S031）9 月以来也超过红灯线。供应链部将在 Q4 试点按星期动态订货。
- **外卖超时**：台风两天深圳外卖超时退款激增，已与美团、饿了么沟通极端天气下的配送时效规则。

## 五、第四季度重点

1. 12 月上市姜饼拿铁，并推出圣诞限定礼盒，预计 12 月周边销售占比回升到 9% 左右。
2. 继续推广 App 3.0 会员日，目标 Q4 自有线上渠道（APP + MP）占比超过 45%。
3. S013 恢复计划：12 月 NPS 回到 20 分以上。
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", required=True)
    ap.add_argument("--region", default=REGION)
    args = ap.parse_args()

    stats = json.loads((DATA_DIR / "stats.json").read_text())

    DOCS_OUT_DIR.mkdir(parents=True, exist_ok=True)
    for f in sorted((SEED_DIR / "docs").glob("*.md")):
        shutil.copy(f, DOCS_OUT_DIR / f.name)
    (DOCS_OUT_DIR / "09-q3-2026-business-review.md").write_text(render_review(stats))

    CONTEXT_OUT_DIR.mkdir(parents=True, exist_ok=True)
    dictionary = build_data_dictionary(GLUE_DB)
    (CONTEXT_OUT_DIR / "data_dictionary.yaml").write_text(yaml.safe_dump(dictionary, allow_unicode=True, sort_keys=False, width=200))
    queries = render_queries(args.region, args.account, GLUE_DB)
    (CONTEXT_OUT_DIR / "verified_queries.sql").write_text(to_sql_document(queries))
    (CONTEXT_OUT_DIR / "verified_queries.json").write_text(json.dumps(queries, ensure_ascii=False, indent=2))
    assert len(RETRIEVAL_INSTRUCTIONS) <= 2048, len(RETRIEVAL_INSTRUCTIONS)
    (CONTEXT_OUT_DIR / "retrieval_instructions.md").write_text(RETRIEVAL_INSTRUCTIONS)

    print(f"docs     -> {DOCS_OUT_DIR} ({len(list(DOCS_OUT_DIR.glob('*.md')))} files)")
    print(f"context  -> {CONTEXT_OUT_DIR} (dictionary, {len(queries)} verified queries, retrieval instructions "
          f"{len(RETRIEVAL_INSTRUCTIONS)} chars)")


if __name__ == "__main__":
    main()
