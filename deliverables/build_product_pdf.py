"""生成《AStockAgent 产品图文说明 v1.5》PDF。

依赖：reportlab、Pillow；中文字体使用 Windows 自带的微软雅黑。
数据来自 deliverables/product_facts_20261207.json；截图来自 deliverables/screenshots/。

用法::

    .venv\\Scripts\\python.exe deliverables/build_product_pdf.py
"""

from __future__ import annotations

import json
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
OUT = ROOT / "deliverables" / "AStockAgent_产品图文说明_v1.5.pdf"
SHOTS = ROOT / "deliverables" / "screenshots"
FACTS = json.loads((ROOT / "deliverables" / "product_facts_20261207.json").read_text("utf-8"))

NAVY = colors.HexColor("#1f2a44")
BLUE = colors.HexColor("#3f5efb")
LIGHT = colors.HexColor("#eef2fb")
GREY = colors.HexColor("#5b6474")
CONTENT_W = A4[0] - 4 * cm


def register_fonts() -> None:
    pdfmetrics.registerFont(TTFont("YaHei", r"C:\Windows\Fonts\msyh.ttc", subfontIndex=0))
    pdfmetrics.registerFont(TTFont("YaHei-Bold", r"C:\Windows\Fonts\msyhbd.ttc", subfontIndex=0))
    pdfmetrics.registerFontFamily("YaHei", normal="YaHei", bold="YaHei-Bold")


def styles():
    getSampleStyleSheet()
    return {
        "title": ParagraphStyle("title", fontName="YaHei-Bold", fontSize=30, leading=38, textColor=NAVY),
        "subtitle": ParagraphStyle("subtitle", fontName="YaHei", fontSize=13, leading=20, textColor=GREY),
        "h1": ParagraphStyle(
            "h1", fontName="YaHei-Bold", fontSize=19, leading=26, textColor=NAVY, spaceBefore=6, spaceAfter=8
        ),
        "h2": ParagraphStyle(
            "h2", fontName="YaHei-Bold", fontSize=13, leading=19, textColor=BLUE, spaceBefore=10, spaceAfter=4
        ),
        "body": ParagraphStyle("body", fontName="YaHei", fontSize=10.2, leading=17),
        "bullet": ParagraphStyle("bullet", fontName="YaHei", fontSize=10.2, leading=17, leftIndent=14, bulletIndent=4),
        "small": ParagraphStyle("small", fontName="YaHei", fontSize=8.6, leading=13, textColor=GREY),
        "caption": ParagraphStyle(
            "caption", fontName="YaHei", fontSize=8.8, leading=13, textColor=GREY, alignment=TA_CENTER, spaceAfter=8
        ),
        "gcap": ParagraphStyle(
            "gcap", fontName="YaHei", fontSize=8.4, leading=12.5, textColor=NAVY, spaceBefore=2, spaceAfter=2
        ),
        "cell": ParagraphStyle("cell", fontName="YaHei", fontSize=8.8, leading=12.5),        "cellb": ParagraphStyle("cellb", fontName="YaHei-Bold", fontSize=8.8, leading=12.5),
        "covermeta": ParagraphStyle("covermeta", fontName="YaHei", fontSize=9.5, leading=16, textColor=GREY),
        "big": ParagraphStyle(
            "big", fontName="YaHei-Bold", fontSize=17, leading=22, textColor=colors.white, alignment=TA_CENTER
        ),
    }


def p(text: str, style) -> Paragraph:
    return Paragraph(text, style)


def bullets(items: list[str], st) -> list[Paragraph]:
    return [Paragraph(f"• {x}", st["bullet"]) for x in items]


