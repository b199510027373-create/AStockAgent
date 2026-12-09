"""`tests/smoke/agent_ui` 的静态契约与纯函数单测（plan-20261119-001 验收 1–5）。

这组测试保证冒烟脚本本身「可复现、可维护、不进普通 CI」：

- 不残留本机绝对路径 / 账号名 / token / 大截图；
- 六条路径的 id 与 README 一一对应；
- 普通 CI（ci.yml）不会误跑需要浏览器的冒烟，只有独立 nightly 入口；
- 启动脚本的路径与端口逻辑是纯函数，可在这里直接验证。
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import re
import socket
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SMOKE_DIR = REPO_ROOT / "tests" / "smoke" / "agent_ui"
DRIVER = SMOKE_DIR / "smoke_drive.py"
RUNNER = SMOKE_DIR / "run_smoke.py"
CDP = SMOKE_DIR / "cdp.py"
FIXTURE_APP = SMOKE_DIR / "fixture_app.py"
README = SMOKE_DIR / "README.md"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
NIGHTLY = WORKFLOWS / "agent-ui-smoke.yml"
CI = WORKFLOWS / "ci.yml"
REQUIREMENTS_DEV = REPO_ROOT / "requirements-dev.txt"
DOM_TEST = REPO_ROOT / "tests" / "test_advisor_dom.py"

EXPECTED_CHECKS = ("upload", "stream", "steps", "figure", "citations", "interrupt")
MAX_FIXTURE_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 512 * 1024

_TEXT_SUFFIXES = {".py", ".md", ".yml", ".yaml", ".txt", ".json", ".ps1", ".sh"}
_SCREENSHOT_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
#: 运行期产物（浏览器 profile、日志、临时库），已被 .gitignore 排除，不参与入库检查。
_RUNTIME_DIRS = {".workdir", "__pycache__"}

#: 只匹配「某台机器上的家目录」与常见凭据前缀，不误伤 macOS 的 /Applications 等系统路径。
_PERSONAL_OR_SECRET_PATTERNS = (
    (re.compile(r"[A-Za-z]:\\Users\\", re.IGNORECASE), "Windows 个人目录"),
    (re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]+/"), "Unix 个人目录"),
    (re.compile(r"b1995", re.IGNORECASE), "个人账号名"),
    (re.compile(r"sk-[A-Za-z0-9]{16,}"), "类 OpenAI 密钥"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "GitHub token"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{20,}"), "Bearer token"),
    (re.compile(r"(?i)api[_-]?key\s*[:=]\s*[\"'][^\"']{8,}"), "硬编码 api_key"),
)


def _shipped_files() -> list[Path]:
    """目录里真正会入库的文件（跳过 .workdir / __pycache__ 等运行期产物）。"""
    assert SMOKE_DIR.is_dir(), f"冒烟目录不存在：{SMOKE_DIR}"
    return sorted(
        path
        for path in SMOKE_DIR.rglob("*")
        if path.is_file()
        and not any(part in _RUNTIME_DIRS for part in path.relative_to(SMOKE_DIR).parts)
    )


def _text_files() -> list[Path]:
    return [path for path in _shipped_files() if path.suffix.lower() in _TEXT_SUFFIXES]


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"无法加载 {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _driver_checks() -> tuple[str, ...]:
    tree = ast.parse(DRIVER.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "CHECKS" for target in node.targets
        ):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError("smoke_drive.py 里找不到 CHECKS 常量")


def _module_literal(path: Path, name: str) -> object:
    """读模块顶层的常量（不执行模块，避免为一个字符串拉起 Gradio）。

    支持字面量与「只由本模块顶层字面量拼出来的 f-string」，例如
    ``FIGURE_CAPTION = f"{CHART_TITLE}｜数据截至 {DATA_AS_OF}..."``。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    scalars: dict[str, object] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
        ):
            scalars[node.targets[0].id] = node.value.value
    for node in tree.body:
        if not (
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
        ):
            continue
        value = node.value
        if isinstance(value, ast.Constant):
            return value.value
        if isinstance(value, ast.JoinedStr):
            parts: list[str] = []
            for item in value.values:
                if isinstance(item, ast.Constant):
                    parts.append(str(item.value))
                elif isinstance(item, ast.FormattedValue) and isinstance(item.value, ast.Name):
                    parts.append(str(scalars[item.value.id]))
                else:
                    raise TypeError(f"{path.name}:{name} 含无法静态求值的片段")
            return "".join(parts)
        raise AssertionError(f"{path.name}:{name} 不是可静态求值的常量")
    raise AssertionError(f"{path.name} 里找不到常量 {name}")


