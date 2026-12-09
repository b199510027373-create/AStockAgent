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


def test_evidence_viewport_height_clamps_finite_page_height():
    assert e2e.evidence_viewport_height(2000) == 2000
    assert e2e.evidence_viewport_height(1450.9) == 1450
    assert e2e.evidence_viewport_height(99999) == e2e.EVIDENCE_VIEWPORT_MAX_HEIGHT


@pytest.mark.parametrize("value", [None, 0, -1, float("nan"), float("inf"), True, "2648"])
def test_evidence_viewport_height_rejects_unusable_height(value):
    # 旧实现会静默回退 1450，正好截出看不到代码框的图；这里必须显式失败。
    with pytest.raises(ValueError):
        e2e.evidence_viewport_height(value)


def test_visibility_problems_checks_both_inputs_are_inside_viewport():
    good = {
        "viewport": 2648,
        "command": {"top": 20.0, "bottom": 60.0},
        "code": {"top": 2400.0, "bottom": 2500.0},
    }
    assert e2e.visibility_problems(good, 2648) == []

    clipped = {
        "viewport": 1450,
        "command": {"top": 20.0, "bottom": 60.0},
        "code": {"top": 1400.0, "bottom": 1600.0},
    }
    problems = e2e.visibility_problems(clipped, 1450)
    assert len(problems) == 1
    assert "研究区代码框" in problems[0]

    assert e2e.visibility_problems(None, 2648)
    assert e2e.visibility_problems({"command": None, "code": None}, 2648)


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


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n"), "截图不是 PNG"
    assert data[12:16] == b"IHDR", "PNG 缺少 IHDR"
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def test_committed_screenshot_is_a_real_png():
    png = e2e.DEFAULT_OUT_DIR / "e2e-object-jump.png"
    assert png.is_file(), f"证据截图未归档：{png}"
    data = png.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n"), "截图不是 PNG"
    assert len(data) > 10_000, "截图过小，疑似占位文件"

    manifest = json.loads((e2e.DEFAULT_OUT_DIR / "e2e-object-jump.json").read_text(encoding="utf-8"))
    width, height = _png_size(png)
    # 不信任清单的自述：PNG 实际尺寸必须与清单一致，且真的高于旧 1450 视口。
    assert width == e2e.EVIDENCE_VIEWPORT_WIDTH
    assert height == manifest["viewport"]["height"]
    assert e2e.EVIDENCE_VIEWPORT_MIN_HEIGHT < height <= e2e.EVIDENCE_VIEWPORT_MAX_HEIGHT


def test_committed_manifest_records_the_assertion():
    manifest_path = e2e.DEFAULT_OUT_DIR / "e2e-object-jump.json"
    assert manifest_path.is_file(), f"运行清单未归档：{manifest_path}"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["object"] == e2e.DEFAULT_OBJECT
    assert manifest["after"]["active"] == ["ad-workspace-research"]
    assert manifest["after"]["code"] == manifest["object"]
    assert manifest["screenshot"] == "e2e-object-jump.png"
    assert manifest["viewport"]["width"] == e2e.EVIDENCE_VIEWPORT_WIDTH
    assert e2e.EVIDENCE_VIEWPORT_MIN_HEIGHT <= manifest["viewport"]["height"] <= e2e.EVIDENCE_VIEWPORT_MAX_HEIGHT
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

    def eval_js(self, expression: str, **kwargs: object) -> object:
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


