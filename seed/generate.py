"""Generate the YunQi Coffee (云栖咖啡) synthetic data warehouse.

Writes Parquet files to data/tables/<table>/data.parquet and a JSON file with headline
statistics (data/stats.json) that render_docs.py uses for the quarterly review document.

The data is deterministic (fixed seed) and deliberately contains the traps that business
context resolves: amounts in cents, numeric status codes, cancelled orders that still carry an
amount, a test store with huge fake orders, employee accounts, franchise vs direct stores,
store openings and closures, a POS outage and a typhoon.

Usage:  uv run python -m seed.generate [--scale 1.0]
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import random
import time
from collections import defaultdict
from datetime import date, datetime, timedelta

import pyarrow as pa
import pyarrow.parquet as pq

from config import DATA_DIR, TABLES_DIR
from seed.schema import TABLE_BY_NAME

START = date(2025, 1, 1)
END = date(2026, 11, 30)          # data is "as of" 2026-12-01
SEED = 20261201

# --------------------------------------------------------------------------------------
# Reference data
# --------------------------------------------------------------------------------------
REGIONS = [
    ("EAST", "华东", "周明远", "上海"),
    ("SOUTH", "华南", "林嘉欣", "深圳"),
    ("NORTH", "华北", "王志强", "北京"),
    ("WEST", "西南", "陈思雨", "成都"),
]

# store_id, name, city, region, type, format, open, close, seats, manager, multiplier
STORES = [
    ("S001", "云栖·静安嘉里中心旗舰店", "上海", "EAST", "DIRECT", "FLAGSHIP", "2021-06-18", None, 86, "赵一凡", 1.15),
    ("S002", "云栖·陆家嘴国金店", "上海", "EAST", "DIRECT", "STANDARD", "2021-09-01", None, 42, "钱晓楠", 1.20),
    ("S003", "云栖·徐家汇港汇店", "上海", "EAST", "DIRECT", "STANDARD", "2022-03-12", None, 38, "孙浩然", 1.00),
    ("S004", "云栖·虹桥站快取店", "上海", "EAST", "DIRECT", "KIOSK", "2022-07-01", None, 0, "李婷", 1.10),
    ("S005", "云栖·五角场店", "上海", "EAST", "FRANCHISE", "STANDARD", "2023-04-20", None, 36, "周子豪", 0.90),
    ("S006", "云栖·前滩太古里店", "上海", "EAST", "DIRECT", "STANDARD", "2025-05-01", None, 48, "吴佳琪", 1.05),
    ("S007", "云栖·杭州西湖银泰旗舰店", "杭州", "EAST", "DIRECT", "FLAGSHIP", "2022-01-08", None, 92, "郑雨桐", 1.05),
    ("S008", "云栖·杭州滨江店", "杭州", "EAST", "FRANCHISE", "STANDARD", "2023-08-15", None, 34, "冯博文", 0.85),
    ("S009", "云栖·杭州东站快取店", "杭州", "EAST", "DIRECT", "KIOSK", "2023-11-01", None, 0, "陈可欣", 1.00),
    ("S010", "云栖·南京新街口德基店", "南京", "EAST", "DIRECT", "STANDARD", "2022-05-20", None, 40, "褚俊杰", 1.00),
    ("S011", "云栖·南京河西万达店", "南京", "EAST", "FRANCHISE", "STANDARD", "2024-03-01", None, 32, "卫思琪", 0.80),
    ("S012", "云栖·深圳福田CBD店", "深圳", "SOUTH", "DIRECT", "STANDARD", "2021-11-11", None, 40, "蒋文涛", 1.10),
    ("S013", "云栖·深圳南山科技园店", "深圳", "SOUTH", "DIRECT", "STANDARD", "2022-02-14", None, 44, "沈欣怡", 1.15),
    ("S014", "云栖·深圳湾万象城旗舰店", "深圳", "SOUTH", "DIRECT", "FLAGSHIP", "2022-10-01", None, 96, "韩一鸣", 1.20),
    ("S015", "云栖·深圳宝安机场快取店", "深圳", "SOUTH", "DIRECT", "KIOSK", "2023-06-01", None, 0, "杨晓东", 1.05),
    ("S016", "云栖·深圳前海得来速", "深圳", "SOUTH", "DIRECT", "DRIVE_THRU", "2026-03-18", None, 12, "朱梦洁", 1.00),
    ("S017", "云栖·广州天河城店", "广州", "SOUTH", "DIRECT", "STANDARD", "2022-04-01", "2026-06-30", 40, "秦浩宇", 0.95),
    ("S018", "云栖·广州珠江新城店", "广州", "SOUTH", "DIRECT", "STANDARD", "2022-08-08", None, 42, "尤佳怡", 1.05),
    ("S019", "云栖·广州番禺店", "广州", "SOUTH", "FRANCHISE", "STANDARD", "2024-01-15", None, 30, "许子轩", 0.80),
    ("S020", "云栖·北京国贸旗舰店", "北京", "NORTH", "DIRECT", "FLAGSHIP", "2021-12-12", None, 88, "何雨萱", 1.20),
    ("S021", "云栖·北京三里屯店", "北京", "NORTH", "DIRECT", "STANDARD", "2022-06-06", None, 46, "吕振宇", 1.05),
    ("S022", "云栖·北京中关村店", "北京", "NORTH", "DIRECT", "STANDARD", "2022-09-09", None, 40, "施雅琳", 1.10),
    ("S023", "云栖·北京望京店", "北京", "NORTH", "FRANCHISE", "STANDARD", "2023-03-03", None, 36, "张天佑", 0.90),
    ("S024", "云栖·北京大兴机场快取店", "北京", "NORTH", "DIRECT", "KIOSK", "2023-10-01", None, 0, "孔思远", 1.00),
    ("S025", "云栖·北京亦庄得来速", "北京", "NORTH", "DIRECT", "DRIVE_THRU", "2026-07-01", None, 10, "曹乐怡", 0.95),
    ("S026", "云栖·天津滨江道店", "天津", "NORTH", "FRANCHISE", "STANDARD", "2023-05-01", None, 34, "严俊熙", 0.80),
    ("S027", "云栖·成都太古里旗舰店", "成都", "WEST", "DIRECT", "FLAGSHIP", "2022-11-11", None, 90, "华诗涵", 1.10),
    ("S028", "云栖·成都高新店", "成都", "WEST", "DIRECT", "STANDARD", "2025-08-08", None, 40, "金宇航", 1.00),
    ("S029", "云栖·成都东站快取店", "成都", "WEST", "FRANCHISE", "KIOSK", "2024-06-01", None, 0, "魏雨涵", 0.90),
    ("S030", "云栖·重庆解放碑店", "重庆", "WEST", "DIRECT", "STANDARD", "2023-01-18", None, 40, "陶子墨", 1.00),
    ("S031", "云栖·重庆观音桥店", "重庆", "WEST", "FRANCHISE", "STANDARD", "2024-09-01", None, 32, "姜欣然", 0.85),
    ("S032", "云栖·重庆江北机场快取店", "重庆", "WEST", "DIRECT", "KIOSK", "2026-09-15", None, 0, "戚浩轩", 0.95),
    ("S999", "IT测试门店（请勿统计）", "上海", "EAST", "DIRECT", "STANDARD", "2024-01-01", None, 0, "系统管理员", 0.0),
]

# Bakery over-ordering factor per store: waste rate ~= (f - 1) / f. Default 1.07 -> ~6.5% waste.
OVER_ORDER = {"S012": 1.19, "S027": 1.13, "S031": 1.14, "S020": 1.04, "S014": 1.05}

# sku, name, name_en, category, sub_category, price, cost, launch, seasonal, active, weight
PRODUCTS = [
    ("C001", "美式咖啡", "Americano", "COFFEE", "黑咖啡", 2400, 450, "2021-06-18", False, True, 14),
    ("C002", "拿铁", "Caffe Latte", "COFFEE", "奶咖", 2800, 650, "2021-06-18", False, True, 16),
    ("C003", "燕麦拿铁", "Oat Latte", "COFFEE", "奶咖", 3100, 800, "2021-06-18", False, True, 8),
    ("C004", "生椰拿铁", "Coconut Latte", "COFFEE", "奶咖", 3000, 780, "2022-04-01", False, True, 10),
    ("C005", "澳白", "Flat White", "COFFEE", "奶咖", 3000, 700, "2021-06-18", False, True, 6),
    ("C006", "卡布奇诺", "Cappuccino", "COFFEE", "奶咖", 2800, 650, "2021-06-18", False, True, 4),
    ("C007", "摩卡", "Caffe Mocha", "COFFEE", "风味咖啡", 3100, 800, "2021-06-18", False, True, 3),
    ("C008", "焦糖玛奇朵", "Caramel Macchiato", "COFFEE", "风味咖啡", 3200, 820, "2021-06-18", False, True, 5),
    ("C009", "冷萃咖啡", "Cold Brew", "COFFEE", "黑咖啡", 2900, 600, "2022-05-01", False, True, 5),
    ("C010", "手冲·耶加雪菲", "Pour-over Yirgacheffe", "COFFEE", "精品手冲", 3800, 1100, "2021-06-18", False, True, 2),
    ("C011", "意式浓缩", "Espresso", "COFFEE", "黑咖啡", 2000, 350, "2021-06-18", False, True, 2),
    ("C012", "Dirty", "Dirty", "COFFEE", "奶咖", 3200, 750, "2025-06-01", False, True, 4),
    ("T001", "茉莉花茶拿铁", "Jasmine Tea Latte", "TEA", "茶拿铁", 2700, 600, "2022-03-01", False, True, 5),
    ("T002", "抹茶拿铁", "Matcha Latte", "TEA", "茶拿铁", 2900, 750, "2021-06-18", False, True, 5),
    ("T003", "柠檬红茶", "Lemon Black Tea", "TEA", "果茶", 2300, 450, "2021-06-18", False, True, 3),
    ("T004", "白桃乌龙", "White Peach Oolong", "TEA", "果茶", 2600, 550, "2026-05-01", False, True, 4),
    ("X001", "桂花拿铁", "Osmanthus Latte", "SEASONAL", "秋季限定", 3200, 800, "2025-09-10", True, False, 0),
    ("X002", "樱花白巧拿铁", "Sakura White Mocha", "SEASONAL", "春季限定", 3300, 850, "2025-03-01", True, False, 0),
    ("X003", "椰青冰咖", "Young Coconut Iced Coffee", "SEASONAL", "夏季限定", 3100, 780, "2025-06-15", True, False, 0),
    ("X004", "姜饼拿铁", "Gingerbread Latte", "SEASONAL", "冬季限定", 3300, 820, "2025-12-10", True, False, 0),
    ("B001", "黄油可颂", "Butter Croissant", "BAKERY", "面包", 1600, 550, "2021-06-18", False, True, 30),
    ("B002", "全麦贝果", "Whole Wheat Bagel", "BAKERY", "面包", 1500, 480, "2021-06-18", False, True, 15),
    ("B003", "纽约芝士蛋糕", "NY Cheesecake", "BAKERY", "甜品", 2800, 1000, "2021-06-18", False, True, 15),
    ("B004", "提拉米苏", "Tiramisu", "BAKERY", "甜品", 3000, 1100, "2021-06-18", False, True, 10),
    ("B005", "鸡肉牛油果三明治", "Chicken Avocado Sandwich", "BAKERY", "轻食", 3200, 1300, "2022-01-01", False, True, 18),
    ("B006", "肉桂卷", "Cinnamon Roll", "BAKERY", "面包", 1800, 600, "2021-06-18", False, True, 12),
    ("M001", "云栖随行杯", "YunQi Tumbler", "MERCH", "杯具", 12800, 4500, "2021-06-18", False, True, 25),
    ("M002", "陶瓷马克杯", "Ceramic Mug", "MERCH", "杯具", 8800, 3000, "2021-06-18", False, True, 20),
    ("M003", "云南保山咖啡豆 250g", "Yunnan Baoshan Beans 250g", "MERCH", "咖啡豆", 9800, 3800, "2021-06-18", False, True, 30),
    ("M004", "挂耳咖啡 10 支装", "Drip Bags x10", "MERCH", "咖啡豆", 6900, 2200, "2021-06-18", False, True, 35),
    ("M005", "圣诞限定礼盒", "Holiday Gift Box", "MERCH", "礼盒", 26800, 11000, "2025-12-01", False, False, 0),
    ("M006", "桂花季帆布袋", "Osmanthus Tote Bag", "MERCH", "周边", 5900, 1800, "2026-09-08", False, False, 0),
]
PRODUCT_BY_SKU = {p[0]: p for p in PRODUCTS}
BEVERAGE_CATS = {"COFFEE", "TEA", "SEASONAL"}

# Seasonal availability windows (inclusive).
SEASONAL_WINDOWS = {
    "X001": [(date(2025, 9, 10), date(2025, 11, 10)), (date(2026, 9, 8), date(2026, 11, 8))],
    "X002": [(date(2025, 3, 1), date(2025, 4, 15)), (date(2026, 3, 1), date(2026, 4, 15))],
    "X003": [(date(2025, 6, 15), date(2025, 8, 31)), (date(2026, 6, 15), date(2026, 8, 31))],
    "X004": [(date(2025, 12, 10), date(2025, 12, 31))],
    "M005": [(date(2025, 12, 1), date(2025, 12, 31))],
    "M006": [(date(2026, 9, 8), date(2026, 11, 8))],
}
SEASONAL_SHARE = {"X001": 0.24, "X002": 0.16, "X003": 0.14, "X004": 0.18}

# campaign_id, name, type, start, end, rate, target_category, budget(分), team
CAMPAIGNS = [
    ("CMP-MD-2025", "2025 会员日（每周三饮品 8 折）", "MEMBER_DAY", "2025-01-01", "2025-12-31", 0.8, "BEVERAGE", 180_000_000, "会员运营部"),
    ("CMP-MD-2026", "2026 会员日（每周三饮品 8 折）", "MEMBER_DAY", "2026-01-01", "2026-12-31", 0.8, "BEVERAGE", 220_000_000, "会员运营部"),
    ("CMP-SAKURA-2025", "2025 樱花季", "SEASONAL", "2025-03-01", "2025-04-15", 0.9, "SEASONAL", 30_000_000, "品牌市场部"),
    ("CMP-SAKURA-2026", "2026 樱花季", "SEASONAL", "2026-03-01", "2026-04-15", 0.9, "SEASONAL", 35_000_000, "品牌市场部"),
    ("CMP-SUMMER-2025", "2025 夏日冰饮季", "DISCOUNT", "2025-06-15", "2025-08-31", 0.85, "COLD_DRINK", 40_000_000, "品牌市场部"),
    ("CMP-SUMMER-2026", "2026 夏日冰饮季", "DISCOUNT", "2026-06-15", "2026-08-31", 0.85, "COLD_DRINK", 45_000_000, "品牌市场部"),
    ("CMP-OSMAN-2025", "2025 桂花季", "SEASONAL", "2025-09-10", "2025-11-10", 0.9, "SEASONAL", 50_000_000, "品牌市场部"),
    ("CMP-OSMAN-2026", "2026 桂花季", "SEASONAL", "2026-09-08", "2026-11-08", 0.9, "SEASONAL", 60_000_000, "品牌市场部"),
    ("CMP-1111-2025", "2025 双 11 周边 7 折", "DISCOUNT", "2025-11-01", "2025-11-11", 0.7, "MERCH", 20_000_000, "电商部"),
    ("CMP-1111-2026", "2026 双 11 周边 7 折", "DISCOUNT", "2026-11-01", "2026-11-11", 0.7, "MERCH", 25_000_000, "电商部"),
    ("CMP-XMAS-2025", "2025 圣诞季", "SEASONAL", "2025-12-10", "2025-12-31", 0.9, "SEASONAL", 30_000_000, "品牌市场部"),
    ("CMP-DLV-2026", "2026 外卖满 60 减 10", "DELIVERY", "2026-04-01", "2026-12-31", 1.0, "ALL", 80_000_000, "外卖运营部"),
    ("CMP-OPEN-S006", "前滩太古里店开业买一送一", "BOGO", "2025-05-01", "2025-05-14", 0.5, "BEVERAGE", 3_000_000, "拓展部"),
    ("CMP-OPEN-S028", "成都高新店开业买一送一", "BOGO", "2025-08-08", "2025-08-21", 0.5, "BEVERAGE", 2_500_000, "拓展部"),
    ("CMP-OPEN-S016", "深圳前海得来速开业买一送一", "BOGO", "2026-03-18", "2026-03-31", 0.5, "BEVERAGE", 2_500_000, "拓展部"),
    ("CMP-OPEN-S025", "北京亦庄得来速开业买一送一", "BOGO", "2026-07-01", "2026-07-14", 0.5, "BEVERAGE", 2_500_000, "拓展部"),
    ("CMP-OPEN-S032", "重庆江北机场店开业买一送一", "BOGO", "2026-09-15", "2026-09-28", 0.5, "BEVERAGE", 2_000_000, "拓展部"),
]
COLD_DRINKS = {"C009", "X003", "T003"}

BASE_DAILY = {"FLAGSHIP": 46, "STANDARD": 29, "KIOSK": 33, "DRIVE_THRU": 30}
CHANNEL_MIX = {
    "KIOSK": [("POS", 60), ("MP", 30), ("APP", 10)],
    "DRIVE_THRU": [("POS", 55), ("MP", 25), ("APP", 10), ("MT", 6), ("ELE", 4)],
    "DEFAULT": [("POS", 38), ("MP", 28), ("APP", 9), ("MT", 16), ("ELE", 9)],
}
MONTH_FACTOR = {1: 0.92, 2: 0.80, 3: 0.95, 4: 1.0, 5: 1.04, 6: 1.06, 7: 1.10, 8: 1.10, 9: 1.06, 10: 1.0, 11: 1.05, 12: 1.15}
SPRING_FESTIVAL = [(date(2025, 1, 28), date(2025, 2, 4)), (date(2026, 2, 16), date(2026, 2, 23))]
GOLDEN_WEEK = [(date(2025, 10, 1), date(2025, 10, 7)), (date(2026, 10, 1), date(2026, 10, 7))]
TYPHOON = (date(2026, 9, 23), date(2026, 9, 24))          # Shenzhen
POS_OUTAGE = date(2026, 3, 15)                           # SOUTH region POS down all day
APP_RELAUNCH = date(2026, 4, 1)                          # 云栖 App 3.0

HOUR_WEIGHTS = [0, 0, 0, 0, 0, 0, 0, 3, 9, 11, 8, 6, 6, 7, 8, 7, 5, 4, 3, 3, 2, 1, 0, 0]

NPS_COMMENTS = {
    "promoter": ["咖啡很稳定，每天上班必点", "店员很热情，记得我的口味", "桂花拿铁太好喝了，期待明年", "环境安静适合办公",
                 "出杯很快，早高峰也不用等", "会员日很划算", "燕麦拿铁比别家顺滑", "可颂很新鲜，推荐"],
    "passive": ["味道还可以，价格略贵", "高峰期排队有点久", "座位有点少", "整体不错，希望多出新品", "外卖包装可以再改进"],
    "detractor": ["外卖送了一个多小时，咖啡都凉了", "做错了饮品，还要重新排队", "杯子漏了，洒了一袋", "最近出品不稳定，拿铁很淡",
                  "店员态度一般", "App 下单后门店说没收到", "价格涨了但分量变少", "台风天外卖超时严重"],
}

SURNAMES = list("王李张刘陈杨黄赵周吴徐孙马朱胡郭何林罗高郑梁谢宋唐许韩冯邓曹彭曾萧田董袁潘蒋蔡余杜叶程魏苏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤")


def d(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


def in_windows(day: date, windows) -> bool:
    return any(a <= day <= b for a, b in windows)


def daterange(a: date, b: date):
    for i in range((b - a).days + 1):
        yield a + timedelta(days=i)


def poisson(rng: random.Random, lam: float) -> int:
    """Knuth's algorithm; lam is small here (daily waste per SKU)."""
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def weighted(rng: random.Random, pairs):
    total = sum(w for _, w in pairs)
    x = rng.random() * total
    for v, w in pairs:
        x -= w
        if x <= 0:
            return v
    return pairs[-1][0]