def _workflow(path: Path) -> dict:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(raw, dict), f"{path.name} 不是合法的 workflow YAML"
    return raw


def _triggers(raw: dict) -> dict:
    # YAML 1.1 会把未加引号的 `on:` 解析成布尔 True。
    value = raw.get("on", raw.get(True))
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------------------
# 验收 1–2：干净检出可运行、不含本机路径/密钥/大体积截图
# ---------------------------------------------------------------------------
def test_smoke_package_has_no_personal_paths_or_secrets() -> None:
    hits: list[str] = []
    for path in _text_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pattern, label in _PERSONAL_OR_SECRET_PATTERNS:
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                hits.append(f"{path.relative_to(REPO_ROOT)}:{line} {label} -> {match.group(0)!r}")
    assert not hits, "冒烟脚本残留本机路径/凭据：\n" + "\n".join(hits)


def test_smoke_package_ships_only_small_fixtures() -> None:
    images = [
        path.relative_to(REPO_ROOT)
        for path in _shipped_files()
        if path.suffix.lower() in _SCREENSHOT_SUFFIXES
    ]
    assert not images, f"冒烟目录不应包含截图：{images}"

    fixtures = SMOKE_DIR / "fixtures"
    pdf = fixtures / "年报.pdf"
    xlsx = fixtures / "利润表.xlsx"
    for path in (pdf, xlsx):
        assert path.is_file(), f"缺少夹具：{path}"
        assert path.stat().st_size <= MAX_FIXTURE_BYTES, f"夹具过大：{path}"

    total = sum(path.stat().st_size for path in _shipped_files())
    assert total <= MAX_PACKAGE_BYTES, f"冒烟目录总大小 {total}B 超过 {MAX_PACKAGE_BYTES}B"


def test_smoke_scripts_are_not_collected_by_pytest() -> None:
    collected = [
        path.name
        for path in _shipped_files()
        if path.suffix == ".py"
        and (path.name.startswith("test_") or path.name.endswith("_test.py") or path.name == "conftest.py")
    ]
    assert not collected, f"这些文件会被主测试流水线收集（冒烟应手动/nightly 触发）：{collected}"


# ---------------------------------------------------------------------------
# 验收 3–4：README 与六条路径一一对应
# ---------------------------------------------------------------------------
def test_six_checks_match_readme_and_fixture() -> None:
    assert _driver_checks() == EXPECTED_CHECKS
    readme = README.read_text(encoding="utf-8")
    for check in EXPECTED_CHECKS:
        assert f"`{check}`" in readme, f"README 没有说明 {check} 路径"
    for label in ("上传", "流式", "步骤", "内嵌图", "引用", "中断"):
        assert label in readme, f"README 缺少「{label}」路径的描述"


def test_readme_documents_dependencies_start_failure_and_limits() -> None:
    readme = README.read_text(encoding="utf-8")
    needles = (
        "## 依赖",
        "## 快速开始",
        "## 失败判据",
        "## 已知限制",
        "退出码",
        "run_smoke.py",
        "agent-ui-smoke.yml",
        "--shots-dir",
        "AGENT_SMOKE_BROWSER",
    )
    missing = [needle for needle in needles if needle not in readme]
    assert not missing, f"README 缺少章节/说明：{missing}"


