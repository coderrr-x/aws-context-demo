"""Generate docs/architecture.drawio (draw.io, native AWS4 icons).

AWS Context has no icon in draw.io or in the official AWS Architecture Icons package
(release 2026-07-31), so it is drawn as an Analytics-style tile with a graph glyph.

Usage:  python docs/make_architecture.py && \
        /Applications/draw.io.app/Contents/MacOS/draw.io -x -f png -s 2 -o "$PWD/docs/architecture.png" docs/architecture.drawio
"""

from __future__ import annotations

import base64
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).with_name("architecture.drawio")

FONT = "fontFamily=Helvetica;"
ICON = ("sketch=0;outlineConnect=0;fontColor=#232F3E;gradientColor=none;strokeColor=none;dashed=0;"
        "verticalLabelPosition=bottom;verticalAlign=top;align=center;html=1;fontSize=14;fontStyle=0;aspect=fixed;"
        "pointerEvents=1;" + FONT)
RES_ICON = ("sketch=0;points=[[0,0,0],[0.25,0,0],[0.5,0,0],[0.75,0,0],[1,0,0],[0,1,0],[0.25,1,0],[0.5,1,0],[0.75,1,0],"
            "[1,1,0],[0,0.25,0],[0,0.5,0],[0,0.75,0],[1,0.25,0],[1,0.5,0],[1,0.75,0]];outlineConnect=0;fontColor=#232F3E;"
            "strokeColor=#ffffff;dashed=0;verticalLabelPosition=bottom;verticalAlign=top;align=center;html=1;fontSize=14;"
            "fontStyle=0;aspect=fixed;shape=mxgraph.aws4.resourceIcon;" + FONT)
ANALYTICS, AI, STORAGE, GENERAL = "#8C4FFF", "#01A88D", "#7AA116", "#232F3D"
QUERY, INGEST = "#E7157B", "#8C4FFF"

cells: list[str] = []
_n = 0


def nid() -> str:
    global _n
    _n += 1
    return f"c{_n}"


