"""公开发布前的敏感信息扫描（plan-20261201-002）。

为什么需要这个脚本
------------------
仓库是公开的。任何一次误提交（API key、Tushare token、私钥、个人绝对路径）都会
立刻暴露在 GitHub 上，而且进入 git 历史后单靠删文件无法收回。人工 ``grep`` 既不
可复现也容易漏；本脚本把「发布前扫描」固化成一条命令，并被 CI 在每次 push / PR
上执行：

    python tools/check_public_release.py
    python tools/check_public_release.py --json release_scan.json
    python tools/check_public_release.py --include "docs/*"
    python tools/check_public_release.py --exclude ".devloop/*"

判定口径
--------
* 只扫描 ``git ls-files`` 列出的文件；未跟踪文件（``.env``、缓存、截图工作目录）
  本来就不该发布，不在扫描范围；
* 二进制文件、超过 ``--max-file-bytes`` 的文件跳过；UTF-8 解码失败时回退 GBK；
* 命中分两级：``error`` 阻断发布，``warning`` 只提示（目前没有按目录降级的规则）；
* ``.devloop/`` 是 DevLoop 会话日志，会原样记录开发者本机命令行，因此其中的
  **个人路径同样是 error**——已跟踪的日志文件可能会被 clone/打包带走，不能因为
  「只是日志」就放行；密钥在 .devloop 里当然也是 error；
* 占位符（``your_xxx``、``<token>``、``changeme`` 等）不算命中，保证
  ``.env.example`` 这类模板可以正常入库；``API_KEY = DEEPSEEK_API_KEY`` 这类
  「右边是常量/环境变量名」**未加引号**的赋值也不算明文，但一旦带引号就必须按
  字面量处理（``api_key = "ABCDEFGH..."`` 会命中，见测试里的拼装样例）。

退出码：0 表示没有 error，1 表示存在 error（可直接当发布门禁）。
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024
# 出现这些片段的取值一律视为占位符，不当成真实密钥。
PLACEHOLDER_MARKERS = (
    "your_",
    "your-",
    "yourkey",
    "xxx",
    "<",
    ">",
    "${",
    "%",
    "example",
    "sample",
    "placeholder",
    "changeme",
    "change_me",
    "dummy",
    "redacted",
    "****",
    "...",
)
# 这些「用户名」是模板/系统账号，不算个人信息。
SAFE_PATH_SEGMENTS = frozenset(
    {"user", "username", "you", "public", "default", "all users", "shared", "runner"}
)


@dataclass(frozen=True)
class Rule:
    """一条扫描规则：正则 + 判定级别 + 是否需要占位符过滤。"""

    id: str
    description: str
    pattern: re.Pattern[str]
    # 取值所在分组；None 表示整个匹配就是敏感内容。
    value_group: int | None = None
    # 仅对「未加引号」的赋值生效：右边是全大写常量/环境变量名时不按明文处理。
    # 带引号的值是字面量，不能套用这条豁免（评审 P2：api_key = "ABCDEFGH..."）。
    env_reference_allowed: bool = False

    @property
    def is_secret(self) -> bool:
        return self.id.startswith("secret.")


RULES: tuple[Rule, ...] = (
    Rule(
        "secret.deepseek-key",
        "DeepSeek / OpenAI 风格 sk- 密钥",
        re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{16,}"),
    ),
    Rule(
        "secret.github-token",
        "GitHub token",
        re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    ),
    Rule(
        "secret.private-key",
        "私钥 PEM 块",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    Rule(
        "secret.tushare-token",
        "Tushare token 明文赋值",
        re.compile(r"(?i)\bTUSHARE_TOKEN\b\s*[:=]\s*[\"']?([0-9a-f]{32,64})\b"),
        value_group=1,
    ),
    Rule(
        "secret.assignment",
        "疑似密钥明文赋值",
        re.compile(
            r"(?i)\b(?:api[_-]?key|apikey|secret|password|passwd|access[_-]?token|auth[_-]?token)"
            r"\b\s*[:=]\s*[\"']([^\"'\s]{12,})[\"']"
        ),
        value_group=1,
    ),
    Rule(
        "secret.assignment-unquoted",
        "疑似密钥明文赋值（未加引号）",
        # 文档与 .env 里更常见的是 `password=<字面量>` 这种不带引号的写法。
        # 排除函数调用（get_token()）、属性访问（os.environ.X）与 URL 查询参数
        # （tree?token=...），避免把代码/链接当密钥。
        re.compile(
            r"(?i)(?<![?&])\b(?:api[_-]?key|apikey|secret|password|passwd|access[_-]?token|auth[_-]?token|token)"
            r"\s*[:=]\s*([A-Za-z0-9_\-]{8,})(?![A-Za-z0-9_\-(\[.])"
        ),
        value_group=1,
        env_reference_allowed=True,
    ),
    Rule(
        "path.windows-profile",
        "个人 Windows 用户目录",
        re.compile(r"(?i)(?<![A-Za-z0-9])[A-Z]:[\\/]+Users[\\/]+([^\\/\s\"'`<>*]+)"),
        value_group=1,
    ),
    Rule(
        "path.posix-home",
        "个人 POSIX 家目录",
        # 不要求末尾斜杠：`/home/<user>` 这类同样算个人路径。
        re.compile(r"(?<![\w.\-])/(?:home|Users)/([A-Za-z0-9._\-]+)(?=[/\s\"'`<>*]|$)"),
        value_group=1,
    ),
)


@dataclass(frozen=True)
class Finding:
    """一处命中。``snippet`` 已脱敏，可直接打印或写进报告。"""

    rule_id: str
    description: str
    path: str
    line: int
    snippet: str
    severity: str = "error"

    def render(self) -> str:
        prefix = "ERROR" if self.severity == "error" else "WARN "
        return f"{prefix} {self.rule_id:<24} {self.path}:{self.line}: {self.snippet}"


@dataclass(frozen=True)
class ScanResult:
    """一次仓库扫描的结果。"""

    root: Path
    scanned: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    findings: tuple[Finding, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def errors(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "error")

    @property
    def warnings(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "warning")

    @property
    def ok(self) -> bool:
        return not self.errors


ENV_REFERENCE = re.compile(
    r"^[A-Z][A-Z0-9_]*_(?:API_KEY|KEY|TOKEN|SECRET|PASSWORD|PASSWD|DSN|URL|HOST|PORT|ENDPOINT|ID)$"
)
ENV_LOOKUP_HINTS = ("environ[", "environ.get(", "getenv(")


def is_env_reference(value: str) -> bool:
    """``token = TUSHARE_TOKEN`` 这类「右边是环境变量名」不是明文密钥。

    只认 ``*_KEY/TOKEN/SECRET/PASSWORD/...`` 后缀的标识符，不能只看「全大写」：
    ``API_KEY=<16 位全大写串>`` 也是全大写串，但它就是明文密钥，必须照报。
    """

    return bool(ENV_REFERENCE.fullmatch(value.strip()))


def is_env_lookup(line: str, match: re.Match[str]) -> bool:
    """``password = os.environ["ASTOCK_PASSWORD"]`` 是代码里的环境变量读取。

    带引号的取值本来是字面量，但 ``os.environ[...]``/``getenv(...)`` 里的名字不是
    密钥本身，不能因为「带引号 + 全大写」就报 error。
    """

    prefix = line[: match.start()]
    return any(hint in prefix for hint in ENV_LOOKUP_HINTS)


def is_placeholder(value: str) -> bool:
    """判断捕获到的取值是不是模板占位符（不是真实密钥）。"""

    lowered = value.strip().casefold()
    if not lowered:
        return True
    if any(marker in lowered for marker in PLACEHOLDER_MARKERS):
        return True
    # 全是同一个字符（xxx、0000、****）也算占位符。
    return len(set(lowered)) == 1


def is_safe_path_segment(segment: str) -> bool:
    """判断路径里的「用户名」段是否只是模板/系统账号。"""

    value = segment.strip()
    if is_placeholder(value):
        return True
    return value.casefold() in SAFE_PATH_SEGMENTS


def redact(value: str) -> str:
    """密钥只保留前 4 位，避免报告本身变成泄密渠道。"""

    if len(value) <= 4:
        return "***"
    return f"{value[:4]}***"


def _match_value(match: re.Match[str], rule: Rule) -> str:
    if rule.value_group is None:
        return match.group(0)
    try:
        return match.group(rule.value_group) or ""
    except IndexError:
        return match.group(0)


def scan_line(line: str, *, rel_path: str) -> list[Finding]:
    """对一行文本跑全部规则，返回命中列表（已脱敏）。"""

    findings: list[Finding] = []
    for rule in RULES:
        for match in rule.pattern.finditer(line):
            value = _match_value(match, rule)
            if value and rule.value_group is not None:
                if rule.id.startswith("path."):
                    if is_safe_path_segment(value):
                        continue
                elif is_placeholder(value) or (rule.env_reference_allowed and is_env_reference(value)):
                    continue
                elif is_env_reference(value) and is_env_lookup(line, match):
                    # 带引号但确实是 os.environ["X"]/getenv("X") 的读取，不是字面量密钥。
                    continue
            elif rule.is_secret and is_placeholder(match.group(0)):
                # 没有捕获组的密钥规则（sk- 前缀）也要放过文档里的伪密钥。
                continue
            findings.append(
                Finding(
                    rule_id=rule.id,
                    description=rule.description,
                    path=rel_path,
                    line=0,
                    snippet=_snippet(line, match, redact_match=rule.is_secret),
                )
            )
    return findings


def _snippet(line: str, match: re.Match[str], *, redact_match: bool) -> str:
    text = line.strip()
    if redact_match:
        text = text.replace(match.group(0), redact(match.group(0)))
    if len(text) > 160:
        text = f"{text[:157]}..."
    return text


def scan_text(rel_path: str, text: str) -> list[Finding]:
    """扫描一段文本，行号从 1 开始。"""

    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for finding in scan_line(line, rel_path=rel_path):
            findings.append(
                Finding(
                    rule_id=finding.rule_id,
                    description=finding.description,
                    path=finding.path,
                    line=lineno,
                    snippet=finding.snippet,
                    severity=finding.severity,
                )
            )
    return findings


def list_tracked_files(root: Path) -> list[str]:
    """用 ``git ls-files -z`` 列出仓库内被跟踪的文件（相对路径，/ 分隔）。"""

    completed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=str(root),
        check=False,
        capture_output=True,
    )
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files 失败：{stderr or completed.returncode}")
    return [item for item in completed.stdout.decode("utf-8", errors="replace").split("\x00") if item]


def read_text_file(path: Path, *, max_bytes: int = DEFAULT_MAX_FILE_BYTES) -> str | None:
    """读取文本文件；二进制、超长或无法解码时返回 None。"""

    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > max_bytes or b"\x00" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("gbk")
        except UnicodeDecodeError:
            return None


def _matches_any(rel_path: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatch(rel_path, pattern) for pattern in patterns)


def scan_repository(
    root: Path,
    *,
    includes: Sequence[str] = (),
    excludes: Sequence[str] = (),
    max_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> ScanResult:
    """扫描仓库内所有被跟踪文件。``includes`` / ``excludes`` 用 fnmatch 语法。"""

    resolved = Path(root).expanduser().resolve()
    tracked = list_tracked_files(resolved)
    scanned: list[str] = []
    skipped: list[str] = []
    findings: list[Finding] = []

    for rel_path in tracked:
        if includes and not _matches_any(rel_path, includes):
            skipped.append(rel_path)
            continue
        if excludes and _matches_any(rel_path, excludes):
            skipped.append(rel_path)
            continue
        text = read_text_file(resolved / rel_path, max_bytes=max_bytes)
        if text is None:
            skipped.append(rel_path)
            continue
        scanned.append(rel_path)
        findings.extend(scan_text(rel_path, text))

    notes: list[str] = []
    pdfs = [path for path in skipped if path.lower().endswith(".pdf")]
    if pdfs:
        notes.append(f"{len(pdfs)} 个 PDF 未做文本提取，需人工确认（示例：{', '.join(pdfs[:3])}）")
    return ScanResult(
        root=resolved,
        scanned=tuple(scanned),
        skipped=tuple(skipped),
        findings=tuple(findings),
        notes=tuple(notes),
    )


def result_to_dict(result: ScanResult) -> dict[str, object]:
    """把扫描结果转成可写盘的 JSON 结构。"""

    return {
        "root": str(result.root),
        "scanned_files": len(result.scanned),
        "skipped_files": len(result.skipped),
        "errors": len(result.errors),
        "warnings": len(result.warnings),
        "ok": result.ok,
        "findings": [
            {
                "rule": finding.rule_id,
                "description": finding.description,
                "path": finding.path,
                "line": finding.line,
                "severity": finding.severity,
                "snippet": finding.snippet,
            }
            for finding in result.findings
        ],
        "notes": list(result.notes),
    }


def _print_result(result: ScanResult) -> None:
    print(f"扫描目录: {result.root}")
    print(f"跟踪文件: {len(result.scanned) + len(result.skipped)}；已扫描 {len(result.scanned)}；跳过 {len(result.skipped)}")
    for finding in result.findings:
        print(finding.render())
    for note in result.notes:
        print(f"NOTE: {note}")
    print(f"总结: error={len(result.errors)} warning={len(result.warnings)}")
    if result.ok:
        print("OK: 未发现可发布范围内的 key / token / 个人绝对路径")
    else:
        print("ERROR: 发现敏感信息，禁止发布；修复后重跑本脚本", file=sys.stderr)


def _iter_patterns(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(value.strip() for value in values if value.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="扫描仓库内被跟踪文件中的 key/token/私钥/个人绝对路径（公开发布门禁）",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="仓库根目录，默认当前目录")
    parser.add_argument("--include", action="append", default=[], help="只扫描匹配的文件（fnmatch，可重复）")
    parser.add_argument("--exclude", action="append", default=[], help="跳过匹配的文件（fnmatch，可重复）")
    parser.add_argument("--json", type=Path, default=None, help="把结果写成 JSON 报告")
    parser.add_argument(
        "--max-file-bytes",
        type=int,
        default=DEFAULT_MAX_FILE_BYTES,
        help=f"跳过超过该大小的文件，默认 {DEFAULT_MAX_FILE_BYTES}",
    )
    args = parser.parse_args(argv)

    try:
        result = scan_repository(
            args.root,
            includes=_iter_patterns(args.include),
            excludes=_iter_patterns(args.exclude),
            max_bytes=args.max_file_bytes,
        )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    _print_result(result)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(result_to_dict(result), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"报告已写入: {args.json}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
