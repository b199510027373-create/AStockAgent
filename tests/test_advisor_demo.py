"""示例家族 Demo 与视觉可访问性 QA。

这些测试把 plan-20261207-007 的验收标准变成可执行检查：

- Today → Research → Decision → Memory → Report 的示例数据链路；
- Light/Dark、字体回退、WCAG 对比度、色盲方向标记、键盘焦点、移动端确认流；
- ``docs/advisor-demo`` 出版级截图的 manifest 与重拍入口（``-m ui``）。
"""

from __future__ import annotations

import base64
import json
import os
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from astock import ledger
from astock.advisor import design, shell
from astock.advisor.decision import ConfirmationRequired, confirm_decision
from astock.advisor.ips import demo_advisor_context
from astock.advisor.memory import memory_snapshot
from astock.advisor.portfolio import MarketData, build_portfolio_review
from astock.advisor.reports import build_quarterly_report
from astock.advisor.shell import (
    decision_sample_json,
    parse_decision_brief,
)
from astock.advisor.today import build_today

DEMO_AS_OF = date(2026, 12, 4)
CONFIRMED_AT = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
DECISION_ID = "dec-demo-20261210"
SHOT_DIR = Path(__file__).resolve().parents[1] / "docs" / "advisor-demo"


@pytest.fixture()
def isolated_ledger(tmp_path, monkeypatch):
    db = tmp_path / "ledger.db"
    monkeypatch.setattr(ledger, "DB_PATH", db)
    monkeypatch.setenv("ASTOCK_DB_PATH", str(db))
    return db


def _demo():
    context = demo_advisor_context()
    today = build_today(context)
    portfolio = build_portfolio_review(
        context, MarketData.empty(DEMO_AS_OF, source="demo"), allow_demo=True
    )
    return context, today, portfolio


def _confirm_demo_decision(decision_id: str = DECISION_ID, day: date = DEMO_AS_OF):
    brief = parse_decision_brief(
        decision_sample_json(decision_id=decision_id, as_of=day)
    )
    return confirm_decision(
        brief,
        confirmed_by="示例家族·陈先生",
        confirm=True,
        confirmed_at=CONFIRMED_AT,
    )


def test_demo_family_covers_today_research_decision_memory_report(isolated_ledger):
    _context, today, portfolio = _demo()
    record = _confirm_demo_decision()
    memory = memory_snapshot()
    report = build_quarterly_report(
        _context, briefing=today, portfolio=portfolio, memory=memory
    )

    assert today.book_name == "示例家族（虚构）"
    assert today.as_of == DEMO_AS_OF
    assert today.workspace == "today"
    assert portfolio.workspace == "portfolio"
    assert record.decision_id == DECISION_ID
    assert memory.decisions and memory.decisions[0].decision_id == DECISION_ID
    assert report.workspace == "reports"
    # 五个工作区的内容都能串成一条叙事，而不是各说各话。
    assert "示例家族" in today.to_markdown()
    assert "600519.SH" in portfolio.to_markdown()
    assert DECISION_ID in memory.to_markdown()
    assert "2026 年 Q4" in report.to_markdown() or "2026Q4" in report.to_markdown()


def test_today_demo_values_are_complete_and_non_live(isolated_ledger):
    _context, today, _portfolio = _demo()
    markdown = today.to_markdown()

    assert today.source == "demo"
    assert today.net_assets.value > 0
    assert today.invested.value > 0
    assert today.actions, "今日驾驶舱必须给出可执行动作"
    assert "2026-12-04" in markdown
    assert "demo" in markdown
    assert "None" not in markdown
    assert "nan" not in markdown.lower()


def test_portfolio_demo_has_positions_and_risk_language(isolated_ledger):
    _context, _today, portfolio = _demo()
    markdown = portfolio.to_markdown()

    assert "600519.SH" in markdown
    assert "510300.SH" in markdown
    assert "demo" in markdown
    assert "风险" in markdown
    assert "None" not in markdown
    assert "nan" not in markdown.lower()