# --------------------------------------------------------------------------------------
# Members
# --------------------------------------------------------------------------------------
def build_members(rng: random.Random, scale: float):
    city_weight = defaultdict(int)
    for s in STORES:
        if s[0] != "S999":
            city_weight[s[2]] += 1
    n = int(48_000 * scale)
    cities = list(city_weight.items())
    rows = []
    for i in range(1, n + 1):
        # Registrations accelerate over time: 2021-06 .. 2026-11
        u = rng.random() ** 0.75
        reg = date(2021, 6, 18) + timedelta(days=int(u * (END - date(2021, 6, 18)).days))
        is_emp = rng.random() < 0.02
        tier = "GREEN"
        age_days = (END - reg).days
        r = rng.random()
        if age_days > 365 and r < 0.09:
            tier = "BLACK"
        elif age_days > 120 and r < 0.38:
            tier = "GOLD"
        rows.append({
            "member_id": f"M{i:07d}",
            "register_date": reg,
            "register_channel": weighted(rng, [("APP", 25 if reg >= APP_RELAUNCH else 12), ("MP", 55), ("POS", 30)]),
            "city": weighted(rng, cities),
            "gender": weighted(rng, [("F", 58), ("M", 38), ("U", 4)]),
            "birth_year": rng.randint(1968, 2006),
            "tier": tier,
            "is_employee": is_emp,
            "marketing_opt_in": rng.random() < 0.67,
        })
    rows.sort(key=lambda r: r["register_date"])
    # Index per city: (register_dates, member_ids, is_employee) for fast "registered before day" picks.
    by_city = defaultdict(lambda: ([], [], []))
    emp_by_city = defaultdict(list)
    for r in rows:
        dates, ids, emps = by_city[r["city"]]
        dates.append(r["register_date"])
        ids.append(r["member_id"])
        emps.append(r["is_employee"])
        if r["is_employee"]:
            emp_by_city[r["city"]].append((r["register_date"], r["member_id"]))
    return rows, by_city, emp_by_city


