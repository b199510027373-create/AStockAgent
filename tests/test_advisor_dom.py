"""Advisor Shell 六画布可见性的 DOM 级回归测试。

评审 rev-20261209-002 的 P2：互斥可见性此前只有 Python 侧「脚本字符串包含
ad-workspace-on」的静态断言，唯一行为证据是手工 CDP 截图。这里用仓库既有的
CDP 基建（tests/smoke/agent_ui）驱动真实无头浏览器，点击顶栏、在命令面板输入
并回车，直接断言 DOM 的 ``ad-workspace-on`` 类与单股代码框的值。

不引入 Playwright：本机与 CI 都已有 Chrome/Edge，CDP 与 websocket-client 已在
requirements-dev.txt 中锁定，满足「Playwright 或等价 DOM 自动化」。

运行方式::

    python -m pytest tests/test_advisor_dom.py -q

默认不进主 CI（ui marker），由 .github/workflows/agent-ui-smoke.yml 的
advisor-dom-e2e job 每晚跑一次。找不到浏览器时 skip，不误伤开发机。
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "tests" / "smoke" / "agent_ui" / ".workdir" / "advisor-dom"


class AdvisorPage:
    """一个已启动的 Advisor Shell 页面 + 无头浏览器会话。"""

    def __init__(self, cdp, url: str, workdir: Path) -> None:
        self.cdp = cdp
        self.url = url
        self.workdir = workdir
        self._shot_no = 0

    def open(self) -> None:
        """重新加载页面，回到初始 today 工作区（每个用例互不继承状态）。"""
        self.cdp.navigate(self.url)
        self.cdp.wait_for("document.readyState === 'complete'", timeout=60)
        self.cdp.wait_for(
            "document.querySelectorAll('#ad-workspaces input').length === 6",
            timeout=60,
        )
        self.cdp.wait_for(
            "document.querySelectorAll('.ad-workspace-on').length === 1",
            timeout=30,
        )
        self.wait_settled()

    def wait_settled(self, *, timeout: float = 30.0) -> None:
        """等首屏 Gradio 队列/遮罩结束，避免单次点击被 loading 层吃掉。

        探针确认首屏加载时会出现 ``.eta-bar`` / ``.progress-text`` 进度遮罩
        （Gradio 6 的 queue 状态），它可能在「6 个单选已挂载」之后才出现，
        所以不能只等元素挂载。这里同时要求遮罩消失并留一帧余量。
        """
        self.cdp.wait_for(
            "document.querySelectorAll('#ad-workspaces input').length === 6"
            " && document.querySelectorAll('.ad-workspace-on').length === 1"
            " && !document.querySelector('.eta-bar')"
            " && !document.querySelector('.progress-text')",
            timeout=timeout,
        )
        time.sleep(0.2)

    def click(self, expression: str) -> None:
        """expression 返回目标元素；滚动到视口后触发 DOM click。

        刷新后 Gradio 组件是异步挂载的：先等目标出现，避免 CI 上把
        「还没渲染」误判成「不存在」（本地快、CI 慢会稳定复现）。
        树目录是 Gradio Button（服务端回调），用 DOM click 可绕开
        坐标点击被 loading 遮罩/隐藏 radio 干扰的问题。
        """
        self.cdp.wait_for(f"!!({expression})", timeout=15)
        if "ad-tree-" in expression:
            # 树目录是 Gradio Button；坐标点击可能被隐藏 radio/遮罩干扰。
            self.cdp.eval(
                "(() => {"
                f"const el = {expression};"
                "el.scrollIntoView({block: 'center', inline: 'center'});"
                "el.click();"
                "return 'ok';"
                "})()"
            )
            return
        rect = self.cdp.eval(
            "(() => {"
            f"const el = {expression};"
            "if (!el) return null;"
            "el.scrollIntoView({block: 'center', inline: 'center'});"
            "const r = el.getBoundingClientRect();"
            "return {x: r.x + r.width / 2, y: r.y + r.height / 2};"
            "})()"
        )
        assert rect, f"未找到可点击元素: {expression}"
        for event in ("mousePressed", "mouseReleased"):
            self.cdp.call(
                "Input.dispatchMouseEvent",
                type=event,
                x=rect["x"],
                y=rect["y"],
                button="left",
                clickCount=1,
            )

    def click_and_wait(self, expression: str, condition: str, *, timeout: float = 20.0) -> None:
        """等首屏稳定后只点一次，再长等待 condition；不重试点击本身。

        旧实现会「点一下→等 4 秒」循环 6 次：条件慢于 4 秒时会重复触发
        change 回调，也分不清「没点到」与「状态没到」。现在遮罩由
        :meth:`wait_settled` 负责，点击只发一次，条件给足 20 秒。
        """
        self.wait_settled()
        self.click(expression)
        self.cdp.wait_for(condition, timeout=timeout)

    def press_enter(self) -> None:
        for event in (
            {"type": "rawKeyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
            {"type": "char", "text": "\r", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
            {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        ):
            self.cdp.call("Input.dispatchKeyEvent", **event)

    def screenshot(self, name: str) -> Path:
        self._shot_no += 1
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        path = EVIDENCE_DIR / f"{self._shot_no:02d}-{name}.png"
        self.cdp.screenshot(path)
        return path


def _browser_or_skip() -> str:
    """环境缺 Chrome/Edge 时 skip；显式 ``AGENT_SMOKE_BROWSER`` 指错仍报错。"""
    from tests.smoke.agent_ui import run_smoke

    browser_path = run_smoke.find_browser_optional()
    if not browser_path:
        pytest.skip("未找到 Chrome/Edge，跳过 Advisor DOM 测试（nightly job 会跑）")
    return browser_path


@pytest.fixture(scope="module")
def advisor_page() -> AdvisorPage:
    from tests.smoke.agent_ui.cdp import CDP, page_target
    from tests.smoke.agent_ui.run_smoke import (
        _start,
        _stop,
        pick_free_port,
        wait_debug_endpoint,
    )

    browser_path = _browser_or_skip()

    import app as app_module

    original_single = app_module.single
    # 真实取数/模型调用不属于本用例的关注点；返回确定性假值，让回调链路快速落地。
    # 图表返回真实 go.Figure，主题切换后的 .ad-chart-stale 提示才有图可挂。
    # 第 4 个参数是会话 id（单用户私密版的凭证隔离），DOM 用例不关心它
    def fake_single(code, mode="basic", theme="light", _session_id=""):
        return f"**{code}** 的确定性假数据", app_module._blank_figure("测试图", theme), "假形态"

    app_module.single = fake_single

    port = pick_free_port()
    debug_port = pick_free_port()
    workdir = Path(tempfile.mkdtemp(prefix="advisor-dom-"))
    from astock import ledger as ledger_module

    original_db = ledger_module.DB_PATH
    ledger_module.DB_PATH = workdir / "ledger.db"
    browser = None
    cdp = None
    try:
        app_module.app.launch(
            server_port=port,
            prevent_thread_lock=True,
            quiet=True,
            share=False,
            head=app_module.advisor_js(),
            theme=app_module.advisor_theme(),
            css=app_module.advisor_css(),
        )
        browser = _start(
            [
                browser_path,
                "--headless=new",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--no-default-browser-check",
                "--no-sandbox",
                f"--remote-debugging-port={debug_port}",
                f"--user-data-dir={workdir / 'profile'}",
                "about:blank",
            ],
            env=dict(os.environ),
            cwd=workdir,
            log_path=workdir / "browser.log",
        )
        assert wait_debug_endpoint(debug_port, timeout=60), "无头浏览器调试端口未就绪"
        cdp = CDP(page_target(url=f"http://127.0.0.1:{debug_port}"))
        yield AdvisorPage(cdp, f"http://127.0.0.1:{port}/", workdir)
    finally:
        if cdp is not None:
            cdp.close()
        if browser is not None:
            _stop(browser, name="advisor-dom-browser")
        app_module.app.close()
        app_module.single = original_single
        ledger_module.DB_PATH = original_db


def _active_workspaces(cdp) -> list[str]:
    return cdp.eval("[...document.querySelectorAll('.ad-workspace-on')].map((c) => c.id)")


def _canvas_ids(cdp) -> list[str]:
    return cdp.eval("[...document.querySelectorAll('.ad-workspace')].map((c) => c.id)")


def test_decision_click_switches_only_decision_canvas(advisor_page: AdvisorPage):
    """点击「决策」后仅 #ad-workspace-decision 带 ad-workspace-on，其余 5 个不带。"""
    page = advisor_page
    page.open()
    assert sorted(_canvas_ids(page.cdp)) == [
        "ad-workspace-decision",
        "ad-workspace-memory",
        "ad-workspace-portfolio",
        "ad-workspace-reports",
        "ad-workspace-research",
        "ad-workspace-today",
    ]
    assert _active_workspaces(page.cdp) == ["ad-workspace-today"]

    page.click_and_wait(
        "document.querySelector('#ad-tree-decision')",
        "document.querySelector('#ad-workspace-decision').classList.contains('ad-workspace-on')",
    )
    assert _active_workspaces(page.cdp) == ["ad-workspace-decision"]
    assert page.cdp.eval(
        "[...document.querySelectorAll('#ad-workspaces input:checked')].map((i) => i.value)"
    ) == ["decision"]
    shot = page.screenshot("decision-only")
    print(f"evidence: {shot}")