def test_fixture_app_supports_both_scenarios() -> None:
    source = FIXTURE_APP.read_text(encoding="utf-8")
    assert '"degraded"' in source and '"interactive"' in source
    assert "AGENT_FILES_DIR" in source, "夹具必须把上传目录指到工作目录"
    assert "chunk_delay" in source, "夹具需要可调流式延时，中断路径才稳定"


# ---------------------------------------------------------------------------
# 验收 5：默认不进普通 CI，提供手动/nightly 入口
# ---------------------------------------------------------------------------
def test_plain_ci_does_not_run_the_browser_smoke() -> None:
    text = CI.read_text(encoding="utf-8").lower()
    assert "smoke" not in text, "ci.yml 不应包含浏览器冒烟（验收 5：默认不进普通 CI）"
    assert "tests/smoke" not in text, "ci.yml 不应收集 tests/smoke"


def test_nightly_workflow_is_scheduled_and_manual_only() -> None:
    raw = _workflow(NIGHTLY)
    triggers = _triggers(raw)
    assert "schedule" in triggers, "nightly 需要 schedule 触发器"
    assert "workflow_dispatch" in triggers, "nightly 需要手动触发入口"
    assert "push" not in triggers and "pull_request" not in triggers, "nightly 不应随 push/PR 运行"

    steps = raw["jobs"]["smoke"]["steps"]
    runs = [str(step.get("run", "")) for step in steps]
    assert any("tests/smoke/agent_ui/run_smoke.py" in run for run in runs), "nightly 必须调用固定启动脚本"
    assert any("--keep-workdir" in run for run in runs), "nightly 必须保留工作目录，失败才有日志可看"
    uploads = [step for step in steps if "upload-artifact" in str(step.get("uses", ""))]
    assert uploads, "nightly 需要上传失败证据（report.json / run.json / 日志）"
    path = str(uploads[0].get("with", {}).get("path", ""))
    for needed in ("report.json", "run.json", "*.log"):
        assert needed in path, f"artifact 路径应包含 {needed}（启动失败只有 run.json/日志）"
    assert str(uploads[0].get("if", "")).strip().lower() == "always()", (
        "上传步骤必须用 if: always()，否则失败时不会上传证据"
    )
    assert uploads[0].get("with", {}).get("include-hidden-files") is True, (
        "工作目录是 .workdir（点开头），upload-artifact v4 默认排除隐藏文件，必须显式打开"
    )


def test_nightly_runs_advisor_dom_regression() -> None:
    """plan-20261209-002：六画布可见性/命令跳转必须有真实浏览器回归入口。"""
    raw = _workflow(NIGHTLY)
    steps = raw["jobs"]["advisor-dom-e2e"]["steps"]
    runs = [str(step.get("run", "")) for step in steps]
    assert any("tests/test_advisor_dom.py" in run and "-m ui" in run for run in runs), (
        "nightly 需要运行 tests/test_advisor_dom.py -m ui"
    )
    uploads = [step for step in steps if "upload-artifact" in str(step.get("uses", ""))]
    assert uploads, "DOM 回归失败时需要上传截图证据"
    assert str(uploads[0].get("if", "")).strip().lower() == "always()", (
        "证据上传必须用 if: always()"
    )
    assert uploads[0].get("with", {}).get("include-hidden-files") is True, (
        "证据目录在 .workdir 下，必须显式包含隐藏文件"
    )


def test_nightly_installs_the_websocket_driver_dependency() -> None:
    assert CDP.is_file()
    assert "websocket" in CDP.read_text(encoding="utf-8"), "cdp.py 应使用 websocket-client"
    requirements = REQUIREMENTS_DEV.read_text(encoding="utf-8")
    assert re.search(r"^websocket-client==\d", requirements, re.MULTILINE), (
        "requirements-dev.txt 需要锁定 websocket-client（nightly 只装这个文件）"
    )