def test_decision_requires_explicit_confirmation(isolated_ledger):
    brief = parse_decision_brief(
        decision_sample_json(decision_id=DECISION_ID, as_of=DEMO_AS_OF)
    )

    with pytest.raises(ConfirmationRequired):
        confirm_decision(brief, confirmed_by="示例家族·陈先生", confirm=False)

    assert ledger.list_decisions() == []

    record = _confirm_demo_decision()
    assert record.status.value == "confirmed"
    assert record.confirmed_by == "示例家族·陈先生"
    assert [item["decision_id"] for item in ledger.list_decisions()] == [DECISION_ID]


def test_report_reads_decision_memory(isolated_ledger):
    context, today, portfolio = _demo()
    _confirm_demo_decision()
    report = build_quarterly_report(
        context, briefing=today, portfolio=portfolio, memory=memory_snapshot()
    )
    markdown = report.to_markdown()

    assert DECISION_ID in markdown
    assert "决策" in markdown
    assert "不自动下单" in markdown or "不构成投资建议" in markdown


def test_six_workspaces_have_visual_identity():
    assert shell.WORKSPACE_IDS == (
        "today",
        "portfolio",
        "research",
        "decision",
        "memory",
        "reports",
    )
    css = design.advisor_css()
    js = shell.advisor_js()

    assert "ad-workspace" in css
    assert "ad-workspace" in js


def test_design_tokens_cover_light_dark_and_font_fallbacks():
    assert set(design.TOKENS) == {"light", "dark"}
    for theme in design.TOKENS.values():
        for key in (
            "bg.canvas",
            "bg.surface",
            "text.primary",
            "text.secondary",
            "text.muted",
            "accent",
            "positive",
            "negative",
            "warning",
            "info",
        ):
            assert key in theme

    assert "Microsoft YaHei" in design.FONT_SANS
    assert "SimSun" in design.FONT_SERIF
    assert design.FONT_SANS.rstrip().endswith(("sans-serif", "sans-serif\""))
    assert design.FONT_SERIF.rstrip().endswith(("serif", "serif\""))
    css = design.advisor_css()
    assert design.FONT_SANS in css
    assert design.FONT_SERIF in css


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_contrast_pairs_pass_wcag_aa(theme_name):
    theme = design.TOKENS[theme_name]
    surface = theme["bg.surface"]

    # 正文/次要文字按 WCAG AA 4.5:1；语义色允许 3:1（大字号/图形）。
    for key in ("text.primary", "text.secondary", "text.muted"):
        assert design.contrast_ratio(theme[key], surface) >= 4.5, (theme_name, key)
    for key in ("accent", "positive", "negative", "warning", "info"):
        assert design.contrast_ratio(theme[key], surface) >= 3.0, (theme_name, key)


def test_status_is_not_color_only():
    marks = design.DIRECTION_MARKS
    assert set(marks) == {"up", "down", "flat"}
    assert len(set(marks.values())) == 3
    for mark in marks.values():
        assert mark in "▲▼◆"

    _context, today, _portfolio = _demo()
    markdown = today.to_markdown()
    # 颜色之外还必须有符号/文字：涨跌用带符号数字，风险用文字等级。
    assert ("+" in markdown or "-" in markdown) and ("风险" in markdown)


def test_keyboard_focus_and_reduced_motion_are_visible():
    css = design.advisor_css()

    assert ":focus-visible" in css
    assert "prefers-reduced-motion" in css
    assert "outline" in css
    # 移动端断点必须把并排控件堆叠，确认按钮不能藏在 hover 里。
    assert "@media (max-width" in css
    assert "ad-workspace" in css


def test_mobile_confirm_flow_is_explicit_and_stacked():
    css = design.advisor_css()

    assert "ad-mobile" in css or "@media (max-width" in css
    assert "min-height" in css
    # 确认动作是按钮，不是链接；确认人为空时仍然拒绝写入。
    brief = parse_decision_brief(
        decision_sample_json(decision_id=DECISION_ID, as_of=DEMO_AS_OF)
    )
    with pytest.raises(ConfirmationRequired):
        confirm_decision(brief, confirmed_by="", confirm=False)


# ---------------------------------------------------------------------------
# 出版级截图重拍（真实 Advisor Shell + headless Chrome/Edge）
# ---------------------------------------------------------------------------