def pick_member(rng, by_city, city, day):
    dates, ids, emps = by_city[city]
    hi = bisect.bisect_right(dates, day)
    if hi == 0:
        return None
    # Older members order more often: skew towards the start of the list.
    for _ in range(4):
        idx = int(hi * (rng.random() ** 1.6))
        if not emps[idx]:
            return ids[idx]
    return ids[idx]


# --------------------------------------------------------------------------------------
# Orders
# --------------------------------------------------------------------------------------
def store_day_factor(store, day: date) -> float:
    sid, _, city, region, _, fmt, open_s, close_s, *_rest, mult = store
    open_d, close_d = d(open_s), d(close_s)
    if day < open_d or (close_d and day > close_d):
        return 0.0
    f = mult * MONTH_FACTOR[day.month]
    wd = day.weekday()
    if fmt == "KIOSK":
        f *= 1.0
    elif fmt == "FLAGSHIP":
        f *= 1.25 if wd >= 5 else 0.95
    else:
        f *= 0.8 if wd >= 5 else 1.08
    if in_windows(day, SPRING_FESTIVAL):
        f *= 1.35 if fmt == "KIOSK" else 0.5
    if in_windows(day, GOLDEN_WEEK):
        f *= {"KIOSK": 1.4, "FLAGSHIP": 1.3}.get(fmt, 0.6)
    if day.year == 2026:
        f *= 1.06                                        # like-for-like growth
    if in_windows(day, [(date(2025, 9, 10), date(2025, 11, 10)), (date(2026, 9, 8), date(2026, 11, 8))]):
        f *= 1.07                                        # osmanthus season lift
    age = (day - open_d).days
    if age < 14:
        f *= 1.8                                         # opening BOGO
    elif age < 90:
        f *= 1.15
    elif age < 180:
        f *= 0.9
    if city == "深圳" and TYPHOON[0] <= day <= TYPHOON[1]:
        f *= 0.45
    if sid == "S017" and day >= date(2026, 5, 1):
        f *= 0.7                                         # mall renovation before closure
    return f