# ---------------------------------------------------------------------------
# 启动脚本的纯函数：路径不写死、端口自动挑、失败给清楚原因
# ---------------------------------------------------------------------------
def test_runner_derives_repo_root_from_file_location() -> None:
    runner = _load(RUNNER, "agent_smoke_run")
    assert runner.REPO_ROOT == REPO_ROOT, "run_smoke.py 必须从 __file__ 推导仓库根，不能写死路径"
    assert runner.DEFAULT_TIMEOUT == 300.0
    assert runner.browser_candidates(), "按平台至少要给出一组浏览器候选"


def test_runner_finds_a_free_port_and_reports_missing_browser() -> None:
    runner = _load(RUNNER, "agent_smoke_run")
    port = runner.pick_free_port()
    assert 0 < port < 65536
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))
    with pytest.raises(FileNotFoundError, match="指定的浏览器不存在"):
        runner.find_browser("definitely-not-a-browser-binary")
    assert runner.find_browser(sys.executable) == sys.executable, "显式路径应原样返回"


def test_optional_browser_lookup_skips_missing_but_keeps_explicit_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _load(RUNNER, "agent_smoke_optional_browser")
    monkeypatch.delenv(runner.BROWSER_ENV, raising=False)
    monkeypatch.setattr(runner, "browser_candidates", list)
    assert runner.find_browser_optional() is None, "环境缺浏览器应返回 None 供用例 skip"
    # 启动脚本仍应把缺件报清楚（不能静默返回空）。
    with pytest.raises(FileNotFoundError, match="找不到 Chrome/Edge"):
        runner.find_browser()
    # 显式指错属于配置错误，不应被当成环境缺件跳过。
    monkeypatch.setenv(runner.BROWSER_ENV, "definitely-not-a-browser-binary")
    with pytest.raises(FileNotFoundError, match="指定的浏览器不存在"):
        runner.find_browser_optional()


def test_advisor_dom_helper_skips_when_browser_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = importlib.import_module("tests.smoke.agent_ui.run_smoke")
    dom = _load(DOM_TEST, "advisor_dom_skip_helper")
    monkeypatch.setattr(runner, "find_browser_optional", lambda: None)
    with pytest.raises(pytest.skip.Exception):
        dom._browser_or_skip()


def test_runner_waits_for_log_and_closed_port() -> None:
    runner = _load(RUNNER, "agent_smoke_run")
    # 用本文件自身当「日志」：内容里含 smoke，且不写任何临时文件。
    # 拼出来的 needle 保证全文都不出现（直接写字面量会命中测试自身源码）。
    absent = "QZX" + "-ABSENT"
    assert runner.wait_for_log(Path(__file__), "agent_ui_smoke_contract", timeout=1)
    assert not runner.wait_for_log(Path(__file__), absent, timeout=0.3)
    assert not runner.wait_for_log(SMOKE_DIR / "no-such.log", "READY", timeout=0.3)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        closed = int(sock.getsockname()[1])
    assert not runner.wait_port("127.0.0.1", closed, timeout=0.3)


def test_cdp_debug_address_is_overridable(monkeypatch: pytest.MonkeyPatch) -> None:
    cdp = _load(CDP, "agent_smoke_cdp")
    assert cdp.DEFAULT_DEBUG_HOST == "127.0.0.1"
    assert cdp.DEFAULT_DEBUG_PORT == 9223
    monkeypatch.delenv(cdp.DEBUG_HOST_ENV, raising=False)
    monkeypatch.delenv(cdp.DEBUG_PORT_ENV, raising=False)
    assert cdp.debug_url() == "http://127.0.0.1:9223"
    monkeypatch.setenv(cdp.DEBUG_PORT_ENV, "1234")
    monkeypatch.setenv(cdp.DEBUG_HOST_ENV, "192.0.2.10")
    assert cdp.debug_url() == "http://192.0.2.10:1234"


