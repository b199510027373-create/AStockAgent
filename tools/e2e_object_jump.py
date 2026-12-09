"""Advisor Shell 对象跳转端到端回归（CDP 真实鼠标/键盘/输入事件）。

覆盖验收：命令面板输入对象代码回车 → 切到「研究」工作区，且单股代码框已预填该代码。
脚本只通过 DevTools Protocol 发真实事件（Input.dispatchMouseEvent / Input.insertText /
Input.dispatchKeyEvent），**不**在页面内合成键盘事件，因此断言的是用户真实路径。

前置条件（脚本会逐项检查，缺失时退出码 2 并打印下一步命令）：

1. 应用已启动（Advisor Shell 在 7861 起找空闲端口，占用则顺延到 7870）::

       .venv\\Scripts\\python.exe app.py

2. headless Chrome 已带 CDP 端口启动::

       & "$env:LOCALAPPDATA\\Google\\Chrome\\Application\\chrome.exe" `
           --headless=new --remote-debugging-port=9222 `
           --user-data-dir="$PWD\\.tmp\\chrome-e2e" --no-first-run --disable-gpu about:blank

3. 依赖 ``websockets``（gradio 的传递依赖，已随 requirements 安装）。

复跑::

    .venv\\Scripts\\python.exe tools\\e2e_object_jump.py

默认自动探测 7861–7870 上的 Gradio 应用；也可显式 ``--app-url http://127.0.0.1:7861``。
通过时把截图与运行清单写入 ``deliverables/screenshots/advisor-shell/``：

* ``e2e-object-jump.png``：回车后研究区单股代码框已预填的整页证据；
* ``e2e-object-jump.json``：对象、耗时、DOM 状态与复跑命令。

退出码：0 通过；1 脚本异常；2 前置条件不满足；3 断言失败（含诊断截图到 ``.tmp``）。
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as _dt
import json
import math
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = REPO_ROOT / "deliverables" / "screenshots" / "advisor-shell"
DEFAULT_OBJECT = "600519.SH"
DEFAULT_CDP_URL = "http://127.0.0.1:9222"
APP_PORT_RANGE = range(7861, 7871)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PRECONDITION = 2
EXIT_ASSERTION = 3

COMMAND_INPUT = "#ad-command-input textarea"
RESEARCH_ROOT = "#ad-workspace-research"
RESEARCH_CODE_INPUT = "#ad-research-single-code textarea"
ACTIVE_WORKSPACE = ".ad-workspace-on"

EVIDENCE_VIEWPORT_WIDTH = 1600
EVIDENCE_VIEWPORT_MIN_HEIGHT = 1450
EVIDENCE_VIEWPORT_MAX_HEIGHT = 3200
# resize 后页面可能重排变高；最多重测/重设三轮，仍不同屏则按断言失败处理。
_VIEWPORT_FIT_ATTEMPTS = 3

# 研究页顶部 landing 的高度随版本变化；截图前按实际文档高度撑高视口，避免代码框落在视口外。
_PAGE_HEIGHT_JS = (
    "Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0)"
)

# 选择器字面量只保留 RESEARCH_CODE_INPUT 一份，JS 侧从模板插值，避免两处各写一份而漂移。
_STATE_TEMPLATE = """
(() => {
  const code = document.querySelector('__CODE_SELECTOR__');
  const commandRoot = document.querySelector('#ad-command-input');
  const command = commandRoot ? commandRoot.querySelector('textarea') : null;
  const hint = document.querySelector('.ad-command-hint');
  return {
    active: [...document.querySelectorAll('.ad-workspace-on')].map((el) => el.id),
    code: code ? code.value : null,
    command: command ? command.value : null,
    command_focused: !!(
      commandRoot && document.activeElement && commandRoot.contains(document.activeElement)
    ),
    hint: hint ? hint.innerText : '',
  };
})()
"""
_STATE_JS = _STATE_TEMPLATE.replace("__CODE_SELECTOR__", RESEARCH_CODE_INPUT)

_VISIBLE_COMMAND_JS = """
(() => {
  const root = document.querySelector('#ad-command-input');
  const input = root ? root.querySelector('textarea') : null;
  return !!input && input.getClientRects().length > 0;
})()
"""

_COMMAND_RECT_JS = """
(() => {
  const root = document.querySelector('#ad-command-input');
  const input = root ? root.querySelector('textarea') : null;
  if (!input) { return null; }
  const rect = input.getBoundingClientRect();
  return {x: rect.x + rect.width / 2, y: rect.y + rect.height / 2};
})()
"""

# 截图前的位置复核：命令框与代码框的 rect 都必须完整落在当前视口内。
_VISIBILITY_TEMPLATE = """
(() => {
  const code = document.querySelector('__CODE_SELECTOR__');
  const commandRoot = document.querySelector('#ad-command-input');
  const command = commandRoot ? commandRoot.querySelector('textarea') : null;
  const rect = (el) => {
    if (!el) { return null; }
    const r = el.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, height: r.height};
  };
  return {viewport: window.innerHeight, command: rect(command), code: rect(code)};
})()
"""
_VISIBILITY_JS = _VISIBILITY_TEMPLATE.replace("__CODE_SELECTOR__", RESEARCH_CODE_INPUT)


class PreconditionError(RuntimeError):
    """启动前置条件不满足（退出码 2）。"""


class AssertionFailed(RuntimeError):
    """e2e 断言失败（退出码 3）。"""


class CDPError(RuntimeError):
    """DevTools Protocol 通信失败。"""


# ---------------------------------------------------------------------------
# 纯断言逻辑（单测直接覆盖，无需 Chrome）
# ---------------------------------------------------------------------------
def state_problems(state: dict[str, Any], expected_object: str) -> list[str]:
    """检查对象跳转后的 DOM 快照；返回问题列表（空 = 通过）。"""
    problems: list[str] = []
    active = state.get("active")
    if active != ["ad-workspace-research"]:
        problems.append(f"工作区未切到研究区：.ad-workspace-on={active!r}")
    if state.get("code") != expected_object:
        problems.append(f"单股代码框未预填：期望 {expected_object!r}，实际 {state.get('code')!r}")
    if state.get("command") != expected_object:
        problems.append(f"命令面板内容异常：期望 {expected_object!r}，实际 {state.get('command')!r}")
    hint = state.get("hint")
    if not isinstance(hint, str) or expected_object not in hint or "在研究区打开该对象" not in hint:
        problems.append(f"命令面板提示未显示对象跳转：{hint!r}")
    return problems


def _finite_float(value: object) -> float | None:
    """把页面高度/矩形坐标转成有限 float；bool、字符串、NaN、inf 一律视为不可用。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def evidence_viewport_height(page_height: object) -> int:
    """把页面实际高度夹成截图视口高度：不低于原 1600×1450，不超过上限。

    读不到真实高度时不再静默回退到 1450（那会重新截出看不到代码框的旧图），
    而是抛 ValueError，由调用方按断言失败（退出码 3）处理。
    """
    number = _finite_float(page_height)
    if number is None or number <= 0:
        raise ValueError(f"页面高度不可用：{page_height!r}")
    return min(max(int(number), EVIDENCE_VIEWPORT_MIN_HEIGHT), EVIDENCE_VIEWPORT_MAX_HEIGHT)


