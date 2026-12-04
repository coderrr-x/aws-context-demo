"""Table definitions for the YunQi Coffee data warehouse.

One source of truth for three consumers:
  * generate.py writes Parquet files with these columns and types.
  * setup_context.py registers the Glue tables, using `comment` as the column description.
  * build_data_dictionary() renders the richer data dictionary that is imported into AWS Context.

Glue comments are kept short, the way most real catalogs look. The business rules that an
agent needs (units, status codes, exclusions) live in `notes`, which only goes into the data
dictionary. That gap is what AWS Context closes.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Col:
    name: str
    glue_type: str
    comment: str
    notes: str = ""
    values: dict[str, str] = field(default_factory=dict)  # code -> meaning

    @property
    def arrow_type(self):
        import pyarrow as pa  # imported lazily: the AgentCore Runtime bundle doesn't ship pyarrow

        return {
            "string": pa.string(),
            "bigint": pa.int64(),
            "int": pa.int32(),
            "double": pa.float64(),
            "boolean": pa.bool_(),
            "date": pa.date32(),
            "timestamp": pa.timestamp("ms"),
        }[self.glue_type]


@dataclass
class Table:
    name: str
    description: str
    grain: str
    columns: list[Col]
    joins: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)

    @property
    def arrow_schema(self):
        import pyarrow as pa

        return pa.schema([pa.field(c.name, c.arrow_type) for c in self.columns])


AMOUNT_NOTE = "单位为「分」(CNY cents)，展示为元时除以 100。"

TABLES: list[Table] = [
    Table(
        name="dim_region",
        description="云栖咖啡经营大区。YunQi Coffee operating regions.",
        grain="每个大区一行",
        columns=[
            Col("region_code", "string", "大区编码", values={"EAST": "华东", "SOUTH": "华南", "NORTH": "华北", "WEST": "西南"}),
            Col("region_name", "string", "大区中文名"),
            Col("regional_director", "string", "大区总监"),
            Col("hq_city", "string", "大区总部城市"),
        ],
    ),
    Table(
        name="dim_store",
        description="门店维表，含直营与加盟门店。Store master data.",
        grain="每家门店一行",
        columns=[
            Col("store_id", "string", "门店编号", notes="S999 是 IT 测试门店，不是真实门店，所有经营分析必须排除。"),
            Col("store_name", "string", "门店名称"),
            Col("city", "string", "城市"),
            Col("region_code", "string", "大区编码", notes="关联 dim_region.region_code。"),
            Col("store_type", "string", "经营类型", values={"DIRECT": "直营", "FRANCHISE": "加盟"},
                notes="销售指标（GMV、净销售额、同店增长）包含直营和加盟门店；财务口径的「公司营收」= 直营净销售额 + 加盟净销售额 × 8%。"),
            Col("store_format", "string", "门店形态", values={"FLAGSHIP": "旗舰店", "STANDARD": "标准店", "KIOSK": "快取店", "DRIVE_THRU": "得来速"}),
            Col("open_date", "date", "开业日期"),
            Col("close_date", "date", "闭店日期", notes="为空表示仍在营业。"),
            Col("seats", "int", "座位数", notes="快取店为 0。"),
            Col("store_manager", "string", "店长"),
            Col("is_test_store", "boolean", "是否测试门店", notes="true 仅出现在 S999。"),
        ],
        joins=["dim_store.region_code = dim_region.region_code"],
        rules=["可比门店（comparable store）：open_date 早于统计期起始日 12 个月以上，且统计期内未闭店（close_date 为空或晚于统计期结束日）。"],
    ),
    Table(
        name="dim_product",
        description="商品维表（饮品、烘焙、零售周边）。Product (SKU) master.",
        grain="每个 SKU 一行",
        columns=[
            Col("sku", "string", "商品编码"),
            Col("product_name", "string", "商品中文名"),
            Col("product_name_en", "string", "商品英文名"),
            Col("category", "string", "品类",
                values={"COFFEE": "咖啡", "TEA": "茶饮", "SEASONAL": "季节限定饮品", "BAKERY": "烘焙轻食", "MERCH": "零售周边"},
                notes="「饮品」= COFFEE + TEA + SEASONAL，计算「杯量」时只统计饮品。"),
            Col("sub_category", "string", "子品类"),
            Col("list_price", "bigint", "标准售价", notes=AMOUNT_NOTE + " 中杯价格，大杯 +300 分，超大杯 +600 分。"),
            Col("unit_cost", "bigint", "标准成本", notes=AMOUNT_NOTE + " 用于计算商品毛利。"),
            Col("launch_date", "date", "上市日期"),
            Col("is_seasonal", "boolean", "是否季节限定"),
            Col("is_active", "boolean", "是否在售"),
        ],
    ),
    Table(
        name="dim_member",
        description="会员维表。Loyalty members.",
        grain="每个会员一行",
        columns=[
            Col("member_id", "string", "会员编号"),
            Col("register_date", "date", "注册日期"),
            Col("register_channel", "string", "注册渠道", values={"APP": "云栖 App", "MP": "微信小程序", "POS": "门店收银台"}),
            Col("city", "string", "常驻城市"),
            Col("gender", "string", "性别", values={"F": "女", "M": "男", "U": "未知"}),
            Col("birth_year", "int", "出生年份"),
            Col("tier", "string", "会员等级（当前）", values={"GREEN": "绿卡（入门）", "GOLD": "金卡", "BLACK": "黑金卡"},
                notes="等级规则见《会员体系规则》。"),
            Col("is_employee", "boolean", "是否员工账号",
                notes="员工账号享受员工价（5 折），统计会员指标（活跃会员、复购率、会员消费占比）时必须排除。"),
            Col("marketing_opt_in", "boolean", "是否同意营销触达"),
        ],
    ),
    Table(
        name="dim_campaign",
        description="营销活动维表。Marketing campaigns.",
        grain="每个活动一行",
        columns=[
            Col("campaign_id", "string", "活动编号"),
            Col("campaign_name", "string", "活动名称"),
            Col("campaign_type", "string", "活动类型",
                values={"SEASONAL": "季节新品", "MEMBER_DAY": "会员日", "BOGO": "买一送一", "DISCOUNT": "折扣", "DELIVERY": "外卖满减"}),
            Col("start_date", "date", "开始日期"),
            Col("end_date", "date", "结束日期（含当日）"),
            Col("discount_rate", "double", "折扣率", notes="0.8 表示 8 折；买一送一为 0.5。"),
            Col("target_category", "string", "目标品类", notes="ALL 表示全品类。"),
            Col("budget", "bigint", "活动预算", notes=AMOUNT_NOTE),
            Col("owner_team", "string", "负责团队"),
        ],
    ),
    Table(
        name="fct_order",
        description="订单事实表（订单头）。Order header facts.",
        grain="每笔订单一行",
        columns=[
            Col("order_id", "string", "订单号"),
            Col("order_ts", "timestamp", "下单时间（北京时间）"),
            Col("order_date", "date", "下单日期（北京时间）", notes="按营业日统计，所有时间都是北京时间。"),
            Col("store_id", "string", "门店编号", notes="关联 dim_store.store_id；需排除 S999 测试门店。"),
            Col("member_id", "string", "会员编号", notes="为空表示非会员（散客）订单。"),
            Col("channel", "string", "下单渠道",
                values={"POS": "门店收银", "APP": "云栖 App", "MP": "微信小程序", "MT": "美团外卖", "ELE": "饿了么外卖"},
                notes="MT 与 ELE 合称「外卖渠道」，APP 与 MP 合称「自有线上渠道」。"),
            Col("order_status", "int", "订单状态码",
                values={"1": "已完成 COMPLETED", "2": "已取消 CANCELLED", "3": "全额退款 REFUNDED", "4": "部分退款 PARTIALLY_REFUNDED"},
                notes="「有效订单」= 状态 1、3、4（已支付）。状态 2 未支付，不计入任何销售额。"),
            Col("gross_amount", "bigint", "商品原价合计", notes=AMOUNT_NOTE + " = 订单行 unit_price × quantity 之和。"),
            Col("discount_amount", "bigint", "活动/员工折扣金额", notes=AMOUNT_NOTE),
            Col("coupon_amount", "bigint", "优惠券抵扣金额", notes=AMOUNT_NOTE),
            Col("delivery_fee", "bigint", "配送费", notes=AMOUNT_NOTE + " 配送费归外卖平台，不计入净销售额。"),
            Col("paid_amount", "bigint", "实付金额",
                notes=AMOUNT_NOTE + " = gross_amount - discount_amount - coupon_amount + delivery_fee。"),
            Col("campaign_id", "string", "参与的营销活动", notes="关联 dim_campaign.campaign_id，可为空。"),
            Col("payment_method", "string", "支付方式", values={"WECHAT": "微信支付", "ALIPAY": "支付宝", "CARD": "银行卡", "STORED_VALUE": "会员储值", "PLATFORM": "外卖平台代收"}),
        ],
        joins=[
            "fct_order.store_id = dim_store.store_id",
            "fct_order.member_id = dim_member.member_id",
            "fct_order.campaign_id = dim_campaign.campaign_id",
            "fct_order_item.order_id = fct_order.order_id",
            "fct_refund.order_id = fct_order.order_id",
        ],
        rules=[
            "净销售额 = Σ(paid_amount - delivery_fee)（有效订单） - Σ(fct_refund.refund_amount)。",
            "2026-03-15 华南大区 POS 故障，当天华南 POS 渠道订单缺失，同比/环比时需注明。",
        ],
    ),
    Table(
        name="fct_order_item",
        description="订单明细事实表。Order line items.",
        grain="每笔订单的每个商品行一行",
        columns=[
            Col("order_id", "string", "订单号"),
            Col("line_no", "int", "行号，从 1 开始"),
            Col("sku", "string", "商品编码", notes="关联 dim_product.sku。"),
            Col("cup_size", "string", "杯型", values={"M": "中杯", "L": "大杯", "XL": "超大杯", "NA": "非饮品"}),
            Col("quantity", "int", "数量"),
            Col("unit_price", "bigint", "成交单价（折前）", notes=AMOUNT_NOTE),
            Col("line_discount", "bigint", "行折扣分摊", notes=AMOUNT_NOTE + " 订单头 discount_amount 按行分摊的结果。"),
            Col("is_free_item", "boolean", "是否赠品", notes="买一送一的赠品为 true，unit_price 记原价、line_discount 等于原价。"),
        ],
        joins=["fct_order_item.sku = dim_product.sku"],
        rules=["杯量 = 饮品（COFFEE/TEA/SEASONAL）的 quantity 之和，含赠品，只统计有效订单。"],
    ),
    Table(
        name="fct_refund",
        description="退款事实表。Refunds.",
        grain="每笔退款一行",
        columns=[
            Col("refund_id", "string", "退款单号"),
            Col("order_id", "string", "原订单号"),
            Col("refund_ts", "timestamp", "退款时间"),
            Col("refund_date", "date", "退款日期", notes="净销售额按「订单日期」冲减退款，不按退款日期。"),
            Col("refund_amount", "bigint", "退款金额", notes=AMOUNT_NOTE + " 不含配送费。"),
            Col("reason_code", "string", "退款原因",
                values={"QUALITY": "品质问题", "WRONG_ITEM": "做错/漏做", "LATE_DELIVERY": "配送超时", "CUSTOMER_CHANGE": "顾客改单", "SYSTEM": "系统重复扣款"}),
            Col("approved_by", "string", "审批层级", values={"STORE": "店长", "AREA": "区域经理", "AUTO": "系统自动"},
                notes="单笔退款超过 20000 分（200 元）须区域经理审批。"),
        ],
    ),
    Table(
        name="fct_bakery_inventory_daily",
        description="烘焙品门店日库存与报损。Daily bakery inventory and waste per store.",
        grain="每天 × 每家门店 × 每个烘焙 SKU 一行",
        columns=[
            Col("biz_date", "date", "营业日"),
            Col("store_id", "string", "门店编号"),
            Col("sku", "string", "烘焙商品编码"),
            Col("received_qty", "int", "当日到货数量"),
            Col("sold_qty", "int", "当日售出数量"),
            Col("waste_qty", "int", "当日报损数量", notes="21:00 后未售出的短保烘焙品按 SOP 报损。"),
            Col("closing_qty", "int", "日终结存"),
        ],
        rules=["报损率 = Σwaste_qty / Σreceived_qty，目标 ≤ 8%，超过 12% 为红灯门店。"],
    ),
    Table(
        name="fct_store_monthly_target",
        description="门店月度净销售额目标。Monthly net-sales targets per store.",
        grain="每家门店每月一行",
        columns=[
            Col("store_id", "string", "门店编号"),
            Col("target_month", "string", "目标月份，格式 YYYY-MM"),
            Col("net_sales_target", "bigint", "净销售额目标", notes=AMOUNT_NOTE),
        ],
        rules=["目标达成率 = 当月净销售额 / net_sales_target。"],
    ),
    Table(
        name="fct_nps_survey",
        description="会员满意度（NPS）问卷。Post-order NPS surveys.",
        grain="每份问卷一行",
        columns=[
            Col("survey_id", "string", "问卷编号"),
            Col("order_id", "string", "关联订单号"),
            Col("member_id", "string", "会员编号"),
            Col("store_id", "string", "门店编号"),
            Col("survey_date", "date", "填写日期"),
            Col("score", "int", "推荐意愿 0-10 分"),
            Col("comment", "string", "顾客留言"),
        ],
        rules=["NPS = 推荐者占比（9-10 分）- 贬损者占比（0-6 分），以百分点表示。"],
    ),
]

TABLE_BY_NAME = {t.name: t for t in TABLES}


def build_data_dictionary(glue_db: str) -> dict:
    """Render the data dictionary (imported into AWS Context as YAML)."""
    out = {
        "data_dictionary": {
            "name": "云栖咖啡数据仓库数据字典",
            "owner": "数据平台组 (data-platform@yunqi.example)",
            "database": glue_db,
            "global_rules": [
                "所有金额字段（*_amount、*_price、*_cost、*_fee、*_target、budget）单位都是「分」，展示时除以 100 换算成元。",
                "所有经营分析必须排除测试门店 S999（dim_store.is_test_store = true）。",
                "订单状态 2（已取消）不计入任何销售指标。",
                "会员相关指标必须排除员工账号（dim_member.is_employee = true）。",
                "财年从每年 4 月 1 日开始：FY2026 = 2026-04-01 至 2027-03-31。",
                "所有日期时间均为北京时间。",
            ],
            "tables": [],
        }
    }
    for t in TABLES:
        cols = []
        for c in t.columns:
            entry = {"name": c.name, "type": c.glue_type, "description": c.comment}
            if c.notes:
                entry["business_notes"] = c.notes
            if c.values:
                entry["allowed_values"] = c.values
            cols.append(entry)
        tdef = {"name": t.name, "description": t.description, "grain": t.grain, "columns": cols}
        if t.joins:
            tdef["join_keys"] = t.joins
        if t.rules:
            tdef["business_rules"] = t.rules
        out["data_dictionary"]["tables"].append(tdef)
    return out