class _SuccessCDP(_FakeCDP):
    """通过路径：页面 2648 高，resize 后 DOM 复核与视口检查都通过。"""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.page_height: object = 2648
        self.viewport_height = e2e.EVIDENCE_VIEWPORT_MIN_HEIGHT
        self.resize_heights: list[int] = []

    def send(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        if method == "Emulation.setDeviceMetricsOverride" and isinstance(params, dict):
            self.resize_heights.append(int(params["height"]))
            self.viewport_height = int(params["height"])
        return super().send(method, params)

    def eval_js(self, expression: str, **kwargs: object) -> object:
        if expression == e2e._PAGE_HEIGHT_JS:
            return self.page_height
        if expression == e2e._STATE_JS:
            # 与 wait_for 的 pre-resize 快照区分：清单 after 必须来自 resize 后重读。
            return {**_passing_state(), "snapshot": "post-resize"}
        if expression == e2e._VISIBILITY_JS:
            return {
                "viewport": self.viewport_height,
                "command": {"top": 10.0, "bottom": 50.0, "height": 40.0},
                "code": {"top": 1200.0, "bottom": 1300.0, "height": 100.0},
            }
        return super().eval_js(expression, **kwargs)

    def wait_for(self, expression: str, predicate, *, timeout: float) -> object:
        if expression == e2e._VISIBLE_COMMAND_JS:
            return True
        return {**_passing_state(), "snapshot": "pre-resize"}


class _UnreadableHeightCDP(_SuccessCDP):
    def eval_js(self, expression: str, **kwargs: object) -> object:
        if expression == e2e._PAGE_HEIGHT_JS:
            return None
        return super().eval_js(expression, **kwargs)


class _HeightExceptionCDP(_SuccessCDP):
    def eval_js(self, expression: str, **kwargs: object) -> object:
        if expression == e2e._PAGE_HEIGHT_JS:
            raise e2e.CDPError("Runtime.evaluate 异常：高度脚本崩溃")
        return super().eval_js(expression, **kwargs)


class _ClippedCodeCDP(_SuccessCDP):
    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.page_height = 1450

    def eval_js(self, expression: str, **kwargs: object) -> object:
        if expression == e2e._VISIBILITY_JS:
            return {
                "viewport": self.viewport_height,
                "command": {"top": 10.0, "bottom": 50.0, "height": 40.0},
                "code": {"top": 1500.0, "bottom": 1700.0, "height": 200.0},
            }
        return super().eval_js(expression, **kwargs)


def _run_with_fake_cdp(monkeypatch, tmp_path, capture, fake_cls=_FakeCDP) -> int:
    _FAKE_INSTANCES.clear()
    monkeypatch.setattr(e2e, "CDP", fake_cls)
    monkeypatch.setattr(e2e, "discover_app_url", lambda _url: "http://127.0.0.1:7862")
    monkeypatch.setattr(e2e, "wait_page_target", lambda _url: {"webSocketDebuggerUrl": "ws://fake"})
    monkeypatch.setattr(e2e, "_capture", capture)
    args = e2e.parse_args(["--app-url", "http://127.0.0.1:7862", "--out-dir", str(tmp_path)])
    return e2e.run(args)


def test_run_success_records_resized_viewport_and_rechecks_dom(monkeypatch, tmp_path):
    captured: list[Path] = []
    rc = _run_with_fake_cdp(
        monkeypatch, tmp_path, lambda _cdp, path: captured.append(path), _SuccessCDP
    )
    assert rc == e2e.EXIT_OK
    fake = _FAKE_INSTANCES[-1]
    assert isinstance(fake, _SuccessCDP)
    manifest = json.loads((tmp_path / "e2e-object-jump.json").read_text(encoding="utf-8"))
    # 视口必须真的从 1450 撑到页面高度；删掉 resize 或写死 1450 时这三条都会失败。
    assert fake.resize_heights == [e2e.EVIDENCE_VIEWPORT_MIN_HEIGHT, 2648]
    assert fake.viewport_height == 2648
    assert manifest["viewport"] == {"width": e2e.EVIDENCE_VIEWPORT_WIDTH, "height": 2648}
    # 清单里的 after 必须来自 resize 后的重读，而不是 resize 前的 wait_for 快照。
    assert manifest["after"]["snapshot"] == "post-resize"
    assert captured and captured[0].name == "e2e-object-jump.png"


def test_run_returns_exit_3_when_page_height_is_unreadable(monkeypatch, tmp_path):
    rc = _run_with_fake_cdp(monkeypatch, tmp_path, lambda _cdp, _path: None, _UnreadableHeightCDP)
    assert rc == e2e.EXIT_ASSERTION
    assert not (tmp_path / "e2e-object-jump.json").exists()


def test_run_returns_exit_3_when_height_script_raises(monkeypatch, tmp_path):
    rc = _run_with_fake_cdp(monkeypatch, tmp_path, lambda _cdp, _path: None, _HeightExceptionCDP)
    assert rc == e2e.EXIT_ASSERTION
    assert not (tmp_path / "e2e-object-jump.json").exists()


def test_run_returns_exit_3_when_code_box_is_outside_viewport(monkeypatch, tmp_path):
    rc = _run_with_fake_cdp(monkeypatch, tmp_path, lambda _cdp, _path: None, _ClippedCodeCDP)
    assert rc == e2e.EXIT_ASSERTION
    assert not (tmp_path / "e2e-object-jump.json").exists()


def test_visibility_js_uses_the_stable_code_selector():
    assert f"document.querySelector('{e2e.RESEARCH_CODE_INPUT}')" in e2e._VISIBILITY_JS
    assert "__CODE_SELECTOR__" not in e2e._VISIBILITY_JS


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
