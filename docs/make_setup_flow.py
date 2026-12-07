"""Generate docs/setup-flow.drawio: the steps that build the demo environment, grouped by phase.

Each card shows the service it uses, what the step creates and why it is needed.
Usage:  python docs/make_setup_flow.py && \
        /Applications/draw.io.app/Contents/MacOS/draw.io -x -f png -s 3 -o "$PWD/docs/setup-flow.png" docs/setup-flow.drawio
"""
from __future__ import annotations

import base64
import math
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).with_name("setup-flow.drawio")
CONTEXT_ICON = ROOT / "blog" / "figures" / "aws-context-icon.svg"

FONT = "fontFamily=Helvetica;"
GREY, TEXT, MUTED = "#545B64", "#232F3E", "#545B64"
COLORS = {"local": "#232F3D", "s3": "#7AA116", "glue": "#8C4FFF", "iam": "#DD344C", "kb": "#01A88D", "ctx": "#825CF6"}

cells: list[str] = []
_n = 0


def nid() -> str:
    global _n
    _n += 1
    return f"c{_n}"


def vertex(value: str, x, y, w, h, style: str) -> str:
    i = nid()
    cells.append(f'<mxCell id="{i}" value="{escape(value, {chr(34): "&quot;"})}" style="{style}" vertex="1" parent="1">'
                 f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>')
    return i


def edge(src: str, dst: str, exit_, entry) -> None:
    style = (f"edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;endFill=1;strokeWidth=2;strokeColor={GREY};"
             f"exitX={exit_[0]};exitY={exit_[1]};exitDx=0;exitDy=0;entryX={entry[0]};entryY={entry[1]};entryDx=0;entryDy=0;")
    cells.append(f'<mxCell id="{nid()}" style="{style}" edge="1" parent="1" source="{src}" target="{dst}">'
                 f'<mxGeometry relative="1" as="geometry"/></mxCell>')


def icon(kind: str, x, y, size=44) -> None:
    if kind == "ctx":
        data = base64.b64encode(CONTEXT_ICON.read_bytes()).decode()
        style = f"shape=image;aspect=fixed;imageAspect=0;image=data:image/svg+xml,{data};"
    elif kind == "local":
        style = f"shape=mxgraph.aws4.client;fillColor={COLORS[kind]};strokeColor=none;aspect=fixed;"
    else:
        res = {"s3": "s3", "glue": "glue", "iam": "identity_and_access_management", "kb": "bedrock_agentcore"}[kind]
        style = (f"shape=mxgraph.aws4.resourceIcon;resIcon=mxgraph.aws4.{res};fillColor={COLORS[kind]};"
                 "strokeColor=#ffffff;aspect=fixed;")
    vertex("", x, y, size, size, style + "sketch=0;outlineConnect=0;html=1;")


# ---------------------------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------------------------
# "|" marks a deliberate line break, so lines don't split in the middle of a term.
PHASES = [
    ("第一阶段：准备数据", None, [
        ("local", "① 生成本地文件", "表数据、业务文档|数据字典、已验证查询、检索指令",
         "后续所有步骤的输入文件"),
        ("s3", "② 上传表数据", "S3 桶|warehouse/ 下每张表一个 Parquet 文件",
         "存放表数据，查询时实时读取"),
        ("glue", "③ 创建 Glue 数据库和表", "数据库 yunqi_coffee_dw 和表定义",
         "只记录列、注释和 S3 路径，不含数据|列注释是第一层业务知识"),
    ]),
    ("第二阶段：权限和知识库", None, [
        ("iam", "④ 创建 IAM 角色", "GlueIngestion、GlueDataAccess|KbExecution",
         "Glue 推送元数据|AWS Context 读取表数据|知识库的服务角色"),
        ("kb", "⑤ 创建托管知识库", "知识库 yunqi-ctx-demo-docs|Custom 数据源 business-docs",
         "存放业务文档|并把内容推送给 AWS Context"),
        ("iam", "⑥ 创建知识库连接的角色", "KbIngestion、KbDataAccess|限定到这个知识库",
         "Bedrock 推送文档|AWS Context 读取文档"),
    ]),
    ("第三阶段：接入 AWS Context", "ctx", [
        ("ctx", "⑦ 创建 Connection", "Glue Data Catalog 连接、知识库连接",
         "把数据源接入 AWS Context|绑定摄取角色和数据访问角色"),
        ("ctx", "⑧ 创建 Agent Context", "yunqi-coffee-context|Glue 连接：Data 本体|知识库连接：Enterprise、|Business Process 本体",
         "Agent 查询的对象|创建后开始构建图谱"),
    ]),
    ("第四阶段：写入业务知识", None, [
        ("kb", "⑨ 导入业务文档", "知识库中的业务文档",
         "AWS Context 按本体抽取文档中的实体|必须在 ⑧ 之后"),
        ("glue", "⑩ 让 Glue 表进入图谱", "每张表增加一个表属性并保存",
         "触发 Glue 重新推送元数据|在 Entities 中确认表已出现"),
        ("ctx", "⑪ 导入数据字典和已验证查询", "数据字典任务、已验证查询任务",
         "补充单位、码值和业务规则|提供口径的标准 SQL 写法"),
        ("ctx", "⑫ 写入检索指令", "检索指令",
         "每次回答都遵守的规则|例如金额换算、财年起点"),
        ("ctx", "✓ 验证", None, "在 Chat with context 中提问|核对标准答案"),
    ]),
]

# ---------------------------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------------------------
X0, TITLE_H = 40, 90
COL_W, COL_GAP = 430, 56
CARD_W, CARD_GAP, PAD = 384, 34, 24
HEAD_H = 64
TEXT_W = CARD_W - 76 - 14          # text area right of the icon
CHARS_PER_LINE = TEXT_W / 14.6      # 14px CJK glyphs, a little slack


def lines(text: str) -> int:
    total = 0
    for part in text.split("|"):
        width = sum(0.56 if ord(ch) < 128 else 1.0 for ch in part)
        total += max(1, math.ceil(width / CHARS_PER_LINE))
    return total


def html(text: str) -> str:
    return "<br>".join(escape(part) for part in text.split("|"))


def card_height(title, create, purpose) -> int:
    n = lines(title) + (lines("创建：" + create) if create else 0) + lines("作用：" + purpose)
    return 30 + 22 * n + (6 if create else 0)


heights = [[card_height(*c[1:]) for c in cards] for _, _, cards in PHASES]
col_h = max(HEAD_H + sum(h) + CARD_GAP * (len(h) - 1) + PAD for h in heights)
page_w = X0 * 2 + COL_W * len(PHASES) + COL_GAP * (len(PHASES) - 1)

BG = vertex("", 0, 0, page_w, 10, "rounded=0;fillColor=#FFFFFF;strokeColor=none;html=1;")
vertex("云栖咖啡 Agent Context 环境创建流程", X0, 26, page_w - 2 * X0, 40,
       f"text;html=1;fontSize=24;fontStyle=1;fontColor={TEXT};align=left;verticalAlign=middle;{FONT}")

card_ids: list[list[str]] = []
for p, (title, kind, cards) in enumerate(PHASES):
    cx = X0 + p * (COL_W + COL_GAP)
    cy = TITLE_H
    if kind == "ctx":
        vertex("", cx, cy, COL_W, col_h,
               f"rounded=1;arcSize=3;fillColor=#F6F3FF;strokeColor={COLORS['ctx']};strokeWidth=2;dashed=1;dashPattern=8 5;html=1;")
        icon("ctx", cx + 20, cy + 14, 36)
        vertex(title, cx + 64, cy + 14, COL_W - 80, 36,
               f"text;html=1;fontSize=16;fontStyle=1;fontColor={TEXT};align=left;verticalAlign=middle;{FONT}")
    else:
        vertex("", cx, cy, COL_W, col_h, "rounded=1;arcSize=3;fillColor=#F4F6F7;strokeColor=#D5DBDB;strokeWidth=1;html=1;")
        vertex(title, cx + 22, cy + 14, COL_W - 44, 36,
               f"text;html=1;fontSize=16;fontStyle=1;fontColor={TEXT};align=left;verticalAlign=middle;{FONT}")
    ids = []
    y = cy + HEAD_H
    for (svc, name, create, purpose), h in zip(cards, heights[p]):
        x = cx + (COL_W - CARD_W) / 2
        body = f"<div style='line-height:1.5'><b style='font-size:15px'>{escape(name)}</b>"
        if create:
            body += f"<br><span style='color:{MUTED}'>创建：</span>{html(create)}"
        body += f"<br><span style='color:{MUTED}'>作用：</span>{html(purpose)}</div>"
        cid = vertex(body, x, y, CARD_W, h,
                     f"rounded=1;arcSize=6;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor={COLORS[svc]};strokeWidth=2;"
                     f"fontSize=14;fontColor={TEXT};align=left;verticalAlign=middle;spacingLeft=76;spacingRight=14;"
                     f"spacingTop=4;spacingBottom=4;{FONT}")
        icon(svc, x + 16, y + (h - 44) / 2)
        ids.append(cid)
        y += h + CARD_GAP
    card_ids.append(ids)

for ids in card_ids:
    for a, b in zip(ids, ids[1:]):
        edge(a, b, (0.5, 1), (0.5, 0))
for left, right in zip(card_ids, card_ids[1:]):
    edge(left[-1], right[0], (1, 0.5), (0, 0.5))

page_h = TITLE_H + col_h + 40
cells[0] = cells[0].replace('height="10"', f'height="{page_h}"')
OUT.write_text(
    f'<mxfile host="drawio"><diagram name="setup-flow" id="setup-flow">'
    f'<mxGraphModel dx="{page_w}" dy="{page_h}" grid="0" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" '
    f'fold="1" page="1" pageScale="1" pageWidth="{page_w}" pageHeight="{page_h}" math="0" shadow="0" background="#FFFFFF">'
    f'<root><mxCell id="0"/><mxCell id="1" parent="0"/>{"".join(cells)}</root></mxGraphModel></diagram></mxfile>\n')
print(f"wrote {OUT} ({page_w}x{page_h})")