def test_cdp_tries_all_loopback_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    # 回归：Windows 上 Edge 的 DevTools 只监听 [::1]，只试 127.0.0.1 会假失败。
    cdp = _load(CDP, "agent_smoke_cdp")
    monkeypatch.delenv(cdp.DEBUG_HOST_ENV, raising=False)
    monkeypatch.delenv(cdp.DEBUG_PORT_ENV, raising=False)
    bases = cdp._candidate_bases()
    assert bases[0] == "http://127.0.0.1:9223"
    assert "http://localhost:9223" in bases
    assert "http://[::1]:9223" in bases
    monkeypatch.setenv(cdp.DEBUG_HOST_ENV, "192.0.2.10")
    assert cdp._candidate_bases() == ["http://192.0.2.10:9223"], "显式远端主机不应回退到本机别名"
    assert cdp._candidate_bases(url="http://127.0.0.1:1/") == ["http://127.0.0.1:1"]


def test_gitignore_excludes_local_scratch_artifacts() -> None:
    text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for needle in (".smoke-agent-ui/", "tests/smoke/agent_ui/.workdir/"):
        assert needle in text, f".gitignore 缺少 {needle}"


# ---------------------------------------------------------------------------
# 评审回归（rev-20261120-001）：启动失败也要留证据、降级断言不能静默跳过、
# 图注双方一致、驱动超时预算真的生效。
# ---------------------------------------------------------------------------
def test_driver_and_fixture_agree_on_chart_marker_and_caption() -> None:
    # 回归：两处各写一份常量，注释却说契约测试会看——现在真的看。
    assert _module_literal(DRIVER, "CHART_MARKER") == _module_literal(FIXTURE_APP, "CHART_MARKER")
    caption = _module_literal(DRIVER, "FIGURE_CAPTION")
    assert caption == _module_literal(FIXTURE_APP, "FIGURE_CAPTION")
    assert isinstance(caption, str) and caption in README.read_text(encoding="utf-8"), (
        "README 的图注判据必须与夹具/驱动保持一致"
    )


