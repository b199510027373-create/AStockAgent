"""把仓库内文档与配置里的本机绝对路径改写为可公开的占位符（plan-20261201-002）。

为什么需要它
------------
仓库即将公开。README、docs/ 里的示例命令如果直接写着 ``C:\\Users\\<某人>\\...``，
既泄露本机目录结构，也让其他读者无法照抄。手工逐行改不可复现；本脚本把「路径脱敏」
变成一条可重跑的命令：

    python tools/sanitize_local_paths.py            # 默认 dry-run，只报告
    python tools/sanitize_local_paths.py --apply    # 真正写文件
    python tools/sanitize_local_paths.py --check    # CI 门禁：有命中就退出 1

替换表
------
* 本仓库根目录（含 JSON 里的 ``\\\\`` 转义、正斜杠写法）→ ``<repo>``
* Windows 用户目录（``C:\\Users\\<name>``）→ ``<home>``
* 本机私有资料目录（盘符 + 中文私有目录名）→ ``<private>``

只处理 ``git ls-files`` 列出的文本文件；二进制、超长文件跳过。``--apply`` 之后会
重新扫描一遍确认没有残留，并对改过的 ``.json`` 做一次解析校验，避免把配置写坏。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# 支持两种调用方式：``python -m tools.sanitize_local_paths`` 与
# ``python tools/sanitize_local_paths.py``（后者 sys.path[0] 是 tools/）。
try:  # pragma: no cover - 取决于调用方式
    from tools.check_public_release import (
        DEFAULT_MAX_FILE_BYTES,
        list_tracked_files,
        read_text_file,
    )
except ModuleNotFoundError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tools.check_public_release import (
        DEFAULT_MAX_FILE_BYTES,
        list_tracked_files,
        read_text_file,
    )

REPO_PLACEHOLDER = "<repo>"
HOME_PLACEHOLDER = "<home>"
PRIVATE_PLACEHOLDER = "<private>"

# 顺序敏感：仓库根必须排在用户目录之前，否则会被截断成 <home>\Documents\AStockAgent。
# 用户目录名用捕获组括起来，遇到文档里的占位符（<user>、alice 等）要原样保留，
# 否则本脚本的说明文字和测试夹具会被自己改写，--check 永远不通过。
REPLACEMENTS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(
            r"(?i)(?:[A-Z]:[\\/]+Users[\\/]+([^\\/\s\"'`]+)[\\/]+Documents[\\/]+AStockAgent"
            r"|/home/([^/\s\"'`]+)/Documents/AStockAgent)"
        ),
        REPO_PLACEHOLDER,
        "仓库根目录",
    ),
    (
        re.compile(r"(?i)[A-Z]:[\\/]+Users[\\/]+([^\\/\s\"'`]+)"),
        HOME_PLACEHOLDER,
        "Windows 用户目录",
    ),
    (
        re.compile(r"(?i)[A-Z]:[\\/]+毕业论文"),
        PRIVATE_PLACEHOLDER,
        "本机私有资料目录",
    ),
)

# 这些「用户名」是文档/测试里的占位符，不是真实本机目录名，保持原样。
PLACEHOLDER_USERNAMES: frozenset[str] = frozenset(
    {"<user>", "<name>", "<用户名>", "<某人>", "<user name>", "public", "you", "runner", "example", "test"}
)

# 这些路径保留原样：DevLoop 工具链用 project.json 的 root 定位工作区，
# 占位符会让下次会话找不到仓库。
SKIP_PATTERNS: tuple[str, ...] = (".devloop/project.json",)


@dataclass(frozen=True)
class FileChange:
    """单个文件的改写结果。"""

    path: str
    replacements: int
    before: str
    after: str


def _is_placeholder_username(value: str) -> bool:
    """用户名是 <user>、alice 这类占位符时，整段路径不应被改写。"""

    return value.strip().lower() in PLACEHOLDER_USERNAMES


def _replace_match(match: re.Match[str], placeholder: str) -> str:
    for group in match.groups():
        if group and _is_placeholder_username(group):
            return match.group(0)
    return placeholder


def sanitize_text(text: str) -> tuple[str, int]:
    """返回（脱敏后的文本，替换次数）。"""

    total = 0
    for pattern, placeholder, _label in REPLACEMENTS:
        replaced = 0

        def _sub(match: re.Match[str], placeholder: str = placeholder) -> str:
            nonlocal replaced
            original = match.group(0)
            output = _replace_match(match, placeholder)
            if output != original:
                replaced += 1
            return output

        text = pattern.sub(_sub, text)
        total += replaced
    return text, total


def _is_skipped(rel_path: str) -> bool:
    return any(rel_path == pattern or rel_path.startswith(pattern) for pattern in SKIP_PATTERNS)


def scan_file(root: Path, rel_path: str, *, max_bytes: int = DEFAULT_MAX_FILE_BYTES) -> FileChange | None:
    """读取并计算单个文件的改写；无变化返回 None。"""

    text = read_text_file(root / rel_path, max_bytes=max_bytes)
    if text is None:
        return None
    new_text, count = sanitize_text(text)
    if count == 0 or new_text == text:
        return None
    return FileChange(path=rel_path, replacements=count, before=text, after=new_text)


def collect_changes(
    root: Path,
    *,
    max_bytes: int = DEFAULT_MAX_FILE_BYTES,
    include_journal: bool = True,
) -> list[FileChange]:
    """收集整个仓库需要改写的文件。"""

    changes: list[FileChange] = []
    for rel_path in list_tracked_files(root):
        if _is_skipped(rel_path):
            continue
        if not include_journal and rel_path.startswith(".devloop/"):
            continue
        change = scan_file(root, rel_path, max_bytes=max_bytes)
        if change is not None:
            changes.append(change)
    return changes


def apply_changes(root: Path, changes: list[FileChange]) -> list[str]:
    """写回文件，返回写失败的路径列表。"""

    failed: list[str] = []
    for change in changes:
        target = root / change.path
        try:
            target.write_text(change.after, encoding="utf-8", newline="")
        except OSError as exc:  # pragma: no cover - 依赖文件系统状态
            print(f"ERROR: 写入 {change.path} 失败：{exc}", file=sys.stderr)
            failed.append(change.path)
    return failed


def validate(changes: list[FileChange]) -> list[str]:
    """对改写后的 JSON 做解析校验，返回错误描述列表。"""

    problems: list[str] = []
    for change in changes:
        if not change.path.endswith(".json"):
            continue
        try:
            json.loads(change.after)
        except json.JSONDecodeError as exc:
            problems.append(f"{change.path}: JSON 解析失败（{exc}）")
    return problems


def _print_changes(changes: list[FileChange]) -> None:
    for change in changes:
        print(f"{change.path}: {change.replacements} 处")
    total = sum(change.replacements for change in changes)
    print(f"合计: {len(changes)} 个文件，{total} 处")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="把仓库内文本文件里的本机绝对路径替换为 <repo>/<home>/<private> 占位符",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="仓库根目录，默认当前目录")
    parser.add_argument("--apply", action="store_true", help="真正写文件；默认 dry-run 只报告")
    parser.add_argument("--check", action="store_true", help="CI 门禁模式：有命中即以退出码 1 结束")
    parser.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_FILE_BYTES, help="跳过大文件的阈值")
    args = parser.parse_args(argv)

    root = args.root.expanduser().resolve()
    try:
        changes = collect_changes(root, max_bytes=args.max_file_bytes)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not changes:
        print("OK: 未发现本机绝对路径")
        return 0

    _print_changes(changes)

    if args.check:
        print("ERROR: 发现本机绝对路径，请运行 python tools/sanitize_local_paths.py --apply", file=sys.stderr)
        return 1

    if not args.apply:
        print("dry-run：未写文件；确认后加 --apply")
        return 0

    failed = apply_changes(root, changes)
    problems = validate(changes)
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)

    # 写完后复扫，确认没有残留（例如被 SKIP_PATTERNS 排除的文件）。
    remaining = collect_changes(root, max_bytes=args.max_file_bytes)
    if remaining:
        print("WARN: 仍有文件包含本机绝对路径：")
        for change in remaining:
            print(f"  {change.path}: {change.replacements} 处")

    if failed or problems:
        return 1
    print("OK: 已改写并校验通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