def test_decision_confirm_writes_ledger_and_memory(advisor_page: AdvisorPage):
    """决策工作台确认示例方案 → ledger 有记录、Memory 工作台可见，且不产生下单表。"""
    page = advisor_page
    page.open()
    page.click_and_wait(
        "document.querySelector('#ad-tree-decision')",
        "document.querySelector('#ad-workspace-decision').classList.contains('ad-workspace-on')",
    )
    page.cdp.wait_for("!!document.querySelector('#ad-decision-brief textarea')", timeout=30)
    assert "do_nothing" in page.cdp.eval(
        "document.querySelector('#ad-decision-brief textarea').value"
    )
    confirmed_by_selector = "#ad-decision-confirmed-by textarea"
    page.cdp.eval(f"document.querySelector('{confirmed_by_selector}').focus(); 'ok'")
    page.cdp.wait_for(
        f"document.activeElement === document.querySelector('{confirmed_by_selector}')",
        timeout=10,
    )
    page.cdp.call("Input.insertText", text="DOM 测试用户")

    page.cdp.eval(
        "(document.querySelector('#ad-decision-confirm button')"
        " || document.querySelector('#ad-decision-confirm')).click(); 'ok'"
    )
    page.cdp.wait_for(
        "document.querySelector('#ad-decision-status').innerText.includes('已确认')",
        timeout=30,
    )

    page.cdp.eval(
        "(document.querySelector('#ad-tree-memory')).click(); 'ok'"
    )
    page.cdp.wait_for(
        "document.querySelector('#ad-workspace-memory').classList.contains('ad-workspace-on')",
        timeout=20,
    )
    page.cdp.wait_for(
        "document.querySelector('#ad-memory-md').innerText.includes('决策日志')",
        timeout=30,
    )

    from astock import ledger

    rows = ledger.list_decisions()
    assert len(rows) == 1
    detail = ledger.get_decision(rows[0]["decision_id"])
    assert detail is not None
    assert detail["status"] == "confirmed"
    assert detail["brief"]["no_auto_trade"] is True
    with __import__("sqlite3").connect(ledger.DB_PATH) as conn:
        tables = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert not any("order" in name or "trade" in name for name in tables)
    shot = page.screenshot("decision-confirm-memory")
    print(f"evidence: {shot}")