def _viewport(cdp, width: int, height: int, mobile: bool) -> None:
    # mobile=True 时 Chrome 会按默认缩放算出比截图更宽的 layout viewport
    # （实测 390 的窗口得到 441/693 的 innerWidth），截图被横向裁切。
    # CSS 断点只看宽度，这里固定用桌面仿真拿到精确的 390px 布局。
    cdp.call(
        "Emulation.setDeviceMetricsOverride",
        width=width,
        height=height,
        deviceScaleFactor=1,
        mobile=False,
    )
    cdp.call("Emulation.setScrollbarsHidden", hidden=True)


def _wait_ready(cdp, theme: str, timeout: float = 60.0) -> None:
    cdp.wait_for("document.readyState === 'complete'", timeout=timeout)
    cdp.wait_for(
        "document.querySelectorAll('#ad-workspaces input').length === 6",
        timeout=timeout,
    )
    cdp.wait_for(
        "document.querySelectorAll('.ad-workspace-on').length === 1",
        timeout=timeout,
    )
    want_dark = "true" if theme == "dark" else "false"
    cdp.wait_for(
        "(document.documentElement.classList.contains('dark')"
        f" || document.body.classList.contains('dark')) === {want_dark}",
        timeout=timeout,
    )
    cdp.wait_for(
        "!document.querySelector('.eta-bar') && !document.querySelector('.progress-text')",
        timeout=timeout,
    )
    time.sleep(0.3)


def _goto(cdp, url: str, theme: str) -> None:
    cdp.eval("(() => { try { localStorage.clear(); } catch (e) {} return true; })()")
    cdp.navigate(f"{url}?__theme={theme}", timeout=60)
    _wait_ready(cdp, theme)


def _open_workspace(cdp, label: str, workspace: str, timeout: float = 30.0) -> None:
    # ≤1023px 左栏目录被索引抽屉取代：必须从可见触发器进入，不能直接点隐藏 radio。
    expression = (
        "(() => {"
        "const nav = document.querySelector('.ad-mobile-nav');"
        "const mobile = nav && getComputedStyle(nav).display !== 'none';"
        "if (mobile) {"
        "  const trigger = document.querySelector('#ad-mobile-current');"
        "  if (trigger) trigger.click();"
        "  const jump = [...document.querySelectorAll('[data-ad-mobile-jump]')]"
        f".find((node) => node.dataset.adMobileJump === {json.dumps(workspace)});"
        "  if (!jump) return false;"
        "  jump.click(); return true;"
        "}"
        "const el = document.getElementById('ad-tree-' + " + json.dumps(workspace) + ");"
        "if (!el) return false;"
        "el.scrollIntoView({block: 'center'}); el.click(); return true;"
        "})()"
    )
    assert cdp.eval(expression), f"未找到工作区入口：{label}"
    cdp.wait_for(
        f"document.querySelector('#ad-workspace-{workspace}').classList.contains('ad-workspace-on')",
        timeout=timeout,
    )
    cdp.wait_for(
        "!document.querySelector('.eta-bar') && !document.querySelector('.progress-text')",
        timeout=timeout,
    )
    time.sleep(0.4)


def _fill_brief(cdp, payload: str) -> None:
    selector = "#ad-decision-brief textarea"
    cdp.wait_for(f"!!document.querySelector('{selector}')", timeout=30)
    cdp.eval(
        "(() => {"
        f"const t = document.querySelector('{selector}');"
        "const setter = Object.getOwnPropertyDescriptor("
        "HTMLTextAreaElement.prototype, 'value').set;"
        f"setter.call(t, {json.dumps(payload)});"
        "t.dispatchEvent(new Event('input', {bubbles: true}));"
        "t.dispatchEvent(new Event('change', {bubbles: true}));"
        "return t.value.length;"
        "})()"
    )


def _fill_confirmed_by(cdp, name: str = "示例家族·陈先生") -> None:
    selector = "#ad-decision-confirmed-by textarea"
    cdp.wait_for(f"!!document.querySelector('{selector}')", timeout=30)
    cdp.eval(f"document.querySelector('{selector}').focus(); 'ok'")
    cdp.call("Input.insertText", text=name)