def vertex(label: str, x, y, w, h, style: str, parent="1") -> str:
    i = nid()
    value = escape(label.replace("\n", "<br>"), {chr(34): "&quot;"})
    cells.append(f'<mxCell id="{i}" value="{value}" style="{style}" vertex="1" parent="{parent}">'
                 f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>')
    return i


def edge(src, dst, label="", color=QUERY, dashed=False, points=(), exit_=None, entry=None, label_style="", label_pos=None) -> str:
    i = nid()
    style = (f"edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;endFill=1;strokeWidth=2;strokeColor={color};"
             f"fontSize=13;fontColor={color};labelBackgroundColor=#FFFFFF;{FONT}{label_style}")
    if dashed:
        style += "dashed=1;dashPattern=6 4;"
    if exit_:
        style += f"exitX={exit_[0]};exitY={exit_[1]};exitDx=0;exitDy=0;"
    if entry:
        style += f"entryX={entry[0]};entryY={entry[1]};entryDx=0;entryDy=0;"
    pts = "".join(f'<mxPoint x="{px}" y="{py}"/>' for px, py in points)
    arr = f'<Array as="points">{pts}</Array>' if pts else ""
    value = escape(label.replace("\n", "<br>"))
    geo = f'<mxGeometry x="{label_pos}" relative="1" as="geometry">' if label_pos is not None else '<mxGeometry relative="1" as="geometry">'
    cells.append(f'<mxCell id="{i}" value="{value}" style="{style}" edge="1" parent="1" source="{src}" target="{dst}">'
                 f'{geo}{arr}</mxGeometry></mxCell>')
    return i


def aws_res(label, x, y, icon, color, size=78):
    return vertex(label, x, y, size, size, f"{RES_ICON}fillColor={color};resIcon=mxgraph.aws4.{icon};")


def aws_shape(label, x, y, w, h, shape, color, extra=""):
    return vertex(label, x, y, w, h, f"{ICON}fillColor={color};shape=mxgraph.aws4.{shape};{extra}")


def group(label, x, y, w, h, gr_icon, stroke, font_color):
    style = (f"points=[[0,0],[0.25,0],[0.5,0],[0.75,0],[1,0],[1,0.25],[1,0.5],[1,0.75],[1,1],[0.75,1],[0.5,1],[0.25,1],[0,1],"
             f"[0,0.75],[0,0.5],[0,0.25]];outlineConnect=0;gradientColor=none;html=1;whiteSpace=wrap;fontSize=15;fontStyle=1;"
             f"container=0;pointerEvents=0;collapsible=0;recursiveResize=0;shape=mxgraph.aws4.group;grIcon=mxgraph.aws4.{gr_icon};"
             f"strokeColor={stroke};fillColor=none;verticalAlign=top;align=left;spacingLeft=30;fontColor={font_color};dashed=0;{FONT}")
    return vertex(label, x, y, w, h, style)


def panel(label, x, y, w, h, fill="#FFFFFF", stroke="#879196", dashed=False, font=15, bold=True, align="left", valign="top"):
    style = (f"rounded=1;arcSize=4;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};fontSize={font};"
             f"fontStyle={1 if bold else 0};verticalAlign={valign};align={align};spacingLeft=12;spacingTop=6;fontColor=#232F3E;{FONT}")
    if dashed:
        style += "dashed=1;dashPattern=8 4;"
    return vertex(label, x, y, w, h, style)


def card(label, x, y, w, h, fill="#F4EDFF", stroke=ANALYTICS, font=14):
    style = (f"rounded=1;arcSize=10;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};fontSize={font};"
             f"fontColor=#232F3E;align=center;verticalAlign=middle;spacing=4;{FONT}")
    return vertex(label, x, y, w, h, style)


def text(label, x, y, w, h, size=14, bold=False, color="#232F3E", align="left"):
    style = (f"text;html=1;whiteSpace=wrap;fontSize={size};fontStyle={1 if bold else 0};fontColor={color};align={align};"
             f"verticalAlign=middle;strokeColor=none;fillColor=none;{FONT}")
    return vertex(label, x, y, w, h, style)


def context_icon_style() -> str:
    """Analytics-style tile with a white knowledge-graph glyph (no official AWS Context icon exists)."""
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80" viewBox="0 0 80 80">
<rect width="80" height="80" fill="{ANALYTICS}"/>
<g stroke="#FFFFFF" stroke-width="2.6" fill="none" stroke-linecap="round">
<line x1="40" y1="22" x2="20" y2="44"/><line x1="40" y1="22" x2="60" y2="44"/><line x1="20" y1="44" x2="40" y2="60"/>
<line x1="60" y1="44" x2="40" y2="60"/><line x1="40" y1="22" x2="40" y2="60"/><line x1="20" y1="44" x2="60" y2="44"/>
</g>
<g fill="{ANALYTICS}" stroke="#FFFFFF" stroke-width="2.6">
<circle cx="40" cy="20" r="6"/><circle cx="18" cy="44" r="6"/><circle cx="62" cy="44" r="6"/><circle cx="40" cy="62" r="6"/>
</g>
<circle cx="40" cy="44" r="4" fill="#FFFFFF"/>
</svg>"""
    data = base64.b64encode(svg.encode()).decode()
    return (f"shape=image;verticalLabelPosition=middle;labelPosition=right;align=left;verticalAlign=middle;spacingLeft=10;"
            f"imageAspect=0;aspect=fixed;image=data:image/svg+xml,{data};fontSize=18;fontStyle=1;fontColor=#232F3E;html=1;{FONT}")


# --------------------------------------------------------------------------------------
# Layout
# --------------------------------------------------------------------------------------
text("AWS Context × Strands Agents：云栖咖啡经营分析助手架构", 30, 20, 1500, 40, size=24, bold=True)
text("Agent 的 prompt 中不写业务规则，运行时通过 AWS Context 获取口径、数据字典、已验证查询和业务文档，再实时查询数据。",
     30, 56, 1500, 26, size=14, color="#545B64")

# Client side
panel("用户与运维", 30, 100, 180, 930, fill="#FAFAFA", dashed=True)
users = aws_shape("业务分析师\n管理层\n（浏览器）", 81, 400, 78, 78, "users", GENERAL)
setup = aws_shape("setup_context.py\ndeploy.py\n（一次性部署）", 86, 891, 68, 78, "external_toolkit", GENERAL)

# AWS cloud, CloudFront (global), region
group("AWS Cloud", 230, 100, 1810, 930, "group_aws_cloud_alt", "#232F3E", "#232F3E")
cf = aws_res("Amazon CloudFront\nHTTPS", 266, 190, "cloudfront", ANALYTICS)
group("US West (Oregon) us-west-2", 380, 140, 1640, 875, "group_region", "#00A4A6", "#147EBA")

site = aws_res("Amazon S3\n静态 Web UI", 440, 190, "s3", STORAGE)
cognito = aws_res("Amazon Cognito\n登录（JWT）", 440, 400, "cognito", "#DD344C")
bedrock = aws_res("Amazon Bedrock\nClaude Sonnet（推理）", 745, 190, "bedrock", AI)

# Agent hosting (Bedrock AgentCore Runtime)
rt = panel("", 400, 560, 480, 240, fill="#F2FBF9", stroke=AI)
aws_res("", 414, 572, "bedrock_agentcore", AI, size=40)
text("Amazon Bedrock AgentCore Runtime", 462, 572, 400, 40, size=15, bold=True)
agent = aws_shape("Strands Agent\nruntime/app.py", 436, 640, 68, 78, "external_sdk", GENERAL)
card("Cognito JWT 授权 · 按会话隔离\nmcp-proxy-for-aws：SigV4 签名\n只开放 5 个只读工具：AgenticRetrieve\nSearchAgentContext · TraverseAgentContext\nExecuteSql · GetAgentContext",
     560, 624, 305, 150, fill="#FFFFFF", stroke="#879196", font=13)

# AWS Context panel
panel("", 940, 175, 720, 560, fill="#FBF8FF", stroke=ANALYTICS)
vertex("AWS Context", 960, 190, 56, 56, context_icon_style())
mcp = card("托管 MCP Server\ncontext-mcp.us-west-2\n.api.aws/mcp", 980, 300, 160, 110)
retr = card("Context 检索 Agent\nAgenticRetrieve\nSearch · Traverse", 980, 445, 160, 90)
sql = card("SQL 引擎（只读）\nExecuteSql", 980, 590, 160, 80)

group_ac = panel("Agent Context：yunqi-coffee-context", 1210, 265, 280, 455, fill="#FFFFFF", stroke=ANALYTICS, font=14)
items = [
    "上下文图谱\n表 · 列 · 指标 · 实体 · 关系",
    "本体：data · enterprise\n· business-process",
    "数据字典（YAML）\n单位 · 码值 · 关联键 · 规则",
    "已验证查询（SQL）",
    "检索指令（retrieval instructions）",
    "策展策略：变更集自动发布\n或人工审核",
]
item_ids = [card(t, 1225, 305 + k * 67, 250, 56, fill="#F4EDFF", stroke="#B48CFF", font=13) for k, t in enumerate(items)]
conn_glue = card("Connection\nGlue Data Catalog", 1510, 290, 135, 70, fill="#FFFFFF")
conn_kb = card("Connection\nBedrock 知识库", 1510, 480, 135, 70, fill="#FFFFFF")

# Data sources
glue = aws_shape("AWS Glue Data Catalog\nyunqi_coffee_dw", 1796, 286, 72, 78, "glue_data_catalog", ANALYTICS)
kb = aws_res("Amazon Bedrock 托管知识库\n业务文档", 1793, 476, "bedrock", AI)
s3 = aws_res("Amazon S3\nParquet 数据\n（数据留在原地）", 1793, 640, "s3", STORAGE)
text("数据与知识来源", 1732, 205, 200, 30, size=15, bold=True, align="center")

# Initialization pipeline
panel("初始化与部署（setup_context.py · deploy.py，可重复执行）", 400, 830, 1600, 165, fill="#FFFFFF", stroke=INGEST, dashed=True)
steps = [
    "① 生成示例数据\n上传 S3 · 注册 Glue 表",
    "② 创建知识库\nConnection · Agent Context",
    "③ 导入业务文档\n等待 Glue 元数据进图",
    "④ ExecuteSql 校验后导入\n已验证查询 + 数据字典",
    "⑤ CreateChangeSet\n写入检索指令",
    "⑥ CloudFormation 部署\nAgentCore Runtime · Cognito · CloudFront",
]
step_ids = [card(t, 420 + k * 262, 890, 236, 80, fill="#F4EDFF", stroke="#B48CFF", font=13) for k, t in enumerate(steps)]
for a, b in zip(step_ids, step_ids[1:]):
    edge(a, b, color=INGEST)

# Query flow (solid pink)
edge(users, cf, "① 打开页面", exit_=(0, 0.2), entry=(0, 0.5), points=[(55, 416), (55, 229)], label_pos=0.1)
edge(cf, site, "OAC", exit_=(1, 0.5), entry=(0, 0.5))
edge(users, cognito, "② 登录 · 获取 JWT", exit_=(1, 0.5), entry=(0, 0.5), label_pos=-0.2)
edge(users, rt, "③ 提问（Bearer JWT）\n⑧ 流式答案（SSE）", label_style="startArrow=block;startFill=1;",
     exit_=(0, 0.8), entry=(0, 0.5), points=[(55, 462), (55, 680)], label_pos=0.45)
edge(rt, bedrock, "④ 推理与工具选择", exit_=(0.95, 0), entry=(1, 0.5), points=[(856, 229)], label_pos=-0.2)
edge(rt, mcp, "⑤ MCP（SigV4）", exit_=(1, 0.3), entry=(0, 0.5), points=[(910, 632), (910, 355)], label_pos=0.05)
edge(mcp, retr, "", exit_=(0.5, 1), entry=(0.5, 0))
edge(retr, group_ac, "⑥ 检索", exit_=(1, 0.5), entry=(0, 0.47))
edge(mcp, sql, "", exit_=(0, 0.8), entry=(0, 0.5), points=[(958, 388), (958, 630)])
edge(sql, s3, "⑦ 实时读取数据（数据不搬移）", exit_=(0.5, 1), entry=(0, 0.5), points=[(1060, 770), (1745, 770), (1745, 679)])

# Ingestion (dashed purple)
edge(glue, conn_glue, "元数据推送\n（表变更事件）", color=INGEST, dashed=True, exit_=(0, 0.5), entry=(1, 0.5))
edge(kb, conn_kb, "文档抽取\n（本体驱动）", color=INGEST, dashed=True, exit_=(0, 0.5), entry=(1, 0.5))
edge(conn_glue, group_ac, "", color=INGEST, dashed=True, exit_=(0, 0.5), entry=(1, 0.132))
edge(conn_kb, group_ac, "", color=INGEST, dashed=True, exit_=(0, 0.5), entry=(1, 0.549))
edge(setup, step_ids[0], "", color=INGEST, dashed=True, exit_=(1, 0.5), entry=(0, 0.5))

# Legend
text("图例", 30, 1045, 60, 26, size=13, bold=True)
vertex("", 90, 1058, 50, 1, f"endArrow=block;html=1;strokeWidth=2;strokeColor={QUERY};shape=line;")
text("问答链路（①–⑧）", 148, 1045, 160, 26, size=13)
vertex("", 320, 1058, 50, 1, f"html=1;strokeWidth=2;strokeColor={INGEST};dashed=1;shape=line;")
text("数据与知识摄入、初始化", 378, 1045, 200, 26, size=13)

xml = ('<mxfile host="drawio"><diagram id="arch" name="AWS Context Demo">'
       '<mxGraphModel dx="1700" dy="1050" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" '
       'page="1" pageScale="1" pageWidth="2060" pageHeight="1090" math="0" shadow="0" background="#FFFFFF"><root>'
       '<mxCell id="0"/><mxCell id="1" parent="0"/>' + "".join(cells) + "</root></mxGraphModel></diagram></mxfile>")
OUT.write_text(xml)
print(f"wrote {OUT} ({len(cells)} cells)")