def visibility_problems(
    visibility: object, viewport_height: int, *, tolerance: float = 1.0
) -> list[str]:
    """检查命令框与研究区代码框是否完整落在截图视口内；返回问题列表（空 = 通过）。"""
    if not isinstance(visibility, dict):
        return ["resize 后未拿到命令框/代码框的位置"]
    problems: list[str] = []
    for key, label in (("command", "命令面板"), ("code", "研究区代码框")):
        rect = visibility.get(key)
        if not isinstance(rect, dict):
            problems.append(f"resize 后找不到{label}")
            continue
        top = _finite_float(rect.get("top"))
        bottom = _finite_float(rect.get("bottom"))
        if top is None or bottom is None:
            problems.append(f"{label}位置不可用：{rect!r}")
        elif top < -tolerance or bottom > viewport_height + tolerance or bottom <= top:
            problems.append(
                f"{label}不在视口内：top={top:.1f}, bottom={bottom:.1f}, viewport={viewport_height}"
            )
    return problems


# ---------------------------------------------------------------------------
# HTTP / 前置条件
# ---------------------------------------------------------------------------
def _http_get(url: str, timeout: float = 2.0) -> bytes:
    request = urllib.request.Request(url, headers={"Cache-Control": "no-store"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _is_gradio_app(app_url: str) -> bool:
    try:
        payload = _http_get(app_url.rstrip("/") + "/config", timeout=2.0)
    except (urllib.error.URLError, TimeoutError, OSError):
        return False
    try:
        config = json.loads(payload)
    except ValueError:
        return False
    return isinstance(config, dict) and "components" in config


def discover_app_url(explicit: str | None, *, timeout: float = 2.0) -> str:
    """显式 URL 先做健康检查；未给则探测 7861–7870 上第一个 Gradio 应用。"""
    if explicit:
        if _is_gradio_app(explicit):
            return explicit.rstrip("/")
        raise PreconditionError(
            f"{explicit} 不是可达的 Gradio 应用。先启动 `.venv\\Scripts\\python.exe app.py`，"
            "并确认控制台打印的端口。"
        )

    deadline = time.monotonic() + timeout
    candidates = [f"http://127.0.0.1:{port}" for port in APP_PORT_RANGE]
    while time.monotonic() < deadline:
        for candidate in candidates:
            if _is_gradio_app(candidate):
                return candidate
        time.sleep(0.25)
    raise PreconditionError(
        "未在 7861–7870 找到 Gradio 应用。先启动 `.venv\\Scripts\\python.exe app.py`，"
        "或用 `--app-url http://127.0.0.1:<端口>` 指定。"
    )


def chrome_candidates() -> list[Path]:
    candidates: list[Path] = []
    env_path = os.environ.get("CHROME_PATH")
    if env_path:
        candidates.append(Path(env_path))
    for name in ("chrome", "chrome.exe", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Google/Chrome/Application/chrome.exe")
    candidates.extend(
        [
            Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
            Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
        ]
    )
    return [path for path in candidates if path.exists()]


def chrome_hint() -> str:
    """返回 Chrome 可执行文件或可复制的启动命令，用于前置条件失败提示。"""
    found = chrome_candidates()
    chrome = str(found[0]) if found else "chrome"
    return (
        f'& "{chrome}" --headless=new --remote-debugging-port=9222 '
        f'--user-data-dir="{REPO_ROOT / ".tmp" / "chrome-e2e"}" '
        "--no-first-run --disable-gpu about:blank"
    )


def wait_page_target(cdp_url: str, *, timeout: float = 10.0) -> dict[str, Any]:
    """等待 headless Chrome 暴露一个 page target。"""
    list_url = cdp_url.rstrip("/") + "/json/list"
    deadline = time.monotonic() + timeout
    last_error: str | None = None
    while time.monotonic() < deadline:
        try:
            pages = json.loads(_http_get(list_url, timeout=2.0))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_error = str(exc)
        else:
            for page in pages:
                if page.get("type") == "page" and page.get("webSocketDebuggerUrl"):
                    return page
            last_error = "CDP 已响应，但没有 page target"
        time.sleep(0.25)
    raise PreconditionError(
        f"无法连接 CDP {list_url}（{last_error or '超时'}）。先启动 headless Chrome：\n  {chrome_hint()}"
    )


# ---------------------------------------------------------------------------
# CDP 客户端
# ---------------------------------------------------------------------------
class CDP:
    def __init__(self, ws_url: str, *, timeout: float = 30.0) -> None:
        try:
            from websockets.sync.client import connect
        except ImportError as exc:  # pragma: no cover - 环境缺失时给出可执行提示
            raise PreconditionError(
                "缺少 websockets（gradio 的传递依赖）。先 `.venv\\Scripts\\python.exe -m pip install -r requirements.txt`。"
            ) from exc
        self._ws = connect(ws_url, max_size=64 * 1024 * 1024, open_timeout=timeout)
        self._mid = 0

    def close(self) -> None:
        self._ws.close()

    def send(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0) -> dict[str, Any]:
        self._mid += 1
        seq = self._mid
        self._ws.send(json.dumps({"id": seq, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPError(f"{method} 等待响应超时（{timeout:.0f}s）")
            try:
                raw = self._ws.recv(timeout=remaining)
            except TimeoutError as exc:
                raise CDPError(f"{method} 等待响应超时（{timeout:.0f}s）") from exc
            data = json.loads(raw)
            if data.get("id") != seq:
                continue
            if "error" in data:
                raise CDPError(f"{method}: {data['error']}")
            return data.get("result", {})

    def eval_js(
        self, expression: str, *, timeout: float = 30.0, raise_on_exception: bool = False
    ) -> Any:
        result = self.send(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True, "timeout": int(timeout * 1000)},
            timeout=timeout,
        )
        if raise_on_exception:
            details = result.get("exceptionDetails")
            if isinstance(details, dict):
                exception = details.get("exception")
                text = ""
                if isinstance(exception, dict):
                    text = str(exception.get("description") or "")
                text = text or str(details.get("text") or "未知错误")
                raise CDPError(f"Runtime.evaluate 异常：{text}")
        return result.get("result", {}).get("value")

    def pump(self, seconds: float) -> None:
        """空转期间排空事件队列，避免 Gradio 事件把 WebSocket 缓冲塞满。"""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            remaining = max(0.0, end - time.monotonic())
            with contextlib.suppress(TimeoutError):
                self._ws.recv(timeout=min(0.05, remaining))

    def wait_for(self, expression: str, predicate: Callable[[Any], bool], *, timeout: float) -> Any:
        deadline = time.monotonic() + timeout
        last: Any = None
        while time.monotonic() < deadline:
            last = self.eval_js(expression)
            if predicate(last):
                return last
            self.pump(0.1)
        return last

    def click(self, x: float, y: float) -> None:
        for event in ("mousePressed", "mouseReleased"):
            self.send(
                "Input.dispatchMouseEvent",
                {"type": event, "x": x, "y": y, "button": "left", "clickCount": 1},
            )
        self.pump(0.3)

    def insert_text(self, text: str) -> None:
        self.send("Input.insertText", {"text": text})
        self.pump(0.3)

    def press_enter(self) -> None:
        """真实按键序列：rawKeyDown → char → keyUp（与浏览器输入法路径一致）。"""
        base = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}
        for event_type in ("rawKeyDown", "char", "keyUp"):
            params: dict[str, Any] = {"type": event_type, **base}
            if event_type == "char":
                params["text"] = "\r"
                params["unmodifiedText"] = "\r"
            self.send("Input.dispatchKeyEvent", params)
        self.pump(0.2)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _capture(cdp: CDP, path: Path) -> None:
    payload = cdp.send("Page.captureScreenshot", {"format": "png"})
    data = payload.get("data")
    if not data:
        raise AssertionFailed("Page.captureScreenshot 未返回图片数据")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.b64decode(data))


def _save_failure_shot(cdp: CDP | None) -> None:
    if cdp is None:
        return
    path = REPO_ROOT / ".tmp" / "e2e-object-jump-failure.png"
    try:
        _capture(cdp, path)
        print(f"[info] 诊断截图：{path}", file=sys.stderr)
    # 写盘失败（只读/磁盘满/.tmp 被占用）与 b64 解码失败也不得把 exit 3 掩盖成 exit 1。
    except (CDPError, AssertionFailed, OSError, ValueError) as exc:
        print(f"[info] 诊断截图失败：{exc}", file=sys.stderr)


def _fit_evidence_viewport(cdp: CDP, object_code: str) -> tuple[int, dict[str, Any]]:
    """把视口撑到页面实际高度，并复核命令框/代码框都在视口内。

    resize 会让 Gradio 重新布局，所以每轮都重新测量页面高度、重读 DOM 快照并检查
    两个输入框的 rect；读不到高度或复核不通过都按断言失败处理，绝不回退旧视口。
    """
    current: int | None = None
    last_problems: list[str] = ["未尝试"]
    for _ in range(_VIEWPORT_FIT_ATTEMPTS):
        try:
            raw_height = cdp.eval_js(_PAGE_HEIGHT_JS, raise_on_exception=True)
            height = evidence_viewport_height(raw_height)
        except (CDPError, ValueError) as exc:
            raise AssertionFailed(f"无法确定截图视口高度：{exc}") from exc

        if height != current:
            cdp.send(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": EVIDENCE_VIEWPORT_WIDTH,
                    "height": height,
                    "deviceScaleFactor": 1,
                    "mobile": False,
                },
            )
            cdp.pump(0.2)
            current = height

        cdp.eval_js("window.scrollTo(0, 0)")
        cdp.pump(0.2)

        state = cdp.eval_js(_STATE_JS)
        if not isinstance(state, dict):
            raise AssertionFailed("截图前复核失败：resize 后无法读取研究区 DOM 快照")
        problems = state_problems(state, object_code)
        if problems:
            raise AssertionFailed("截图前复核失败：" + "；".join(problems))

        visibility = cdp.eval_js(_VISIBILITY_JS)
        last_problems = visibility_problems(visibility, height)
        if not last_problems:
            return height, state
        if height >= EVIDENCE_VIEWPORT_MAX_HEIGHT:
            break
    raise AssertionFailed("视口内未同时包含命令面板与研究区代码框：" + "；".join(last_problems))


def run(args: argparse.Namespace) -> int:
    object_code = args.object
    out_dir = Path(args.out_dir).resolve()
    if not out_dir.is_relative_to(REPO_ROOT):
        # 允许自定义目录，但默认值必须落在仓库内，让证据随代码归档。
        print(f"[warn] 输出目录不在仓库内：{out_dir}", file=sys.stderr)

    app_url = discover_app_url(args.app_url)
    page = wait_page_target(args.cdp_url)
    print(f"[precheck] app: {app_url}")
    print(f"[precheck] cdp: {page['webSocketDebuggerUrl']}")
    print(f"[precheck] chrome: {chrome_candidates()[0] if chrome_candidates() else '未找到（复用已启动实例）'}")

    cdp: CDP | None = None
    try:
        cdp = CDP(page["webSocketDebuggerUrl"])
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")
        cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": EVIDENCE_VIEWPORT_WIDTH,
                "height": EVIDENCE_VIEWPORT_MIN_HEIGHT,
                "deviceScaleFactor": 1,
                "mobile": False,
            },
        )
        cdp.send("Page.navigate", {"url": f"{app_url}/?t={int(time.time())}"})

        visible = cdp.wait_for(
            _VISIBLE_COMMAND_JS,
            bool,
            timeout=args.load_timeout,
        )
        if not visible:
            raise AssertionFailed(f"页面 {args.load_timeout:.0f}s 内未出现命令面板（{COMMAND_INPUT}）")

        rect = cdp.eval_js(_COMMAND_RECT_JS)
        if not rect:
            raise AssertionFailed(f"命令面板不可见，找不到 {COMMAND_INPUT}")
        cdp.click(rect["x"], rect["y"])

        focused = cdp.eval_js(
            "(() => { const r = document.querySelector('#ad-command-input');"
            " return !!(r && document.activeElement && r.contains(document.activeElement)); })()"
        )
        if not focused:
            raise AssertionFailed("真实鼠标点击后命令面板未获得焦点（DOM/遮挡可能变了）")

        cdp.insert_text(object_code)
        cdp.pump(0.2)
        typed = cdp.eval_js(
            "(() => { const r = document.querySelector('#ad-command-input');"
            " const t = r ? r.querySelector('textarea') : null; return t ? t.value : null; })()"
        )
        if typed != object_code:
            raise AssertionFailed(f"Input.insertText 未写入命令面板：期望 {object_code!r}，实际 {typed!r}")

        before = cdp.eval_js(_STATE_JS)
        started = time.monotonic()
        cdp.press_enter()

        state = cdp.wait_for(
            _STATE_JS,
            lambda value: isinstance(value, dict)
            and value.get("active") == ["ad-workspace-research"]
            and value.get("code") == object_code,
            timeout=args.timeout,
        )
        elapsed = time.monotonic() - started

        problems = state_problems(state or {}, object_code)
        if problems:
            raise AssertionFailed("；".join(problems))

        viewport_height, state = _fit_evidence_viewport(cdp, object_code)

        png_path = out_dir / "e2e-object-jump.png"
        manifest_path = out_dir / "e2e-object-jump.json"
        _capture(cdp, png_path)

        manifest = {
            "object": object_code,
            "assertion": "命令面板回车 → 研究区激活 + 单股代码框预填（真实鼠标/输入/键盘事件）",
            "app_url": app_url,
            "cdp_url": args.cdp_url,
            "checked_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "prefill_elapsed_s": round(elapsed, 3),
            "before": before,
            "after": state,
            "viewport": {"width": EVIDENCE_VIEWPORT_WIDTH, "height": viewport_height},
            "screenshot": png_path.name,
            "rerun": "python tools/e2e_object_jump.py",
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        print(f"[pass] 工作区已切到研究区，代码框预填 {object_code}（{elapsed:.2f}s）")
        print(f"[pass] 截图：{png_path}")
        print(f"[pass] 清单：{manifest_path}")
        return EXIT_OK
    except AssertionFailed as exc:
        _save_failure_shot(cdp)
        print(f"[FAIL] {exc}", file=sys.stderr)
        return EXIT_ASSERTION
    finally:
        if cdp is not None:
            cdp.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Advisor Shell 对象跳转 e2e（CDP 真实输入事件）")
    parser.add_argument("--app-url", help="Gradio 应用地址；省略时探测 7861–7870")
    parser.add_argument("--cdp-url", default=DEFAULT_CDP_URL, help=f"Chrome CDP 地址（默认 {DEFAULT_CDP_URL}）")
    parser.add_argument("--object", default=DEFAULT_OBJECT, help=f"要跳转的对象代码（默认 {DEFAULT_OBJECT}）")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="截图与清单输出目录")
    parser.add_argument("--timeout", type=float, default=15.0, help="回车后等待预填的秒数")
    parser.add_argument("--load-timeout", type=float, default=90.0, help="页面加载等待命令面板的秒数")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    try:
        return run(args)
    except PreconditionError as exc:
        print(f"[precondition] {exc}", file=sys.stderr)
        return EXIT_PRECONDITION
    except KeyboardInterrupt:
        print("[info] 已中断", file=sys.stderr)
        return EXIT_ERROR
    except (CDPError, OSError, ValueError, KeyError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