def test_runner_writes_run_json_on_every_startup_stage(tmp_path: Path) -> None:
    # 回归：启动失败曾直接 return 1，工作目录里没有 run.json，nightly 拿不到证据。
    runner = _load(RUNNER, "agent_smoke_run")
    workdir = tmp_path / "work"
    workdir.mkdir()
    path = runner._write_summary(
        workdir,
        {"stage": "browser", "ok": False, "error": "browser debug endpoint not ready"},
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["stage"] == "browser"
    assert payload["ok"] is False
    assert payload["error"] == "browser debug endpoint not ready"

    source = RUNNER.read_text(encoding="utf-8")
    for stage in (
        '"stage": "fixture"',
        'summary["stage"] = "degraded"',
        'summary["stage"] = "browser"',
        'summary["stage"] = "driver"',
        'summary["stage"] = "done"',
    ):
        assert stage in source, f"run.json 缺少阶段标记 {stage}"
    assert "raise _Abort" in source, "启动失败必须走统一收尾，否则 run.json 会缺证据"


def test_expected_degraded_fixture_is_not_skipped_silently() -> None:
    # 回归：降级夹具没起来只 WARN，结果仍 SMOKE OK，与 --no-degraded 无法区分。
    source = RUNNER.read_text(encoding="utf-8")
    assert '"degraded_expected": not args.no_degraded' in source
    assert 'summary["error"] = "degraded fixture not ready"' in source
    assert "INFO --no-degraded：跳过降级横幅断言" in source
    driver = DRIVER.read_text(encoding="utf-8")
    assert '"skipped": "no --degraded-url"' in driver, "驱动要在 report.json 标记降级断言未运行"


def test_driver_timeout_budget_is_wired_not_ignored() -> None:
    # 回归：--timeout 解析后从未使用，各步硬编码最坏约 765s。
    source = DRIVER.read_text(encoding="utf-8")
    assert "_DEADLINE = started + args.timeout" in source
    assert "def _timeout(" in source
    assert "driver timeout" in source
    leftovers = re.findall(r"\btimeout=[0-9]", source)
    assert not leftovers, f"还有硬编码 timeout 没用预算收敛：{leftovers}"


def test_interrupt_recheck_requires_a_new_completion_marker() -> None:
    # 回归：第三轮的完成判据只看全页 ✅ 已完成，会被第一轮标记或本轮流式中间态提前满足。
    source = DRIVER.read_text(encoding="utf-8")
    assert "_completed_count" in source
    assert "completed_before = _completed_count(cdp)" in source
    assert "done > {completed_before}" in source
    assert "!last.includes('正在输出回答')" in source
    assert "!last.includes('正在分析问题')" in source
    assert "没有新增完成标记" in source
    readme = README.read_text(encoding="utf-8")
    assert "必须**新增**一次" in readme, "README 的 interrupt 判据要与增量断言一致"


def test_driver_timeout_keeps_driver_log(tmp_path: Path) -> None:
    # 回归：TimeoutExpired 分支丢掉 stdout/stderr，README 的「失败保留 driver.log」不成立。
    source = RUNNER.read_text(encoding="utf-8")
    assert "except subprocess.TimeoutExpired as exc:" in source
    assert 'summary["driver_log"] = "driver.log"' in source
    assert "_as_text(exc.stdout)" in source
    assert "强制结束前的输出已写入" in source

    runner = _load(RUNNER, "agent_smoke_run_log")
    assert runner._as_text(None) == ""
    assert runner._as_text("partial") == "partial"
    assert runner._as_text(b"\xe5\xa4\xb1\xe8\xb4\xa5") == "失败"
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps({"ok": False, "error": "AssertionError: driver timeout（预算用尽）"}),
        encoding="utf-8",
    )
    assert runner._driver_error(report, 1) == "driver timeout"
    assert runner._driver_error(tmp_path / "missing.json", 2) == "driver exited with code 2"
    readme = README.read_text(encoding="utf-8")
    assert "可能缺失" in readme, "README 要写清强杀时 report.json 可能缺失、driver.log 仍会写"


# ---------------------------------------------------------------------------
# 回归（plan-20261210-002）：引用锚点已按轮次命名空间化（#cite-1-1），
# 驱动不能再写死 #cite-1；引用区渲染有先后，必须有限等待 + 重试，超时带 DOM 证据。
# ---------------------------------------------------------------------------
def _citation_driver() -> ModuleType:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from tests.smoke.agent_ui import smoke_drive

    return smoke_drive


class _FakeCitationCDP:
    """只实现 check_citations 用到的 JS 求值，模拟流式后的引用 DOM。

    anchors_after / cards_after 分开控制「锚点先就绪、详情卡后挂载」的真实时序；
    click_misses 模拟点击瞬间节点被流式重渲染替换、querySelector 落空。
    """

    def __init__(
        self,
        *,
        anchors: list[str],
        cards: list[str],
        card_text: str = "文件：年报.pdf\n定位：第 2 页",
        anchors_after: int = 0,
        cards_after: int = 0,
        click_misses: int = 0,
        hash_on_click: bool = True,
        body: str = "文件：年报.pdf\n定位：第 2 页\n✅ 已完成",
    ) -> None:
        self.anchors = anchors
        self.cards = cards
        self.card_text = card_text
        self.anchors_after = anchors_after
        self.cards_after = cards_after
        self.click_misses = click_misses
        self.hash_on_click = hash_on_click
        self.body = body
        self.hash = ""
        self.state_reads = 0
        self.click_attempts = 0
        self.clicks: list[str] = []
        self.hash_waits: list[str] = []

    def eval(self, expression: str) -> object:
        if "querySelectorAll" in expression:  # _CITATION_STATE_JS
            self.state_reads += 1
            return {
                "anchors": (
                    list(self.anchors) if self.state_reads > self.anchors_after else []
                ),
                "cards": list(self.cards) if self.state_reads > self.cards_after else [],
                "hash": self.hash,
                "messages": 2,
                "completed": 1,
                "last_len": 1200,
                "body_tail": "…✅ 已完成",
            }
        if "link.click" in expression:
            self.click_attempts += 1
            if self.click_attempts <= self.click_misses:
                return False  # 节点被替换，querySelector 落空
            href = re.search(r'a\[href=\\?"([^"\\]+)\\?"\]', expression)
            if href is None:
                raise AssertionError(f"点击表达式没有带 href：{expression}")
            self.clicks.append(expression)
            if self.hash_on_click:
                self.hash = href.group(1)
            return True
        if expression == "document.body.innerText":
            return self.body
        if "innerText" in expression and "getElementById" in expression:
            card_id = re.search(r'getElementById\("([^"]+)"\)', expression)
            if card_id is None:
                raise AssertionError(f"文本读取表达式没有带卡片 id：{expression}")
            if card_id.group(1) not in self.cards:
                return None
            return self.card_text
        raise AssertionError(f"未预期的 JS：{expression}")

    def wait_for(self, expression: str, *, timeout: float, interval: float = 0.2) -> bool:
        assert "location.hash === " in expression, expression
        expected = json.loads(expression.split("=== ", 1)[1])
        self.hash_waits.append(expected)
        if self.hash != expected:
            raise TimeoutError(f"等待超时：{expression}")
        return True


