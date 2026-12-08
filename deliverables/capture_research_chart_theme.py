"""研究区图表 Light/Dark 截图走查（ADR-020 / plan-20261209-001）。

前置：
1. ``.venv\\Scripts\\python.exe app.py`` 或等价方式在 7865 起服务（可用 ``ASTOCK_CAPTURE_URL`` 覆盖）；
2. 无头 Edge 开调试端口：

       msedge.exe --headless=new --remote-debugging-port=9228 ^
         --user-data-dir=%TEMP%\\astock-edge-cdp-theme --window-size=1440,1000 about:blank

3. ``python deliverables/capture_research_chart_theme.py``

产物：``deliverables/screenshots/22_research_chart_light.png`` /
``23_research_chart_dark.png``，并打印 Plotly 背景的实际计算值作为验收证据。
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "smoke" / "agent_ui"))
from cdp import CDP  # noqa: E402

APP_URL = os.environ.get("ASTOCK_CAPTURE_URL", "http://127.0.0.1:7865")
CDP_PORT = int(os.environ.get("ASTOCK_CAPTURE_CDP_PORT", "9228"))
OUT = ROOT / "deliverables" / "screenshots"
CODE = "600519.SH"


def connect() -> CDP:
    targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list"))
    pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    if not pages:
        raise RuntimeError(f"CDP 端点 {CDP_PORT} 没有可用的页面，请先启动 headless Edge")
    page = next((t for t in pages if str(t.get("url", "")).startswith(APP_URL)), pages[0])
    return CDP(page["webSocketDebuggerUrl"], timeout=180)


def js(cdp: CDP, template: str, **subs: object) -> object:
    expr = template
    for key, value in subs.items():
        expr = expr.replace(f"__{key}__", json.dumps(value))
    return cdp.eval(expr)


def wait_ready(cdp: CDP, *, timeout: float = 90.0) -> None:
    """等壳层挂载完成；研究区 13 Tab 中只有前 3 个常驻 DOM，其余在 overflow 菜单，不能按 Tab 数判断。"""
    cdp.wait_for(
        "document.querySelector('#ad-workspaces') && document.querySelectorAll('button').length > 20",
        timeout=timeout,
    )
    time.sleep(1.0)


def open_research(cdp: CDP) -> None:
    """切到研究区：旧 13 Tab 都挂在这个工作区。"""
    ok = js(
        cdp,
        """(() => {
      const box = document.querySelector('#ad-workspaces');
      if (!box) return false;
      const label = Array.from(box.querySelectorAll('label'))
        .find(x => (x.innerText || '').trim().startsWith('研究'));
      if (!label) return false;
      label.click();
      return true;
    })()""",
    )
    if not ok:
        raise RuntimeError("找不到研究区工作区切换项")
    cdp.wait_for(
        "document.querySelector('#ad-workspace-research') && "
        "document.querySelector('#ad-workspace-research').classList.contains('ad-workspace-on')",
        timeout=30,
    )
    time.sleep(0.5)


def open_single(cdp: CDP) -> None:
    ok = js(
        cdp,
        """(() => {
      const tab = Array.from(document.querySelectorAll('[role=tab]'))
        .filter(x => x.offsetParent !== null)
        .find(x => (x.innerText || '').includes('单股'));
      if (!tab) return false;
      tab.scrollIntoView({block: 'center'});
      tab.click();
      return true;
    })()""",
    )
    if not ok:
        raise RuntimeError("研究区找不到「单股」Tab")
    time.sleep(1.0)


def fill_code(cdp: CDP) -> None:
    ok = js(
        cdp,
        """(() => {
      const el = Array.from(document.querySelectorAll('textarea'))
        .filter(x => x.offsetParent !== null)
        .find(x => (x.placeholder || '').includes('例如: 600519.SH'));
      if (!el) return false;
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      setter.call(el, __VALUE__);
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
      return true;
    })()""",
        VALUE=CODE,
    )
    if not ok:
        raise RuntimeError("找不到单股代码输入框")


def click_submit(cdp: CDP) -> None:
    ok = js(
        cdp,
        """(() => {
      const btn = Array.from(document.querySelectorAll('button'))
        .filter(x => x.offsetParent !== null && x.getBoundingClientRect().width > 0)
        .find(x => (x.innerText || '').trim() === '体检');
      if (!btn) return false;
      btn.scrollIntoView({block: 'center'});
      btn.click();
      return true;
    })()""",
    )
    if not ok:
        raise RuntimeError("找不到「体检」按钮")


def wait_chart(cdp: CDP, *, timeout: float = 300.0) -> None:
    """等 K 线渲染完成：摘要文本 + Plotly trace + 背景 rect 都在。"""
    cdp.wait_for(
        """(() => {
      const text = document.body.innerText || '';
      return text.includes('MA5/20/60')
        && document.querySelectorAll('.js-plotly-plot .plotly .trace').length >= 5
        && document.querySelector('.js-plotly-plot .plotly .bg');
    })()""",
        timeout=timeout,
        interval=1.0,
    )
    time.sleep(1.5)


def plot_evidence(cdp: CDP) -> dict[str, object]:
    """取图表背景/刻度文字的实际计算样式，作为 Dark 无白底的可核对证据。"""
    return js(
        cdp,
        """(() => {
      const plot = document.querySelector('.js-plotly-plot .plotly');
      const bg = plot ? plot.querySelector('.bg') : null;
      const tick = plot ? plot.querySelector('.xtick text') : null;
      const outer = plot ? plot.closest('.js-plotly-plot') : null;
      const pick = el => (el ? getComputedStyle(el) : null);
      return {
        dark: document.documentElement.classList.contains('dark')
          || document.body.classList.contains('dark'),
        plot_bg: bg ? pick(bg).fill : null,
        plot_wrapper_bg: outer ? pick(outer).backgroundColor : null,
        tick_text: tick ? pick(tick).fill : null,
        body_bg: pick(document.body).backgroundColor,
        traces: document.querySelectorAll('.js-plotly-plot .plotly .trace').length,
      };
    })()""",
    )


def shot_research(cdp: CDP, name: str) -> Path:
    """以 K 线图为主体：含图例/标题与四周壳层留白，Light/Dark 各一张。"""
    box = js(
        cdp,
        """(() => {
      const plot = document.querySelector('.js-plotly-plot');
      if (!plot) return null;
      plot.scrollIntoView({block: 'center'});
      const r = plot.getBoundingClientRect();
      const top = r.top + window.scrollY;
      const bottom = r.bottom + window.scrollY;
      return {
        x: Math.max(0, r.left + window.scrollX - 80),
        y: Math.max(0, top - 150),
        width: Math.min(1600, Math.max(900, r.width + 160)),
        height: Math.min(1000, bottom - top + 220),
      };
    })()""",
    )
    if not box:
        raise RuntimeError("图表元素不存在，无法截图")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.png"
    raw = cdp.call(
        "Page.captureScreenshot",
        format="png",
        clip={**box, "scale": 1},
        captureBeyondViewport=True,
    )["data"]
    import base64

    path.write_bytes(base64.b64decode(raw))
    return path


def capture(cdp: CDP, *, theme: str) -> dict[str, object]:
    cdp.call("Emulation.setDeviceMetricsOverride", width=1440, height=1100, deviceScaleFactor=1, mobile=False)
    url = APP_URL if theme == "light" else f"{APP_URL}/?__theme=dark"
    cdp.navigate(url)
    wait_ready(cdp)
    if theme == "dark":
        applied = cdp.wait_for(
            "document.documentElement.classList.contains('dark') || document.body.classList.contains('dark')",
            timeout=15,
            interval=0.25,
        )
        if not applied:
            # Gradio 6 若未把 __theme 写进 class，这里显式加类，等价于用户点 Dark 开关。
            js(cdp, "document.documentElement.classList.add('dark'); true")
            time.sleep(0.5)
    open_research(cdp)
    open_single(cdp)
    fill_code(cdp)
    click_submit(cdp)
    wait_chart(cdp)
    evidence = plot_evidence(cdp)
    path = shot_research(cdp, f"22_research_chart_light" if theme == "light" else "23_research_chart_dark")
    return {"theme": theme, "shot": str(path.relative_to(ROOT)), **evidence}


def main() -> int:
    cdp = connect()
    results = [capture(cdp, theme="light"), capture(cdp, theme="dark")]
    cdp.close()
    for item in results:
        print(json.dumps(item, ensure_ascii=False))
    dark_bg = str(results[1]["plot_bg"])
    assert results[0]["plot_bg"] == "rgb(251, 248, 242)", results[0]["plot_bg"]
    assert dark_bg == "rgb(23, 26, 29)", dark_bg  # --ad-bg-surface (Dark)
    assert results[1]["dark"] is True
    print("OK: Light/Dark 图表背景都与壳层一致，Dark 无白底")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
