"""Verified queries ("query examples") imported into AWS Context.

Each entry pairs a business question with SQL that the data team trusts. Table references use
the `{t:<table>}` placeholder, which render() expands to the quoted Glue table ARN that
AWS Context's SQL engine requires. setup_context.py runs every query through ExecuteSql
before importing, so a broken query never reaches the context.
"""

from __future__ import annotations

import re

REFUNDS_CTE = 'r AS (SELECT "order_id", SUM("refund_amount") AS "refund_amount" FROM {t:fct_refund} GROUP BY "order_id")'

QUERIES: list[dict] = [
    {
        "question": "2026 年 11 月各大区的净销售额是多少（元）？",
        "notes": "净销售额 = 有效订单 paid_amount - delivery_fee - 退款；排除 S999 和取消订单；金额从分换算为元。",
        "sql": f"""
WITH {REFUNDS_CTE}
SELECT s."region_code", g."region_name",
       ROUND(SUM(o."paid_amount" - o."delivery_fee" - COALESCE(r."refund_amount", 0)) / 100.0, 2) AS "net_sales_yuan"
FROM {{t:fct_order}} AS o
JOIN {{t:dim_store}} AS s ON s."store_id" = o."store_id"
JOIN {{t:dim_region}} AS g ON g."region_code" = s."region_code"
LEFT JOIN r ON r."order_id" = o."order_id"
WHERE o."order_status" IN (1, 3, 4)
  AND s."is_test_store" = false
  AND o."order_date" BETWEEN DATE '2026-11-01' AND DATE '2026-11-30'
GROUP BY s."region_code", g."region_name"
ORDER BY "net_sales_yuan" DESC""",
    },
    {
        "question": "2026 年第三季度的同店销售增长（SSSG）是多少？",
        "notes": "可比门店：open_date 早于统计期起始日 12 个月以上（2025-07-01 之前开业），且统计期内未闭店。去年同期用同一批门店。",
        "sql": f"""
WITH {REFUNDS_CTE},
comp AS (
  SELECT "store_id" FROM {{t:dim_store}}
  WHERE "is_test_store" = false
    AND "open_date" < DATE '2025-07-01'
    AND ("close_date" IS NULL OR "close_date" > DATE '2026-09-30')
),
net AS (
  SELECT o."store_id", EXTRACT(YEAR FROM o."order_date") AS "yr",
         SUM(o."paid_amount" - o."delivery_fee" - COALESCE(r."refund_amount", 0)) AS "net_fen"
  FROM {{t:fct_order}} AS o
  LEFT JOIN r ON r."order_id" = o."order_id"
  WHERE o."order_status" IN (1, 3, 4)
    AND (o."order_date" BETWEEN DATE '2026-07-01' AND DATE '2026-09-30'
         OR o."order_date" BETWEEN DATE '2025-07-01' AND DATE '2025-09-30')
  GROUP BY o."store_id", EXTRACT(YEAR FROM o."order_date")
)
SELECT COUNT(DISTINCT c."store_id") AS "comparable_stores",
       ROUND(SUM(CASE WHEN n."yr" = 2026 THEN n."net_fen" ELSE 0 END) / 100.0, 2) AS "q3_2026_net_sales_yuan",
       ROUND(SUM(CASE WHEN n."yr" = 2025 THEN n."net_fen" ELSE 0 END) / 100.0, 2) AS "q3_2025_net_sales_yuan",
       ROUND((SUM(CASE WHEN n."yr" = 2026 THEN n."net_fen" ELSE 0 END) * 1.0
              / SUM(CASE WHEN n."yr" = 2025 THEN n."net_fen" ELSE 0 END) - 1) * 100, 2) AS "sssg_pct"
FROM net AS n
JOIN comp AS c ON c."store_id" = n."store_id\"""",
    },
    {
        "question": "截至 2026-11-30，最近 30 天的活跃会员有多少？",
        "notes": "活跃会员：最近 30 天（2026-11-01 至 2026-11-30）至少 1 笔有效订单的非员工会员。",
        "sql": """
SELECT COUNT(DISTINCT o."member_id") AS "active_members_30d"
FROM {t:fct_order} AS o
JOIN {t:dim_member} AS m ON m."member_id" = o."member_id"
WHERE o."order_status" IN (1, 3, 4)
  AND m."is_employee" = false
  AND o."store_id" <> 'S999'
  AND o."order_date" BETWEEN DATE '2026-11-01' AND DATE '2026-11-30'""",
    },
    {
        "question": "2026 年 11 月的会员复购率是多少？",
        "notes": "复购率 = 当月下单 ≥ 2 次的非员工会员数 ÷ 当月下单 ≥ 1 次的非员工会员数。",
        "sql": """
WITH c AS (
  SELECT o."member_id", COUNT(*) AS "orders"
  FROM {t:fct_order} AS o
  JOIN {t:dim_member} AS m ON m."member_id" = o."member_id"
  WHERE o."order_status" IN (1, 3, 4)
    AND m."is_employee" = false
    AND o."store_id" <> 'S999'
    AND o."order_date" BETWEEN DATE '2026-11-01' AND DATE '2026-11-30'
  GROUP BY o."member_id"
)
SELECT COUNT(*) AS "buying_members",
       SUM(CASE WHEN "orders" >= 2 THEN 1 ELSE 0 END) AS "repeat_members",
       ROUND(100.0 * SUM(CASE WHEN "orders" >= 2 THEN 1 ELSE 0 END) / COUNT(*), 2) AS "repurchase_rate_pct"
FROM c""",
    },
    {
        "question": "2026 年桂花季（9/8–11/8）桂花拿铁卖了多少杯，订单渗透率是多少？",
        "notes": "杯量含赠品；渗透率 = 含桂花拿铁（X001）的有效订单数 ÷ 同期有效订单数。",
        "sql": """
WITH v AS (
  SELECT o."order_id" FROM {t:fct_order} AS o
  WHERE o."order_status" IN (1, 3, 4)
    AND o."store_id" <> 'S999'
    AND o."order_date" BETWEEN DATE '2026-09-08' AND DATE '2026-11-08'
),
x AS (
  SELECT i."order_id", SUM(i."quantity") AS "cups"
  FROM {t:fct_order_item} AS i
  JOIN v ON v."order_id" = i."order_id"
  WHERE i."sku" = 'X001'
  GROUP BY i."order_id"
)
SELECT (SELECT COUNT(*) FROM v) AS "valid_orders",
       COUNT(*) AS "orders_with_osmanthus_latte",
       SUM(x."cups") AS "osmanthus_latte_cups",
       ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM v), 2) AS "penetration_pct"
FROM x""",
    },
    {
        "question": "2026 年 11 月各门店的目标达成率是多少？哪些门店没有达标？",
        "notes": "目标达成率 = 当月净销售额 ÷ fct_store_monthly_target.net_sales_target。",
        "sql": f"""
WITH {REFUNDS_CTE},
n AS (
  SELECT o."store_id", SUM(o."paid_amount" - o."delivery_fee" - COALESCE(r."refund_amount", 0)) AS "net_fen"
  FROM {{t:fct_order}} AS o
  LEFT JOIN r ON r."order_id" = o."order_id"
  WHERE o."order_status" IN (1, 3, 4)
    AND o."order_date" BETWEEN DATE '2026-11-01' AND DATE '2026-11-30'
  GROUP BY o."store_id"
)
SELECT s."store_id", s."store_name",
       ROUND(n."net_fen" / 100.0, 2) AS "net_sales_yuan",
       ROUND(t."net_sales_target" / 100.0, 2) AS "target_yuan",
       ROUND(100.0 * n."net_fen" / t."net_sales_target", 1) AS "attainment_pct"
FROM n
JOIN {{t:fct_store_monthly_target}} AS t ON t."store_id" = n."store_id" AND t."target_month" = '2026-11'
JOIN {{t:dim_store}} AS s ON s."store_id" = n."store_id"
WHERE s."is_test_store" = false
ORDER BY "attainment_pct\"""",
    },
    {
        "question": "2026 年 9 月以来，哪些门店的烘焙报损率是红灯（超过 12%）？",
        "notes": "报损率 = Σwaste_qty ÷ Σreceived_qty，按月计算；> 12% 为红灯门店。",
        "sql": """
SELECT SUBSTRING(CAST(i."biz_date" AS VARCHAR), 1, 7) AS "month", i."store_id", s."store_name",
       SUM(i."waste_qty") AS "waste_qty", SUM(i."received_qty") AS "received_qty",
       ROUND(100.0 * SUM(i."waste_qty") / SUM(i."received_qty"), 1) AS "waste_rate_pct"
FROM {t:fct_bakery_inventory_daily} AS i
JOIN {t:dim_store} AS s ON s."store_id" = i."store_id"
WHERE i."biz_date" >= DATE '2026-09-01'
GROUP BY SUBSTRING(CAST(i."biz_date" AS VARCHAR), 1, 7), i."store_id", s."store_name"
HAVING 100.0 * SUM(i."waste_qty") / SUM(i."received_qty") > 12
ORDER BY "month", "waste_rate_pct" DESC""",
    },
    {
        "question": "2026 年每个月外卖渠道的超时退款率是多少？",
        "notes": "超时退款率 = 有 LATE_DELIVERY 退款的外卖有效订单数 ÷ 外卖（MT + ELE）有效订单数。",
        "sql": """
WITH d AS (
  SELECT o."order_id", SUBSTRING(CAST(o."order_date" AS VARCHAR), 1, 7) AS "month"
  FROM {t:fct_order} AS o
  WHERE o."channel" IN ('MT', 'ELE')
    AND o."order_status" IN (1, 3, 4)
    AND o."order_date" >= DATE '2026-01-01'
),
lr AS (SELECT DISTINCT "order_id" FROM {t:fct_refund} WHERE "reason_code" = 'LATE_DELIVERY')
SELECT d."month", COUNT(*) AS "delivery_orders", COUNT(lr."order_id") AS "late_refund_orders",
       ROUND(100.0 * COUNT(lr."order_id") / COUNT(*), 2) AS "late_refund_rate_pct"
FROM d
LEFT JOIN lr ON lr."order_id" = d."order_id"
GROUP BY d."month"
ORDER BY d."month\"""",
    },
    {
        "question": "2026 年 10–11 月各门店的 NPS 是多少？",
        "notes": "NPS = (9-10 分问卷数 - 0-6 分问卷数) ÷ 问卷总数 × 100，单位是分（百分点）。",
        "sql": """
SELECT n."store_id", s."store_name", COUNT(*) AS "surveys",
       ROUND(100.0 * (SUM(CASE WHEN n."score" >= 9 THEN 1 ELSE 0 END)
                      - SUM(CASE WHEN n."score" <= 6 THEN 1 ELSE 0 END)) / COUNT(*), 1) AS "nps"
FROM {t:fct_nps_survey} AS n
JOIN {t:dim_store} AS s ON s."store_id" = n."store_id"
WHERE n."survey_date" BETWEEN DATE '2026-10-01' AND DATE '2026-11-30'
GROUP BY n."store_id", s."store_name"
ORDER BY "nps\"""",
    },
    {
        "question": "本财年（FY2026）截至目前的公司营收是多少？",
        "notes": "FY2026 从 2026-04-01 开始；公司营收 = 直营净销售额 + 加盟净销售额 × 8%。",
        "sql": f"""
WITH {REFUNDS_CTE},
n AS (
  SELECT s."store_type", SUM(o."paid_amount" - o."delivery_fee" - COALESCE(r."refund_amount", 0)) AS "net_fen"
  FROM {{t:fct_order}} AS o
  JOIN {{t:dim_store}} AS s ON s."store_id" = o."store_id"
  LEFT JOIN r ON r."order_id" = o."order_id"
  WHERE o."order_status" IN (1, 3, 4)
    AND s."is_test_store" = false
    AND o."order_date" BETWEEN DATE '2026-04-01' AND DATE '2026-11-30'
  GROUP BY s."store_type"
)
SELECT ROUND(SUM(CASE WHEN "store_type" = 'DIRECT' THEN "net_fen" ELSE 0 END) / 100.0, 2) AS "direct_net_sales_yuan",
       ROUND(SUM(CASE WHEN "store_type" = 'FRANCHISE' THEN "net_fen" ELSE 0 END) / 100.0, 2) AS "franchise_net_sales_yuan",
       ROUND((SUM(CASE WHEN "store_type" = 'DIRECT' THEN "net_fen" ELSE 0 END)
              + 0.08 * SUM(CASE WHEN "store_type" = 'FRANCHISE' THEN "net_fen" ELSE 0 END)) / 100.0, 2) AS "company_revenue_yuan"
FROM n""",
    },
    {
        "question": "2026 年各月各渠道的净销售额及占比是多少？",
        "notes": "外卖渠道 = MT + ELE；自有线上渠道 = APP + MP；到店 = POS。",
        "sql": f"""
WITH {REFUNDS_CTE},
m AS (
  SELECT SUBSTRING(CAST(o."order_date" AS VARCHAR), 1, 7) AS "month", o."channel",
         SUM(o."paid_amount" - o."delivery_fee" - COALESCE(r."refund_amount", 0)) AS "net_fen"
  FROM {{t:fct_order}} AS o
  LEFT JOIN r ON r."order_id" = o."order_id"
  WHERE o."order_status" IN (1, 3, 4)
    AND o."store_id" <> 'S999'
    AND o."order_date" >= DATE '2026-01-01'
  GROUP BY SUBSTRING(CAST(o."order_date" AS VARCHAR), 1, 7), o."channel"
)
SELECT "month", "channel", ROUND("net_fen" / 100.0, 2) AS "net_sales_yuan",
       ROUND(100.0 * "net_fen" / SUM("net_fen") OVER (PARTITION BY "month"), 1) AS "share_pct"
FROM m
ORDER BY "month", "channel\"""",
    },
    {
        "question": "2026 年 11 月的商品毛利和毛利率是多少？",
        "notes": "商品毛利 = 净销售额 - Σ(quantity × unit_cost)；成本含赠品。",
        "sql": """
WITH v AS (
  SELECT o."order_id", o."paid_amount" - o."delivery_fee" AS "net_before_refund"
  FROM {t:fct_order} AS o
  WHERE o."order_status" IN (1, 3, 4)
    AND o."store_id" <> 'S999'
    AND o."order_date" BETWEEN DATE '2026-11-01' AND DATE '2026-11-30'
),
s AS (SELECT SUM("net_before_refund") AS "amt" FROM v),
rf AS (SELECT SUM(r."refund_amount") AS "amt" FROM {t:fct_refund} AS r JOIN v ON v."order_id" = r."order_id"),
c AS (
  SELECT SUM(i."quantity" * p."unit_cost") AS "amt"
  FROM {t:fct_order_item} AS i
  JOIN v ON v."order_id" = i."order_id"
  JOIN {t:dim_product} AS p ON p."sku" = i."sku"
)
SELECT ROUND((s."amt" - COALESCE(rf."amt", 0)) / 100.0, 2) AS "net_sales_yuan",
       ROUND(c."amt" / 100.0, 2) AS "cogs_yuan",
       ROUND((s."amt" - COALESCE(rf."amt", 0) - c."amt") / 100.0, 2) AS "gross_margin_yuan",
       ROUND(100.0 * (s."amt" - COALESCE(rf."amt", 0) - c."amt") / (s."amt" - COALESCE(rf."amt", 0)), 2) AS "gross_margin_pct"
FROM s CROSS JOIN rf CROSS JOIN c""",
    },
]

_PLACEHOLDER = re.compile(r"\{t:([a-z_]+)\}")


def table_arn(region: str, account: str, db: str, table: str) -> str:
    return f"arn:aws:glue:{region}:{account}:table/{db}/{table}"


def render(region: str, account: str, db: str) -> list[dict]:
    """Expand placeholders; return entries with sql, tables (ARNs) and question."""
    out = []
    for q in QUERIES:
        tables = sorted(set(_PLACEHOLDER.findall(q["sql"])))
        sql = _PLACEHOLDER.sub(lambda m: f'"{table_arn(region, account, db, m.group(1))}"', q["sql"]).strip()
        out.append({**q, "sql": sql, "tables": [table_arn(region, account, db, t) for t in tables]})
    return out


def to_sql_document(rendered: list[dict]) -> str:
    """One SQL file: each statement is preceded by the question it answers."""
    parts = ["-- 云栖咖啡数据团队验证过的查询（Verified queries）。金额单位为分，结果已换算为元。\n"]
    for i, q in enumerate(rendered, start=1):
        parts.append(f"-- Query {i}\n-- Question: {q['question']}\n-- Notes: {q['notes']}\n{q['sql']};\n")
    return "\n".join(parts)