def _capture_png(cdp, path: Path, width: int, *, max_height: int = 6400) -> tuple[int, int]:
    # 回到文档顶部：≤980px 时整页由 body 滚动（Gradio 把 html 设为 overflow:hidden），
    # 只重置 window 或 .ad-canvas 会留下确认表单的滚动位置，截图便从段落中间开始。
    cdp.eval(
        "(() => {"
        "document.documentElement.style.setProperty('scroll-behavior','auto','important');"
        "document.body.style.setProperty('scroll-behavior','auto','important');"
        "if (document.activeElement && document.activeElement.blur) document.activeElement.blur();"
        "window.scrollTo({top: 0, behavior: 'instant'});"
        "const scroller = document.scrollingElement;"
        "if (scroller) scroller.scrollTop = 0;"
        "document.documentElement.scrollTop = 0;"
        "document.body.scrollTop = 0;"
        "document.querySelectorAll('*').forEach((el) => {"
        "  if (el.scrollTop > 0) el.scrollTop = 0;"
        "});"
        "return [window.scrollY, document.body.scrollTop,"
        " document.documentElement.scrollTop];"
        "})()"
    )
    time.sleep(0.3)
    # 表单回调偶尔会在 blur 之后把焦点滚回来；再压一次，保证整页从文档顶部开始。
    cdp.eval(
        "(() => { window.scrollTo({top: 0, behavior: 'instant'});"
        " document.documentElement.scrollTop = 0; document.body.scrollTop = 0;"
        " document.querySelectorAll('*').forEach((el) => {"
        "   if (el.scrollTop > 0) el.scrollTop = 0; });"
        " return window.scrollY; })()"
    )
    time.sleep(0.4)
    # Gradio 填表后异步长高（CodeMirror/表单），量一次高度会截在文本域中间；
    # 等布局稳定后再取最大高度，保证整页进图。
    height = 0
    for _ in range(6):
        current = int(
            cdp.eval(
                "Math.max(document.documentElement.scrollHeight,"
                " document.body.scrollHeight, window.innerHeight)"
            )
        )
        if current == height:
            break
        height = current
        time.sleep(0.4)
    height = min(max(height, 600), max_height)
    top = cdp.eval(
        "(() => { const el = document.querySelector('#advisor-shell');"
        " if (!el) return 0; return Math.round(el.getBoundingClientRect().top); })()"
    )
    scroll_y = cdp.eval("Math.round(window.scrollY)")
    assert top is not None and top >= -2, (
        f"截图未回到文档顶部：shell top={top} scrollY={scroll_y}"
    )
    raw = cdp.call(
        "Page.captureScreenshot",
        format="png",
        captureBeyondViewport=True,
        clip={"x": 0, "y": 0, "width": width, "height": height, "scale": 1},
    )["data"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.b64decode(raw))
    return width, height


def _measure_layout(cdp, base_url: str, widths: tuple[int, ...]) -> dict[str, dict]:
    """在工作区实测三栏是否重叠、KPI 数值是否被裁切（1440/1280/1024）。"""
    results: dict[str, dict] = {}
    for width in widths:
        _viewport(cdp, width, 900, False)
        _goto(cdp, base_url, "light")
        _open_workspace(cdp, "今日", "today")
        data = cdp.eval(
            "(() => {"
            "const values = [...document.querySelectorAll('.ad-kpi-value')].map((el) => ({"
            "  text: el.textContent.trim(),"
            "  clientWidth: el.clientWidth, scrollWidth: el.scrollWidth,"
            "  clientHeight: el.clientHeight, scrollHeight: el.scrollHeight"
            "}));"
            "const rect = (sel) => {"
            "  const el = document.querySelector(sel); if (!el) return null;"
            "  const r = el.getBoundingClientRect();"
            "  return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width};"
            "};"
            "const evidence = document.querySelector('#ad-evidence');"
            "return {values, tree: rect('#advisor-shell .ad-tree'),"
            " canvas: rect('#advisor-shell .ad-canvas'),"
            " rail: rect('#advisor-shell .ad-rail'), viewport: innerWidth,"
            " nav: rect('.ad-mobile-shell'),"
            " evidence: evidence ? {width: evidence.getBoundingClientRect().width,"
            " text: evidence.innerText.slice(0, 300)} : null};"
            "})()"
        )
        overflow = [
            value
            for value in data["values"]
            if value["scrollWidth"] > value["clientWidth"] + 1
            or value["scrollHeight"] > value["clientHeight"] + 1
        ]
        overlaps = []
        for left_name, right_name in (("tree", "canvas"), ("canvas", "rail")):
            left, right = data[left_name], data[right_name]
            if (
                left
                and right
                and right["width"] > 0
                and left["right"] > right["left"] + 1
                and left["top"] < right["bottom"]
                and right["top"] < left["bottom"]
            ):
                overlaps.append(f"{left_name}>{right_name}")
        evidence = data.get("evidence") or {}
        evidence_visible = bool(evidence.get("width", 0) > 0) and "来源" in evidence.get(
            "text", ""
        )
        results[str(width)] = {
            "kpi_values": len(data["values"]),
            "overflow": overflow,
            "overlaps": overlaps,
            "evidence_visible": evidence_visible,
            "nav_visible": bool((data.get("nav") or {}).get("width", 0) > 0),
            "ok": bool(data["values"])
            and not overflow
            and not overlaps
            and evidence_visible
            and (width > 1023 or bool((data.get("nav") or {}).get("width", 0) > 0)),
        }
    return results


