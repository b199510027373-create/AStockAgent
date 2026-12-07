"""生成《AStockAgent 产品图文说明 v1.4》PDF。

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
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "deliverables" / "AStockAgent_产品图文说明_v1.4.pdf"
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
    canvas.drawString(2.0 * cm, 1.1 * cm, "AStockAgent 产品图文说明 v1.4 · 2026-12-07")
    canvas.drawRightString(A4[0] - 2.0 * cm, 1.1 * cm, f"第 {doc.page} 页")
    canvas.setStrokeColor(colors.HexColor("#dfe4ee"))
    canvas.setLineWidth(0.5)
    canvas.line(2.0 * cm, 1.5 * cm, A4[0] - 2.0 * cm, 1.5 * cm)
    canvas.restoreState()


def cover(st) -> list:
    flow = [Spacer(1, 2.2 * cm), p("AStockAgent", st["title"]), Spacer(1, 0.2 * cm)]
    flow.append(
        p("产品图文说明 v1.4", ParagraphStyle("t2", fontName="YaHei-Bold", fontSize=22, leading=30, textColor=BLUE))
    )
    flow.append(Spacer(1, 0.35 * cm))
    flow.append(p("本地优先的 A 股研究助手：真实界面 · 可复现自测 · 能力边界", st["subtitle"]))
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
                        "<b>阅读提示</b>：本文件截图来自 2026-12-01 与 2026-12-07 的真实运行界面；"
                        "「+20.78pp 超额」是 52 个批次的区间拼接、不计交易成本，<b>不是 alpha 证据</b>。"
                        "alpha 尚未证明，详见第 6 节（含 20 日实盘复盘）。",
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
        title="AStockAgent 产品图文说明 v1.4",
        author="AStockAgent",
    )
    flow: list = cover(st)

    # 1 定位
    flow.append(p("1. 定位与用户", st["h1"]))
    flow.append(
        p(
            "AStockAgent 是一个本地单用户的 A 股研究台：把「看单股 → 选股 → 每日推荐 → 跟踪 → 导出」"
            "串成可复现的研究流程。它不是投顾产品，不接券商、不自动下单，也不承诺收益。",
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
    ]:
        flow.append(p(title, st["h2"]))
        flow += bullets(items, st)

    # 2 结构
    flow.append(p("2. 产品结构：13 个 Tab", st["h1"]))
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
                ["分组", "Tab", "作用"],
                [
                    "看",
                    "单股 / 组合 / 简报 / 多周期",
                    "单股体检与 AI 点评、组合净值与相关性、自选简报、日/周/月/季与分钟 K 线",
                ],
                ["选", "选股 / 自选", "多条件过滤 49 只自选池并导出 CSV；维护 stocks.csv"],
                ["推", "每日推荐 / 推荐跟踪", "技术 65% + 事件 35% 生成 Top5；T+1/5/20 结算与显著性"],
                [
                    "研",
                    "参数优化 / 因子 IC / 策略实验室 / 回测",
                    "MA 网格 + 连续持仓 WF、11 因子 RankIC、多标的 WF、A 股规则回测",
                ],
            ],
            st,
            widths=[1.4 * cm, 6.2 * cm, CONTENT_W - 7.6 * cm],
        )
    )
    flow.append(Spacer(1, 0.25 * cm))
    flow.append(
        p(
            "分层原则：UI 只做装配；用例层统一返回 RunResult(run_id, status, payload, diagnostics)；"
            "SQLite 是事实源；统计只走 astock/stats.py；LLM 只解释，不参与排序。",
            st["small"],
        )
    )
    flow += shot("01_home.png", "图 1  首页：13 个 Tab（2026-12-01 真实界面，1680×1050）", st, max_h=6.6 * cm)

    # 3 工作流
    flow.append(p("3. 三个工作流", st["h1"]))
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
    flow.append(
        KeepTogether(
            [
                p("图 2  选股结果示例（2026-12-01，完整 49 行可在界面下载 CSV）", st["caption"]),
                table(
                    [
                        ["代码", "收盘", "MA5", "RSI", "MACD", "CCI", "VR", "PSY"],
                        ["600519.SH", "1481.06", "1472.6", "62.1", "28.965", "32.7", "227.1", "66.7"],
                        ["000001.SZ", "12.16", "12.3", "55.5", "0.179", "19.5", "123.9", "41.7"],
                        ["300750.SZ", "220", "213.5", "37.7", "-12.631", "-106.4", "87", "41.7"],
                        ["600036.SH", "42.34", "42.7", "45.7", "0.085", "-135.8", "108.8", "58.3"],
                        ["601318.SH", "56.2", "55.3", "63.6", "0.602", "92", "175.9", "58.3"],
                        ["000858.SZ", "71.98", "71.9", "45.5", "-0.293", "-67", "58.8", "41.7"],
                        ["600900.SH", "31.26", "31.5", "59.9", "0.533", "57.2", "99", "66.7"],
                        ["601012.SH", "10.98", "10.9", "43.3", "-0.163", "-50.5", "85.7", "33.3"],
                    ],
                    st,
                    widths=[2.4 * cm] + [(CONTENT_W - 2.4 * cm) / 7] * 7,
                ),
            ]
        )
    )
    flow.append(Spacer(1, 0.3 * cm))
    flow += shot(
        "03_screening_conditions.png", "图 3  选股条件：均线 / RSI / MACD / 量能等多条件组合", st, max_h=7.0 * cm
    )
    flow += shot(
        "04_recommendation_header.png",
        "图 4  每日推荐抬头：数据截止 2026-12-01、可成交 2026-12-02、生成时间 16:46",
        st,
        max_h=5.8 * cm,
    )
    flow += shot(
        "04_recommendation.png",
        "图 5  Top5 候选：中国平安 83.9 / 大全能源 80.6 / 长江电力 80.1 / 美的集团 78.7 / 中芯国际 78.3",
        st,
        max_h=9.2 * cm,
    )
    flow.append(p("工作流 C：证据、图表、跟踪与导出", st["h2"]))
    flow += bullets(
        [
            "证据链：每只候选 4–6 条，带日期与来源，可点原文；",
            "多周期：600519.SH 近 3 年单图叠加，状态行 725 根日线 / 周 155 / 月 37 / 季 13，前复权；",
            "推荐跟踪：点「刷新跟踪」，读组合净值（52 批 / 65 个交易日），再读折叠区的平均超额表；",
            "导出：下载 CSV/JSON，或「导出单批简报」生成单批 Markdown。",
        ],
        st,
    )
    flow += shot(
        "05_recommendation_evidence.png", "图 6  证据链：公告 / 研报 / 新闻 / 政策，带日期与来源", st, max_h=9.4 * cm
    )
    flow += shot("06_export.png", "图 7  导出：CSV 1.6 KB / JSON 70.4 KB，run_id 可回到批次", st, max_h=6.0 * cm)
    flow += shot(
        "07_multiperiod.png",
        "图 8  多周期 K 线：600519.SH 近 3 年、前复权、725 根日线（2023-12-04 ~ 2026-12-01）",
        st,
        max_h=9.2 * cm,
    )
    flow += shot(
        "08_tracking.png",
        "图 9  推荐跟踪：52 批 / 65 个交易日，Top5 +8.33% vs 沪深300 -12.45%（区间拼接，非 alpha）",
        st,
        max_h=10.2 * cm,
    )

    # 4 功能效果：一功能一图，全宽展示
    flow.append(PageBreak())
    flow.append(p("4. 功能效果：13 个 Tab 的真实输出", st["h1"]))
    flow.append(
        p(
            "每个功能一张整幅截图（不是缩略图），全部来自 2026-12-01 本机运行的同一套界面与数据；"
            "图注写这次点击后实际产生的数字。研究型三个 Tab 的结果同样来自界面实跑，"
            "参数与复核口径见 6.1。",
            st["body"],
        )
    )
    for caption, files in [
        (
            (
                "(1) 单股体检：600519.SH 截至 2026-12-01 收盘 1481.06，MA5/20/60 = 1472.6/1452.3/1352.4，"
                "RSI 62.1；AI 只陈述事实并给出不构成建议的免责声明"
            ),
            ["02_single_stock.png"],
        ),
        (
            (
                "(2) 组合分析：600519 40% + 601318 35% + 600900 25%，健康度 6.0/10，集中度 40%、前两大 75%，"
                "AI 给出 5 条结构性风险与约束前对比"
            ),
            ["09_portfolio.png"],
        ),
        (
            "(3) 自选简报：49 只技术面速览表（收盘 / MA / RSI / 状态）+ 横向对比 + 数据事实小结，数据日 2026-12-01",
            ["10_briefing.png"],
        ),
        (
            (
                "(4) 选股：上半部分是 MA/EMA/RSI/MACD/OBV/CCI/VR/PSY 八类条件，下半部分是点击「筛选」后的 49 行结果"
                "（收盘 / MA5 / RSI / MACD / CCI / VR / PSY），可下载 CSV"
            ),
            ["03_screening_conditions.png", "03_screening.png"],
        ),
        (
            "(5) 自选池：49 只代码即选股 / 简报 / 推荐的默认池，增删即时生效并回写 stocks.csv",
            ["11_watchlist.png"],
        ),
        (
            (
                "(6) AI 对话：函数调用 trace（kline 3.36s / kline2 1.18s / indicator 1.23s，含 MA/RSI/MACD/BOLL/ATR 数值）"
                "+ 日线 K 线图 + 图表导出（HTML/PNG）"
            ),
            ["12_ai_chat.png"],
        ),
        (
            "(7) 多周期：600519.SH 近 3 年 725 根日线叠加 MA5/20/60/120，状态行标注前复权与 2023-12-04 ~ 2026-12-01",
            ["07_multiperiod.png"],
        ),
        (
            (
                "(8) 每日推荐：抬头给出数据截止 2026-12-01、可成交 2026-12-02、生成 16:46；"
                "Top5 为中国平安 83.9 / 大全能源 80.6 / 长江电力 80.1 / 美的集团 78.7 / 中芯国际 78.3，附组合层约束"
            ),
            ["04_recommendation_header.png", "04_recommendation.png"],
        ),
        (
            "(9) 证据链：5 只候选 × 4–6 条公告 / 研报 / 新闻 / 政策，带日期与来源，可点原文",
            ["05_recommendation_evidence.png"],
        ),
        (
            "(10) 导出：CSV 1.6 KB / JSON 70.4 KB / run_id rec_20261201T164522_605abed8，可回到批次",
            ["06_export.png"],
        ),
        (
            (
                "(11) 推荐跟踪：52 批 / 65 个交易日，Top5 累计 +8.33% vs 沪深300 -12.45%，超额 +20.78pp"
                "（区间拼接、不计成本，非 alpha）"
            ),
            ["08_tracking.png"],
        ),
        (
            (
                "(12) 参数优化：3 年 6 组网格 + 5 窗口 Walk-forward；全样本最优 fast=3 / slow=10（夏普 -0.06），"
                "样本外累计 -6.74%、年化 -5.43%、回撤 -12.62%，基准 +4.49%、超额 -11.23%"
            ),
            ["13_optimize.png"],
        ),
        (
            (
                "(13) 因子 IC：49 只自选池、1 年、T+5，1760 行横截面、缺失率 0.0%、36 个 IC 日；"
                "11 个因子 BH 校正后均不显著（最强 Amihud p=0.1615，BH p=0.7213）"
            ),
            ["14_factor_ic.png"],
        ),
        (
            (
                "(14) 策略实验室：3 只标的 MACD 多标的 Walk-forward，各 5 个窗口；等权组合样本外 -1.65%，"
                "沪深300 +8.35%，超额 -10.00%"
            ),
            ["15_strategy_lab.png"],
        ),
        (
            (
                "(15) 回测：600519.SH MA5/20 三年 725 根日线、23 笔交易，500,000 → 375,773.75 元，"
                "累计 -24.85%、回撤 -36.01%、Alpha -12.08%，对比沪深300 +17.98%"
            ),
            ["16_backtest.png"],
        ),
    ]:
        flow.append(
            KeepTogether(
                [
                    p(caption, st["caption"]),
                    Image(str(_figure(files)), width=_geom(files)[0], height=_geom(files)[1]),
                ]
            )
        )

    # 5 架构
    flow.append(PageBreak())
    flow.append(p("5. 架构图", st["h1"]))
    flow += shot(
        "architecture.png", "图 18  逻辑架构：UI → 应用编排 → 领域能力 → 基础设施 → 外部服务", st, max_h=10.6 * cm
    )
    flow += bullets(
        [
            "用户层：Gradio Web UI，13 个 Tab；",
            "应用编排层：行情/图表、推荐编排、跟踪/研究、回测/优化、AI 对话；",
            "领域能力层：data/indicators、events、recommend、track、research、universe；",
            "基础设施层：TushareClient（trust_env=False 绕系统代理）、Parquet 缓存、LLM Client、配置与状态；",
            "外部服务：Tushare 代理（daily/stk_mins/anns_d/report_rc/research_report/npr/news/major_news）、DeepSeek API（只解释）。",
        ],
        st,
    )

    # 5 边界
    flow.append(PageBreak())
    flow.append(p("6. 能力边界：alpha 尚未证明", st["h1"]))
    flow.append(p("这是本产品的第一结论，也是所有演示必须先说的部分。", st["body"]))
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
    flow.append(p("6.1 数据源、已知缺口与复核", st["h2"]))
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
            "<b>不要</b>把缩小版、回填批次或合成标签结果当正式结论：回填批次事件分固定 50，只能检验技术分；"
            "论文侧 gate-thesis-005/006 未关闭，对外材料只能标「工作稿」。",
            st["body"],
        )
    )

    # 6.2 20 日实盘复盘
    flow.append(PageBreak())
    flow.append(p("6.2 20 日实盘复盘：2026-08-31 → 2026-12-07", st["h2"]))
    flow.append(
        p(
            "样本口径：实盘交易日 <b>20/20</b>（门槛已达标），live 推荐 48 批 / 228 条；"
            "技术分回填 35 批 / 175 条只进跟踪页、不进显著性检验。下面五张图全部来自同一台机器、同一份 SQLite 台账，"
            "每张都是整幅界面截图（非示意图）。",
            st["body"],
        )
    )
    flow += wide_shot(
        "17_live_tracking_20d.png",
        "图 10  推荐跟踪首屏：52 批 / 65 个交易日，Top5 等权 +8.33% vs 沪深300 -12.45%，超额 +20.78pp"
        "（区间拼接、不计成本，非 alpha 证据）",
        st,
    )
    flow += wide_shot(
        "18_live_significance.png",
        "图 11  平均超额表与显著性检验（含回填批次，重叠窗口）：T+1 Top2 +0.33% vs 其余 +0.07%，"
        "NW p=0.2756、BH p=0.5604 → 不显著；T+5/T+20 有效独立样本不足，p 值隐藏",
        st,
        width_cm=15.5,
    )
    flow += wide_shot(
        "19_live_records.png",
        "图 12  逐条记录（节选）：每个推荐日 × 5 只候选的 run_id、来源、排名、T+1 收益与超额，可逐行回溯",
        st,
        width_cm=17.0,
        crop=(0, 0, 1680, 560),
    )
    flow += wide_shot(
        "20_latest_recommendation.png",
        "图 13  最新一批实盘（2026-12-07）：五粮液 88.7 / 美的 82.9 / 中国平安 80.3 / 中芯国际 79.8 / 格力 79.4，"
        "数据截止 12-07、可成交 12-08、生成 16:46",
        st,
        width_cm=17.0,
        crop=(0, 0, 1680, 1180),
    )
    flow += wide_shot(
        "21_latest_evidence.png",
        "图 14  同一批证据链：5 只候选 4–6 条公告/研报/新闻/政策，带日期与来源；CSV 1.5 KB / JSON 69.9 KB",
        st,
        width_cm=17.0,
        crop=(0, 0, 1680, 900),
    )
    flow.append(
        p(
            "<b>20 日复盘结论</b>：样本达标只说明「可以开始检验」，不代表有效。T+1 的 Top2−其余 差值为 +0.23pp、"
            "NW p=0.5301，仍不显著；T+5/T+20 的有效独立样本分别只有 2.8 / 1.0，p 值按 ADR-006 隐藏。"
            "因此对外只能写「20 个实盘交易日、T+1 不显著、alpha 未证明」，不能把 +20.78pp 的跟踪超额当成策略有效。",
            st["body"],
        )
    )

    # 6 路线图
    flow.append(p("7. 路线图", st["h1"]))
    flow.append(
        table(
            [
                ["阶段", "内容", "状态"],
                ["已完成", "台账/契约/调度幂等/跟踪净值/无 alpha 横幅/板块规则/事件分校准", "2026-11"],
                ["本阶段", "产品图文说明、PDF、面试教学、GitHub 文案；真实截图与可复现自测", "2026-12-01"],
                [
                    "下一步",
                    "GitHub 密钥/历史清理（plan-20261201-002）；20 日复核已完成（T+1 不显著）；详情页百分比修复；生成/历史统一",
                    "待排期",
                ],
                [
                    "之后",
                    "数据健康夜间任务内嵌调度（plan-20261128-004，目标 2026-12-15）；扩因子前先修 PIT/统计",
                    "计划中",
                ],
            ],
            st,
            widths=[2.2 * cm, CONTENT_W - 4.4 * cm, 2.2 * cm],
        )
    )

    # 7 自测
    flow.append(PageBreak())
    flow.append(p("8. 可复现自测（2026-12-01 实测）", st["h1"]))
    flow.append(
        p(
            "环境：Windows 10/11，Python 3.13.5（.venv），Edge；.env 已配置 Tushare/DeepSeek。命令在仓库根目录执行。",
            st["small"],
        )
    )
    flow.append(
        table(
            [
                ["步骤", "操作 / 命令", "预期"],
                [
                    "T1 启动",
                    ".venv\\Scripts\\python.exe app.py；(Invoke-WebRequest http://127.0.0.1:7861 -UseBasicParsing).StatusCode",
                    "200；页面 13 个 Tab",
                ],
                ["T2 选股", "「选股」→「筛选」→「下载CSV」", "49 行数据；下载约 2.4 KB filtered_stocks.csv"],
                [
                    "T3 推荐",
                    "「每日推荐」→「加载最近一次（SQLite）」→ 展开证据链",
                    "抬头 2026-12-07 / 2026-12-08；run_id rec_20261207T164511_1f0fe7af",
                ],
                [
                    "T4 图表",
                    "「多周期」输入 600519.SH，近3年 / 单图叠加 / 日线，勾 MA5/20/60/120 →「生成图表」",
                    "状态行 725 根日线，前复权，2023-12-04 ~ 2026-12-07",
                ],
                ["T5 导出", "推荐页「下载结果（CSV / JSON）」→ 落盘核对", "csv 约 1.6 KB，json 约 70 KB"],
                [
                    "T6 回归",
                    "collect_facts.py → check_doc_consistency.py → capture_screenshots.py --only ... --fresh",
                    "OK；截图覆盖 01/02/03/04/05/06/07/08",
                ],
            ],
            st,
            widths=[1.8 * cm, 8.2 * cm, CONTENT_W - 10.0 * cm],
        )
    )

    # 8 口径
    flow.append(p("9. 数字口径与事实源", st["h1"]))
    flow += bullets(
        [
            "综合分 = 0.65 × 技术分 + 0.35 × 事件分；技术分为绝对规则分与横截面排名混合（0.45/0.55）；",
            "批次：一次生成写一条 runs（run_id、data_as_of、tradable_from、generated_at、source、diagnostics），条目写 items，证据写 evidence；",
            "跟踪：从 tradable_from 开盘等权买入 Top5，持有到下一批次入场日开盘换仓；T+N 按 qfq 收盘；超额 = 个股 - 沪深300；",
            "显著性：日期层面 NW（lag=horizon-1）+ Student-t + BH；有效独立样本 = 已结算交易日 / horizon，<10 隐藏 p；",
            "产品口径以 deliverables/product_facts_20261207.json 为准；论文只引用 docs/thesis_product_fact_source_v1.json 的 citable 条目。",
        ],
        st,
    )
    flow.append(Spacer(1, 0.4 * cm))
    flow.append(
        p("免责声明：本项目仅用于技术学习与研究，所有输出均不构成投资建议。股市有风险，投资需谨慎。", st["small"])
    )

    doc.build(flow, onFirstPage=on_page, onLaterPages=on_page)
    print(f"PDF -> {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    build()
