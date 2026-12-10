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
import shutil
import tempfile
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from astock import ledger
from astock.advisor import design, shell
from astock.advisor.decision import (
    BriefValidationError,
    ConfirmationRequired,
    confirm_decision,
)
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
    portfolio = build_portfolio_review(context, MarketData.empty(DEMO_AS_OF, source="demo"), allow_demo=True)
    return context, today, portfolio


def _confirm_demo_decision(decision_id: str = DECISION_ID, day: date = DEMO_AS_OF):
    brief = parse_decision_brief(decision_sample_json(decision_id=decision_id, as_of=day))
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
    report = build_quarterly_report(_context, briefing=today, portfolio=portfolio, memory=memory)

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
    brief = parse_decision_brief(decision_sample_json(decision_id=DECISION_ID, as_of=DEMO_AS_OF))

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
    report = build_quarterly_report(context, briefing=today, portfolio=portfolio, memory=memory_snapshot())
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
    assert design.FONT_SANS.rstrip().endswith(("sans-serif", 'sans-serif"'))
    assert design.FONT_SERIF.rstrip().endswith(("serif", 'serif"'))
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
    # 移动端把上下文树让给正文，确认按钮不必先滚过 9 个导航项。
    assert "ad-tree { display: none !important; }" in css
    # 第 4 列短值（来源/日期/金额）不得把 demo 拆成 dem o。
    assert "td:nth-child(4) { white-space: nowrap; }" in css


def test_confirm_flag_and_blank_confirmed_by_are_rejected(isolated_ledger):
    """confirm=False、confirm=True+空/空白名都不能写 ledger。"""
    brief = parse_decision_brief(decision_sample_json(decision_id=DECISION_ID, as_of=DEMO_AS_OF))

    with pytest.raises(ConfirmationRequired):
        confirm_decision(brief, confirmed_by="示例家族·陈先生", confirm=False)
    assert memory_snapshot().decisions == ()

    for blank in ("", "   "):
        with pytest.raises(BriefValidationError):
            confirm_decision(brief, confirmed_by=blank, confirm=True)
        assert memory_snapshot().decisions == ()


def test_confirm_with_valid_name_writes_ledger(isolated_ledger):
    brief = parse_decision_brief(decision_sample_json(decision_id=DECISION_ID, as_of=DEMO_AS_OF))
    record = confirm_decision(
        brief,
        confirmed_by="示例家族·陈先生",
        confirm=True,
        confirmed_at=CONFIRMED_AT,
    )
    memory = memory_snapshot()

    assert record.confirmed_by == "示例家族·陈先生"
    assert record.executed is False
    assert memory.decisions[0].decision_id == DECISION_ID
    assert memory.decisions[0].confirmed_by == "示例家族·陈先生"


def test_demo_evidence_rail_labels_local_snapshot_not_tushare():
    state = shell.ContextState(
        workspace="today",
        data_as_of=DEMO_AS_OF.isoformat(),
        source="本地示例快照（demo，非实时）",
    )
    items = {label: value for label, value, _tone in shell.evidence_items("today", state)}
    html = shell.render_evidence_html("today", state)

    assert items["数据来源"] == "本地示例快照（demo，非实时）"
    assert "本地示例快照" in html
    assert "Tushare（唯一数据源）" not in html

    # 未显式传 source 的真实路径仍保持 Tushare 口径。
    real = {label: value for label, value, _tone in shell.evidence_items("today")}
    assert real["数据来源"] == "Tushare（唯一数据源）"


def test_research_landing_does_not_repeat_boundary_notice():
    from astock.advisor.research import InstrumentDrawer, render_research_landing_html

    drawer = InstrumentDrawer(
        code="600519.SH", name="贵州茅台", data_as_of="2026-12-04"
    )
    markup = render_research_landing_html(drawer=drawer)
    assert markup.count("研究结论仅用于研究") == 1
    assert render_research_landing_html().count("研究结论仅用于研究") == 1


def test_context_tree_group_labels_do_not_repeat_workspace_titles():
    titles = {workspace.title for workspace in shell.WORKSPACES}
    for group, _ids in shell._TREE_GROUPS:
        assert group not in titles, f"分组名与工作区标题重名：{group}"


# ---------------------------------------------------------------------------
# 出版级截图重拍（真实 Advisor Shell + headless Chrome/Edge）
# ---------------------------------------------------------------------------


