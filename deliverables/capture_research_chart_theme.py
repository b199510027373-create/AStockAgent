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
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "smoke" / "agent_ui"))
sys.path.insert(0, str(ROOT))
from cdp import CDP  # noqa: E402

from astock.advisor.design import TOKENS, contrast_ratio  # noqa: E402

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


def wait_theme_probe(cdp: CDP, theme: str, *, timeout: float = 20.0) -> None:
    """等 advisor_js 把 Gradio 主题同步进隐藏输入，图表回调才会拿到正确主题。"""
    cdp.wait_for(
        f"""(() => {{
      const ta = document.querySelector('#ad-theme-probe textarea');
      return !!ta && ta.value === {json.dumps(theme)};
    }})()""",
        timeout=timeout,
        interval=0.25,
    )


def plot_evidence(cdp: CDP) -> dict[str, object]:
    """取图表背景/刻度/K 线填充的实际计算样式，作为主题生效的可核对证据。"""
    return js(
        cdp,
        """(() => {
      const plot = document.querySelector('.js-plotly-plot .plotly');
      const bg = plot ? plot.querySelector('.bg') : null;
      const tick = plot ? plot.querySelector('.xtick text') : null;
      const outer = plot ? plot.closest('.js-plotly-plot') : null;
      const pick = el => (el ? getComputedStyle(el) : null);
      const boxes = plot ? plot.querySelectorAll('g.trace.boxes path.box') : [];
      const fills = Array.from(new Set(Array.from(boxes).map(el => pick(el).fill)));
      const probe = document.querySelector('#ad-theme-probe textarea');
      return {
        dark: document.documentElement.classList.contains('dark')
          || document.body.classList.contains('dark'),
        theme_probe: probe ? probe.value : null,
        plot_bg: bg ? pick(bg).fill : null,
        plot_wrapper_bg: outer ? pick(outer).backgroundColor : null,
        tick_text: tick ? pick(tick).fill : null,
        body_bg: pick(document.body).backgroundColor,
        candle_fills: fills,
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
    theme_applied_by = "url"
    if theme == "dark":
        applied = cdp.wait_for(
            "document.documentElement.classList.contains('dark') || document.body.classList.contains('dark')",
            timeout=15,
            interval=0.25,
        )
        if not applied:
            # 仅在 URL 主题未生效时兜底（等价于用户点 Dark 开关）；证据里会记成 class，主流程断言不允许走到这里。
            js(cdp, "document.documentElement.classList.add('dark'); true")
            time.sleep(0.5)
            theme_applied_by = "class"
    open_research(cdp)
    wait_theme_probe(cdp, theme)
    open_single(cdp)
    fill_code(cdp)
    click_submit(cdp)
    wait_chart(cdp)
    evidence = plot_evidence(cdp)
    evidence["theme_applied_by"] = theme_applied_by
    path = shot_research(cdp, "22_research_chart_light" if theme == "light" else "23_research_chart_dark")
    return {"theme": theme, "shot": str(path.relative_to(ROOT)), **evidence}


def _rgb_triplet(css: str) -> tuple[int, int, int]:
    if css.startswith("#"):
        h = css.lstrip("#")
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    digits = [float(x) for x in re.findall(r"[\d.]+", css)]
    return (round(digits[0]), round(digits[1]), round(digits[2]))


def main() -> int:
    cdp = connect()
    results = [capture(cdp, theme="light"), capture(cdp, theme="dark")]
    cdp.close()
    for item in results:
        print(json.dumps(item, ensure_ascii=False))

    light, dark = TOKENS["light"], TOKENS["dark"]
    assert results[0]["plot_bg"] == "rgb(251, 248, 242)", results[0]["plot_bg"]
    assert results[1]["plot_bg"] == "rgb(23, 26, 29)", results[1]["plot_bg"]  # --ad-bg-surface (Dark)
    assert results[1]["dark"] is True
    # 主题必须由产品自身的 ?__theme=dark 生效，不能靠脚本加类兜底
    assert results[1]["theme_applied_by"] == "url", "Dark 未通过 ?__theme=dark 生效"
    assert results[0]["theme_probe"] == "light" and results[1]["theme_probe"] == "dark", (
        results[0]["theme_probe"],
        results[1]["theme_probe"],
    )
    # K 线填充色跟随主题：Light 用 token 实体色，Dark 必须换成 Dark token（P1 修复的可核对证据）
    light_fills = {_rgb_triplet(fill) for fill in results[0]["candle_fills"]}
    dark_fills = {_rgb_triplet(fill) for fill in results[1]["candle_fills"]}
    assert light_fills == {_rgb_triplet(light["positive"]), _rgb_triplet(light["negative"])}, light_fills
    assert dark_fills == {_rgb_triplet(dark["positive"]), _rgb_triplet(dark["negative"])}, dark_fills
    for name, tok in (("Light", light), ("Dark", dark)):
        for key in ("positive", "negative"):
            ratio = contrast_ratio(tok[key], tok["bg.surface"])
            print(f"{name} candlestick {key} on surface: {ratio:.2f}:1")
            assert ratio >= 3.0, (name, key, ratio)
    print("OK: Light/Dark 图表背景与壳层一致，Dark 无白底且 K 线改用 Dark token")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