def test_command_enter_prefills_single_code_and_opens_research(advisor_page: AdvisorPage):
    """命令面板输入 600519.SH 回车：单股代码框预填，且研究区成为唯一可见画布。"""
    page = advisor_page
    page.open()

    command_input = (
        "(document.querySelector('#ad-command-input textarea')"
        " || document.querySelector('#ad-command-input input'))"
    )
    page.cdp.wait_for("!!document.querySelector('#ad-context-meta')", timeout=30)
    context_before = page.cdp.eval(
        "document.querySelector('#ad-context-meta').innerHTML"
    )
    page.click_and_wait(command_input, "document.activeElement === " + command_input)
    page.cdp.call("Input.insertText", text="600519.SH")
    page.press_enter()

    page.cdp.wait_for(
        "(() => {"
        "const el = [...document.querySelectorAll('textarea')]"
        ".find((t) => t.placeholder === '例如: 600519.SH');"
        "return !!el && el.value === '600519.SH';"
        "})()",
        timeout=20,
    )
    assert page.cdp.eval(
        "[...document.querySelectorAll('textarea')]"
        ".find((t) => t.placeholder === '例如: 600519.SH').value"
    ) == "600519.SH"
    assert _active_workspaces(page.cdp) == ["ad-workspace-research"]
    # 程序化切换的唯一有效信号是 Context Bar 重渲染：这里把它钉住，
    # 避免以后只 gr.update 单选、不刷新 Context Bar 的改动静默破坏互斥可见性。
    page.cdp.wait_for(
        "!!(document.querySelector('#ad-context-meta [data-workspace=\"research\"]'))",
        timeout=10,
    )
    context = page.cdp.eval(
        "(() => {"
        "const el = document.querySelector('#ad-context-meta');"
        "return {html: el.innerHTML, workspace: el.querySelector('[data-workspace]')"
        "? el.querySelector('[data-workspace]').dataset.workspace : null};"
        "})()"
    )
    assert context["workspace"] == "research", "Context Bar 未随命令跳转重渲染"
    assert context["html"] != context_before, "Context Bar 内容应随工作区切换更新"
    shot = page.screenshot("command-prefill")
    print(f"evidence: {shot}")


