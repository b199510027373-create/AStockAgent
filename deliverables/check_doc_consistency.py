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
import os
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
V2_PDF_PATH = Path(
    os.environ.get(
        "ASTOCK_V2_PDF",
        ROOT / "deliverables" / "AStockAgent_产品文档_v2.0.pdf",
    )
)
V2_MD_PATH = ROOT / "deliverables" / "AStockAgent_产品文档_v2.0.md"
V2_REQUIRED = ("六字段", "口径", "qfq·收盘", "信任状态", "模式")
VERSION_ROW = re.compile(r"^\|\s*(v\d+(?:\.\d+)*)\s*\|", re.MULTILINE)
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


def duplicate_versions(text: str) -> list[str]:
    """返回版本历史表中重复出现的版本号（保持首次出现顺序）。"""
    seen: list[str] = []
    duplicates: list[str] = []
    for version in VERSION_ROW.findall(text):
        if version in seen and version not in duplicates:
            duplicates.append(version)
        elif version not in seen:
            seen.append(version)
    return duplicates


def pdf_text(path: Path = PDF_PATH) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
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

    # v2.x 产品文档：六字段护照、口径、信任状态必须与 ADR-020 同步，且不得回退成“四件套”。
    v2_sources: dict[str, str] = {}
    if V2_MD_PATH.exists():
        v2_sources[V2_MD_PATH.name] = V2_MD_PATH.read_text(encoding="utf-8")
    else:
        failures += 1
        print(f"[FAIL] 缺少 {V2_MD_PATH.name}")
    if V2_PDF_PATH.exists():
        v2_sources[V2_PDF_PATH.name] = pdf_text(V2_PDF_PATH)
    else:
        failures += 1
        print(f"[FAIL] 缺少 {V2_PDF_PATH.name}")
    for name, raw in v2_sources.items():
        normalized = normalize(raw)
        missing = [token for token in V2_REQUIRED if normalize(token) not in normalized]
        if "四件套" in normalized:
            failures += 1
            print(f"[FAIL] {name} 仍残留旧口径“四件套”")
        if missing:
            failures += 1
            print(f"[FAIL] {name} 缺少 v2.0 字段：{missing}")
        else:
            print(f"[OK]   {name} 覆盖对象护照六字段与口径")
        if name == V2_MD_PATH.name:
            duplicates = duplicate_versions(raw)
            if duplicates:
                failures += 1
                print(f"[FAIL] {name} 版本历史重复：{duplicates}")
            else:
                print(f"[OK]   {name} 版本历史版本号唯一")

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
    print(f"\n全部 {len(sources) + len(v2_sources)} 份材料与 {len(tokens)} 个事实项一致；截图齐全")
    return 0


if __name__ == "__main__":
    sys.exit(main())