def test_citations_waits_for_namespaced_anchor_and_clicks_live_href() -> None:
    drv = _citation_driver()
    cdp = _FakeCitationCDP(
        anchors=["#cite-1-1", "#cite-1-2"],
        cards=["cite-1-1", "cite-1-2"],
        anchors_after=2,  # 前两次采样锚点还没挂载，模拟渲染时序
    )
    result = drv.check_citations(cdp, None)
    assert "2 条引用" in result
    assert "#cite-1-1" in result
    assert cdp.state_reads >= 3, "必须先等到锚点就绪再点击"
    assert len(cdp.clicks) == 1
    assert '#cite-1-1' in cdp.clicks[0]
    assert cdp.hash == "#cite-1-1"
    assert cdp.hash_waits == ["#cite-1-1"]


def test_citations_waits_until_detail_card_mounts_after_anchors() -> None:
    # 真实 nightly 时序：锚点 1.137s 就先出现，详情卡 6.0s 才挂载；
    # 只等锚点会点到尚未挂卡的 href。去掉卡片等待条件时，本用例会因
    # 「详情卡不存在」失败。
    drv = _citation_driver()
    cdp = _FakeCitationCDP(
        anchors=["#cite-1-1", "#cite-1-2"],
        cards=["cite-1-1", "cite-1-2"],
        anchors_after=0,
        cards_after=5,  # 前 5 次采样只有锚点、没有卡片
    )
    result = drv.check_citations(cdp, None)
    assert "文件/定位" in result
    assert cdp.state_reads >= 6, "必须等详情卡挂载后才点击"
    assert cdp.click_attempts == 1
    assert cdp.hash == "#cite-1-1"


def test_citations_picks_anchor_whose_detail_card_is_rendered() -> None:
    drv = _citation_driver()
    cdp = _FakeCitationCDP(
        anchors=["#cite-1-1", "#cite-1-2"],
        cards=["cite-1-2"],  # 第一张卡片仍在渲染，点击它会白等
    )
    result = drv.check_citations(cdp, None)
    assert "#cite-1-2" in result
    assert cdp.hash == "#cite-1-2"


def test_citations_retries_click_when_anchor_node_missing() -> None:
    # 流式重渲染会替换锚点节点，首次 querySelector 可能落空；去掉重试循环时，
    # 点击失败后 hash 等不到，本用例会失败。
    drv = _citation_driver()
    cdp = _FakeCitationCDP(
        anchors=["#cite-1-1", "#cite-1-2"],
        cards=["cite-1-1", "cite-1-2"],
        click_misses=2,
    )
    result = drv.check_citations(cdp, None)
    assert cdp.click_attempts == 3, "节点落空后应重新定位并重试点击"
    assert len(cdp.clicks) == 1, "只有最终命中节点的点击才算成功"
    assert "#cite-1-1" in result
    assert cdp.hash == "#cite-1-1"


