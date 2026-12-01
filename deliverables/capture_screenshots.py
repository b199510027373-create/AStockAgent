"""用本机 Edge（CDP）截取 AStockAgent 真实 Gradio 界面截图。

前置：
1. ``.venv\\Scripts\\python.exe app.py`` 已启动（默认 http://127.0.0.1:7861）；
2. 以无头模式启动 Edge 并开调试端口，例如::

       msedge.exe --headless=new --remote-debugging-port=9227 ^
         --user-data-dir=%TEMP%\\astock-edge-cdp --window-size=1440,1000 ^
         http://127.0.0.1:7861

3. ``python deliverables/capture_screenshots.py --only home,multiperiod``

产物写到 ``deliverables/screenshots/``，文件名带场景名；数据时点来自界面本身。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "smoke" / "agent_ui"))
from cdp import CDP  # noqa: E402

APP_URL = "http://127.0.0.1:7861"
OUT = ROOT / "deliverables" / "screenshots"
PORT = 9227


def connect(port: int = PORT) -> CDP:
    targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list"))
    pages = [t for t in targets if t.get("url", "").startswith(APP_URL)]
    if not pages:
        raise RuntimeError("CDP 里没有打开 AStockAgent 的页面，请先按模块 docstring 启动 Edge")
    return CDP(pages[0]["webSocketDebuggerUrl"], timeout=180)


def evaluate(cdp: CDP, expression: str):
    return cdp.eval(expression)


def js(cdp: CDP, template: str, **subs) -> object:
    """把 __NAME__ 占位符替换成 JSON 字面量后求值（避免 % 格式化与 JS 花括号冲突）。"""
    expr = template
    for key, value in subs.items():
        expr = expr.replace(f"__{key}__", json.dumps(value))
    return evaluate(cdp, expr)


def js_click_text(cdp: CDP, text: str, *, tag: str = "button") -> None:
    """点击 offsetParent 可见、文本完全匹配的元素（JS click，触发 Gradio handler）。"""
    ok = js(
        cdp,
        """(() => {
      const el = Array.from(document.querySelectorAll(__TAG__))
        .filter(x => x.offsetParent !== null && x.getBoundingClientRect().width > 0)
        .find(x => x.innerText.trim() === __TEXT__);
      if (!el) return false;
      el.scrollIntoView({block: 'center'});
      el.click();
      return true;
    })()""",
        TAG=tag,
        TEXT=text,
    )
    if not ok:
        raise RuntimeError(f"找不到可点击元素：{text}")


def js_click_contains(cdp: CDP, text: str, *, tag: str = "button") -> None:
    """点击 offsetParent 可见、文本包含 text 的第一个元素（用于带「▼」的折叠标题）。"""
    ok = js(
        cdp,
        """(() => {
      const el = Array.from(document.querySelectorAll(__TAG__))
        .filter(x => x.offsetParent !== null && x.getBoundingClientRect().width > 0)
        .find(x => x.innerText.includes(__TEXT__));
      if (!el) return false;
      el.scrollIntoView({block: 'center'});
      el.click();
      return true;
    })()""",
        TAG=tag,
        TEXT=text,
    )
    if not ok:
        raise RuntimeError(f"找不到可点击元素（包含）：{text}")
    time.sleep(1.0)


def open_tab(cdp: CDP, name: str) -> None:
    ok = js(
        cdp,
        """(() => {
      const el = Array.from(document.querySelectorAll('[role=tab]'))
        .find(x => x.innerText.trim() === __NAME__);
      if (!el) return false;
      window.scrollTo(0, 0);
      el.click();
      return true;
    })()""",
        NAME=name,
    )
    if not ok:
        raise RuntimeError(f"找不到页签：{name}")
    time.sleep(1.0)


def set_code(cdp: CDP, value: str, *, placeholder: str = "例如: 600519.SH") -> None:
    ok = js(
        cdp,
        """(() => {
      const visible = Array.from(document.querySelectorAll('textarea')).filter(x => x.offsetParent !== null);
      const el = visible.find(x => (x.placeholder || '').trim() === __PLACEHOLDER__)
        || visible.find(x => (x.placeholder || '').includes(__PLACEHOLDER__));
      if (!el) return false;
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      setter.call(el, __VALUE__);
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
      return true;
    })()""",
        PLACEHOLDER=placeholder,
        VALUE=value,
    )
    if not ok:
        raise RuntimeError(f"找不到输入框：{placeholder}")
    time.sleep(0.3)


def panel_text(cdp: CDP) -> str:
    return (
        evaluate(
            cdp,
            """(() => {
          const p = Array.from(document.querySelectorAll('.tabitem')).find(x => x.offsetParent !== null);
          return p ? p.innerText : '';
        })()""",
        )
        or ""
    )


def wait_text(cdp: CDP, needle: str, *, timeout: float = 180.0) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        last = panel_text(cdp)
        if needle in last and "正在" not in last[:200]:
            return last
        time.sleep(1.0)
    raise TimeoutError(f"等待界面文本超时：{needle}；当前长度 {len(last)}，开头：{last[:200]!r}")


def scroll_to(cdp: CDP, text: str, *, offset: int = 96) -> None:
    ok = js(
        cdp,
        """(() => {
      const all = Array.from(document.querySelectorAll('div,h4,h3,h2,span,strong,summary,label,p'))
        .filter(x => x.offsetParent !== null && x.innerText && x.innerText.trim() === __TEXT__);
      if (!all.length) return false;
      const el = all[all.length - 1];
      el.scrollIntoView({block: 'start'});
      window.scrollBy(0, -__OFFSET__);
      return true;
    })()""",
        TEXT=text,
        OFFSET=offset,
    )
    if not ok:
        # 标题可能在 markdown 容器里，退化为包含匹配
        ok = js(
            cdp,
            """(() => {
          const all = Array.from(document.querySelectorAll('div,h4,h3,h2,span,strong,summary,label,p'))
            .filter(x => x.offsetParent !== null && x.innerText && x.innerText.includes(__TEXT__));
          if (!all.length) return false;
          all[0].scrollIntoView({block: 'start'});
          window.scrollBy(0, -__OFFSET__);
          return true;
        })()""",
            TEXT=text,
            OFFSET=offset,
        )
    if not ok:
        raise RuntimeError(f"找不到滚动锚点：{text}")
    time.sleep(0.8)


def shot_table(cdp: CDP, name: str, *, height: int = 1000) -> Path:
    """从第一张可见表格的顶部开始裁剪，保留表头与数据行。"""
    box = evaluate(
        cdp,
        """(() => {
      const t = Array.from(document.querySelectorAll('table')).find(x => x.offsetParent !== null);
      if (!t) return null;
      const r = t.getBoundingClientRect();
      return {y: r.y + window.scrollY};
    })()""",
    )
    if not box:
        raise RuntimeError("找不到可见表格")
    import base64

    clip = {"x": 0, "y": max(0, box["y"] - 40), "width": 1680, "height": height, "scale": 1}
    raw = cdp.call("Page.captureScreenshot", format="png", clip=clip, captureBeyondViewport=True)["data"]
    path = OUT / f"{name}.png"
    path.write_bytes(base64.b64decode(raw))
    return path


def shot(cdp: CDP, name: str, *, full: bool = False, clip_top: str | None = None, clip_h: int = 1000) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.png"
    if clip_top:
        box = js(
            cdp,
            """(() => {
          const el = Array.from(document.querySelectorAll('div,h4,h3,h2,span,strong,summary,label,p'))
            .filter(x => x.offsetParent !== null && x.innerText && x.innerText.trim().includes(__TEXT__))
            .pop();
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return {y: r.y + window.scrollY, x: r.x + window.scrollX};
        })()""",
            TEXT=clip_top,
        )
        if not box:
            raise RuntimeError(f"找不到截图锚点：{clip_top}")
        clip = {"x": 0, "y": max(0, box["y"] - 16), "width": 1680, "height": clip_h, "scale": 1}
        raw = cdp.call("Page.captureScreenshot", format="png", clip=clip, captureBeyondViewport=True)["data"]
        import base64

        path.write_bytes(base64.b64decode(raw))
        return path
    if not full:
        cdp.screenshot(path)
        return path
    height = evaluate(cdp, "document.documentElement.scrollHeight")
    width = evaluate(cdp, "document.documentElement.scrollWidth")
    height = min(int(height), 3000)
    cdp.call("Emulation.setDeviceMetricsOverride", width=int(width), height=height, deviceScaleFactor=1, mobile=False)
    time.sleep(0.6)
    cdp.screenshot(path)
    cdp.call("Emulation.clearDeviceMetricsOverride")
    time.sleep(0.3)
    return path


def goto_app(cdp: CDP, *, width: int = 1680, height: int = 1050) -> None:
    cdp.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
    cdp.navigate(APP_URL)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if evaluate(cdp, "document.querySelectorAll('[role=tab]').length") >= 10:
            break
        time.sleep(0.5)
    time.sleep(1.5)


# ---------------------------------------------------------------- scenarios
def scenario_home(cdp: CDP) -> None:
    open_tab(cdp, "🔍 单股")
    shot(cdp, "01_home")


def scenario_single(cdp: CDP) -> None:
    open_tab(cdp, "🔍 单股")
    set_code(cdp, "600519.SH")
    js_click_text(cdp, "体检")
    wait_text(cdp, "MA5/20/60", timeout=180)
    time.sleep(1.0)
    shot(cdp, "02_single_stock", clip_top="【600519.SH】", clip_h=1000)
    print("单股：", panel_text(cdp)[:200].replace("\n", " "))


def scenario_screen(cdp: CDP) -> None:
    open_tab(cdp, "🎯 选股")
    js_click_text(cdp, "🚀 筛选")
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        rows = evaluate(cdp, "document.querySelectorAll('table tbody tr').length")
        if int(rows or 0) >= 10:
            break
        time.sleep(1.0)
    time.sleep(1.0)
    shot(cdp, "03_screening_conditions", clip_top="条件（基于自选股池）", clip_h=900)
    shot_table(cdp, "03_screening")
    print("选股：表格行数", evaluate(cdp, "document.querySelectorAll('table tbody tr').length"))


def scenario_recommend(cdp: CDP) -> None:
    open_tab(cdp, "📰 每日推荐")
    js_click_text(cdp, "加载最近一次（SQLite）")
    wait_text(cdp, "今日候选", timeout=90)
    shot(cdp, "04_recommendation_header", clip_top="每日推荐 ·", clip_h=560)
    shot(cdp, "04_recommendation", clip_top="今日候选", clip_h=1000)
    js_click_contains(cdp, "证据链（公告/研报/新闻/政策）")
    shot(cdp, "05_recommendation_evidence", clip_top="证据链（公告/研报/新闻/政策）", clip_h=1000)
    shot(cdp, "06_export", clip_top="下载结果（CSV / JSON）", clip_h=360)
    print("推荐：", panel_text(cdp)[:160].replace("\n", " "))


def scenario_multiperiod(cdp: CDP) -> None:
    open_tab(cdp, "📈 多周期")
    set_code(cdp, "600519.SH")
    js_click_text(cdp, "生成图表")
    wait_text(cdp, "根", timeout=180)
    time.sleep(1.5)
    shot(cdp, "07_multiperiod_header", clip_top="✅ 600519.SH", clip_h=300)
    shot(cdp, "07_multiperiod", clip_top="主图", clip_h=1000)
    print("多周期：", panel_text(cdp)[-300:].replace("\n", " "))


def scenario_tracking(cdp: CDP) -> None:
    open_tab(cdp, "📈 推荐跟踪")
    js_click_text(cdp, "刷新跟踪")
    wait_text(cdp, "累计", timeout=180)
    time.sleep(2)
    shot(cdp, "08_tracking", clip_top="组合净值：", clip_h=1000)
    print("跟踪：", panel_text(cdp)[panel_text(cdp).find("组合净值：") :][:220].replace("\n", " "))


SCENARIOS = {
    "home": scenario_home,
    "single": scenario_single,
    "screen": scenario_screen,
    "recommend": scenario_recommend,
    "multiperiod": scenario_multiperiod,
    "tracking": scenario_tracking,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default=",".join(SCENARIOS))
    parser.add_argument("--fresh", action="store_true", help="每个场景前重载页面")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    names = [n.strip() for n in args.only.split(",") if n.strip()]
    unknown = [n for n in names if n not in SCENARIOS]
    if unknown:
        parser.error(f"未知场景：{unknown}")
    cdp = connect(args.port)
    for name in names:
        print(f"== {name} ==")
        if args.fresh or name != names[0]:
            goto_app(cdp)
        SCENARIOS[name](cdp)
    cdp.close()
    print("done ->", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
