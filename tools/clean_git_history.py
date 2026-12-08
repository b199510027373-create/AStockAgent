"""清理 git 历史里的敏感/运行期产物（plan-20261201-002）。

背景
----
工作区已经是干净的（``git ls-files`` 里没有 ``.env``、日志或浏览器配置），但 git
历史里曾经提交过截图流程用到的 Edge 配置目录（``.screenshot-profile/`` 内有
``Login Data``、``History``、``Vpn Tokens``）、临时日志与 parquet 中间产物。仓库一旦
公开，这些对象仍可从历史里取出，所以必须在发布前重写历史。

用法::

    python tools/clean_git_history.py --verify
    python tools/clean_git_history.py --apply --dry-run
    python tools/clean_git_history.py --apply

安全设计
--------
* ``--verify`` 只读：用 ``git log --branches --tags HEAD --diff-filter=A --name-only``
  枚举本地分支/标签历史里出现过的所有路径，按规则分类并打印；命中则以退出码 1 结束。
  不用 ``--all``：``--all`` 会把 ``refs/remotes/*`` 也算进去，而远端跟踪分支在重写后
  仍指向旧提交，会让复核永远失败（重写只作用于本地 branches/tags）。
* 远端核对：``--verify`` 默认再把 ``origin`` 镜像 clone 到临时目录，对
  ``refs/heads/*``、``refs/tags/*`` 与 ``refs/pull/*`` 的全部历史跑同一份规则，
  输出会区分「本地 branches/tags」与「远端已核对」。拉不到远端时**不视为通过**
  （fail-closed），只能显式 ``--skip-remote`` 做本地检查。
* stash：本地 ``refs/stash`` 不会被 ``git push`` 推送，但它保存了本机曾提交过的
  Edge ``Login Data``/``Vpn Tokens`` 等凭据；只要 stash 里还有敏感路径，任何模式都
  不会打印全局 OK，``--apply`` 也默认拒绝，必须 ``git stash drop``/迁走，或显式
  ``--allow-stash`` 声明已轮换凭据并接受保留（并在发布清单 §0 记录）。
* ``--apply`` 先检查工作区是否干净（脏工作区拒绝执行，除非 ``--allow-dirty``），
  再用 ``git bundle create`` 把全部 refs 备份到 ``.git-history-backup/``，备份失败
  立即中止；备份完成后执行 ``git bundle verify`` 自检。备份目录已在 ``.gitignore`` 里。
* 重写本身用 ``git filter-branch --index-filter``（本机 git 没有 filter-repo，
  pip 安装受镜像限制），``FILTER_BRANCH_SQUELCH_WARNING=1`` 抑制告警。pathspec 逐项
  用 ``shlex.quote`` 引号包裹，避免 ``--index-filter`` 的 ``/bin/sh`` 先把 ``*.log``
  展开成仓库根文件、漏掉嵌套日志。
* 重写范围是 ``--branches --tags``（**不改** ``refs/remotes/*``），因此随后
  ``git push --force-with-lease origin --all`` 的 lease 仍能匹配远端旧值。
* 重写后删除 ``refs/original``、清 reflog、``git gc --prune=now``，最后自动复跑
  ``--verify``；仍然命中则报告失败，便于排查规则遗漏。
* 推送需要 ``git push --force-with-lease --all`` 与 ``--tags``，本脚本**不会**自动推送：
  强推会影响开放 PR 与其他分支，必须由人确认后执行（先 ``git fetch --prune``）。

注意：重写历史会改变所有 commit hash。已推送的仓库需要 force push，GitHub 上的
旧对象在缓存到期前仍可能通过 URL 访问（见发布检查清单的残留风险一节）。
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

BACKUP_DIR = ".git-history-backup"

# 目录前缀：整棵子树都算敏感（浏览器配置、组合产物）。
SENSITIVE_DIRS: tuple[str, ...] = (
    ".screenshot-profile",
    ".screenshot-profile2",
    ".thesis_compose_out",
)
# 文件名/扩展名规则。
SENSITIVE_GLOBS: tuple[str, ...] = (
    "*.log",
    "*.tmp",
    "*.parquet",
    "*.db-journal",
    ".tmp_*",
    ".env",
    "env.env",
)
# 传给 git filter-branch 的 pathspec（覆盖上面两类）。
# 通配项用 :(glob)**/ 前缀：git 的默认 pathspec 里 ``*`` 不跨目录，``*.log`` 只能
# 命中根目录；``:(glob)**/*.log`` 才能覆盖任意深度的日志（评审 P2：cache/run.log）。
FILTER_PATHSPECS: tuple[str, ...] = (
    ".screenshot-profile",
    ".screenshot-profile2",
    ".thesis_compose_out*",
    ":(glob)**/*.log",
    ":(glob)**/*.tmp",
    ":(glob)**/*.parquet",
    ":(glob)**/*.db-journal",
    ":(glob)**/.tmp_*",
    ".env",
    "env.env",
)


@dataclass(frozen=True)
class HistoryReport:
    """历史扫描结果。

    ``sensitive`` 只统计会被 push 的本地分支/标签；``stash_sensitive`` 是本地 stash
    （``refs/stash``）里的敏感路径；``remote_*`` 是对远端 ref（heads/tags/PR）的核对
    结果。stash 与远端都不影响「本地 branches/tags」判定，但**任何一项不干净都不能
    视为完成**（发布对象包含远端历史与可能被迁移/打包的 stash）。
    """

    total_paths: int
    sensitive: tuple[str, ...]
    stash_sensitive: tuple[str, ...] = ()
    remote_name: str = "origin"
    remote_total_paths: int | None = None
    remote_sensitive: tuple[str, ...] = ()
    remote_error: str = ""

    @property
    def remote_checked(self) -> bool:
        """是否真的核对过远端（未配置远端时为 False，拉取失败时 remote_error 非空）。"""

        return self.remote_total_paths is not None and not self.remote_error

    @property
    def ok(self) -> bool:
        """本地 branches/tags、stash、远端 ref 全部干净，且远端可核对。"""

        if self.remote_error:
            return False
        return not (self.sensitive or self.stash_sensitive or self.remote_sensitive)


def is_sensitive(path: str) -> bool:
    """判断一个历史路径是否属于要清理的对象。"""

    normalized = path.strip().strip("/")
    if not normalized:
        return False
    top = normalized.split("/", 1)[0]
    if top in SENSITIVE_DIRS:
        return True
    return any(fnmatch.fnmatchcase(normalized, pattern) for pattern in SENSITIVE_GLOBS)


def _run_git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(root),
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def list_history_paths(root: Path) -> list[str]:
    """枚举所有分支/标签历史里被新增过的路径（去重，保持首次出现顺序）。"""

    completed = _run_git(
        root,
        "log",
        "--branches",
        "--tags",
        "HEAD",
        "--diff-filter=A",
        "--pretty=format:",
        "--name-only",
        "-z",
    )
    return _parse_paths(completed.stdout)


def _parse_paths(output: str) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in output.split("\x00"):
        path = raw.strip("\r\n")
        if not path or path in seen:
            continue
        seen.add(path)
        ordered.append(path)
    return ordered


def list_stash_paths(root: Path) -> list[str]:
    """枚举本地 stash 里被新增过的路径；没有 stash 时返回空列表。"""

    exists = _run_git(root, "rev-parse", "--verify", "-q", "refs/stash", check=False)
    if exists.returncode != 0:
        return []
    completed = _run_git(
        root,
        "log",
        "stash",
        "--diff-filter=A",
        "--pretty=format:",
        "--name-only",
        "-z",
        check=False,
    )
    return _parse_paths(completed.stdout)


def _remote_url(root: Path, remote: str) -> str | None:
    """返回远端 URL；未配置该远端时返回 None。"""

    completed = _run_git(root, "remote", "get-url", remote, check=False)
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def _fetch_pull_refs(mirror: Path, url: str) -> str:
    """把 ``refs/pull/*/head`` 同步进镜像；返回空串表示成功。

    先 ``ls-remote`` 确认服务端是否真的广告 PR ref：没有 PR ref 时 fetch 失败可以忽略
    （例如普通 bare 仓库）；一旦确认存在 PR ref，fetch 失败必须返回错误——否则镜像里
    缺了 PR 提交，``remote_checked`` 会误报「已核对 0 条敏感」。
    """

    probe = subprocess.run(
        ["git", "-C", str(mirror), "ls-remote", "--refs", url, "refs/pull/*/head"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if probe.returncode != 0:
        return f"ls-remote refs/pull/* 失败：{probe.stderr.strip()[:300]}"
    if not probe.stdout.strip():
        return ""
    fetch = subprocess.run(
        # 目标用独立命名空间：refs/pull/1 与 refs/pull/1/head 前缀冲突，直接映射会
        # 报 "some local refs could not be updated"。
        ["git", "-C", str(mirror), "fetch", "--quiet", "--no-tags", "--force", url,
         "+refs/pull/*/head:refs/clean-history/pull/*"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if fetch.returncode != 0:
        # 确认存在 PR ref 却拉不下来：不能把它当成「PR ref 干净」。
        return f"fetch refs/pull/* 失败（PR 提交未扫描）：{fetch.stderr.strip()[:300]}"
    return ""


def list_remote_history_paths(root: Path, remote: str = "origin") -> tuple[list[str] | None, str]:
    """镜像 clone 远端后枚举全部 ref 历史里的路径。

    返回 ``(paths, error)``：``paths`` 为 None 表示没有配置该远端；``error`` 非空表示
    拉取失败——两种情况都不能当作「远端干净」，由调用方决定是否失败。
    """

    url = _remote_url(root, remote)
    if url is None:
        return None, ""
    with tempfile.TemporaryDirectory(prefix="astock-history-") as tmp:
        mirror = Path(tmp) / "mirror.git"
        clone = subprocess.run(
            ["git", "clone", "--mirror", "--quiet", url, str(mirror)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if clone.returncode != 0:
            return [], f"镜像 clone 失败：{clone.stderr.strip()[:300]}"
        # --mirror 会取 heads/tags；PR ref 需要显式 fetch，失败按 fail-closed 处理。
        error = _fetch_pull_refs(mirror, url)
        if error:
            return [], error
        log = subprocess.run(
            ["git", "-C", str(mirror), "log", "--all", "--diff-filter=A", "--pretty=format:", "--name-only", "-z"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if log.returncode != 0:
            return [], f"远端历史读取失败：{log.stderr.strip()[:300]}"
        return _parse_paths(log.stdout), ""


def verify_history(root: Path, *, check_remote: bool = True, remote: str = "origin") -> HistoryReport:
    """扫描本地分支/标签、stash，并按需核对远端全部 ref，返回敏感路径清单。"""

    paths = list_history_paths(root)
    sensitive = tuple(path for path in paths if is_sensitive(path))
    stash_sensitive = tuple(path for path in list_stash_paths(root) if is_sensitive(path))
    report = HistoryReport(
        total_paths=len(paths),
        sensitive=sensitive,
        stash_sensitive=stash_sensitive,
        remote_name=remote,
    )
    if not check_remote:
        return report
    remote_paths, remote_error = list_remote_history_paths(root, remote)
    if remote_paths is None:
        return report
    return HistoryReport(
        total_paths=report.total_paths,
        sensitive=report.sensitive,
        stash_sensitive=report.stash_sensitive,
        remote_name=remote,
        remote_total_paths=len(remote_paths),
        remote_sensitive=tuple(path for path in remote_paths if is_sensitive(path)),
        remote_error=remote_error,
    )


def _summarize_sensitive(sensitive: tuple[str, ...], *, limit: int = 20) -> list[str]:
    buckets: dict[str, int] = {}
    for path in sensitive:
        top = path.split("/", 1)[0]
        key = f"{top}/*" if top in SENSITIVE_DIRS else path.rsplit("/", 1)[-1]
        buckets[key] = buckets.get(key, 0) + 1
    lines = [f"  {key}: {count}" for key, count in sorted(buckets.items(), key=lambda kv: -kv[1])]
    if len(sensitive) > limit:
        lines.append(f"  …… 共 {len(sensitive)} 条，仅列前 20 个分类")
    return lines


def worktree_is_clean(root: Path) -> tuple[bool, str]:
    """返回（是否干净，状态摘要）。"""

    completed = _run_git(root, "status", "--porcelain")
    status = completed.stdout.strip()
    return not status, status


def _index_filter_command() -> str:
    """构造 ``--index-filter`` 命令：pathspec 逐项加引号，避免被 sh 提前展开。"""

    quoted = " ".join(shlex.quote(path) for path in FILTER_PATHSPECS)
    return f"git rm -r --cached --ignore-unmatch -- {quoted}"


def create_backup(root: Path) -> Path:
    """把全部 refs 打包成 bundle 备份，并用 ``git bundle verify`` 自检。"""

    backup_dir = root / BACKUP_DIR
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    target = backup_dir / f"history-{stamp}.bundle"
    _run_git(root, "bundle", "create", str(target), "--all")
    verify = _run_git(root, "bundle", "verify", str(target), check=False)
    if verify.returncode != 0:
        raise RuntimeError(f"备份 bundle 校验失败：\n{verify.stdout}\n{verify.stderr}")
    return target


def _filter_branch(root: Path) -> None:
    env = dict(os.environ)
    env["FILTER_BRANCH_SQUELCH_WARNING"] = "1"
    cmd = [
        "git",
        "filter-branch",
        "-f",
        "--index-filter",
        _index_filter_command(),
        "--prune-empty",
        "--tag-name-filter",
        "cat",
        "--",
        "--branches",
        "--tags",
    ]
    completed = subprocess.run(
        cmd,
        cwd=str(root),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"git filter-branch 失败：\n{completed.stdout}\n{completed.stderr}")


def _drop_original_refs(root: Path) -> None:
    """删除 filter-branch 留下的 refs/original，并让旧对象可被 gc。"""

    original = _run_git(root, "for-each-ref", "--format=%(refname)", "refs/original/", check=False)
    for ref in original.stdout.splitlines():
        ref = ref.strip()
        if ref:
            _run_git(root, "update-ref", "-d", ref, check=False)
    _run_git(root, "reflog", "expire", "--expire=now", "--all", check=False)
    _run_git(root, "gc", "--prune=now", "--quiet", check=False)


def _stash_accepted_note(count: int) -> str:
    return (
        f"NOTE: stash 保留（已显式 --allow-stash 接受，共 {count} 条敏感路径）；"
        "--verify 仍会因 stash 未清理而返回 1"
    )


def _print_report(report: HistoryReport, *, accept_stash: bool = False) -> None:
    print(f"本地 branches/tags: {report.total_paths} 条路径，敏感 {len(report.sensitive)} 条")
    for line in _summarize_sensitive(report.sensitive):
        print(line)
    if report.remote_error:
        print(f"ERROR: 远端 {report.remote_name} 未能核对：{report.remote_error}", file=sys.stderr)
    elif report.remote_total_paths is None:
        print(f"NOTE: 未配置远端 {report.remote_name}，本次只核对本地 branches/tags 与 stash")
    else:
        print(
            f"远端 {report.remote_name}（heads/tags/PR refs）: "
            f"{report.remote_total_paths} 条路径，敏感 {len(report.remote_sensitive)} 条"
        )
        for line in _summarize_sensitive(report.remote_sensitive):
            print(line)
    if report.stash_sensitive:
        if accept_stash:
            print(_stash_accepted_note(len(report.stash_sensitive)))
            return
        print(f"BLOCK: 本地 stash 仍有 {len(report.stash_sensitive)} 条敏感路径，不能视为完成：")
        for line in _summarize_sensitive(report.stash_sensitive):
            print(line)
        print(
            "  处理：确认 stash 不再需要后 git stash drop（会丢 WIP），或迁到加密离线备份；"
            "同时轮换/吊销其中的浏览器登录态、VPN 与推送 token。"
        )


def apply_cleanup(root: Path, *, dry_run: bool, allow_stash: bool = False) -> int:
    """执行（或演练）历史重写。

    ``allow_stash`` 的语义：**接受保留**本地 stash（不 drop、不迁移），只要求本地
    branches/tags 重写干净。它既不删除 stash，也不会让 ``--verify`` 忽略 stash；
    传了它之后 ``--apply`` 在重写完成时返回 0，未传则 stash 非空一律返回 1。
    """

    print("重写范围: 本地 branches/tags（refs/remotes/* 与 stash 不改写）")
    report = verify_history(root, check_remote=False)
    _print_report(report, accept_stash=allow_stash)
    if report.stash_sensitive and not allow_stash:
        print(
            "ERROR: 本地 stash 仍有敏感路径，先 git stash drop 或迁走；"
            "如已轮换凭据并决定保留，加 --allow-stash 并在发布清单 §0 记录",
            file=sys.stderr,
        )
        return 1
    if not report.sensitive:
        print("OK: 本地 branches/tags 历史里没有敏感路径（远端仍需 --verify 核对）")
        return 0
    if dry_run:
        print("dry-run：未重写；确认备份可用后去掉 --dry-run")
        print(
            '重写命令: git filter-branch -f --index-filter "'
            + _index_filter_command()
            + '" --prune-empty --tag-name-filter cat -- --branches --tags'
        )
        return 0

    if shutil.which("git") is None:  # pragma: no cover - 依赖环境
        print("ERROR: 找不到 git", file=sys.stderr)
        return 1

    try:
        backup = create_backup(root)
    except RuntimeError as exc:
        print(f"ERROR: 备份失败，未重写：{exc}", file=sys.stderr)
        return 1
    print(f"备份完成（已 verify）: {backup}")

    try:
        _filter_branch(root)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        print(f"可用备份恢复: git clone {backup} AStockAgent-restored", file=sys.stderr)
        return 1
    _drop_original_refs(root)

    after = verify_history(root, check_remote=False)
    print(f"重写后本地敏感路径: {len(after.sensitive)}")
    if after.sensitive:
        for line in _summarize_sensitive(after.sensitive):
            print(line)
        print("ERROR: 重写后仍有敏感路径，请补充规则后重跑", file=sys.stderr)
        return 1
    if after.stash_sensitive:
        if not allow_stash:
            print(f"BLOCK: 本地 stash 仍有 {len(after.stash_sensitive)} 条敏感路径，不能视为完成")
            for line in _summarize_sensitive(after.stash_sensitive):
                print(line)
            return 1
        print(_stash_accepted_note(len(after.stash_sensitive)))
    print("OK: 本地 branches/tags 历史已清理")
    print("警示: 远端仍是旧历史，push 之前 --verify 会显示远端敏感路径，属预期；推送后必须重跑 --verify")
    print(
        "下一步（人工确认后执行）：git fetch --prune origin && "
        "git push --force-with-lease origin --all && git push --force-with-lease origin --tags"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="检查并清理 git 历史中的敏感路径（.screenshot-profile、日志、临时产物、.env）",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="仓库根目录，默认当前目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="只扫描历史（默认行为）")
    mode.add_argument("--apply", action="store_true", help="真正重写历史；先备份")
    parser.add_argument("--dry-run", action="store_true", help="配合 --apply：只打印将要执行的命令")
    parser.add_argument("--allow-dirty", action="store_true", help="允许在工作区有改动时重写（不推荐）")
    parser.add_argument(
        "--skip-remote",
        action="store_true",
        help="只核对本地 branches/tags 与 stash；不能证明 GitHub 远端历史干净",
    )
    parser.add_argument(
        "--allow-stash",
        action="store_true",
        help="配合 --apply：接受保留本地 stash（不 drop），只要求本地 branches/tags 干净；"
        "--verify 仍会因 stash 返回 1",
    )
    args = parser.parse_args(argv)

    root = args.root.expanduser().resolve()
    try:
        _run_git(root, "rev-parse", "--show-toplevel")
    except (OSError, subprocess.CalledProcessError):
        print(f"ERROR: {root} 不是 git 仓库", file=sys.stderr)
        return 1

    if args.apply:
        clean, status = worktree_is_clean(root)
        if not clean and not args.allow_dirty:
            print("ERROR: 工作区有未提交改动，重写会丢失上下文；先 commit/stash 或加 --allow-dirty", file=sys.stderr)
            print(status[:2000], file=sys.stderr)
            return 1
        return apply_cleanup(root, dry_run=args.dry_run, allow_stash=args.allow_stash)

    report = verify_history(root, check_remote=not args.skip_remote)
    _print_report(report)
    if report.stash_sensitive:
        print("ERROR: 本地 stash 仍有敏感路径，不能视为完成（先 git stash drop/迁走）", file=sys.stderr)
        return 1
    if report.remote_error:
        print("ERROR: 远端未能核对，不能证明公开历史干净", file=sys.stderr)
        return 1
    if report.ok:
        if report.remote_checked:
            print("OK: 本地 branches/tags、stash 与远端全部 ref 均无敏感路径")
        else:
            print("OK: 本地 branches/tags 与 stash 无敏感路径（远端未核对，不能证明 GitHub 历史干净）")
        return 0
    print("ERROR: 历史里仍有敏感路径，发布前请运行 python tools/clean_git_history.py --apply", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