def test_citations_timeout_reports_dom_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    drv = _citation_driver()
    monkeypatch.setattr(drv, "_DEADLINE", time.monotonic() + 0.05)
    cdp = _FakeCitationCDP(anchors=[], cards=[])
    with pytest.raises(AssertionError) as excinfo:
        drv.check_citations(cdp, None)
    message = str(excinfo.value)
    assert "引用锚点在" in message
    assert "hrefs=[]" in message and "cards=[]" in message
    assert "completed=1" in message and "body_tail=" in message
    assert cdp.clicks == [], "锚点没就绪时不应尝试点击"


def test_citations_timeout_when_cards_never_mount(monkeypatch: pytest.MonkeyPatch) -> None:
    # 锚点够 2 条但详情卡一直没挂载：必须超时报 DOM 证据，不能点空锚点。
    drv = _citation_driver()
    monkeypatch.setattr(drv, "_DEADLINE", time.monotonic() + 0.3)
    cdp = _FakeCitationCDP(anchors=["#cite-1-1", "#cite-1-2"], cards=[])
    with pytest.raises(AssertionError) as excinfo:
        drv.check_citations(cdp, None)
    message = str(excinfo.value)
    assert "详情卡存在" in message
    assert "hrefs=['#cite-1-1', '#cite-1-2']" in message
    assert cdp.click_attempts == 0


@pytest.mark.parametrize(
    ("card_text", "missing"),
    [
        ("文件：年报.pdf", "没有显示定位信息"),
        ("定位：第 3 页", "没有显示「文件：年报.pdf」"),
    ],
)
def test_citations_requires_card_text_not_page_text(card_text: str, missing: str) -> None:
    # 两张卡都含文件名/定位；只看整页 innerText 会放过内容错误的卡片。
    drv = _citation_driver()
    cdp = _FakeCitationCDP(
        anchors=["#cite-1-1", "#cite-1-2"],
        cards=["cite-1-1", "cite-1-2"],
        card_text=card_text,
    )
    with pytest.raises(AssertionError) as excinfo:
        drv.check_citations(cdp, None)
    message = str(excinfo.value)
    assert missing in message
    assert "card_text=" in message, "失败证据要带被点击卡片的文本片段"


def test_citations_hash_timeout_reports_dom_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    drv = _citation_driver()
    monkeypatch.setattr(drv, "_DEADLINE", time.monotonic() + 1.0)
    cdp = _FakeCitationCDP(
        anchors=["#cite-1-1", "#cite-1-2"],
        cards=["cite-1-1", "cite-1-2"],
        hash_on_click=False,
    )
    with pytest.raises(AssertionError) as excinfo:
        drv.check_citations(cdp, None)
    message = str(excinfo.value)
    assert "location.hash 未生效" in message
    assert '#cite-1-1' in message and "hrefs=" in message
    assert cdp.clicks, "已经点击过锚点才失败"


def test_driver_does_not_hardcode_single_turn_citation_selector() -> None:
    driver = DRIVER.read_text(encoding="utf-8")
    assert 'a[href="#cite-1"]' not in driver, "首个轮次已命名空间化为 #cite-1-1"
    for needle in ("_CITATION_HREF_RE", "_wait_citation_target", "_click_citation_anchor", "_citation_evidence"):
        assert needle in driver, f"缺少引用等待/证据辅助函数 {needle}"
    assert "getElementById(" in driver
    assert "card_text=" in driver, "详情卡文本断言要带卡片文本证据"
    readme = README.read_text(encoding="utf-8")
    assert "#cite-1-1" in readme, "README 的引用判据要写清多轮命名空间锚点"