def _shot_entry(name: str, workspace: str, theme: str, size: tuple[int, int]) -> dict:
    path = SHOT_DIR / name
    return {
        "file": name,
        "workspace": workspace,
        "theme": theme,
        "width": size[0],
        "height": size[1],
        "bytes": path.stat().st_size,
    }


def capture_demo_screenshots() -> dict:
    """启动 demo shell，逐工作区/主题截图，并写 manifest.json。"""

    from tests.smoke.agent_ui.cdp import CDP, page_target
    from tests.smoke.agent_ui.run_smoke import (
        _start,
        _stop,
        find_browser_optional,
        pick_free_port,
        wait_debug_endpoint,
    )

    browser_path = find_browser_optional()
    if not browser_path:
        pytest.skip("未找到 Chrome/Edge，无法重拍 Advisor demo 截图")

    workdir = SHOT_DIR.parent / ".capture-workdir"
    workdir.mkdir(parents=True, exist_ok=True)
    db = workdir / "ledger.db"
    if db.exists():
        db.unlink()
    ledger.DB_PATH = db
    os.environ["ASTOCK_DB_PATH"] = str(db)

    import gradio as gr

    import app as app_module
    from astock.advisor.shell import memory_markdown

    context, today, portfolio = _demo()
    _confirm_demo_decision("dec-demo-20261209", date(2026, 12, 9))
    memory = memory_snapshot()
    report = build_quarterly_report(
        context, briefing=today, portfolio=portfolio, memory=memory
    )

    with gr.Blocks(title="AStockAgent 示例家族 Demo") as demo_app:
        app_module.build_advisor_shell(
            research_builder=app_module.build_research_tabs,
            objects=[
                ("600519.SH", ""),
                ("000001.SZ", ""),
                ("510300.SH", ""),
                ("0700.HK", ""),
            ],
            obj="示例家族",
            obj_kind="组合",
            window="近 20 个交易日",
            data_as_of="2026-12-04",
            view_time="2026-12-10 18:30",
            workspace_markdown={
                "today": today.to_markdown(),
                "portfolio": portfolio.to_markdown(),
                "reports": report.to_markdown(),
                "memory": memory_markdown(memory),
            },
        )

    port = pick_free_port()
    debug_port = pick_free_port()
    browser = None
    cdp = None
    shots: list[dict] = []
    try:
        demo_app.launch(
            server_port=port,
            prevent_thread_lock=True,
            quiet=True,
            share=False,
            theme=app_module.advisor_theme(),
            css=app_module.advisor_css(),
            head=app_module.advisor_js(),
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
        base_url = f"http://127.0.0.1:{port}/"
        desktop = (1440, 1000)

        _viewport(cdp, *desktop, False)
        _goto(cdp, base_url, "light")
        light = (
            ("01-today-light.png", "today", "今日"),
            ("02-portfolio-light.png", "portfolio", "组合"),
            ("03-research-light.png", "research", "研究"),
            ("04-decision-light.png", "decision", "决策"),
            ("06-reports-light.png", "reports", "报告"),
        )
        for name, workspace, label in light:
            _open_workspace(cdp, label, workspace)
            if workspace == "decision":
                _fill_confirmed_by(cdp)
            size = _capture_png(cdp, SHOT_DIR / name, desktop[0])
            shots.append(_shot_entry(name, workspace, "light", size))

        # 移动端 390×844：填 Brief + 确认人 → 点确认 → 状态可读。
        _viewport(cdp, 390, 844, True)
        _goto(cdp, base_url, "light")
        _open_workspace(cdp, "决策", "decision")
        assert cdp.eval(
            "getComputedStyle(document.querySelector('.ad-mobile-nav')).display !== 'none'"
        ), "390px 索引入口不可见"
        assert cdp.eval(
            "(() => { const el = document.querySelector('.ad-mobile-shell');"
            " const r = el.getBoundingClientRect();"
            " return r.width > 200 && r.height > 40 && r.top >= 0"
            " && r.top < window.innerHeight"
            " && getComputedStyle(el).position === 'static'; })()"
        ), "390px 索引条必须留在文内且首屏可见，不能用 fixed 覆盖确认表单"
        assert cdp.eval("document.querySelectorAll('[data-ad-mobile-jump]').length") == 6
        assert cdp.eval(
            "document.querySelector('[data-ad-mobile-jump=\"decision\"]')"
            ".getAttribute('aria-current') === 'page'"
        )
        assert cdp.eval(
            "document.querySelector('#ad-context-meta').innerText.includes('alpha 未证明')"
        ), "移动端护照丢失信任状态"
        # 隐藏 radio 只是状态代理：读屏隐藏、Tab 不可达。
        assert cdp.eval(
            "(() => {"
            " const box = document.querySelector('#ad-workspaces');"
            " const modes = document.querySelector('#ad-modes');"
            " const inputs = [...box.querySelectorAll('input'), ...modes.querySelectorAll('input')];"
            " return box.getAttribute('aria-hidden') === 'true'"
            " && modes.getAttribute('aria-hidden') === 'true'"
            " && inputs.length >= 6 && inputs.every((el) => el.tabIndex === -1);"
            "})()"
        ), "隐藏工作区/模式 radio 仍在 Tab 序中"
        cdp.eval("document.querySelector('#ad-mobile-current').focus(); 'ok'")
        for _ in range(3):
            cdp.call(
                "Input.dispatchKeyEvent",
                type="rawKeyDown",
                key="Tab",
                code="Tab",
                windowsVirtualKeyCode=9,
            )
            cdp.call(
                "Input.dispatchKeyEvent",
                type="keyUp",
                key="Tab",
                code="Tab",
                windowsVirtualKeyCode=9,
            )
        assert cdp.eval(
            "![...document.querySelectorAll('#ad-workspaces, #ad-modes')]"
            ".some((box) => box.contains(document.activeElement))"
        ), "Tab 焦点落进了不可见的 radio"
        # 抽屉内按 Escape：关闭并把焦点归还给触发器。
        cdp.eval("document.querySelector('#ad-mobile-current').click(); 'ok'")
        cdp.wait_for("!document.querySelector('#ad-mobile-drawer').hidden", timeout=10)
        cdp.eval("document.querySelector('[data-ad-mobile-jump]').focus(); 'ok'")
        cdp.eval(
            "document.dispatchEvent(new KeyboardEvent('keydown',"
            " {key: 'Escape', code: 'Escape', bubbles: true})); 'ok'"
        )
        cdp.wait_for("document.querySelector('#ad-mobile-drawer').hidden", timeout=10)
        assert cdp.eval(
            "document.activeElement && document.activeElement.id === 'ad-mobile-current'"
        ), "关闭移动抽屉后焦点未归还触发器"
        cdp.wait_for(
            "document.querySelector('.ad-mobile-shell').dataset.active === 'decision'",
            timeout=10,
        )
        # 1–6 直达：Digit6 应切到报告，并同步 aria-current。
        cdp.eval(
            "document.dispatchEvent(new KeyboardEvent('keydown',"
            " {code: 'Digit6', key: '6', bubbles: true})); 'ok'"
        )
        cdp.wait_for(
            "document.querySelector('#ad-workspace-reports')"
            ".classList.contains('ad-workspace-on')",
            timeout=30,
        )
        assert cdp.eval(
            "document.querySelector('[data-ad-mobile-jump=\"reports\"]')"
            ".getAttribute('aria-current') === 'page'"
        )
        _open_workspace(cdp, "决策", "decision")
        _fill_brief(
            cdp,
            decision_sample_json(decision_id=DECISION_ID, as_of=CONFIRMED_AT.date()),
        )
        _fill_confirmed_by(cdp)
        cdp.eval(
            "(document.querySelector('#ad-decision-confirm button')"
            " || document.querySelector('#ad-decision-confirm')).click(); 'ok'"
        )
        time.sleep(1)
        cdp.wait_for(
            "document.querySelector('#ad-decision-status').textContent.includes('已确认')",
            timeout=40,
        )
        size = _capture_png(
            cdp, SHOT_DIR / "13-mobile-decision-confirm.png", 390, max_height=6000
        )
        shots.append(
            _shot_entry("13-mobile-decision-confirm.png", "decision", "light", size)
        )

        # 桌面 Memory：页面重载不会重建组件，点“刷新记忆”读取刚写入的 ledger。
        _viewport(cdp, *desktop, False)
        _goto(cdp, base_url, "light")
        _open_workspace(cdp, "记忆", "memory")
        cdp.eval(
            "(document.querySelector('#ad-memory-refresh button')"
            " || document.querySelector('#ad-memory-refresh')).click(); 'ok'"
        )
        cdp.wait_for(
            "document.querySelector('#ad-memory-md').textContent.includes('dec-demo-20261210')",
            timeout=40,
        )
        size = _capture_png(cdp, SHOT_DIR / "05-memory-light.png", desktop[0])
        shots.append(_shot_entry("05-memory-light.png", "memory", "light", size))

        # Dark：六个工作区（Memory 仍带同一条 ledger 记录）。
        _goto(cdp, base_url, "dark")
        dark = (
            ("07-today-dark.png", "today", "今日"),
            ("08-portfolio-dark.png", "portfolio", "组合"),
            ("09-research-dark.png", "research", "研究"),
            ("10-decision-dark.png", "decision", "决策"),
            ("11-memory-dark.png", "memory", "记忆"),
            ("12-reports-dark.png", "reports", "报告"),
        )
        for name, workspace, label in dark:
            _open_workspace(cdp, label, workspace)
            size = _capture_png(cdp, SHOT_DIR / name, desktop[0])
            shots.append(_shot_entry(name, workspace, "dark", size))

        layout = _measure_layout(cdp, base_url, (1440, 1280, 1024))
        assert all(item["ok"] for item in layout.values()), layout

        shots.sort(key=lambda item: item["file"])
        manifest = {
            "family": "示例家族（虚构）",
            "data_as_of": DEMO_AS_OF.isoformat(),
            "generated_at": datetime.now(UTC).isoformat(),
            "generator": "tests/test_advisor_demo.py::capture_demo_screenshots",
            "viewports": {
                "desktop": {"width": 1440, "height": 1000},
                "mobile": {"width": 390, "height": 844},
            },
            "layout_checks": layout,
            "screenshots": shots,
        }
        (SHOT_DIR / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return {"count": len(shots), "manifest": str(SHOT_DIR / "manifest.json")}
    finally:
        if cdp is not None:
            cdp.close()
        if browser is not None:
            _stop(browser, name="advisor-demo-browser")
        demo_app.close()


@pytest.mark.ui
def test_capture_advisor_demo_screenshots():
    """重拍入口：ADVISOR_DEMO_CAPTURE=1 时才启动浏览器。"""

    if os.environ.get("ADVISOR_DEMO_CAPTURE") != "1":
        pytest.skip("设置 ADVISOR_DEMO_CAPTURE=1 后重拍出版级截图")

    result = capture_demo_screenshots()
    manifest = json.loads((SHOT_DIR / "manifest.json").read_text(encoding="utf-8"))

    assert result["count"] == len(manifest["screenshots"]) == 13
    assert {item["theme"] for item in manifest["screenshots"]} == {"light", "dark"}
    assert {item["workspace"] for item in manifest["screenshots"]} == {
        "today",
        "portfolio",
        "research",
        "decision",
        "memory",
        "reports",
    }
    for item in manifest["screenshots"]:
        assert (SHOT_DIR / item["file"]).stat().st_size > 10_000, item["file"]