def _viewport(cdp, width: int, height: int, mobile: bool) -> None:
    cdp.call(
        "Emulation.setDeviceMetricsOverride",
        width=width,
        height=height,
        deviceScaleFactor=1,
        mobile=mobile,
    )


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
    expression = (
        "(() => {"
        "const el = [...document.querySelectorAll('#ad-workspaces label')]"
        f".find((node) => node.textContent.includes({json.dumps(label)}));"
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


def _png_size(raw: bytes) -> tuple[int, int]:
    """PNG IHDR 宽高（bytes 16:24），用于校验实际资产尺寸。"""
    return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")


def _view_time(cdp) -> str:
    """读上下文栏实际显示的视图时点：01/07 为构建期固定值，其余切页后为运行时值。"""
    value = cdp.eval(
        "(() => {"
        " const t = document.querySelector('#ad-context-meta')?.innerText || '';"
        " const m = t.match(/视图时点\\s*(\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2})/);"
        " return m ? m[1] : '';"
        "})()"
    )
    return str(value or "")


def _refresh_memory(cdp, timeout: int = 40) -> str:
    """点“刷新记忆”并等待刚确认的 ledger 记录进入 DOM，返回正文。"""
    cdp.eval(
        "(document.querySelector('#ad-memory-refresh button')"
        " || document.querySelector('#ad-memory-refresh')).click(); 'ok'"
    )
    cdp.wait_for(
        f"document.querySelector('#ad-memory-md').textContent.includes('{DECISION_ID}')",
        timeout=timeout,
    )
    return str(cdp.eval("document.querySelector('#ad-memory-md').innerText"))


def _capture_png(
    cdp,
    path: Path,
    width: int,
    *,
    max_height: int = 6400,
    viewport_only: bool = False,
) -> tuple[int, int]:
    if viewport_only:
        raw = cdp.call(
            "Page.captureScreenshot",
            format="png",
            captureBeyondViewport=False,
            fromSurface=True,
        )["data"]
    else:
        height = int(
            cdp.eval("Math.max(document.documentElement.scrollHeight, document.body.scrollHeight, window.innerHeight)")
        )
        height = min(max(height, 600), max_height)
        raw = cdp.call(
            "Page.captureScreenshot",
            format="png",
            captureBeyondViewport=True,
            clip={"x": 0, "y": 0, "width": width, "height": height, "scale": 1},
        )["data"]
    data = base64.b64decode(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return _png_size(data)


def _shot_entry(
    base: Path,
    name: str,
    workspace: str,
    theme: str,
    size: tuple[int, int],
    *,
    full_page: bool = True,
    view_time: str = "",
) -> dict:
    path = base / name
    return {
        "file": name,
        "workspace": workspace,
        "theme": theme,
        "width": size[0],
        "height": size[1],
        "bytes": path.stat().st_size,
        "full_page": full_page,
        "view_time": view_time,
    }


def _keyboard_audit(cdp, *, limit: int = 160) -> dict:
    """Tab 走一遍 DOM：无正向 tabindex、焦点环可见、移动确认可达。"""
    positive = cdp.eval(
        "(() => Array.from(document.querySelectorAll('[tabindex]'))"
        ".map((el) => Number(el.getAttribute('tabindex')))"
        ".filter((n) => Number.isFinite(n) && n > 0))()"
    )
    cdp.eval("document.activeElement && document.activeElement.blur(); 'ok'")
    steps: list[dict] = []
    reached = False
    for _ in range(limit):
        for event in ("rawKeyDown", "keyUp"):
            cdp.call(
                "Input.dispatchKeyEvent",
                type=event,
                key="Tab",
                code="Tab",
                windowsVirtualKeyCode=9,
                nativeVirtualKeyCode=9,
            )
        info = cdp.eval(
            "(() => { const el = document.activeElement;"
            " const s = getComputedStyle(el);"
            " return { tag: el.tagName, id: el.id || '',"
            " confirm: !!el.closest('#ad-decision-confirm'),"
            " text: (el.innerText || el.value || '').trim().slice(0, 32),"
            " outline: s.outlineStyle + ' ' + s.outlineWidth,"
            " tabindex: el.getAttribute('tabindex') }; })()"
        )
        steps.append(info)
        if info["confirm"]:
            reached = True
            break
    assert not positive, f"存在正向 tabindex：{positive}"
    assert reached, f"Tab {limit} 次仍未到达确认按钮；末项={steps[-1] if steps else None}"
    focused = steps[-1]
    assert focused["outline"].startswith("solid"), f"焦点环不可见：{focused}"
    return {
        "positive_tabindex": positive,
        "confirm_reachable": reached,
        "steps": len(steps),
        "focused": focused,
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

    original_db_path = ledger.DB_PATH
    original_env_db = os.environ.get("ASTOCK_DB_PATH")
    workdir = Path(tempfile.mkdtemp(prefix="advisor-demo-"))
    out_dir = Path(tempfile.mkdtemp(prefix="advisor-demo-shots-"))
    db = workdir / "ledger.db"
    ledger.DB_PATH = db
    os.environ["ASTOCK_DB_PATH"] = str(db)

    import gradio as gr

    import app as app_module
    from astock.advisor.shell import memory_markdown

    context, today, portfolio = _demo()
    _confirm_demo_decision("dec-demo-20261209", date(2026, 12, 9))
    memory = memory_snapshot()
    report = build_quarterly_report(context, briefing=today, portfolio=portfolio, memory=memory)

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
            source="本地示例快照（demo，非实时）",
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
            size = _capture_png(cdp, out_dir / name, desktop[0])
            shots.append(
                _shot_entry(
                    out_dir, name, workspace, "light", size, view_time=_view_time(cdp)
                )
            )

        # 移动端 390×844：填 Brief + 确认人 → 点确认 → 状态可读。
        _viewport(cdp, 390, 844, True)
        _goto(cdp, base_url, "light")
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
        keyboard = _keyboard_audit(cdp)
        # 390×844 视口图：滚到确认状态，避免整页长图被压成缩略图。
        cdp.eval("document.querySelector('#ad-decision-status').scrollIntoView({block: 'center'}); 'ok'")
        time.sleep(0.4)
        size = _capture_png(
            cdp,
            out_dir / "13-mobile-decision-confirm.png",
            390,
            viewport_only=True,
        )
        assert size == (390, 844), f"移动截图应为 390×844，实际 {size}"
        shots.append(
            _shot_entry(
                out_dir,
                "13-mobile-decision-confirm.png",
                "decision",
                "light",
                size,
                full_page=False,
                view_time=_view_time(cdp),
            )
        )

        # 桌面 Memory：页面重载不会重建组件，点“刷新记忆”读取刚写入的 ledger。
        _viewport(cdp, *desktop, False)
        _goto(cdp, base_url, "light")
        _open_workspace(cdp, "记忆", "memory")
        light_memory_text = _refresh_memory(cdp)
        assert DECISION_ID in light_memory_text
        size = _capture_png(cdp, out_dir / "05-memory-light.png", desktop[0])
        shots.append(
            _shot_entry(
                out_dir,
                "05-memory-light.png",
                "memory",
                "light",
                size,
                view_time=_view_time(cdp),
            )
        )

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
        dark_memory_text = ""
        for name, workspace, label in dark:
            _open_workspace(cdp, label, workspace)
            if workspace == "memory":
                # 页面重载不会重建 memory 组件；Dark 也要先刷新才能看到刚确认的记录。
                dark_memory_text = _refresh_memory(cdp)
                assert DECISION_ID in dark_memory_text
            size = _capture_png(cdp, out_dir / name, desktop[0])
            shots.append(
                _shot_entry(
                    out_dir, name, workspace, "dark", size, view_time=_view_time(cdp)
                )
            )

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
            "keyboard": keyboard,
            "memory": {
                "record_id": DECISION_ID,
                "light_contains": DECISION_ID in light_memory_text,
                "dark_contains": DECISION_ID in dark_memory_text,
                "light_chars": len(light_memory_text),
                "dark_chars": len(dark_memory_text),
            },
            "screenshots": shots,
        }
        (out_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        # 原子发布：新图先落在临时目录，成功后再替换 docs/advisor-demo；
        # 中途失败保留旧图，不留半套资产（评审 iss-mxhgsvk28）。
        backup = SHOT_DIR.with_name(SHOT_DIR.name + ".bak")
        if backup.exists():
            shutil.rmtree(backup)
        if SHOT_DIR.exists():
            SHOT_DIR.rename(backup)
        try:
            shutil.copytree(out_dir, SHOT_DIR)
        except Exception:
            if SHOT_DIR.exists():
                shutil.rmtree(SHOT_DIR)
            if backup.exists():
                backup.rename(SHOT_DIR)
            raise
        else:
            if backup.exists():
                shutil.rmtree(backup)
        return {"count": len(shots), "manifest": str(SHOT_DIR / "manifest.json")}
    finally:
        if cdp is not None:
            cdp.close()
        if browser is not None:
            _stop(browser, name="advisor-demo-browser")
        demo_app.close()
        shutil.rmtree(workdir, ignore_errors=True)
        shutil.rmtree(out_dir, ignore_errors=True)
        ledger.DB_PATH = original_db_path
        if original_env_db is None:
            os.environ.pop("ASTOCK_DB_PATH", None)
        else:
            os.environ["ASTOCK_DB_PATH"] = original_env_db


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
    mobile = next(item for item in manifest["screenshots"] if item["file"].startswith("13-"))
    assert mobile["width"] == 390 and mobile["height"] == 844
    assert mobile["full_page"] is False
    assert manifest["keyboard"]["confirm_reachable"] is True
    assert manifest["keyboard"]["positive_tabindex"] == []
    assert manifest["keyboard"]["focused"]["outline"].startswith("solid")
    memory = manifest["memory"]
    assert memory["record_id"] == DECISION_ID
    assert memory["light_contains"] is True and memory["dark_contains"] is True
    assert memory["light_chars"] > 0 and memory["dark_chars"] > 0
    by_file = {item["file"]: item for item in manifest["screenshots"]}
    assert by_file["05-memory-light.png"]["height"] == by_file["11-memory-dark.png"]["height"]
    assert all(item["view_time"] for item in manifest["screenshots"])