def available_skus(day: date):
    out = []
    for p in PRODUCTS:
        sku = p[0]
        if sku in SEASONAL_WINDOWS:
            if in_windows(day, SEASONAL_WINDOWS[sku]):
                out.append(p)
        elif d(p[7]) <= day:
            out.append(p)
    return out


def active_campaigns(day: date):
    return [c for c in CAMPAIGNS if d(c[3]) <= day <= d(c[4])]


def generate(scale: float = 1.0):
    rng = random.Random(SEED)
    t0 = time.time()
    members, by_city, emp_by_city = build_members(rng, scale)
    store_by_id = {s[0]: s for s in STORES}
    employee_set = {m["member_id"] for m in members if m["is_employee"]}

    orders = defaultdict(list)
    items = defaultdict(list)
    refunds = defaultdict(list)
    surveys = defaultdict(list)
    bakery_sold = defaultdict(int)                        # (day, store, sku) -> qty
    net_by_store_month = defaultdict(int)                 # (store, 'YYYY-MM') -> 分
    order_seq = refund_seq = survey_seq = 0

    for day in daterange(START, END):
        skus = available_skus(day)
        bev = [p for p in skus if p[3] in BEVERAGE_CATS]
        seasonal_now = [p for p in bev if p[3] == "SEASONAL"]
        regular_bev = [(p, p[10]) for p in bev if p[3] != "SEASONAL"]
        bakery = [(p, p[10]) for p in skus if p[3] == "BAKERY"]
        merch = [(p, p[10] or 30) for p in skus if p[3] == "MERCH"]
        camps = {c[2]: c for c in active_campaigns(day)}
        camp_list = active_campaigns(day)
        merch_share = 0.09 if day.month in (11, 12) else 0.035
        app_share = 2.0 if day >= APP_RELAUNCH else 1.0

        for store in STORES:
            sid, _, city, region, stype, fmt = store[:6]
            if sid == "S999":
                continue
            f = store_day_factor(store, day)
            if f <= 0:
                continue
            lam = BASE_DAILY[fmt] * f * scale
            n_orders = max(0, int(rng.gauss(lam, math.sqrt(lam))))
            mix = CHANNEL_MIX.get(fmt, CHANNEL_MIX["DEFAULT"])
            mix = [(c, w * app_share if c == "APP" else w) for c, w in mix]
            open_bogo = next((c for c in camp_list if c[2] == "BOGO" and c[0].endswith(sid)), None)
            typhoon = city == "深圳" and TYPHOON[0] <= day <= TYPHOON[1]
            if typhoon:
                mix = [(c, w * 4 if c in ("MT", "ELE") else w) for c, w in mix]

            for _ in range(n_orders):
                channel = weighted(rng, mix)
                if channel == "POS" and region == "SOUTH" and day == POS_OUTAGE:
                    continue                              # POS outage: orders never reached the warehouse
                delivery = channel in ("MT", "ELE")
                # member?
                member_id = None
                p_member = {"POS": 0.45, "APP": 1.0, "MP": 1.0, "MT": 0.28, "ELE": 0.25}[channel]
                if rng.random() < p_member:
                    if emp_by_city[city] and rng.random() < 0.06:
                        cands = [m for (rd, m) in emp_by_city[city] if rd <= day]
                        member_id = rng.choice(cands) if cands else None
                    if member_id is None:
                        member_id = pick_member(rng, by_city, city, day)
                is_emp = member_id in employee_set

                hour = weighted(rng, list(enumerate(HOUR_WEIGHTS)))
                ts = datetime(day.year, day.month, day.day, hour, rng.randint(0, 59), rng.randint(0, 59))
                order_seq += 1
                order_id = f"YQ{day:%Y%m%d}{order_seq:08d}"

                # --- lines
                n_lines = weighted(rng, [(1, 58), (2, 29), (3, 9), (4, 4)] if not delivery else [(1, 30), (2, 40), (3, 20), (4, 10)])
                lines = []
                for _l in range(n_lines):
                    r = rng.random()
                    if r < merch_share and merch:
                        p = weighted(rng, merch)
                    elif r < merch_share + 0.19:
                        p = weighted(rng, bakery)
                    else:
                        if seasonal_now and rng.random() < sum(SEASONAL_SHARE[x[0]] for x in seasonal_now):
                            p = rng.choice(seasonal_now)
                        else:
                            p = weighted(rng, regular_bev)
                    is_bev = p[3] in BEVERAGE_CATS
                    size = weighted(rng, [("M", 55), ("L", 35), ("XL", 10)]) if is_bev else "NA"
                    price = p[5] + {"M": 0, "L": 300, "XL": 600, "NA": 0}[size]
                    qty = 2 if rng.random() < 0.07 else 1
                    lines.append({"sku": p[0], "cat": p[3], "size": size, "qty": qty, "price": price, "disc": 0, "free": False})

                campaign_id = None
                # Priority: employee > opening BOGO > member day > seasonal/discount > delivery
                if is_emp:
                    for ln in lines:
                        ln["disc"] = ln["price"] * ln["qty"] // 2
                elif open_bogo:
                    bev_lines = [ln for ln in lines if ln["cat"] in BEVERAGE_CATS]
                    if bev_lines:
                        src = bev_lines[0]
                        lines.append({**src, "qty": 1, "disc": src["price"], "free": True})
                        campaign_id = open_bogo[0]
                elif member_id and day.weekday() == 2 and channel in ("APP", "MP") and "MEMBER_DAY" in camps:
                    for ln in lines:
                        if ln["cat"] in BEVERAGE_CATS:
                            ln["disc"] = ln["price"] * ln["qty"] * 20 // 100
                    campaign_id = camps["MEMBER_DAY"][0]
                else:
                    seasonal_c = next((c for c in camp_list if c[2] == "SEASONAL"), None)
                    disc_c = [c for c in camp_list if c[2] == "DISCOUNT"]
                    if member_id and seasonal_c and any(ln["cat"] == "SEASONAL" for ln in lines):
                        for ln in lines:
                            if ln["cat"] == "SEASONAL":
                                ln["disc"] = ln["price"] * ln["qty"] * 10 // 100
                        campaign_id = seasonal_c[0]
                    else:
                        for c in disc_c:
                            target = c[6]
                            hit = [ln for ln in lines if (target == "MERCH" and ln["cat"] == "MERCH") or (target == "COLD_DRINK" and ln["sku"] in COLD_DRINKS)]
                            if hit:
                                for ln in hit:
                                    ln["disc"] = ln["price"] * ln["qty"] * int(round((1 - c[5]) * 100)) // 100
                                campaign_id = c[0]
                                break

                gross = sum(ln["price"] * ln["qty"] for ln in lines)
                discount = sum(ln["disc"] for ln in lines)
                if delivery and campaign_id is None and not is_emp and "DELIVERY" in camps and gross - discount >= 6000:
                    discount += 1000
                    campaign_id = camps["DELIVERY"][0]
                    lines[0]["disc"] += 1000
                coupon = 0
                if member_id and not is_emp and rng.random() < 0.08:
                    coupon = min(rng.choice([300, 500, 800]), gross - discount)
                delivery_fee = rng.choice([500, 600, 700, 800, 900]) if delivery else 0
                paid = gross - discount - coupon + delivery_fee

                # --- status / refunds
                status = 1
                r = rng.random()
                p_cancel = 0.05 if delivery else 0.02
                p_full, p_part = (0.012, 0.018)
                if delivery:
                    p_full, p_part = (0.02, 0.025)
                if sid == "S013" and day >= date(2026, 8, 1):
                    p_full, p_part = (p_full * 2.5, p_part * 3.0)   # new crew, wrong items
                if typhoon and delivery:
                    p_full, p_part = (0.30, 0.15)
                if r < p_cancel:
                    status = 2
                elif r < p_cancel + p_full:
                    status = 3
                elif r < p_cancel + p_full + p_part:
                    status = 4

                if status in (3, 4):
                    refundable = paid - delivery_fee
                    if status == 3:
                        amt = refundable
                    else:
                        ln = rng.choice(lines)
                        amt = max(100, min(refundable - 100, ln["price"] * ln["qty"] - ln["disc"]))
                    if amt > 0:
                        if typhoon and delivery:
                            reason = "LATE_DELIVERY"
                        elif sid == "S013" and day >= date(2026, 8, 1) and rng.random() < 0.6:
                            reason = "WRONG_ITEM"
                        elif delivery:
                            reason = weighted(rng, [("LATE_DELIVERY", 45), ("QUALITY", 20), ("WRONG_ITEM", 20), ("CUSTOMER_CHANGE", 15)])
                        else:
                            reason = weighted(rng, [("QUALITY", 35), ("WRONG_ITEM", 35), ("CUSTOMER_CHANGE", 25), ("SYSTEM", 5)])
                        rts = ts + timedelta(minutes=rng.randint(20, 60 * 30))
                        refund_seq += 1
                        refunds["refund_id"].append(f"RF{refund_seq:09d}")
                        refunds["order_id"].append(order_id)
                        refunds["refund_ts"].append(rts)
                        refunds["refund_date"].append(rts.date())
                        refunds["refund_amount"].append(amt)
                        refunds["reason_code"].append(reason)
                        refunds["approved_by"].append("AREA" if amt > 20000 else ("AUTO" if reason in ("LATE_DELIVERY", "SYSTEM") else "STORE"))
                        net_by_store_month[(sid, f"{day:%Y-%m}")] -= amt
                    else:
                        status = 1

                if status != 2:
                    net_by_store_month[(sid, f"{day:%Y-%m}")] += paid - delivery_fee
                    for ln in lines:
                        if ln["cat"] == "BAKERY":
                            bakery_sold[(day, sid, ln["sku"])] += ln["qty"]

                payment = "PLATFORM" if delivery else (
                    "WECHAT" if channel == "MP" else weighted(rng, [("WECHAT", 55), ("ALIPAY", 30), ("CARD", 5), ("STORED_VALUE", 10 if member_id else 0)]))

                orders["order_id"].append(order_id)
                orders["order_ts"].append(ts)
                orders["order_date"].append(day)
                orders["store_id"].append(sid)
                orders["member_id"].append(member_id)
                orders["channel"].append(channel)
                orders["order_status"].append(status)
                orders["gross_amount"].append(gross)
                orders["discount_amount"].append(discount)
                orders["coupon_amount"].append(coupon)
                orders["delivery_fee"].append(delivery_fee)
                orders["paid_amount"].append(paid)
                orders["campaign_id"].append(campaign_id)
                orders["payment_method"].append(payment)

                for i, ln in enumerate(lines, start=1):
                    items["order_id"].append(order_id)
                    items["line_no"].append(i)
                    items["sku"].append(ln["sku"])
                    items["cup_size"].append(ln["size"])
                    items["quantity"].append(ln["qty"])
                    items["unit_price"].append(ln["price"])
                    items["line_discount"].append(ln["disc"])
                    items["is_free_item"].append(ln["free"])

                # --- NPS survey
                if member_id and status != 2 and rng.random() < 0.035:
                    base = 8.3
                    if status in (3, 4):
                        base = 4.0
                    if sid == "S013" and day >= date(2026, 8, 1):
                        base -= 1.2
                    if delivery:
                        base -= 0.6
                    score = int(max(0, min(10, round(rng.gauss(base, 1.6)))))
                    bucket = "promoter" if score >= 9 else ("passive" if score >= 7 else "detractor")
                    comment = rng.choice(NPS_COMMENTS[bucket]) if rng.random() < 0.6 else None
                    if bucket == "detractor" and typhoon and delivery:
                        comment = "台风天外卖超时严重"
                    survey_seq += 1
                    surveys["survey_id"].append(f"NPS{survey_seq:08d}")
                    surveys["order_id"].append(order_id)
                    surveys["member_id"].append(member_id)
                    surveys["store_id"].append(sid)
                    surveys["survey_date"].append(day + timedelta(days=rng.randint(0, 2)))
                    surveys["score"].append(score)
                    surveys["comment"].append(comment)

    # --- test store S999: small test orders plus a handful of absurd ones
    test_seq = 0
    for day in daterange(START, END):
        for _ in range(rng.randint(2, 7)):
            test_seq += 1
            big = rng.random() < 0.004
            gross = 9_999_900 if big else rng.choice([1, 100, 2800, 3000])
            oid = f"YQTEST{day:%Y%m%d}{test_seq:06d}"
            orders["order_id"].append(oid)
            orders["order_ts"].append(datetime(day.year, day.month, day.day, rng.randint(9, 18), rng.randint(0, 59)))
            orders["order_date"].append(day)
            orders["store_id"].append("S999")
            orders["member_id"].append(None)
            orders["channel"].append("POS")
            orders["order_status"].append(1)
            orders["gross_amount"].append(gross)
            orders["discount_amount"].append(0)
            orders["coupon_amount"].append(0)
            orders["delivery_fee"].append(0)
            orders["paid_amount"].append(gross)
            orders["campaign_id"].append(None)
            orders["payment_method"].append("WECHAT")
            items["order_id"].append(oid)
            items["line_no"].append(1)
            items["sku"].append("C002")
            items["cup_size"].append("M")
            items["quantity"].append(1)
            items["unit_price"].append(gross)
            items["line_discount"].append(0)
            items["is_free_item"].append(False)

    # --- bakery inventory
    inv = defaultdict(list)
    bakery_skus = [p[0] for p in PRODUCTS if p[3] == "BAKERY"]
    for day in daterange(START, END):
        for store in STORES:
            sid = store[0]
            if sid == "S999" or store_day_factor(store, day) <= 0:
                continue
            over = OVER_ORDER.get(sid, 1.07)
            for sku in bakery_skus:
                sold = bakery_sold.get((day, sid, sku), 0)
                waste = poisson(rng, sold * (over - 1) + 0.05)
                received = sold + waste
                inv["biz_date"].append(day)
                inv["store_id"].append(sid)
                inv["sku"].append(sku)
                inv["received_qty"].append(received)
                inv["sold_qty"].append(sold)
                inv["waste_qty"].append(waste)
                inv["closing_qty"].append(0)

    # --- monthly targets (including Dec 2026, the current month)
    tgt = defaultdict(list)
    months = sorted({m for (_, m) in net_by_store_month})
    for store in STORES:
        sid = store[0]
        if sid == "S999":
            continue
        for m in months + ["2026-12"]:
            actual = net_by_store_month.get((sid, m if m != "2026-12" else "2026-11"), 0)
            if actual <= 0:
                continue
            factor = 1.12 if m == "2026-12" else rng.uniform(0.93, 1.10)
            if sid == "S013" and m >= "2026-08":
                factor = rng.uniform(1.12, 1.2)           # target set before the crew issues
            tgt["store_id"].append(sid)
            tgt["target_month"].append(m)
            tgt["net_sales_target"].append(int(round(actual * factor / 100_000)) * 100_000)

    dims = {
        "dim_region": {k: [r[i] for r in REGIONS] for i, k in enumerate(["region_code", "region_name", "regional_director", "hq_city"])},
        "dim_store": {
            "store_id": [s[0] for s in STORES], "store_name": [s[1] for s in STORES], "city": [s[2] for s in STORES],
            "region_code": [s[3] for s in STORES], "store_type": [s[4] for s in STORES], "store_format": [s[5] for s in STORES],
            "open_date": [d(s[6]) for s in STORES], "close_date": [d(s[7]) for s in STORES], "seats": [s[8] for s in STORES],
            "store_manager": [s[9] for s in STORES], "is_test_store": [s[0] == "S999" for s in STORES],
        },
        "dim_product": {
            "sku": [p[0] for p in PRODUCTS], "product_name": [p[1] for p in PRODUCTS], "product_name_en": [p[2] for p in PRODUCTS],
            "category": [p[3] for p in PRODUCTS], "sub_category": [p[4] for p in PRODUCTS], "list_price": [p[5] for p in PRODUCTS],
            "unit_cost": [p[6] for p in PRODUCTS], "launch_date": [d(p[7]) for p in PRODUCTS], "is_seasonal": [p[8] for p in PRODUCTS],
            "is_active": [p[9] for p in PRODUCTS],
        },
        "dim_member": {k: [m[k] for m in members] for k in members[0]},
        "dim_campaign": {
            "campaign_id": [c[0] for c in CAMPAIGNS], "campaign_name": [c[1] for c in CAMPAIGNS], "campaign_type": [c[2] for c in CAMPAIGNS],
            "start_date": [d(c[3]) for c in CAMPAIGNS], "end_date": [d(c[4]) for c in CAMPAIGNS], "discount_rate": [c[5] for c in CAMPAIGNS],
            "target_category": [c[6] for c in CAMPAIGNS], "budget": [c[7] for c in CAMPAIGNS], "owner_team": [c[8] for c in CAMPAIGNS],
        },
        "fct_order": orders,
        "fct_order_item": items,
        "fct_refund": refunds,
        "fct_bakery_inventory_daily": inv,
        "fct_store_monthly_target": tgt,
        "fct_nps_survey": surveys,
    }

    counts = {}
    for name, cols in dims.items():
        schema = TABLE_BY_NAME[name].arrow_schema
        table = pa.table({f.name: pa.array(cols[f.name], type=f.type) for f in schema}, schema=schema)
        out = TABLES_DIR / name
        out.mkdir(parents=True, exist_ok=True)
        pq.write_table(table, out / "data.parquet", compression="zstd")
        counts[name] = table.num_rows
        print(f"  {name:<28} {table.num_rows:>10,} rows")

    stats = compute_stats(dims, store_by_id)
    stats["row_counts"] = counts
    (DATA_DIR / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
    print(f"done in {time.time() - t0:.1f}s")
    return stats


# --------------------------------------------------------------------------------------
# Headline statistics (used to write the quarterly review document consistently)
# --------------------------------------------------------------------------------------
def compute_stats(dims, store_by_id):
    o = dims["fct_order"]
    rf = dims["fct_refund"]
    refund_by_order = defaultdict(int)
    for oid, amt in zip(rf["order_id"], rf["refund_amount"]):
        refund_by_order[oid] += amt

    def quarter_key(day: date):
        return f"{day.year}Q{(day.month - 1) // 3 + 1}"

    net_region_q = defaultdict(int)
    net_store_q = defaultdict(int)
    orders_q = defaultdict(int)
    channel_q = defaultdict(int)
    for oid, day, sid, st, paid, fee, ch in zip(o["order_id"], o["order_date"], o["store_id"], o["order_status"],
                                               o["paid_amount"], o["delivery_fee"], o["channel"]):
        if sid == "S999" or st == 2:
            continue
        q = quarter_key(day)
        net = paid - fee - refund_by_order.get(oid, 0)
        net_region_q[(store_by_id[sid][3], q)] += net
        net_store_q[(sid, q)] += net
        orders_q[q] += 1
        channel_q[(ch, q)] += net

    def comparable(sid, period_start: date, period_end: date):
        s = store_by_id[sid]
        opened = d(s[6])
        closed = d(s[7])
        months_open = (period_start.year - opened.year) * 12 + period_start.month - opened.month
        return sid != "S999" and months_open >= 13 and (closed is None or closed > period_end)

    q3_start, q3_end = date(2026, 7, 1), date(2026, 9, 30)
    comp = [sid for sid in store_by_id if comparable(sid, q3_start, q3_end)]
    comp_26 = sum(net_store_q[(s, "2026Q3")] for s in comp)
    comp_25 = sum(net_store_q[(s, "2025Q3")] for s in comp)

    yuan = lambda v: round(v / 100, 2)
    return {
        "as_of": "2026-12-01",
        "q3_2026_net_sales_by_region_yuan": {r[0]: yuan(net_region_q[(r[0], "2026Q3")]) for r in REGIONS},
        "q3_2025_net_sales_by_region_yuan": {r[0]: yuan(net_region_q[(r[0], "2025Q3")]) for r in REGIONS},
        "q3_2026_total_net_sales_yuan": yuan(sum(net_region_q[(r[0], "2026Q3")] for r in REGIONS)),
        "q3_2025_total_net_sales_yuan": yuan(sum(net_region_q[(r[0], "2025Q3")] for r in REGIONS)),
        "q3_2026_valid_orders": orders_q["2026Q3"],
        "q3_2026_comparable_stores": comp,
        "q3_2026_sssg_pct": round((comp_26 / comp_25 - 1) * 100, 2) if comp_25 else None,
        "q3_2026_channel_net_sales_yuan": {c: yuan(channel_q[(c, "2026Q3")]) for c in ["POS", "MP", "APP", "MT", "ELE"]},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=float, default=1.0, help="volume multiplier (1.0 ~ 0.65M orders)")
    args = ap.parse_args()
    print(f"Generating YunQi Coffee data {START} .. {END} (scale={args.scale})")
    generate(args.scale)


if __name__ == "__main__":
    main()