def test_theme_toggle_stale_hint_clears_only_rerun_chart(advisor_page: AdvisorPage):
    """主题切换 → 单股图挂 .ad-chart-stale；切工作区不清，重跑体检只清单股（iss-mxgeivm7）。"""
    page = advisor_page
    page.open()
    page.click_and_wait(
        "document.querySelector('#ad-tree-research')",
        "document.querySelector('#ad-workspace-research').classList.contains('ad-workspace-on')",
    )
    # 先跑一次体检，让单股 Plot 真正渲染出 .js-plotly-plot，stale 才有挂载对象。
    # 用 JS click：Gradio 队列遮罩会吃掉按坐标的 CDP 点击，脚本点击不依赖遮罩位置。
    page.cdp.eval(
        "(document.querySelector('#ad-run-single button')"
        " || document.querySelector('#ad-run-single')).click(); 'ok'"
    )
    page.cdp.wait_for(
        "!!document.querySelector('.ad-chart-single .js-plotly-plot')", timeout=30
    )

    # 与产品主题按钮等价的路径：html 加 .dark，advisor_js 的 themeObserver 同步探针并挂提示。
    page.cdp.eval("document.documentElement.classList.add('dark'); 'ok'")
    page.cdp.wait_for(
        "!!document.querySelector('.ad-chart-single.ad-chart-stale')", timeout=10
    )
    # 切工作区不会重绘图表：提示必须保留（旧实现会在点 label 时清空全部提示）。
    page.click_and_wait(
        "document.querySelector('#ad-tree-today')",
        "document.querySelector('#ad-workspace-today').classList.contains('ad-workspace-on')",
    )
    assert page.cdp.eval(
        "!!document.querySelector('.ad-chart-single.ad-chart-stale')"
    ), "切工作区不应清除 stale 提示"
    page.click_and_wait(
        "document.querySelector('#ad-tree-research')",
        "document.querySelector('#ad-workspace-research').classList.contains('ad-workspace-on')",
    )
    # 重跑体检：只清单股图的提示（组合图未重跑则提示保留）。
    page.cdp.eval(
        "(document.querySelector('#ad-run-single button')"
        " || document.querySelector('#ad-run-single')).click(); 'ok'"
    )
    page.cdp.wait_for(
        "!document.querySelector('.ad-chart-single.ad-chart-stale')", timeout=30
    )
    shot = page.screenshot("theme-stale-scope")
    print(f"evidence: {shot}")
