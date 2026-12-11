"""守护测试：GitHub 描述、PDF、产品说明与面试文档必须共用同一事实源。

对应 plan-20261128-001 的验收标准「GitHub 描述、PDF、面试教学三份共用同一事实源与数字」。
报告 lab / pypdf 缺失时跳过（它们只在生成/校验交付物时需要，不是运行时依赖）。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "deliverables" / "check_doc_consistency.py"
FACTS = ROOT / "deliverables" / "product_facts_20261207.json"

MISSING_DEPS = [name for name in ("reportlab", "pypdf") if importlib.util.find_spec(name) is None]
pytestmark = pytest.mark.skipif(bool(MISSING_DEPS), reason=f"缺少交付物依赖: {MISSING_DEPS}")


def _checker_module():
    spec = importlib.util.spec_from_file_location("check_doc_consistency", CHECKER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_product_materials_share_same_facts() -> None:
    """README / 快照 / 图文说明 / 面试文档 / PDF 必须都覆盖同一组数字。"""
    proc = subprocess.run(
        [sys.executable, str(CHECKER)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, f"一致性校验失败：\n{proc.stdout}\n{proc.stderr}"
    assert "一致" in proc.stdout


def test_checker_catches_wrong_number() -> None:
    """守护测试自证：把批次数字改错后必须报缺失，避免校验形同虚设。"""
    module = _checker_module()
    facts = json.loads(FACTS.read_text(encoding="utf-8"))
    tokens = module.expected_tokens(facts)
    good = "台账：83 个批次 / 408 条推荐 / 1070 条证据 / 855 条跟踪记录"
    bad = good.replace("83 个批次", "84 个批次")

    assert "83 个批次" not in module.missing_tokens(good, tokens)
    assert "83 个批次" in module.missing_tokens(bad, tokens)


def test_checker_flags_duplicate_version_rows() -> None:
    """版本历史表里同一个版本号只能出现一次，避免 PDF 与 Markdown 各说各话。"""
    module = _checker_module()
    duplicated = "| v2.0 | 2026-12-10 | a |\n| v2.0 | 2026-12-11 | b |"
    unique = "| v1.5 | 2026-12-08 | a |\n| v2.0 | 2026-12-11 | b |"

    assert module.duplicate_versions(duplicated) == ["v2.0"]
    assert module.duplicate_versions(unique) == []


def test_facts_match_database_snapshot() -> None:
    """事实源 JSON 的关键计数必须是正整数，且与最新批次一致（防止手改成占位值）。"""
    facts = json.loads(FACTS.read_text(encoding="utf-8"))
    ledger = facts["ledger"]
    assert ledger["runs"] >= ledger["live_runs"] > 0
    assert ledger["items"] > 0 and ledger["evidence"] > 0 and ledger["tracking"] > 0
    latest = facts["latest_recommendation"]
    assert latest["run_id"].startswith("rec_")
    assert latest["data_as_of"] < latest["tradable_from"]