def table(rows: list[list[str]], st, *, widths=None) -> Table:
    data = [[p(c, st["cellb"] if i == 0 else st["cell"]) for c in row] for i, row in enumerate(rows)]
    t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
    cmds = [
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cdd4e3")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 0), (-1, 0), LIGHT),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    for i in range(1, len(rows)):
        if i % 2 == 0:
            cmds.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#fafbfe")))
    t.setStyle(TableStyle(cmds))
    return t


def _trim(path: Path, pad: int = 10) -> Path:
    with PILImage.open(path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        px = rgb.load()
        xs: list[int] = []
        ys: list[int] = []
        for y in range(0, h, 2):
            for x in range(0, w, 2):
                r, g, b = px[x, y]
                if r < 245 or g < 245 or b < 245:
                    xs.append(x)
                    ys.append(y)
        if not xs:
            return path
        box = (max(0, min(xs) - pad), max(0, min(ys) - pad), min(w, max(xs) + pad), min(h, max(ys) + pad))
        out = path.with_name(f"{path.stem}_trim.png")
        rgb.crop(box).save(out)
        return out


def shot(name: str, caption: str, st, *, max_h: float = 11.0 * cm) -> list:
    path = SHOTS / name
    if not path.exists():
        path = ROOT / "deliverables" / name
    with PILImage.open(path) as im:
        w, h = im.size
    width = CONTENT_W
    height = width * h / w
    if height > max_h:
        height = max_h
        width = height * w / h
    return [Image(str(path), width=width, height=height), p(caption, st["caption"])]


def gallery(items: list[tuple[str, str]], st) -> list:
    """两列截图墙：每格图 + 说明，按比例缩放到 8.1cm 宽 / 6.4cm 高以内。"""
    cells = []
    for name, caption in items:
        path = SHOTS / name
        with PILImage.open(path) as im:
            w, h = im.size
        width = 8.1 * cm
        height = width * h / w
        if height > 6.4 * cm:
            height = 6.4 * cm
            width = height * w / h
        cells.append([Image(str(path), width=width, height=height), p(caption, st["gcap"])])

    rows = []
    for i in range(0, len(cells), 2):
        pair = list(cells[i : i + 2])
        if len(pair) == 1:
            pair.append([Spacer(1, 1), Spacer(1, 1)])
        rows.append(pair)
    t = Table(rows, colWidths=[CONTENT_W / 2, CONTENT_W / 2])
    t.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    return [t]


def wide_shot(
    name: str,
    caption: str,
    st,
    *,
    width_cm: float = CONTENT_W / cm,
    crop: tuple[int, int, int, int] | None = None,
) -> list:
    """整幅截图：按内容宽度铺满，必要时先裁掉空白区域。"""
    from io import BytesIO

    path = SHOTS / name
    image = PILImage.open(path).convert("RGB")
    if crop:
        image = image.crop(crop)
    buf = BytesIO()
    image.save(buf, format="PNG")
    buf.seek(0)
    width = width_cm * cm
    height = width * image.height / image.width
    return [
        Image(buf, width=width, height=height),
        p(caption, st["caption"]),
        Spacer(1, 0.35 * cm),
    ]


def _figure(files: list[str]) -> Path:
    """把同一功能的 1–2 张截图纵向拼成一张整幅图，避免小图。"""
    if len(files) == 1:
        path = SHOTS / files[0]
        return path if path.exists() else ROOT / "deliverables" / files[0]
    ims = []
    for name in files:
        path = SHOTS / name
        if not path.exists():
            path = ROOT / "deliverables" / name
        ims.append(PILImage.open(path).convert("RGB"))
    width = max(im.width for im in ims)
    gap = 24
    height = sum(im.height for im in ims) + gap * (len(ims) - 1)
    canvas = PILImage.new("RGB", (width, height), "white")
    y = 0
    for im in ims:
        canvas.paste(im, (0, y))
        y += im.height + gap
    out = SHOTS / ("_figure_" + "_".join(Path(n).stem for n in files) + ".png")
    canvas.save(out)
    return out


def _fit(files: list[str], max_h: float = 20.2 * cm) -> float:
    return _geom(files, max_h)[1]


def _geom(files: list[str], max_h: float = 20.2 * cm) -> tuple[float, float]:
    path = _figure(files)
    with PILImage.open(path) as im:
        w, h = im.size
    width = CONTENT_W
    height = width * h / w
    if height > max_h:
        height = max_h
        width = height * w / h
    return width, height


def on_page(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFont("YaHei", 8)
    canvas.setFillColor(GREY)
    canvas.drawString(2.0 * cm, 1.1 * cm, "AStockAgent 产品图文说明 v1.5 · 2026-12-07")
    canvas.drawRightString(A4[0] - 2.0 * cm, 1.1 * cm, f"第 {doc.page} 页")
    canvas.setStrokeColor(colors.HexColor("#dfe4ee"))
    canvas.setLineWidth(0.5)
    canvas.line(2.0 * cm, 1.5 * cm, A4[0] - 2.0 * cm, 1.5 * cm)
    canvas.restoreState()


def cover(st) -> list:
    flow = [Spacer(1, 2.2 * cm), p("AStockAgent", st["title"]), Spacer(1, 0.2 * cm)]
    flow.append(
        p("产品图文说明 v1.5", ParagraphStyle("t2", fontName="YaHei-Bold", fontSize=22, leading=30, textColor=BLUE))
    )
    flow.append(Spacer(1, 0.35 * cm))
    flow.append(p("本地优先的 A 股研究台：可追溯的推荐、证据与统计边界", st["subtitle"]))
    flow.append(Spacer(1, 1.4 * cm))
    flow.append(
        Table(
            [
                [p("83", st["big"]), p("408", st["big"]), p("1070", st["big"]), p("855", st["big"])],
                [
                    p("推荐批次", st["covermeta"]),
                    p("推荐条目", st["covermeta"]),
                    p("证据条目", st["covermeta"]),
                    p("跟踪记录", st["covermeta"]),
                ],
            ],
            colWidths=[CONTENT_W / 4] * 4,
            style=TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                    ("BACKGROUND", (0, 1), (-1, 1), LIGHT),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("TOPPADDING", (0, 0), (-1, 0), 12),
                    ("BOTTOMPADDING", (0, 0), (-1, 0), 8),
                    ("TOPPADDING", (0, 1), (-1, 1), 4),
                    ("BOTTOMPADDING", (0, 1), (-1, 1), 8),
                ]
            ),
        )
    )
    flow.append(Spacer(1, 1.2 * cm))
    flow.append(
        p(
            "数据时点：2026-12-07 16:46（Asia/Shanghai）<br/>"
            "台账：83 个批次 / 408 条推荐 / 1070 条证据 / 855 条跟踪记录<br/>"
            "最新批次：rec_20261207T164511_1f0fe7af · data_as_of 2026-12-07 · tradable_from 2026-12-08<br/>"
            "实盘样本：20/20 个交易日（T+1 门槛已达标，T+1 仍不显著）<br/>"
            "事实源：docs/AStockAgent_product_snapshot_v1.3.md + SQLite 台账",
            st["covermeta"],
        )
    )
    flow.append(Spacer(1, 0.9 * cm))
    flow.append(
        Table(
            [
                [
                    p(
                        "<b>阅读提示</b>：本文件截图来自 2026-12-07 的真实运行界面；"
                        "「+20.78pp 超额」是 52 个批次的区间拼接、不计交易成本，<b>不是 alpha 证据</b>。"
                        "alpha 尚未证明，详见第 6 节（含 20 日实盘复核）。",
                        st["body"],
                    )
                ]
            ],
            colWidths=[CONTENT_W],
            style=TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fff7e6")),
                    ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#e0b45c")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, -1), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ]
            ),
        )
    )
    flow.append(PageBreak())
    return flow




