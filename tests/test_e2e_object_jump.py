"""``tools/e2e_object_jump.py`` 的自检与归档证据完整性。

真实浏览器路径需要应用 + headless Chrome，由脚本手动/发布前执行；这里覆盖无需浏览器的
断言逻辑、退出码契约，以及截图与运行清单是否真的随仓库归档（防止证据只留在临时 worktree）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import e2e_object_jump as e2e


def _passing_state() -> dict[str, object]:
    return {
        "active": ["ad-workspace-research"],
        "code": "600519.SH",
        "command": "600519.SH",
        "command_focused": False,
        "hint": "<div>贵州茅台</div>",
    }


def test_state_problems_accepts_expected_prefill():
    assert e2e.state_problems(_passing_state(), "600519.SH") == []


def test_state_problems_reports_workspace_and_prefill_misses():
    state = _passing_state()
    state["active"] = ["ad-workspace-today"]
    state["code"] = ""
    state["command"] = "600519"
    problems = e2e.state_problems(state, "600519.SH")
    assert len(problems) == 3
    assert any("工作区" in item for item in problems)
    assert any("单股代码框" in item for item in problems)
    assert any("命令面板" in item for item in problems)


def test_script_uses_real_events_not_synthetic_keydown():
    source = Path(e2e.__file__).read_text(encoding="utf-8")
    assert "KeyboardEvent" not in source
    assert "dispatchEvent" not in source
    assert "Input.dispatchMouseEvent" in source
    assert "Input.insertText" in source
    assert "Input.dispatchKeyEvent" in source


def test_default_out_dir_is_archived_inside_repo():
    assert e2e.DEFAULT_OUT_DIR == e2e.REPO_ROOT / "deliverables" / "screenshots" / "advisor-shell"


def test_exit_codes_are_distinct():
    codes = {e2e.EXIT_OK, e2e.EXIT_ERROR, e2e.EXIT_PRECONDITION, e2e.EXIT_ASSERTION}
    assert len(codes) == 4


def test_discover_app_url_rejects_unreachable_explicit_url(monkeypatch):
    monkeypatch.setattr(e2e, "_is_gradio_app", lambda _url: False)
    with pytest.raises(e2e.PreconditionError):
        e2e.discover_app_url("http://127.0.0.1:1")


def test_committed_screenshot_is_a_real_png():
    png = e2e.DEFAULT_OUT_DIR / "e2e-object-jump.png"
    assert png.is_file(), f"证据截图未归档：{png}"
    data = png.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n"), "截图不是 PNG"
    assert len(data) > 10_000, "截图过小，疑似占位文件"


def test_committed_manifest_records_the_assertion():
    manifest_path = e2e.DEFAULT_OUT_DIR / "e2e-object-jump.json"
    assert manifest_path.is_file(), f"运行清单未归档：{manifest_path}"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["object"] == e2e.DEFAULT_OBJECT
    assert manifest["after"]["active"] == ["ad-workspace-research"]
    assert manifest["after"]["code"] == manifest["object"]
    assert manifest["screenshot"] == "e2e-object-jump.png"
    assert manifest["prefill_elapsed_s"] >= 0
