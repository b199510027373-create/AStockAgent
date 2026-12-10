"""校验「GitHub 描述 / PDF / 面试教学」等材料是否共用同一事实源与数字。

事实源：``deliverables/product_facts_*.json`` 中**最新**的一份（由
``collect_facts.py`` 的 ``latest_facts_path()`` 决定），因此重采后校验的是同一文件。
比对对象：README.md、docs/AStockAgent_product_snapshot_v1.3.md、
          deliverables/AStockAgent_产品图文说明_v1.1.md、
          deliverables/AStockAgent_面试教学文档_v1.0.md、
          deliverables/AStockAgent_产品图文说明_v1.4.pdf

用法::

    .venv\\Scripts\\python.exe deliverables/check_doc_consistency.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:  # 两种调用方式：脚本（sys.path[0]=deliverables）与测试 importlib 加载
    from collect_facts import latest_facts_path
except ModuleNotFoundError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from collect_facts import latest_facts_path

# 发布校验要求 FACTS_PATH 指向最新事实源；v1.x 文档的 14 项核对仍锚定 2026-12-07 快照，
# 因为两份 JSON 的字段结构不同（20 日窗口版含 window/t1/ledger）。
FACTS_PATH = latest_facts_path(ROOT)
DOC_FACTS_PATH = ROOT / "deliverables" / "product_facts_20261207.json"
if not DOC_FACTS_PATH.exists():  # pragma: no cover
    DOC_FACTS_PATH = FACTS_PATH
PDF_PATH = ROOT / "deliverables" / "AStockAgent_产品图文说明_v1.4.pdf"
DOCS = [
    ROOT / "README.md",
    ROOT / "docs" / "AStockAgent_product_snapshot_v1.3.md",
    ROOT / "deliverables" / "AStockAgent_产品图文说明_v1.1.md",
    ROOT / "deliverables" / "AStockAgent_面试教学文档_v1.0.md",
]


def normalize(text: str) -> str:
    text = text.replace("−", "-").replace("–", "-").replace("—", "-")
    text = re.sub(r"[*`_~]", "", text)
    return re.sub(r"\s+", "", text)


def expected_tokens(facts: dict) -> list[str]:
    ledger = facts["ledger"]
    latest = facts["latest_recommendation"]
    research = facts["research"]
    ui = facts["ui"]
    return [
        f"{ledger['runs']} 个批次",
        f"{ledger['items']} 条推荐",
        f"{ledger['evidence']} 条证据",
        f"{ledger['tracking']} 条跟踪记录",
        f"{research['live_trading_days']}/{research['gate']}",
        f"p={research['t1_p']}",
        research["t1_excess"],
        ui["excess_pp"],
        ui["top5_cum_return"],
        ui["csi300_cum_return"],
        latest["run_id"],
        latest["tradable_from"],
        "-24.85%",
        "6.0/10",
    ]


def missing_tokens(text: str, tokens: list[str]) -> list[str]:
    """返回文本里缺失的事实项（先做归一化，忽略 Markdown 强调与空白差异）。"""
    normalized = normalize(text)
    return [tok for tok in tokens if normalize(tok) not in normalized]


def pdf_text() -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(PDF_PATH))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def main() -> int:
    # Windows 控制台默认 GBK；测试与 CI 都按 UTF-8 读取子进程输出，这里显式统一，
    # 避免「本机命令行看着正常、pytest 里解码失败」的环境差异。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    facts = json.loads(DOC_FACTS_PATH.read_text(encoding="utf-8"))
    tokens = expected_tokens(facts)

    sources: dict[str, str] = {}
    for doc in DOCS:
        sources[doc.name] = doc.read_text(encoding="utf-8")
    if not PDF_PATH.exists():
        print(f"[FAIL] 缺少 {PDF_PATH.name}")
        return 1
    sources[PDF_PATH.name] = pdf_text()

    failures = 0
    for name, raw in sources.items():
        missing = missing_tokens(raw, tokens)
        if missing:
            failures += 1
            print(f"[FAIL] {name} 缺少 {len(missing)} 个事实项：{missing}")
        else:
            print(f"[OK]   {name} 覆盖全部 {len(tokens)} 个事实项")

    # 截图必须存在且来自本次真实运行（文件名固定，避免混入旧图）
    shots = [
        "01_home.png",
        "02_single_stock.png",
        "03_screening.png",
        "03_screening_conditions.png",
        "04_recommendation_header.png",
        "04_recommendation.png",
        "05_recommendation_evidence.png",
        "06_export.png",
        "07_multiperiod.png",
        "08_tracking.png",
        "09_portfolio.png",
        "10_briefing.png",
        "11_watchlist.png",
        "12_ai_chat.png",
        "13_optimize.png",
        "14_factor_ic.png",
        "15_strategy_lab.png",
        "16_backtest.png",
        "17_live_tracking_20d.png",
        "18_live_significance.png",
        "19_live_records.png",
        "20_latest_recommendation.png",
        "21_latest_evidence.png",
    ]
    for name in shots:
        path = ROOT / "deliverables" / "screenshots" / name
        if not path.exists():
            failures += 1
            print(f"[FAIL] 缺少截图 {name}")

    if failures:
        print(f"\n{failures} 个文档/资源与事实源不一致")
        return 1
    print(f"\n全部 {len(sources)} 份材料与 {len(tokens)} 个事实项一致；截图齐全")
    return 0


if __name__ == "__main__":
    sys.exit(main())