def docinfo(st) -> list:
    flow = [p("文档信息", st["h1"])]
    flow.append(
        table(
            [
                ["项目", "内容"],
                ["文档", "AStockAgent 产品图文说明 v1.5"],
                ["版本 / 日期", "v1.5 · 2026-12-08（数据时点 2026-12-07 16:46）"],
                ["适用对象", "A 股量化研究者、面试/答辩评审、需要复核口径的合作方"],
                ["范围", "产品定位、信息架构、核心工作流、最新交易日案例、系统架构、设计取舍、数据口径、可靠性、能力边界、路线图、复现步骤"],
                ["不包含", "收益承诺、投资建议、全 A 覆盖结论、云端多租户方案"],
                ["配套材料", "README.md、docs/AStockAgent_product_snapshot_v1.3.md、面试教学文档 v1.0、product_facts_20261207.json"],
                ["事实源", "SQLite 台账 data/astock.db + deliverables/product_facts_20261207.json"],
            ],
            st,
            widths=[3.2 * cm, CONTENT_W - 3.2 * cm],
        )
    )
    flow.append(Spacer(1, 0.5 * cm))
    flow.append(p("目录", st["h1"]))
    toc = [
        ["章节", "内容"],
        ["1", "定位与用户：解决什么、不做什么、成功标准"],
        ["2", "产品结构：13 个 Tab 与三层分工"],
        ["3", "核心工作流：启动、选股→推荐、证据→跟踪→导出"],
        ["4", "最新交易日案例：2026-12-07 一批推荐的完整链路"],
        ["5", "系统架构：UI / 用例 / 领域能力 / 基础设施 / 外部服务"],
        ["6", "关键设计取舍：为什么是本地、规则排序、SQLite 台账、PIT"],
        ["7", "能力边界：alpha 未证明、数据源与已知缺口"],
        ["8", "可靠性与运维：调度、幂等、缓存、降级、可观测性"],
        ["9", "路线图：已完成 / 本阶段 / 下一步 / 之后"],
        ["10", "复现与自测：5 条命令从零到导出"],
        ["附录 A", "13 个 Tab 的功能输出（真实截图）"],
        ["附录 B", "数据口径与事实源（公式、统计、版本历史）"],
    ]
    flow.append(table(toc, st, widths=[2.2 * cm, CONTENT_W - 2.2 * cm]))
    flow.append(Spacer(1, 0.4 * cm))
    flow.append(
        p(
            "阅读顺序建议：评审先读第 1、7 节建立预期，再看第 4 节的一个交易日；"
            "技术评审补第 5、6、8 节；需要复现时直接跳第 10 节。",
            st["small"],
        )
    )
    flow.append(PageBreak())
    return flow

