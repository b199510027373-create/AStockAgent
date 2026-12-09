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
        "hint": "600519.SH · 在研究区打开该对象\n对象",
    }


def test_state_problems_accepts_expected_prefill():
    assert e2e.state_problems(_passing_state(), "600519.SH") == []


def test_state_problems_reports_workspace_and_prefill_misses():
    state = _passing_state()
    state["active"] = ["ad-workspace-today"]
    state["code"] = ""
    state["command"] = "600519"
    state["hint"] = ""
    problems = e2e.state_problems(state, "600519.SH")
    assert len(problems) == 4
    assert any("工作区" in item for item in problems)
    assert any("单股代码框" in item for item in problems)
    assert any("命令面板内容" in item for item in problems)
    assert any("命令面板提示" in item for item in problems)


def test_evidence_viewport_height_clamps_page_height():
    assert e2e.evidence_viewport_height(None) == e2e.EVIDENCE_VIEWPORT_MIN_HEIGHT
    assert e2e.evidence_viewport_height(0) == e2e.EVIDENCE_VIEWPORT_MIN_HEIGHT
    assert e2e.evidence_viewport_height(float("nan")) == e2e.EVIDENCE_VIEWPORT_MIN_HEIGHT
    assert e2e.evidence_viewport_height(2000) == 2000
    assert e2e.evidence_viewport_height(99999) == e2e.EVIDENCE_VIEWPORT_MAX_HEIGHT


def test_code_selector_uses_stable_elem_id():
    assert e2e.RESEARCH_CODE_INPUT == "#ad-research-single-code textarea"
    # 断言完整选择器（不是子串）：JS 里少写 ` textarea` 时这里必须失败。
    assert f"document.querySelector('{e2e.RESEARCH_CODE_INPUT}')" in e2e._STATE_JS
    assert "__CODE_SELECTOR__" not in e2e._STATE_JS
    app_source = (e2e.REPO_ROOT / "app.py").read_text(encoding="utf-8")
    assert 'elem_id="ad-research-single-code"' in app_source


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
    assert manifest["viewport"]["width"] == e2e.EVIDENCE_VIEWPORT_WIDTH
    assert manifest["viewport"]["height"] >= e2e.EVIDENCE_VIEWPORT_MIN_HEIGHT
    assert manifest["prefill_elapsed_s"] >= 0


_FAKE_INSTANCES: list[_FakeCDP] = []


class _FakeCDP:
    """假 CDP：只回放 run() 需要的 DOM 快照，让断言失败分支可在无浏览器时覆盖。"""

    def __init__(self, url: str) -> None:
        self.url = url
        self.sent: list[tuple[str, object]] = []
        self.closed = False
        _FAKE_INSTANCES.append(self)

    def send(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        self.sent.append((method, params))
        return {}

    def eval_js(self, expression: str) -> object:
        if expression == e2e._COMMAND_RECT_JS:
            return {"x": 100.0, "y": 80.0}
        if "activeElement" in expression:
            return True
        if "const t = r ? r.querySelector('textarea')" in expression:
            return "600519.SH"
        return None

    def wait_for(self, expression: str, predicate, *, timeout: float) -> object:
        if expression == e2e._VISIBLE_COMMAND_JS:
            return True
        # 回车后研究区已激活，但代码框与提示都为空：触发退出码 3。
        return {
            "active": ["ad-workspace-research"],
            "code": "",
            "command": "600519.SH",
            "command_focused": True,
            "hint": "",
        }

    def click(self, x: float, y: float) -> None:
        pass

    def insert_text(self, text: str) -> None:
        pass

    def pump(self, seconds: float) -> None:
        pass

    def press_enter(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _run_with_fake_cdp(monkeypatch, tmp_path, capture) -> int:
    _FAKE_INSTANCES.clear()
    monkeypatch.setattr(e2e, "CDP", _FakeCDP)
    monkeypatch.setattr(e2e, "discover_app_url", lambda _url: "http://127.0.0.1:7862")
    monkeypatch.setattr(e2e, "wait_page_target", lambda _url: {"webSocketDebuggerUrl": "ws://fake"})
    monkeypatch.setattr(e2e, "_capture", capture)
    args = e2e.parse_args(["--app-url", "http://127.0.0.1:7862", "--out-dir", str(tmp_path)])
    return e2e.run(args)


def test_run_returns_exit_3_and_writes_failure_shot(monkeypatch, tmp_path):
    captured: list[Path] = []
    rc = _run_with_fake_cdp(monkeypatch, tmp_path, lambda _cdp, path: captured.append(path))
    assert rc == e2e.EXIT_ASSERTION
    assert captured == [e2e.REPO_ROOT / ".tmp" / "e2e-object-jump-failure.png"]
    assert _FAKE_INSTANCES and _FAKE_INSTANCES[-1].closed is True


def test_failure_shot_error_does_not_mask_assertion(monkeypatch, tmp_path):
    def boom(_cdp, _path):
        raise e2e.CDPError("诊断截图失败")

    rc = _run_with_fake_cdp(monkeypatch, tmp_path, boom)
    assert rc == e2e.EXIT_ASSERTION


def test_failure_shot_write_error_does_not_mask_assertion(monkeypatch, tmp_path):
    def boom(_cdp, _path):
        raise OSError("磁盘只读")

    rc = _run_with_fake_cdp(monkeypatch, tmp_path, boom)
    assert rc == e2e.EXIT_ASSERTION


def test_failure_shot_decode_error_does_not_mask_assertion(monkeypatch, tmp_path):
    def boom(_cdp, _path):
        raise ValueError("Invalid base64-encoded string")

    rc = _run_with_fake_cdp(monkeypatch, tmp_path, boom)
    assert rc == e2e.EXIT_ASSERTION
