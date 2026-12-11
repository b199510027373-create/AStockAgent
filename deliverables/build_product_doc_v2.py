"""生成《AStockAgent 私人证券研究台 · 产品文档 v2.0》PDF。

数据：deliverables/product_facts_20261210_20d.json（近 20 个交易日窗口 + demo）
截图：docs/advisor-demo/01–06、13（真实浏览器拍摄）

用法::

    .venv\\Scripts\\python.exe deliverables/build_product_doc_v2.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("ASTOCK_DOC_OUT", ROOT / "deliverables" / "AStockAgent_产品文档_v2.0.pdf"))
SHOTS = ROOT / "docs" / "advisor-demo"
FACTS = json.loads((ROOT / "deliverables" / "product_facts_20261210_20d.json").read_text("utf-8"))

INK = colors.HexColor("#1A1A1A")
GOLD = colors.HexColor("#8A6A3B")
PAPER = colors.HexColor("#F4F0E8")
RULE = colors.HexColor("#DDD5C8")
MUTED = colors.HexColor("#6B665C")
CONTENT_W = A4[0] - 4 * cm
DB = FACTS["demo"]
T1 = FACTS["t1"]
WIN = FACTS["window"]
WL = FACTS["window_ledger"]
LATEST = FACTS["latest"]


def register_fonts() -> None:
    pdfmetrics.registerFont(TTFont("Serif", r"C:\Windows\Fonts\simsun.ttc", subfontIndex=0))
    pdfmetrics.registerFont(TTFont("Sans", r"C:\Windows\Fonts\msyh.ttc", subfontIndex=0))
    pdfmetrics.registerFont(TTFont("Sans-Bold", r"C:\Windows\Fonts\msyhbd.ttc", subfontIndex=0))
    pdfmetrics.registerFontFamily("Sans", normal="Sans", bold="Sans-Bold")


def styles():
    getSampleStyleSheet()
    return {
        "title": ParagraphStyle("title", fontName="Sans-Bold", fontSize=30, leading=38, textColor=INK),
        "subtitle": ParagraphStyle("subtitle", fontName="Sans", fontSize=12.5, leading=20, textColor=MUTED),
        "h1": ParagraphStyle(
            "h1", fontName="Sans-Bold", fontSize=18, leading=25, textColor=INK, spaceBefore=4, spaceAfter=6
        ),
        "h2": ParagraphStyle(
            "h2", fontName="Sans-Bold", fontSize=12.5, leading=18, textColor=GOLD, spaceBefore=8, spaceAfter=3
        ),
        "body": ParagraphStyle("body", fontName="Sans", fontSize=9.8, leading=16.5),
        "bullet": ParagraphStyle("bullet", fontName="Sans", fontSize=9.8, leading=16, leftIndent=13, bulletIndent=3),
        "small": ParagraphStyle("small", fontName="Sans", fontSize=8.3, leading=12.5, textColor=MUTED),
        "caption": ParagraphStyle(
            "caption", fontName="Sans", fontSize=8.3, leading=12, textColor=MUTED, alignment=TA_CENTER, spaceAfter=7
        ),
        "cell": ParagraphStyle("cell", fontName="Sans", fontSize=8.4, leading=12),
        "cellb": ParagraphStyle("cellb", fontName="Sans-Bold", fontSize=8.4, leading=12),
        "covermeta": ParagraphStyle("covermeta", fontName="Sans", fontSize=9.4, leading=16, textColor=MUTED),
        "big": ParagraphStyle("big", fontName="Sans-Bold", fontSize=15, leading=20, alignment=TA_CENTER),
        "bigmeta": ParagraphStyle(
            "bigmeta", fontName="Sans", fontSize=7.6, leading=11, alignment=TA_CENTER, textColor=MUTED
        ),
    }


def p(text: str, style) -> Paragraph:
    return Paragraph(text, style)


def bullets(items: list[str], st) -> list[Paragraph]:
    return [Paragraph(f"• {x}", st["bullet"]) for x in items]


def table(rows: list[list[str]], st, *, widths=None) -> Table:
    data = [[p(str(c), st["cellb"] if i == 0 else st["cell"]) for c in row] for i, row in enumerate(rows)]
    t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
    cmds = [
        ("LINEBELOW", (0, 0), (-1, 0), 0.7, GOLD),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8F4EC")),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]
    t.setStyle(TableStyle(cmds))
    return t


def shot(name: str, caption: str, st, *, max_h: float = 8.4 * cm, crop_box: tuple | None = None) -> list:
    path = SHOTS / name
    if crop_box:
        cache = ROOT / "deliverables" / "_v2_shots"
        cache.mkdir(exist_ok=True)
        tag = "_" .join(str(v) for v in crop_box)
        out = cache / f"{Path(name).stem}_{tag}.png"
        if not out.exists():
            with PILImage.open(path) as im:
                box = (
                    max(0, crop_box[0]),
                    max(0, crop_box[1]),
                    min(im.width, crop_box[2]),
                    min(im.height, crop_box[3]),
                )
                im.crop(box).save(out)
        path = out
    with PILImage.open(path) as im:
        w, h = im.size
    width = CONTENT_W
    height = width * h / w
    if height > max_h:
        height = max_h
        width = height * w / h
    return [Image(str(path), width=width, height=height), p(caption, st["caption"])]



def wide_shot(name: str, caption: str, st, *, bottom: int) -> list:
    """整页截图按内容切首屏，显式给宽高（避免 ReportLab 用原始文件比例）。"""
    cache = ROOT / "deliverables" / "_v2_shots"
    cache.mkdir(exist_ok=True)
    src = SHOTS / name
    out = cache / f"{Path(name).stem}_wide_{bottom}.png"
    with PILImage.open(src) as im:
        im.crop((0, 0, min(im.width, 1440), min(im.height, bottom))).save(out)
    with PILImage.open(out) as im:
        w, h = im.size
    width = CONTENT_W - 0.8 * cm
    height = width * h / w
    img = Image(str(out), width=width, height=height)
    img.hAlign = "LEFT"
    return [p(caption, st["caption"]), Spacer(1, 0.15 * cm), img]


def kpi_band(items: list[tuple[str, str]], st) -> Table:
    top = [p(v, ParagraphStyle("v", fontName="Sans-Bold", fontSize=17, leading=21, textColor=colors.white,
                               alignment=TA_CENTER)) for v, _ in items]
    bot = [p(k, ParagraphStyle("k", fontName="Sans", fontSize=7.6, leading=10.5, textColor=colors.white,
                               alignment=TA_CENTER)) for _, k in items]
    t = Table([top, bot], colWidths=[CONTENT_W / len(items)] * len(items))
    t.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), INK),
                ("TOPPADDING", (0, 0), (-1, 0), 8),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 8),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    return t


def on_page(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(PAPER)
    canvas.rect(0, 0, A4[0], A4[1], stroke=0, fill=1)
    canvas.setFillColor(MUTED)
    canvas.setFont("Sans", 7.6)
    canvas.drawString(2 * cm, 1.35 * cm, f"AStockAgent 产品文档 v2.0 · {WIN['end']}")
    canvas.drawRightString(A4[0] - 2 * cm, 1.35 * cm, f"第 {doc.page} 页")
    canvas.restoreState()


def build() -> None:
    register_fonts()
    st = styles()
    flow: list = []

    # ---------- 封面 ----------
    flow.append(Spacer(1, 5.2 * cm))
    flow.append(p("AStockAgent", st["title"]))
    flow.append(p("私人证券研究台 · 产品文档 v2.0", ParagraphStyle(
        "t2", fontName="Sans-Bold", fontSize=19, leading=26, textColor=GOLD)))
    flow.append(Spacer(1, 0.5 * cm))
    flow.append(p("把「今天该看什么 → 为什么 → 证据 → 决定了什么 → 怎么复盘」串成一条可追溯的链路",
                  st["subtitle"]))
    flow.append(Spacer(1, 2.2 * cm))
    flow.append(kpi_band([
        (str(FACTS["ledger"]["runs_total"]), "台账累计批次"),
        (str(FACTS["ledger"]["items_total"]), "推荐条目"),
        (str(FACTS["ledger"]["evidence_total"]), "证据条目"),
        (f"{WIN['days']}", "实盘交易日窗口"),
    ], st))
    flow.append(Spacer(1, 1.6 * cm))
    flow.append(p(
        f"数据时点：{WIN['end']} · 近 20 个交易日窗口（{WIN['start']} → {WIN['end']}）<br/>"
        f"示例家族：{DB['family']}（虚构，仅演示）· ¥{DB['total_value']:,.0f} · {DB['as_of']}<br/>"
        f"事实源：deliverables/product_facts_20261210_20d.json", st["covermeta"]))
    flow.append(Spacer(1, 1.0 * cm))
    note = Table([[p(
        "阅读提示：本文所有收益数字均为历史/区间口径，不含交易成本；"
        f"近 20 个交易日 T+1 Top2−其余 = {T1['diff_pp']}pp（NW p={T1['nw_p']}），<b>不显著</b>。"
        "alpha 未证明，示例家族为虚构数据。", st["body"])]], colWidths=[CONTENT_W])
    note.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FBF8F2")),
        ("LINEBEFORE", (0, 0), (0, -1), 3, GOLD),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    flow.append(note)
    flow.append(PageBreak())

    # ---------- 文档信息 + 目录 ----------
    flow.append(p("文档信息", st["h1"]))
    flow.append(table([
        ["项目", "内容"],
        ["文档", "AStockAgent 私人证券研究台 · 产品文档"],
        ["版本 / 日期", "v2.0 · 2026-12-11"],
        ["适用对象", "产品/技术评审、面试讲解、真实用户试用"],
        ["范围", "定位、信息架构、示例家族链路、近 20 个交易日实测、架构、取舍、边界、复现"],
        ["不包含", "收益承诺、投资建议、全 A 覆盖结论、多租户方案"],
        ["配套", "docs/advisor_demo.md（demo 与走查）、docs/advisor-demo/*.png（截图）、"  # noqa: ISC004
                 "deliverables/product_facts_20261210_20d.json（事实源）"],
    ], st, widths=[3.2 * cm, CONTENT_W - 3.2 * cm]))
    flow.append(Spacer(1, 0.6 * cm))
    flow.append(p("目录", st["h1"]))
    toc = [
        ["章节", "内容"],
        ["1", "定位与用户：把决策权留在用户手里"],
        ["2", "产品结构：六工作区 + 四模式 + 对象护照六字段"],
        ["3", "示例家族：一次完整决策（虚构，仅演示）"],
        ["4", f"近 20 个交易日实测（{WIN['start']} → {WIN['end']}）"],
        ["5", "研究能力：13 项，结论与研究分离"],
        ["6", "架构：一条数据流，四层边界"],
        ["7", "设计语言：私人银行研究台"],
        ["8", "关键取舍"],
        ["9", "能力边界：alpha 未证明，demo 不是实盘"],
        ["10", "可靠性与运维"],
        ["11", "复现与自测"],
        ["12", "路线图"],
        ["附录 A", "真实界面（全幅截图）"],
        ["附录 B", "截图索引"],
        ["附录 C", "口径与版本"],
    ]
    flow.append(table(toc, st, widths=[2.2 * cm, CONTENT_W - 2.2 * cm]))
    flow.append(PageBreak())

    # ---------- 1 定位 ----------
    flow.append(p("1. 定位与用户", st["h1"]))
    flow.append(p(
        "AStockAgent 是<b>本地优先、单用户</b>的研究台：它不预测明天涨什么，"
        "而是把一次投资决策所需的材料按顺序摆好——对象与约束、今日驾驶舱、研究、决策 Brief、"
        "确认写账本、记忆与报告。", st["body"]))
    flow.append(Spacer(1, 0.25 * cm))
    flow.append(p("给谁用", st["h2"]))
    flow += bullets([
        "有 50 万–5,000 万可投资产、自己做决策，但不想被卖方观点牵着走的个人/家族；",
        "需要向客户/家人/评审解释「为什么这么做」的投顾或研究员；",
        "面试/答辩场景，需要展示完整闭环而不是单点模型的人。",
    ], st)
    flow.append(p("不做什么", st["h2"]))
    flow += bullets([
        "不做荐股群、不承诺收益、不接券商下单、不做多租户 SaaS；",
        "不把回测/区间收益包装成 alpha；",
        "不替用户做风险偏好判断——IPS 由用户确认，系统只做一致性检查。",
    ], st)
    flow.append(p("成功标准", st["h2"]))
    flow += bullets([
        "同一 data_as_of 的推荐可被完整复算：run_id → 条目 → 证据 → 跟踪四层可对齐；",
        "任何收益数字都能说清口径（区间、成本、样本、显著性），且与能力边界一致；",
        "演示不依赖记忆中的数字：所有截图与表格都来自可重跑的界面与台账。",
    ], st)
    flow.append(p("与 v1.5 的关系", st["h2"]))
    flow.append(p(
        "旧版是 13 个 Tab 的工具集合；v2.0 把这些能力收进「研究」工作区，并在外面补上今日、组合、决策、记忆、报告，"
        "让「研究结论」不会直接变成「买卖建议」。旧版截图仍保留在历史版本与附录中，数字口径以本文为准。", st["body"]))
    flow.append(p("三条硬约束", st["h2"]))
    flow += bullets([
        "不自动下单、不托管资金：决策确认只写本地 ledger，executed=False；",
        "不用示例数据冒充真实持仓：未配置资产账本时明确显示「不展示净资产/目标/风险数字」；",
        f"alpha 未证明：近 20 个交易日 T+1 Top2−其余 = {T1['diff_pp']}pp，NW p={T1['nw_p']}，不能包装成策略有效。",
    ], st)
    flow.append(PageBreak())

    # ---------- 2 产品结构 ----------
    flow.append(p("2. 产品结构：六工作区 + 四模式", st["h1"]))
    flow.append(p(
        "页面顶部固定「对象护照六字段」：对象、口径、数据时点、视图时点、信任状态、模式；任何截图都能回答"
        "「这是什么对象、按什么口径、数据截止哪天、视图是哪天、缓存是否可信、当前是什么模式」。"
        "模式单选 <b>观察 / 分析 / 决策 / 复盘</b> 控制信息密度；", st["body"]))
    flow.append(Spacer(1, 0.2 * cm))
    flow.append(table([
        ["字段", "当前值（2026-12-11）"],
        ["对象", "组合 · 示例家族"],
        ["口径", "qfq · 收盘"],
        ["数据时点", "2026-12-04 · 本地缓存（交易日）"],
        ["视图时点", "2026-12-11 21:04"],
        ["信任状态", "本地缓存 · alpha 未证明"],
        ["模式", "观察"],
    ], st, widths=[3.2 * cm, CONTENT_W - 3.2 * cm]))
    flow.append(Spacer(1, 0.35 * cm))
    flow.append(table([
        ["工作区", "回答的问题", "关键组件"],
        ["今日", "现在怎么样？今天最该做什么？", "一屏总览、目标缺口、今日 3 件事、证据索引"],
        ["组合", "钱分布在哪？风险藏在哪？", "SAA 目标 vs 实际、账户/币种/成员、风险 X 光、压力测试、再平衡清单"],
        ["研究", "有哪些研究能力？结论是什么？", "13 项能力入口；结论只留在研究区，不自动进决策"],
        ["决策", "选项、证据、代价是什么？", "Brief JSON、预览、确认人、写 ledger（executed=False）"],
        ["记忆", "过去决定了什么？谁确认的？", "系统事实 + 决策账本，按时间可追溯"],
        ["报告", "对外怎么讲？数字是否同源？", "季报复用同一份 briefing/portfolio/memory"],
    ], st, widths=[2.3 * cm, 6.0 * cm, CONTENT_W - 8.3 * cm]))
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p(
        "右侧常驻<b>证据栏</b>（来源、时间、口径、反证、置信度）与 <b>Artifact Tray</b>（本次会话产出的图表/文件），"
        "避免「结论在左、证据在右找不到」。", st["body"]))
    flow += shot("01-today-light.png", "图 1  今日驾驶舱：对象护照六字段、目标缺口、今日 3 件事（示例家族，2026-12-04 快照）",
                 st, max_h=8.6 * cm, crop_box=(260, 150, 1215, 900))
    flow.append(PageBreak())
    flow += shot("02-portfolio-light.png", "图 2  组合：SAA 目标 vs 实际、账户/币种/成员、风险与再平衡", st, max_h=8.0 * cm, crop_box=(260, 300, 1215, 1050))
    flow += shot("03-research-light.png", "图 3  研究：13 项能力入口，未运行具体研究时不做判断", st, max_h=8.0 * cm, crop_box=(260, 560, 1215, 1310))
    flow.append(PageBreak())

    # ---------- 3 demo ----------
    flow.append(p("3. 示例家族：一次完整决策（虚构，仅演示）", st["h1"]))
    flow.append(table([
        ["项目", "值"],
        ["家庭", DB["family"]],
        ["净资产", f"¥{DB['total_value']:,.0f}"],
        ["证券市值", f"¥{DB['invested_value']:,.0f}（6 只，占 {DB['invested_ratio']}%）"],
        ["现金", f"¥{DB['cash_value']:,.0f}（3 个账户，含 USD/HKD 折算）"],
        ["IPS", f"目标收益 {DB['target_return']:.2%}，风险容量 {DB['risk_capacity']} / 意愿 {DB['risk_willingness']}，"  # noqa: ISC004
                f"最大回撤 {DB['max_drawdown']:.0%}"],
        ["SAA 目标", "权益 60% / 固收 30% / 现金 10%"],
        ["数据时点", f"{DB['as_of']}（demo 快照，不接实时行情）"],
    ], st, widths=[3.2 * cm, CONTENT_W - 3.2 * cm]))
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p("目标缺口（今日页直接给「进度 / 缺口 / 剩余年数 / 所需年化」）", st["h2"]))
    goal_rows = [["目标", "目标金额", "已备", "进度", "缺口", "目标日期"]]
    for g in DB["goals"]:
        goal_rows.append([
            g["name"], f"{g['target']:,.0f}", f"{g['funded']:,.0f}",
            f"{g['progress']}%", f"{g['remaining']:,.0f}", g["target_date"],
        ])
    flow.append(table(goal_rows, st, widths=[2.6 * cm, 3.0 * cm, 3.0 * cm, 2.0 * cm, 3.2 * cm, 3.2 * cm]))
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p(
        f"IPS 检查：{'通过' if DB['ips_check']['passed'] else '未通过'}；流动性覆盖率 ×{DB['ips_check']['liquidity_coverage']}；"
        f"再平衡：{DB['rebalance_trigger']}。", st["body"]))
    flow.append(p("链路演示（90 秒版）", st["h2"]))
    flow += bullets([
        "今日：一屏看到净资产、证券/现金、三个目标缺口；「今日 3 件事」每条带为什么/下一步/入口/证据。",
        "研究：13 项能力都在，但页面明确写「尚未运行具体研究时不做任何判断」。",
        "决策：Brief 是结构化 JSON（选项、证据、概率、成本、认错条件）；先预览人话，再填确认人。",
        "确认：确认人必填；点击后只写 ledger 与 memory，executed=False，页面不承诺下单。",
        "记忆：立刻出现 dec-demo-20261210，确认人/时间/结果可追溯，历史不可改写。",
        "报告：季报复用同一份 briefing/portfolio/memory，开头标注数据时点、来源、非投资建议。",
    ], st)
    flow.append(PageBreak())
    flow += shot("04-decision-light.png", "图 4  决策：Brief → 预览 → 填确认人 → 写 Ledger（executed=False）", st, max_h=8.2 * cm, crop_box=(260, 380, 1215, 1130))
    flow += shot("05-memory-light.png", "图 5  记忆：dec-demo-20261210 的确认人、时间与结果", st, max_h=8.2 * cm, crop_box=(260, 380, 1215, 1130))
    flow.append(PageBreak())
    flow += shot("06-reports-light.png", "图 6  报告：复用同一份 briefing/portfolio/memory，数字同源", st,
                 max_h=8.6 * cm, crop_box=(260, 300, 1215, 1050))
    flow.append(p("移动端确认流要验证什么", st["h2"]))
    flow.append(p(
        "窄屏只保留「看 + 确认」：页头常驻对象/口径/数据时点/信任状态四项，视图时点与模式隐藏并取该页默认值；"
        "决策卡单列（Brief → 加载示例 → 预览 → 确认按钮 → 确认人）、"
        "确认后逐字显示 decision_id、确认人、executed=False，并提示「系统只记录决策，不自动下单」。", st["body"]))
    mobile = shot("13-mobile-decision-confirm.png", "图 7  移动端（390×844）：确认人必填，确认后写入 ledger",
                  st, max_h=10.4 * cm, crop_box=(0, 1900, 390, 3000))
    left = [
        p("验收要点", st["h2"]),
        *bullets([
            "390×844 无横向滚动；决策卡不与证据栏抢宽度；",
            "确认人留空时按钮不可用，提示「请填写确认人」；",
            "确认成功后状态含 dec-demo-20261210 与 executed=False；",
            "页面文案明确「不下单、不托管资金」。",
        ], st),
    ]
    pair = Table([[left, mobile[0]]], colWidths=[CONTENT_W - 4.6 * cm, 4.6 * cm])
    pair.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    flow.append(pair)
    flow.append(p(mobile[1].text, st["caption"]))
    flow.append(PageBreak())

    # ---------- 4 20 日实测 ----------
    flow.append(p(f"4. 近 20 个交易日实测（{WIN['start']} → {WIN['end']}）", st["h1"]))
    flow.append(p(
        "窗口定义：data_as_of 落在上述区间的 live 推荐批次，共 20 个交易日；"
        "所有数字由 deliverables/build_doc_facts_v2.py 从 SQLite 台账重算，未手填。", st["body"]))
    flow.append(Spacer(1, 0.25 * cm))
    flow.append(table([
        ["指标", "数值"],
        ["窗口内 live 推荐批次", f"{WL['runs_live']}"],
        ["窗口内推荐条目", f"{WL['items']}"],
        ["窗口内证据条目", f"{WL['evidence']}"],
        ["窗口内跟踪记录", f"{WL['tracking']}"],
        ["台账累计", f"{FACTS['ledger']['runs_total']} 批 / {FACTS['ledger']['items_total']} 条 / "  # noqa: ISC004
                     f"{FACTS['ledger']['evidence_total']} 证据 / {FACTS['ledger']['tracking_total']} 跟踪"],
    ], st, widths=[7.2 * cm, CONTENT_W - 7.2 * cm]))
    flow.append(p("4.1 T+1 结果：没有可宣称的优势", st["h2"]))
    flow.append(table([
        ["指标", "数值", "口径"],
        ["已结算交易日", f"{T1['settled_dates']}", "次日开盘买入、T+1 收盘计"],
        ["Top2 平均超额", f"{T1['top2_mean_excess_pct']}%", "相对沪深300"],
        ["其余（3–5 名）平均超额", f"{T1['rest_mean_excess_pct']}%", "相对沪深300"],
        ["Top2 − 其余", f"{T1['diff_pp']}pp", "日级均值差"],
        ["Newey-West p", f"{T1['nw_p']}", "horizon=1，重叠校正"],
        ["Top5 命中率（超额>0）", f"{T1['top5_hit_rate']}%", "逐条统计"],
    ], st, widths=[5.6 * cm, 3.4 * cm, CONTENT_W - 9.0 * cm]))
    flow.append(Spacer(1, 0.2 * cm))
    flow.append(p(
        "读法：排序没有带来可测量的超额；正负号在 0 附近摆动（逐日明细见 JSON 的 t1.per_date）。"
        "这既不是「策略有效」，也不是「策略失效」——样本只有 "
        f"{T1['settled_dates']} 个结算日，只够说「暂时看不出」。", st["body"]))
    flow.append(p("逐日样本（节选 6 个结算日）", st["h2"]))
    sample = [["data_as_of", "tradable_from", "Top2 超额", "其余超额", "差（pp）"]]
    pick = [T1["per_date"][0], T1["per_date"][4], T1["per_date"][8], T1["per_date"][11],
            T1["per_date"][14], T1["per_date"][-1]]
    for r in pick:
        sample.append([r["data_as_of"], r["tradable_from"], f"{r['top2_excess_pct']}%",
                       f"{r['rest_excess_pct']}%", f"{r['diff_pp']}"])
    flow.append(table(sample, st, widths=[3.0 * cm, 3.0 * cm, 3.4 * cm, 3.4 * cm, 2.4 * cm]))
    flow.append(p("节选仅示意正负号在 0 附近摆动；完整 18 个结算日见 JSON t1.per_date。", st["small"]))
    # ---------- 4.2 latest ----------
    flow.append(p("4.2 最新一批（2026-12-10）", st["h2"]))
    rows = [["排名", "代码", "名称", "行业", "综合", "技术", "事件", "收盘", "20 日%", "RSI"]]
    for r in LATEST["top5"]:
        rows.append([str(r["rank"]), r["code"], r["name"], r["industry"], f"{r['composite']}", f"{r['technical']}",
                     f"{r['event']}", f"{r['close']}", f"+{r['ret20']}", f"{r['rsi']}"])
    flow.append(table(rows, st, widths=[1.1 * cm, 1.9 * cm, 2.0 * cm, 1.7 * cm, 1.3 * cm, 1.3 * cm,
                                        1.3 * cm, 1.7 * cm, 1.5 * cm, 1.2 * cm]))
    flow.append(Spacer(1, 0.15 * cm))
    flow.append(p(
        f"run_id={LATEST['run_id']} · data_as_of={LATEST['data_as_of']} · tradable_from={LATEST['tradable_from']} · "
        f"候选 {LATEST['candidate_n']} 只 → Top5；权重重合 65% 技术 / 35% 事件。", st["small"]))
    flow.append(Spacer(1, 0.25 * cm))
    flow.append(p(
        "组合层：综合分 = 0.65×技术 + 0.35×事件；技术分 = 0.45×绝对规则 + 0.55×候选池排名分位；"
        "事件分来自公告/研报/新闻/政策的规则打分，AI 只写叙述，不参与排序。", st["body"]))
    flow.append(p("4.3 怎么读这些数字", st["h2"]))
    flow += bullets([
        "窗口是「最近 20 个有实盘推荐的交易日」，不是自然月，也不是回测；",
        "超额是相对沪深300的个股收益差，不含交易成本、不含隔夜跳空；",
        "p 值用 Newey-West（horizon=1）校正重叠；p>0.05 只能写「不显著」，不能写「无效」；",
        "任何区间累计收益（如旧版跟踪页的 +20.78pp）都是拼接口径，只能作跟踪记录，不能当 alpha 证据。",
    ], st)
    flow.append(Spacer(1, 0.2 * cm))
    flow.append(p("5. 研究能力：13 项，结论与研究分离", st["h1"]))
    flow.append(table([
        ["分组", "能力", "输出"],
        ["看", "单股 / 组合 / 简报 / 多周期", "体检与 AI 点评、组合健康度、自选简报、日/周/月/季与分钟 K 线"],
        ["选", "选股 / 自选", "多条件过滤 49 只自选池并导出 CSV；维护 stocks.csv"],
        ["推", "每日推荐 / 推荐跟踪", "技术 65% + 事件 35% 生成 Top5；T+1/5/20 结算与显著性"],
        ["研", "参数优化 / 因子 IC / 策略实验室 / 回测", "MA 网格 + Walk-forward、11 因子 RankIC、多标的 WF、A股规则回测"],
    ], st, widths=[1.6 * cm, 6.6 * cm, CONTENT_W - 8.2 * cm]))
    flow.append(Spacer(1, 0.25 * cm))
    flow.append(p("设计原则：<b>研究结论只留在研究区</b>，不自动生成 Decision；要进入决策，必须由人写 Brief 并确认。",
                  st["body"]))
    flow.append(PageBreak())

    # ---------- 6 架构 ----------
    flow.append(p("6. 架构：一条数据流，四层边界", st["h1"]))
    flow.append(table([
        ["层", "职责", "边界"],
        ["UI", "六工作区、四模式、对象护照六字段、证据栏、Artifact Tray", "只装配，不做业务计算"],
        ["领域", "上下文、组合估值、IPS 检查、研究编排、决策 Brief、记忆、报告", "统一返回结构化对象，可单测"],
        ["数据", "ledger（runs/items/evidence/tracking/decisions）、推荐 JSON/CSV、Parquet", "唯一事实源，数字可回查 run_id/decision_id"],
        ["外部", "Tushare 行情/公告/研报/新闻；DeepSeek 叙述", "单点依赖；失败显示 failed/degraded，不静默补零"],
    ], st, widths=[1.6 * cm, 8.6 * cm, CONTENT_W - 10.2 * cm]))
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p(
        "关键设计：ContextBar 对象护照六字段由同一份 context 渲染，报告、决策、记忆引用同一个 data_as_of，"
        "从结构上杜绝「截图一套、报告另一套」。", st["body"]))
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p("分层怎么落地", st["h2"]))

    def layer(label: str, text: str, fill) -> Table:
        t = Table(
            [[p(label, ParagraphStyle("lab", fontName="Sans-Bold", fontSize=8.2, leading=11,
                                       textColor=colors.white)),
              p(text, ParagraphStyle("lay", fontName="Sans", fontSize=8.2, leading=11.5))]],
            colWidths=[2.3 * cm, CONTENT_W - 2.3 * cm],
        )
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, 0), INK),
            ("BACKGROUND", (1, 0), (1, 0), fill),
            ("BOX", (0, 0), (-1, -1), 0.4, RULE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        return t

    flow.append(layer("UI", "六工作区（今日/组合/研究/决策/记忆/报告）· 四模式 · 对象护照六字段 · 证据栏 · Artifact Tray",
                      colors.HexColor("#FBF8F2")))
    flow.append(p("↓  只装配，不计算", st["small"]))
    flow.append(layer("领域", "上下文 ContextBar · 组合估值 · IPS 检查 · 研究编排 · 决策 Brief · 记忆 · 报告",
                      colors.HexColor("#F6EFE2")))
    flow.append(p("↓  结构化对象，可单测", st["small"]))
    flow.append(layer("数据", "SQLite ledger（runs/items/evidence/tracking/decisions）· 推荐 JSON/CSV · Parquet 缓存",
                      colors.HexColor("#EFE6D6")))
    flow.append(p("↓  唯一事实源，可回查 run_id / decision_id", st["small"]))
    flow.append(layer("外部", "Tushare（行情/公告/研报/新闻）· DeepSeek（只写叙述，不参与排序）",
                      colors.HexColor("#E8DECB")))
    flow.append(Spacer(1, 0.25 * cm))
    flow += bullets([
        "UI 不复制业务逻辑：工作区只负责把 context 渲染成卡片，换主题/换布局不改数字；",
        "领域层是唯一的“计算入口”：组合估值、IPS 检查、统计检验都在这里，可被单测直接调用；",
        "数据层是唯一事实源：页面、报告、导出、决策都引用同一个 run_id/decision_id；",
        "外部只通过适配器进入：Tushare/DeepSeek 失败时降级为显式错误，不让 UI 猜。",
    ], st)
    flow.append(PageBreak())
    flow.append(p("7. 设计语言：私人银行研究台", st["h1"]))
    flow += bullets([
        "Light：暖米白 #F4F0E8 + 墨黑 #1A1A1A + 低饱和金 #8A6A3B；Dark：#111315 + #EDE8DD + #C6A15B；",
        "serif 标题 + sans 正文 + mono 数字；8pt 网格、hairline、无重阴影；",
        "金色只用于「当前选择、关键结论、确认按钮」，不做装饰；",
        "对比度 AA：正文/次级/弱化/强调 ≥ 4.5:1；warning 3.78:1 只用于大号标签；",
        "键盘可达（:focus-visible 2px 焦点环）、色盲冗余（状态带文字、数字带正负号）、prefers-reduced-motion。",
    ], st)
    # ---------- 8 取舍 ----------
    flow.append(p("8. 关键取舍", st["h1"]))
    flow.append(table([
        ["决策点", "选择", "理由", "代价"],
        ["部署", "本地单用户，不上云", "数据与密钥留在本机，评审可直接复跑", "无并发/权限体系"],
        ["决策", "只写 ledger，不接券商", "责任边界清晰，避免「AI 下单」风险", "用户需自行执行交易"],
        ["研究 vs 决策", "物理分区，不自动流转", "防止研究结论被当成投资建议", "多一步人工确认"],
        ["数据", "Tushare 单源 + Parquet 缓存", "结构稳定、离线可复跑", "单点依赖，限流时只能 stale/failed"],
        ["排序", "规则打分 + 排名分位，LLM 只解释", "可复现、可归因", "语义理解弱于 LLM 排序"],
        ["示例数据", "demo 标注「虚构」，不冒充真实持仓", "避免误导", "demo 与真实账本需两套配置"],
        ["统计", "NW + BH + 有效独立样本", "避免把重叠窗口读成证据", "样本要求高，短期只能给「不显著」"],
    ], st, widths=[2.6 * cm, 5.0 * cm, 6.2 * cm, CONTENT_W - 13.8 * cm]))
    flow.append(PageBreak())

    # ---------- 9 边界 ----------
    flow.append(p("9. 能力边界：alpha 未证明，demo 不是实盘", st["h1"]))
    flow.append(p("已验证", st["h2"]))
    flow += bullets([
        "六工作区链路可走通（今日→研究→决策→记忆→报告），决策真实写入 ledger；",
        "Light/Dark、移动端确认流、键盘、对比度、色盲冗余通过走查；",
        "近 20 个交易日窗口的所有数字可从 SQLite 重算，脚本一键生成 JSON。",
    ], st)
    flow.append(p("未证明", st["h2"]))
    flow += bullets([
        f"排序 alpha：T+1 Top2−其余 = {T1['diff_pp']}pp，NW p={T1['nw_p']}，不显著；",
        "T+5/T+20 有效独立样本不足，p 值按 ADR-006 隐藏；",
        "事件分校准标签为规则生成（153 条 / 51 case），不是独立人工标注；",
        "策略实验室/回测结果受样本与规则假设限制，不能外推为实盘收益。",
    ], st)
    flow.append(p("已知缺口", st["h2"]))
    flow.append(table([
        ["#", "缺口", "影响", "处理"],
        ["1", "未配置 ASTOCK_ADVISOR_BOOK/IPS/POLICY 时不显示净资产/目标/风险", "新用户首屏为空", "页面明确提示缺哪三个环境变量"],
        ["2", "demo 快照 data_as_of=2026-12-04，不接实时行情", "演示数字非当日", "页面固定标注数据时点"],
        ["3", "Tushare 单点依赖，限流时 stale/failed", "当日推荐可能缺失", "diagnostics 显式记录，不静默补零"],
        ["4", "旧 13-Tab 页面部分文案与排名存在 [20 日 +295%] 显示缺陷", "详情页百分比翻倍", "表格口径正确；待修复"],
        ["5", "上下文树分组名与工作区重名", "首屏略重复", "已列入 polish"],
        ["6", "回测无盘口/排队/冲击成本", "结果偏乐观", "只作研究，不作收益承诺"],
    ], st, widths=[0.8 * cm, 7.4 * cm, 4.4 * cm, CONTENT_W - 12.6 * cm]))
    flow.append(Spacer(1, 0.2 * cm))
    flow.append(p("对外表述模板（不要越过边界）", st["h2"]))
    flow += bullets([
        "可以说：近 20 个实盘交易日里，Top2 与其余候选的 T+1 超额差为 -0.01pp（NW p=0.97），目前看不到排序优势。",
        "可以说：六工作区把研究、决策、记忆、报告串成可追溯链路，决策只写本地账本，不下单。",
        "不能说：策略有效 / 跑赢基准 / 可以照着买；演示家族是虚构数据，不能当实盘。",
    ], st)
    flow.append(PageBreak())

    # ---------- 10 可靠性 ----------
    flow.append(p("10. 可靠性与运维", st["h1"]))
    flow += bullets([
        "调度：交易日 16:40 自动生成推荐；jobs 记录 pending/running/success/stale/failed 与 attempts；"  # noqa: ISC004
        "同一 data_as_of 重启按 run_id 去重。",
        "缓存与降级：Parquet 按数据集/日期分区；数据缺失不静默补零，stale guard 拦截过期数据，UI 横幅显示 stale/degraded。",
        "可观测：status_line 汇总股票池/候选/耗时/data_as_of/run_id；diagnostics 记录 failed/stale/degraded 与丢弃原因。",
        "备份：唯一事实源是 data/astock.db 与 data/recommendations/，建议每日复制到独立磁盘；损坏时可用 JSON 归档重建最近批次。",
    ], st)
    flow.append(p("11. 复现与自测（2026-12-10 实测）", st["h1"]))
    flow.append(p("命令（仓库根目录）", st["h2"]))
    flow += bullets([
        "$env:PYTHONPATH=(Get-Location).Path; .venv\\Scripts\\python.exe deliverables\\build_doc_facts_v2.py",
        ".venv\\Scripts\\python.exe -c \"import app; app.main()\"  # http://127.0.0.1:7861",
        ".venv\\Scripts\\python.exe -m pytest tests/test_advisor_demo.py -q -m \"not ui\"",
        "$env:ADVISOR_DEMO_CAPTURE='1'; .venv\\Scripts\\python.exe -m pytest tests/test_advisor_demo.py -q -m ui --timeout=600",
    ], st)
    flow.append(p("手工自测清单", st["h2"]))
    flow.append(table([
        ["步骤", "操作", "预期"],
        ["T1", "打开首页", "对象护照六字段可见；未配置账本时显示缺失的 3 个环境变量，不显示假数字"],
        ["T2", "配置 demo 后看「今日」", "净资产 ¥5,689,000、证券 89.67%、三个目标缺口"],
        ["T3", "切「研究」", "13 项能力入口；无运行结果时不做判断"],
        ["T4", "切「决策」→ 预览 Brief", "结构化选项/证据/概率/成本/认错条件"],
        ["T5", "填确认人 → 确认", "状态含 dec-demo-20261210、executed=False；不下单"],
        ["T6", "切「记忆」/「报告」", "同一决策可追溯；报告数字与今日一致"],
    ], st, widths=[1.2 * cm, 5.6 * cm, CONTENT_W - 6.8 * cm]))
    flow.append(Spacer(1, 0.2 * cm))
    flow.append(p("自测通过标准", st["h2"]))
    flow += bullets([
        "T1–T2：有账本时显示净资产/目标缺口/风险；无账本时显式提示缺 3 个环境变量，不出现假数字；",
        "T3：研究页 13 项入口齐全，未运行研究时明确写「不做判断」；",
        "T4–T5：确认人必填；确认后 decision_id、确认人、executed=False 同时出现在页面与 ledger；",
        "T6：报告中的净资产、目标缺口、决策条数与今日/记忆一致，页脚含数据时点与免责声明。",
    ], st)
    flow.append(PageBreak())

    # ---------- 12 路线图 + 附录 ----------
    flow.append(p("12. 路线图", st["h1"]))
    flow.append(table([
        ["阶段", "内容", "状态"],
        ["已完成", "Advisor Shell 六工作区、决策 Brief/写账本、demo 家族与截图、20 日窗口统计", "2026-12"],
        ["本阶段", "产品文档 v2.0、面试教学材料、真实截图与复现步骤", "2026-12-11"],
        ["下一步", "真实账本接入（BOOK/IPS/POLICY 配置向导）、T+5/T+20 样本累积、UI polish 5 条", "待排期"],
        ["之后", "数据健康夜间任务、PIT/统计扩展、报告导出 PDF", "计划中"],
    ], st, widths=[2.2 * cm, 10.4 * cm, CONTENT_W - 12.6 * cm]))
    flow.append(PageBreak())
    flow.append(p("附录 A. 真实界面（全幅截图）", st["h1"]))
    flow.append(p(
        "以下六张为 1440 宽的整页截图（按内容切成首屏段），不是示意图；页面上的对象/口径/数据时点、"
        "目标缺口、决策状态都可以在运行中的界面里逐一核对。", st["body"]))
    full = [
        ("01-today-light.png", "A1 今日：对象/口径/数据时点/视图时点/信任状态/模式 + 目标缺口 + 今日 3 件事", 1500),
        ("02-portfolio-light.png", "A2 组合：SAA vs 实际、账户/币种/成员、风险与再平衡", 1500),
        ("03-research-light.png", "A3 研究：13 项能力入口，未运行具体研究时不做判断", 1500),
        ("04-decision-light.png", "A4 决策：Brief JSON → 预览 → 确认人 → 写 ledger（executed=False）", 1445),
        ("05-memory-light.png", "A5 记忆：决策账本 dec-demo-20261210，谁确认、何时、结果", 1490),
        ("06-reports-light.png", "A6 报告：复用同一份 briefing/portfolio/memory，数字同源", 1500),
    ]
    for name, cap, bottom in full:
        flow += wide_shot(name, cap, st, bottom=bottom)
        flow.append(PageBreak())
    flow.append(p("附录 B. 截图索引", st["h1"]))
    flow.append(table([
        ["#", "文件", "内容"],
        ["1", "docs/advisor-demo/01-today-light.png", "今日驾驶舱：对象护照六字段、目标缺口、今日 3 件事"],
        ["2", "docs/advisor-demo/02-portfolio-light.png", "组合：SAA vs 实际、账户/币种、风险与再平衡"],
        ["3", "docs/advisor-demo/03-research-light.png", "研究：13 项能力入口"],
        ["4", "docs/advisor-demo/04-decision-light.png", "决策：Brief、预览、确认人"],
        ["5", "docs/advisor-demo/05-memory-light.png", "记忆：决策账本 dec-demo-20261210"],
        ["6", "docs/advisor-demo/06-reports-light.png", "报告：复用同一份 briefing/portfolio/memory"],
        ["7", "docs/advisor-demo/13-mobile-decision-confirm.png", "移动端确认流（390×844）"],
    ], st, widths=[0.9 * cm, 7.6 * cm, CONTENT_W - 8.5 * cm]))
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p("附录 C. 口径与版本", st["h1"]))
    flow += bullets([
        "综合分 = 0.65×技术 + 0.35×事件；技术分 = 0.45×绝对规则 + 0.55×候选池排名分位；",
        "批次：一次生成写一条 runs（run_id、data_as_of、tradable_from、generated_at、source、diagnostics），"  # noqa: ISC004
        "条目写 items，证据写 evidence；",
        "跟踪：tradable_from 开盘等权买入 Top5，持有到下一批次入场日换仓；T+N 按 qfq 收盘；超额 = 个股 − 沪深300；",
        "显著性：日层面 NW（lag=horizon−1）+ Student-t + BH；有效独立样本 < 10 隐藏 p；",
        "产品口径以 deliverables/product_facts_20261210_20d.json 为准；论文只引用 docs/thesis_product_fact_source_v1.json 的 citable 条目。",
    ], st)
    flow.append(Spacer(1, 0.35 * cm))
    flow.append(table([
        ["版本", "日期", "变更"],
        ["v1.5", "2026-12-08", "13-Tab 版产品说明，保留最新交易日案例"],
        ["v2.0", "2026-12-11", "六工作区、四模式、对象护照六字段、示例家族链路、近 20 个交易日实测、架构/取舍/边界"],
    ], st, widths=[1.6 * cm, 2.6 * cm, CONTENT_W - 4.2 * cm]))
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p("免责声明：本项目仅用于技术学习与研究，所有输出均不构成投资建议。示例家族为虚构；"
                  "历史数据不代表未来表现；alpha 未证明。", st["small"]))

    doc = SimpleDocTemplate(
        str(OUT), pagesize=A4,
        leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.9 * cm, bottomMargin=1.9 * cm,
        title="AStockAgent 产品文档 v2.0", author="AStockAgent",
    )
    doc.build(flow, onFirstPage=on_page, onLaterPages=on_page)
    print(f"PDF -> {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    build()