def build() -> None:
    register_fonts()
    st = styles()
    doc = SimpleDocTemplate(
        str(OUT),
        pagesize=A4,
        leftMargin=2.0 * cm,
        rightMargin=2.0 * cm,
        topMargin=1.9 * cm,
        bottomMargin=1.9 * cm,
        title="AStockAgent 产品图文说明 v1.5",
        author="AStockAgent",
    )
    flow: list = cover(st)
    flow += docinfo(st)

    # 1 定位
    flow.append(p("1. 定位与用户", st["h1"]))
    flow.append(
        p(
            "AStockAgent 是一个本地单用户的 A 股研究台：把「看单股 → 选股 → 每日推荐 → 跟踪 → 导出」"
            "串成可复现、可追溯、可复核的研究流程。它不是投顾产品，不接券商、不自动下单，也不承诺收益。",
            st["body"],
        )
    )
    for title, items in [
        (
            "给谁用",
            [
                "每天要过一遍自选池、又不想在行情软件 / Excel / 新闻之间来回切的研究者；",
                "需要「推荐 + 证据 + 可追溯 run_id」而不是一句「买入」的量化初学者；",
                "面试 / 答辩场景，需要展示数据、打分、台账、统计、边界完整闭环的候选人。",
            ],
        ),
        (
            "解决什么",
            [
                "把行情、公告、研报、新闻、政策统一到一次推荐，并保留证据链与原文链接；",
                "用 SQLite 台账固定 run_id / data_as_of / tradable_from，回答「哪天推荐、按哪天数据、何时能买」；",
                "用 T+1/5/20 跟踪与显著性检验，明确告诉用户「现在还不能下结论」。",
            ],
        ),
        (
            "不做什么",
            [
                "不接入券商、不自动下单、不做资金分配建议；",
                "不承诺 alpha，不把回测或区间跟踪收益包装成「策略有效」；",
                "不做多用户与云端多租户；.env 与本地 data/ 不入库。",
            ],
        ),
        (
            "成功标准",
            [
                "同一 data_as_of 的推荐可被完整复算：run_id → 条目 → 证据 → 跟踪记录四层可对齐；",
                "任何收益数字都能说清口径（区间、成本、样本、显著性），且与能力边界一致；",
                "演示不依赖「记忆中的数字」：所有截图与表格都来自可重跑的界面与台账。",
            ],
        ),
    ]:
        flow.append(p(title, st["h2"]))
        flow += bullets(items, st)

    # 2 结构
    flow.append(p("2. 产品结构：13 个 Tab 与三层分工", st["h1"]))
    flow.append(
        p(
            "按使用频率分四组：看（单股 / 组合 / 简报 / 多周期）、选（选股 / 自选）、推（每日推荐 / 推荐跟踪）、"
            "研（参数优化 / 因子 IC / 策略实验室 / 回测）。",
            st["body"],
        )
    )
    flow.append(
        table(
            [
                ["分组", "Tab", "作用", "事实源"],
                ["看", "单股 / 组合 / 简报 / 多周期", "单股体检与 AI 点评、组合健康度、自选简报、多周期 K 线", "日线/指标缓存 + LLM 解释"],
                ["选", "选股 / 自选", "多条件过滤 49 只自选池并导出 CSV；维护 stocks.csv", "stocks.csv + 指标缓存"],
                ["推", "每日推荐 / 推荐跟踪", "技术 65% + 事件 35% 生成 Top5；T+1/5/20 结算与显著性", "SQLite 台账（runs/items/evidence/tracking）"],
                ["研", "参数优化 / 因子 IC / 策略实验室 / 回测", "MA 网格 + 连续持仓 WF、11 因子 RankIC、多标的 WF、A 股规则回测", "日线缓存 + 本地计算"],
            ],
            st,
            widths=[1.2 * cm, 5.4 * cm, CONTENT_W - 10.0 * cm, 3.4 * cm],
        )
    )
    flow.append(Spacer(1, 0.25 * cm))
    flow.append(
        p(
            "三层分工：UI 只做装配（Gradio）；用例层统一返回 RunResult(run_id, status, payload, diagnostics)；"
            "领域层负责数据、事件、推荐、跟踪、研究；SQLite 是事实源，统计只走 astock/stats.py；"
            "LLM 只解释，不参与排序。",
            st["small"],
        )
    )
    flow += shot("01_home.png", "图 1  首页：13 个 Tab 与全局面包屑（2026-12-07 真实界面）", st, max_h=6.2 * cm)

    # 3 工作流
    flow.append(p("3. 核心工作流", st["h1"]))
    flow.append(p("工作流 A：启动与日常", st["h2"]))
    flow += bullets(
        [
            "双击 start_app.bat，或 .venv\\Scripts\\python.exe app.py；浏览器打开 http://127.0.0.1:7861 ；",
            "交易日 16:40 自动生成推荐（ASTOCK_AUTO_RECOMMEND=0 可关）；也可单独运行 start_scheduler.bat；",
            "首次运行拉 49 只股票 3 年日线约 30–60 秒，之后走 cache/ 下的 parquet。",
        ],
        st,
    )
    flow.append(p("工作流 B：选股 → 每日推荐", st["h2"]))
    flow += bullets(
        [
            "「选股」勾选 MA5>MA20、RSI 30–70、MACD positive、VR 40–150 等条件，点「筛选」；",
            "结果表 49 行数据，含收盘 / MA5 / RSI / MACD / CCI / VR / PSY，可下载 CSV；",
            "「每日推荐」点「加载最近一次（SQLite）」，先读顶部横幅的样本状态，再核对数据截止 / 可成交 / run_id；",
            "5 只候选各带技术面、逻辑、催化、风险；展开证据链看公告 / 研报 / 新闻 / 政策原文。",
        ],
        st,
    )
    flow.append(p("工作流 C：证据、跟踪与导出", st["h2"]))
    flow += bullets(
        [
            "证据链：每只候选 3–9 条，带日期与来源，可点原文；",
            "多周期：600519.SH 近 3 年单图叠加，状态行 725 根日线 / 周 155 / 月 37 / 季 13，前复权；",
            "推荐跟踪：点「刷新跟踪」，先读组合净值（52 批 / 65 个交易日），再读折叠区的平均超额与显著性表；",
            "导出：下载 CSV/JSON，或「导出单批简报」生成单批 Markdown；两类文件都带 run_id。",
        ],
        st,
    )
    flow.append(
        p(
            "每个功能点开后的实际输出见附录 A；本节的三个工作流只用来说明顺序，不重复贴图。",
            st["small"],
        )
    )

    # 4 最新交易日案例
    flow.append(PageBreak())
    flow.append(p("4. 最新交易日案例：2026-12-07", st["h1"]))
    flow.append(
        p(
            "本节只保留最新一个交易日，用来把「数据 → 打分 → 推荐 → 证据 → 导出」走通一遍。"
            "它是产品能力的一个样本，不是收益证据；历史区间的统计与边界见第 7 节。",
            st["body"],
        )
    )
    flow.append(
        table(
            [
                ["字段", "值"],
                ["数据截止", "2026-12-07 收盘"],
                ["可成交起点", "2026-12-08 开盘"],
                ["生成时间 / 来源", "2026-12-07 16:46 / live"],
                ["run_id", "rec_20261207T164511_1f0fe7af"],
                ["候选池 / 输出", "49 只自选池 → 15 只候选 → Top5"],
                ["导出", "CSV 1.5 KB / JSON 69.9 KB，均带 run_id"],
            ],
            st,
            widths=[3.4 * cm, CONTENT_W - 3.4 * cm],
        )
    )
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(
        table(
            [
                ["排名", "代码", "名称", "行业", "综合", "技术", "事件", "20 日", "RSI"],
                ["1", "000858.SZ", "五粮液", "白酒", "88.7", "98.7", "70.1", "+2.8%", "67.1"],
                ["2", "000333.SZ", "美的集团", "家用电器", "82.9", "92.5", "65.1", "+5.5%", "62.9"],
                ["3", "601318.SH", "中国平安", "保险", "80.3", "96.9", "50.0", "+1.8%", "57.5"],
                ["4", "688981.SH", "中芯国际", "半导体", "79.8", "89.4", "62.0", "+16.7%", "57.4"],
                ["5", "000651.SZ", "格力电器", "家用电器", "79.4", "85.6", "67.9", "+4.9%", "63.6"],
            ],
            st,
            widths=[1.0 * cm, 2.2 * cm, 2.2 * cm, 2.0 * cm] + [1.6 * cm] * 5,
        )
    )
    flow.append(
        p(
            "读法：综合 = 0.65×技术 + 0.35×事件；技术分由绝对规则分与候选池排名混合（0.45/0.55），"
            "事件分来自公告/研报/新闻/政策的规则打分。五粮液技术分 98.7 但事件分仅 70.1，"
            "中芯国际 20 日 +16.7% 已属高波动区间——这些差异会直接体现在「风险」字段里。",
            st["small"],
        )
    )
    flow += shot(
        "20_latest_recommendation.png",
        "图 2  2026-12-07 推荐：抬头（数据截止 / 可成交 / 生成时间）+ Top5 技术面、逻辑、催化、风险 + 组合层约束",
        st,
        max_h=15.6 * cm,
    )
    flow += shot(
        "21_latest_evidence.png",
        "图 3  同一批次的证据链：5 只候选共 3–9 条，公告/研报/新闻/政策带日期与来源，底部为 CSV / JSON 导出",
        st,
        max_h=14.0 * cm,
    )
    flow.append(
        p(
            "同一 run_id 下，条目、证据、跟踪记录三层可逐条对齐；任一数字都能回到批次与原文。"
            "这也是「案例」与「营销截图」的区别：案例可复核，且允许被证伪。",
            st["body"],
        )
    )

    # 5 架构
    flow.append(PageBreak())
    flow.append(p("5. 系统架构", st["h1"]))
    flow.append(
        p(
            "五层：用户层（Gradio 13 Tab）→ 应用编排层（行情/图表、推荐编排、跟踪/研究、回测/优化、AI 对话）"
            "→ 领域能力层（data/indicators、events、recommend、track、research、universe）"
            "→ 基础设施层（TushareClient、Parquet 缓存、LLM Client、配置与状态）→ 外部服务（Tushare 代理、DeepSeek API）。",
            st["body"],
        )
    )
    flow += shot("architecture.png", "图 4  逻辑架构：数据方向 外部服务 → 基础设施 → 领域能力 → 应用编排 → UI", st, max_h=13.4 * cm)
    flow += bullets(
        [
            "依赖方向单向向下：领域层不 import UI，UI 不直接拼 SQL；",
            "推荐与跟踪共用 RunResult，生成路径与历史读取路径同一口径；",
            "LLM 只在应用层被调用，输入是结构化摘要，输出只进入叙述字段，不进入排序与分数。",
        ],
        st,
    )

    # 6 设计取舍
    flow.append(PageBreak())
    flow.append(p("6. 关键设计取舍", st["h1"]))
    flow.append(
        p(
            "这一节回答「为什么这么做」。每条取舍都给出代价，避免只讲优点。",
            st["body"],
        )
    )
    flow.append(
        table(
            [
                ["决策点", "选择", "理由", "代价 / 边界"],
                ["部署形态", "本地单用户 Gradio，不上云", "数据与密钥留在本机，零运维，评审可直接复跑", "无并发与权限体系，不适合多人协作"],
                ["排序", "规则打分（技术 65% + 事件 35%），LLM 只解释", "可复现、可审计、可逐因子归因", "语义理解弱于 LLM 排序；解释与排序解耦"],
                ["事实源", "SQLite 台账 + RunResult 单一入口", "run_id 贯穿生成/读取/跟踪，回答「哪天、按哪份数据」", "写路径必须幂等，历史迁移需兼容"],
                ["数据", "Tushare 单源 + Parquet 分区缓存 + 契约校验", "结构稳定、离线可复跑、缺列显式报错", "单点依赖；限流时只能 stale/failed"],
                ["防前视", "data_as_of / tradable_from + PIT 指数池", "时点语义清晰，回测与实盘同口径", "历史成分覆盖有限，跨版本行业未完全校准"],
                ["回测", "A 股规则（涨跌停/ST/板块/成本），无盘口冲击", "方向正确、可解释", "仍偏乐观，不能当实盘收益"],
                ["统计", "NW + Student-t + BH + 有效独立样本门槛", "避免把重叠窗口读成证据", "样本需求高，短期只能给「不显著」"],
                ["事件分校准", "规则标签网格搜索（153 条 / 51 case）", "可复现、可版本化", "标签非人工独立标注，不能证明有效性"],
            ],
            st,
            widths=[2.6 * cm, 4.6 * cm, 5.2 * cm, CONTENT_W - 12.4 * cm],
        )
    )
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p("6.1 架构决策记录（ADR）索引", st["h2"]))
    flow += bullets(
        [
            "ADR-002 契约层：BarFrame / EventFrame / Evidence / RecommendationRun 四类 schema，缺列显式报错；",
            "ADR-003 台账：runs / items / evidence / tracking 四表，生成与历史读取共用一条读路径；",
            "ADR-004 调度：锁、墙钟、幂等与补偿，状态机落 jobs 表；",
            "ADR-006 统计：NW + Student-t + BH，有效独立样本不足 10 时隐藏 p 值；",
            "ADR-007 PIT：指数成分与行业快照按历史时点取数，避免未来函数；",
            "ADR-008 回测：涨跌停、ST、板块、成本规则；ADR-010 研究语义：动作词退场、技术面强弱 + 分位。",
        ],
        st,
    )

    # 7 边界
    flow.append(PageBreak())
    flow.append(p("7. 能力边界：alpha 尚未证明", st["h1"]))
    flow.append(
        p(
            "这是本产品的第一结论，也是所有演示必须先说的部分。20/20 个交易日只说明「可以开始检验」，不等于有效。",
            st["body"],
        )
    )
    flow.append(
        table(
            [
                ["检查项", "2026-12-07 状态", "判读"],
                ["实盘样本", "20/20 个交易日（T+1 门槛已达标）", "门槛达标≠显著；T+1 仍不显著"],
                ["T+1 Top2-其余", "+0.23pp，NW p=0.5301（18 日结算）", "不显著"],
                ["T+5", "−0.15pp，有效独立样本 2.8（14 日结算）", "p 隐藏"],
                ["T+20", "+0.39pp，有效独立样本 1.0（3 日结算）", "p 隐藏"],
                ["跟踪净值", "52 批 / 65 日，+8.33% vs -12.45%，+20.78pp", "区间拼接、不计成本，非样本外 alpha"],
                ["事件分校准", "153 条 / 51 case，规则标签网格搜索", "排序先验，不是有效性证明"],
            ],
            st,
            widths=[3.6 * cm, 8.0 * cm, CONTENT_W - 11.6 * cm],
        )
    )
    flow.append(p("7.1 数据源、已知缺口与复核", st["h2"]))
    flow += bullets(
        [
            "数据源：单一 Tushare 代理（日线/分钟/公告/研报/新闻/政策/指数/日历），无备用源；失败显示 failed/degraded；",
            "股票池 49 只，结论不外推全 A；PIT 指数池只用于因子 IC 研究；",
            "行业：2021-12-13 前 SW2014 L1、之后 SW2021 L1，跨版本边界未精确校准；",
            "跟踪净值不含交易成本与隔夜跳空；回测无盘口/排队/冲击成本；",
            "推荐详情页存在「20 日 +295.00%」百分比重复放大缺陷（表格 +2.9% 正确），待修；",
            "推荐页「生成」与「历史读取」两条路径尚未完全统一；",
            "页面长时间不刷新会复用旧会话的进度条，重开页面即可正常回填；三个研究型 Tab 的截图均为重载后实跑结果。",
        ],
        st,
    )
    flow.append(
        p(
            "<b>复核（同一界面实跑）</b>：因子 IC 自选池 49 只 / 1 年 / T+5 → 36 个 IC 日、1760 个有效样本；"
            "最强 Amihud 非流动性 IC 0.0321（t=1.43，p=0.1615，BH p=0.7213），11 个因子在 BH 校正后均不显著；"
            "与「11 个技术因子无 BH 显著项」的既有结论一致。",
            st["small"],
        )
    )
    flow.append(
        p(
            "不要把缩小版、回填批次或合成标签结果当正式结论：回填批次事件分固定 50，只能检验技术分；"
            "论文侧 gate-thesis-005/006 未关闭，对外材料只能标「工作稿」。",
            st["small"],
        )
    )

    # 8 可靠性与运维
    flow.append(PageBreak())
    flow.append(p("8. 可靠性与运维", st["h1"]))
    flow.append(
        p(
            "研究台的可靠性不在「永不失败」，而在「失败可见、可重跑、可解释」。",
            st["body"],
        )
    )
    for title, items in [
        (
            "调度与幂等",
            [
                "交易日 16:40 自动生成；jobs 表记录 pending/running/success/stale/failed 与 attempts；",
                "同一 data_as_of 重跑按 run_id 去重/覆盖，避免同一天两条互相矛盾的推荐；",
                "心跳检查：连续两个交易日未运行触发告警（本地日志 + 页面提示）。",
            ],
        ),
        (
            "缓存与降级",
            [
                "Parquet 按数据集/日期分区；首跑 30–60 秒，之后命中缓存；",
                "数据缺失不静默补零：stale guard 拦截过期数据，UI 横幅显示 stale/degraded 代码；",
                "LLM 不可用时降级为规则叙述，排序不受影响（LLM 本就不参与排序）。",
            ],
        ),
        (
            "可观测与追溯",
            [
                "status_line 汇总「股票池 / 候选 / 耗时 / data_as_of / run_id」；",
                "diagnostics 记录 failed/stale/degraded、删除的脏数据条数与原因；",
                "导出文件与页面共用同一 run_id，出现分歧时可回到批次逐条比对。",
            ],
        ),
        (
            "备份与恢复",
            [
                "唯一事实源是 data/astock.db 与 data/recommendations/，建议每日复制到独立磁盘；",
                "当前未内置自动备份；数据库损坏时可用 JSON 归档重建最近批次，但历史跟踪需重新回填。",
            ],
        ),
    ]:
        flow.append(p(title, st["h2"]))
        flow += bullets(items, st)

    # 9 路线图
    flow.append(p("9. 路线图", st["h1"]))
    flow.append(
        table(
            [
                ["阶段", "内容", "状态"],
                ["已完成", "台账/契约/调度幂等/跟踪净值/无 alpha 横幅/板块规则/事件分校准", "2026-11"],
                ["本阶段", "产品图文说明、PDF、面试教学、GitHub 文案；真实截图与可复现自测", "2026-12"],
                ["下一步", "GitHub 密钥/历史清理（plan-20261201-002）；实盘到 20 日后复核（已完成，T+1 不显著）；详情页百分比修复；生成/历史统一", "待排期"],
                ["之后", "数据健康夜间任务内嵌调度（plan-20261128-004，目标 2026-12-15）；扩因子前先修 PIT/统计", "计划中"],
            ],
            st,
            widths=[2.2 * cm, CONTENT_W - 6.2 * cm, 4.0 * cm],
        )
    )

    # 10 自测
    flow.append(PageBreak())
    flow.append(p("10. 复现与自测（2026-12-07 实测）", st["h1"]))
    flow.append(
        p("环境：Windows 10/11、Python 3.13.5（.venv）、Edge；.env 已配置 Tushare/DeepSeek。命令在仓库根目录执行。", st["small"])
    )
    flow.append(
        table(
            [
                ["步骤", "操作 / 命令", "预期"],
                ["T1 启动", ".venv\\Scripts\\python.exe app.py；（Invoke-WebRequest http://127.0.0.1:7861 -UseBasicParsing).StatusCode", "200；页面 13 个 Tab"],
                ["T2 选股", "「选股」→ 勾选条件 →「筛选」→「下载 CSV」", "49 行数据；下载 filtered_stocks.csv"],
                ["T3 推荐", "「每日推荐」→「加载最近一次（SQLite）」→ 展开证据链", "抬头 2026-12-07 / 12-08；run_id rec_20261207T164511_1f0fe7af"],
                ["T4 图表", "「多周期」输入 600519.SH，近 3 年 / 单图叠加 →「生成图表」", "状态行 725 根日线，前复权，截至 2026-12-07"],
                ["T5 导出", "推荐页「下载结果（CSV / JSON）」→ 落盘核对", "csv 约 1.5 KB，json 约 70 KB"],
                ["T6 回归", "collect_facts.py → check_doc_consistency.py → capture_screenshots.py --only ... --fresh", "OK；截图覆盖 01–21"],
            ],
            st,
            widths=[2.0 * cm, 9.4 * cm, CONTENT_W - 11.4 * cm],
        )
    )
    flow.append(Spacer(1, 0.3 * cm))
    flow.append(p("复现产物", st["h2"]))
    flow += bullets(
        [
            "deliverables/product_facts_20261207.json：本次全部数字的唯一事实源；",
            "deliverables/screenshots/01–21：22 张真实界面截图，文件名与图注一一对应；",
            ".venv\\Scripts\\python.exe deliverables/check_doc_consistency.py → 5 份材料 / 14 个事实项一致；",
            ".venv\\Scripts\\python.exe deliverables/build_product_pdf.py → 本 PDF（v1.5，16 页）。",
        ],
        st,
    )

    # 附录 A 功能输出
    flow.append(PageBreak())
    flow.append(p("附录 A. 功能输出：13 个 Tab 的真实截图", st["h1"]))
    flow.append(
        p(
            "每格一张真实界面截图（不是缩略图），图注写这次点击后实际产生的数字；"
            "研究型三个 Tab 的结果来自重载后实跑，参数与复核口径见 7.1。",
            st["body"],
        )
    )
    flow += gallery(
        [
            (
                "02_single_stock.png",
                "(1) 单股体检：600519.SH 收盘 1481.06，MA5/20/60 = 1472.6/1452.3/1352.4，RSI 62.1；AI 只陈述事实",
            ),
            (
                "09_portfolio.png",
                "(2) 组合分析：600519 40% + 601318 35% + 600900 25%，健康度 6.0/10，集中度 40%、前两大 75%，AI 列风险",
            ),
            (
                "10_briefing.png",
                "(3) 自选简报：49 只技术面速览（收盘/MA/RSI/状态）+ 横向对比 + 数据事实小结",
            ),
            (
                "03_screening_conditions.png",
                "(4) 选股条件：MA/EMA/RSI/MACD/OBV/CCI/VR/PSY 八类过滤可组合",
            ),
            (
                "03_screening.png",
                "(5) 选股结果：默认条件下 49 行（收盘/MA5/RSI/MACD/CCI/VR/PSY），可下载 CSV",
            ),
            (
                "11_watchlist.png",
                "(6) 自选池：49 只代码即选股/简报/推荐的默认池，增删即时生效并回写 stocks.csv",
            ),
            (
                "12_ai_chat.png",
                "(7) AI 对话：函数调用 trace（kline/indicator）+ K 线图 + 结论，图表可导出 HTML/PNG",
            ),
            (
                "07_multiperiod.png",
                "(8) 多周期：600519.SH 近 3 年 725 根日线叠加 MA5/20/60/120，状态行标注前复权",
            ),
            (
                "20_latest_recommendation.png",
                "(9) 每日推荐（2026-12-07）：数据截止/可成交/生成时间 + Top5 + 组合层约束",
            ),
            (
                "21_latest_evidence.png",
                "(10) 证据链：5 只候选共 3–9 条，公告/研报/新闻/政策带日期与来源，可点原文",
            ),
            (
                "18_live_significance.png",
                "(11) 平均超额与显著性：T+1 Top2 +0.33% vs 其余 +0.07%（NW p=0.2756 / BH p=0.5604，不显著）",
            ),
            (
                "17_live_tracking_20d.png",
                "(12) 推荐跟踪：52 批 / 65 个交易日，Top5 +8.33% vs 沪深300 -12.45%，超额 +20.78pp（非 alpha）",
            ),
            (
                "16_backtest.png",
                "(13) 回测：600519.SH MA5/20 三年 725 根日线、23 笔交易，累计 -24.85%、回撤 -36.01%、Alpha -12.08%",
            ),
            (
                "13_optimize.png",
                "(14) 参数优化：全样本网格 + Walk-forward，全样本最优 fast=3/slow=10（夏普 -0.06），样本外累计 -6.74%",
            ),
            (
                "14_factor_ic.png",
                "(15) 因子 IC：11 因子 × T+5，49 只自选池，36 个 IC 日、1760 个有效样本；BH 校正后均不显著",
            ),
            (
                "15_strategy_lab.png",
                "(16) 策略实验室：3 只标的 MACD 多标的 Walk-forward，等权组合样本外 -1.65% vs 沪深300 +8.35%",
            ),
        ],
        st,
    )

    # 附录 B 口径
    flow.append(PageBreak())
    flow.append(p("附录 B. 数据口径与事实源", st["h1"]))
    flow += bullets(
        [
            "综合分 = 0.65 × 技术分 + 0.35 × 事件分；技术分为绝对规则分与横截面排名混合（0.45/0.55）；",
            "批次：一次生成写一条 runs（run_id、data_as_of、tradable_from、generated_at、source、diagnostics），条目写 items，证据写 evidence；",
            "跟踪：从 tradable_from 开盘等权买入 Top5，持有到下一批次入场日开盘换仓；T+N 按 qfq 收盘；超额 = 个股收益 − 沪深300；",
            "显著性：日期层面 NW（lag=horizon−1）+ Student-t + BH；有效独立样本 = 已结算交易日 / horizon，<10 隐藏 p；",
            "产品口径以 deliverables/product_facts_20261207.json 为准；论文只引用 docs/thesis_product_fact_source_v1.json 的 citable 条目。",
        ],
        st,
    )
    flow.append(Spacer(1, 0.4 * cm))
    flow.append(
        table(
            [
                ["版本", "日期", "变更"],
                ["v1.2", "2026-12-01", "13 Tab 功能画廊 + 整幅截图，首版图文说明"],
                ["v1.3", "2026-12-07", "事实源刷新到 2026-12-07，20 日实盘复核"],
                ["v1.4", "2026-12-07", "20 日复盘整幅截图（图 10–14）"],
                ["v1.5", "2026-12-08", "去旧案例、只保留最新交易日；新增文档信息/目录、设计取舍、可靠性；功能输出移入附录"],
            ],
            st,
            widths=[1.8 * cm, 2.6 * cm, CONTENT_W - 4.4 * cm],
        )
    )
    flow.append(Spacer(1, 0.5 * cm))
    flow.append(p("免责声明：本项目仅用于技术学习与研究，所有输出均不构成投资建议。股市有风险，投资需谨慎。", st["small"]))

    doc.build(flow, onFirstPage=on_page, onLaterPages=on_page)


if __name__ == "__main__":
    build()
