#!/usr/bin/env python3
"""审计一个提交（通常是已 drop 的 stash 的 untracked 父提交）里的 Edge 配置目录。

回答两个问题，且必须能区分「文件不存在」和「文件为空」：

1. `.screenshot-profile*/` 下到底有哪些文件（完整清单 + 每个文件的 sha256）；
2. 凭据类文件里有没有内容：`Login Data`/`Login Data For Account`（sqlite 行数）、
   `Vpn Tokens`（sqlite 行数）、`Cookies`/`Network/Cookies`（是否存在）、
   `EdgePushStorageWithConnectTokenAndKey/` 下每个文件（大小与哈希）。

输出 JSON（机器可核对）+ Markdown（人可读）。审计只读，不修改仓库。

用法::

    python tools/audit_stash_credentials.py --ref 07696d7 \\
        --json docs/AStockAgent_credential_audit_20261209.json \\
        --md docs/AStockAgent_credential_audit_20261209.md

`--ref` 可以是提交 SHA/引用；stash 已 drop 时用 `git rev-parse 'stash@{0}^3'` 得到的
untracked 父提交 SHA。该对象在 `git gc` 宽限期后可能消失，因此报告一旦提交即作为冻结证据。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

PROFILES = (".screenshot-profile", ".screenshot-profile2")
PUSH_DIR = "EdgePushStorageWithConnectTokenAndKey"

LOGIN_TABLES = ("logins", "stats", "insecure_credentials", "breached")
ACCOUNT_TABLES = ("logins", "insecure_credentials", "password_notes", "breached")
VPN_TABLES = ("vpn_token_config", "vpn_metrics_config")


def git(root: Path, *args: str) -> bytes:
    out = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        check=False,
    )
    if out.returncode != 0:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError("git " + " ".join(args) + " failed: " + detail)
    return out.stdout


def blob_size(root: Path, ref: str, path: str) -> int:
    return int(git(root, "cat-file", "-s", ref + ":" + path))


def blob_bytes(root: Path, ref: str, path: str) -> bytes:
    return git(root, "cat-file", "blob", ref + ":" + path)


def path_exists(root: Path, ref: str, path: str) -> bool:
    out = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", ref + ":" + path],
        capture_output=True,
        check=False,
    )
    return out.returncode == 0


def sqlite_counts(data: bytes, tables: tuple[str, ...]) -> dict[str, int]:
    """把 blob 写成临时文件后统计指定表的行数（表不存在记 -1）。"""
    counts: dict[str, int] = {}
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "audit.sqlite"
        db.write_bytes(data)
        con = sqlite3.connect(str(db))
        try:
            existing = {
                row[0]
                for row in con.execute("select name from sqlite_master where type='table'")
            }
            for table in tables:
                if table not in existing:
                    counts[table] = -1
                    continue
                counts[table] = con.execute(
                    'select count(*) from "' + table + '"'
                ).fetchone()[0]
        finally:
            con.close()
    return counts


def classify(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if name == "Login Data":
        return "login-data"
    if name == "Login Data For Account":
        return "login-data-account"
    if name == "Vpn Tokens":
        return "vpn-tokens"
    if name in ("Cookies", "Cookies-journal"):
        return "cookies"
    if "/" + PUSH_DIR + "/" in path:
        return "push-token"
    return "other"


def collect(root: Path, ref: str) -> dict:
    commit_subject = git(root, "log", "-1", "--format=%h %ci %s", ref).decode(
        "utf-8", "replace"
    ).strip()
    listing = git(root, "ls-tree", "-r", "-z", "--name-only", ref).split(b"\0")
    paths = sorted(
        p.decode("utf-8", "surrogateescape")
        for p in listing
        if p and p.decode("utf-8", "surrogateescape").startswith(PROFILES)
    )

    entries = []
    for path in paths:
        data = blob_bytes(root, ref, path)
        entries.append(
            {
                "path": path,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "category": classify(path),
            }
        )

    credential_checks = []
    for profile in PROFILES:
        for rel, category in (
            ("Default/Login Data", "login-data"),
            ("Default/Login Data For Account", "login-data-account"),
            ("Default/Vpn Tokens", "vpn-tokens"),
        ):
            path = profile + "/" + rel
            exists = path_exists(root, ref, path)
            check: dict = {"profile": profile, "path": path, "exists": exists}
            if exists:
                data = blob_bytes(root, ref, path)
                check["size"] = len(data)
                check["sha256"] = hashlib.sha256(data).hexdigest()
                if category == "login-data":
                    check["rows"] = sqlite_counts(data, LOGIN_TABLES)
                elif category == "login-data-account":
                    check["rows"] = sqlite_counts(data, ACCOUNT_TABLES)
                else:
                    check["rows"] = sqlite_counts(data, VPN_TABLES)
            credential_checks.append(check)

        # Cookies 有两处可能位置；不存在也必须显式记录，避免「没查到」被当成「没检查」。
        # 存在时连同行数一起记录，否则 LEAK 判定会漏掉「已有 cookie」的情况。
        for rel in ("Default/Network/Cookies", "Default/Cookies"):
            path = profile + "/" + rel
            exists = path_exists(root, ref, path)
            check = {"profile": profile, "path": path, "exists": exists}
            if exists:
                data = blob_bytes(root, ref, path)
                check["size"] = len(data)
                check["sha256"] = hashlib.sha256(data).hexdigest()
                check["rows"] = sqlite_counts(data, ("cookies",))
            credential_checks.append(check)

        push_dir = profile + "/Default/" + PUSH_DIR
        push_files = [e for e in entries if str(e["path"]).startswith(push_dir + "/")]
        credential_checks.append(
            {
                "profile": profile,
                "path": push_dir,
                "exists": path_exists(root, ref, push_dir),
                "files": push_files,
            }
        )

    return {
        "ref": ref,
        "commit": commit_subject,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "profiles": list(PROFILES),
        "path_count": len(entries),
        "paths": entries,
        "credential_checks": credential_checks,
    }


def render_markdown(report: dict) -> str:
    lines = [
        "# Edge 配置目录凭据审计（冻结证据）",
        "",
        "- 审计对象：`" + report["ref"] + "`（" + report["commit"] + "）",
        "- 生成时间：" + report["generated_at"],
        "- 范围：`" + PROFILES[0] + "/`、`" + PROFILES[1] + "/` 共 **"
        + str(report["path_count"]) + "** 个文件；完整路径/sha256 清单见同名 `.json`。",
        "",
        "## 判定规则",
        "",
        (
            "- 凭据候选的**存在性**由 `git ls-tree`/`git cat-file -e` 判定，存在才统计内容；"
            "「不存在」与「0 字节」在文件中分开记录。"
        ),
        "- sqlite 行数为 0 才算没有保存凭据；`-1` 表示该表不存在。",
        "- `EdgePushStorageWithConnectTokenAndKey/` 目录逐个文件列出，不只看 `LOG`/`LOCK`。",
        "",
        "## 凭据候选结果",
        "",
        "| profile | 文件 | 存在 | 大小 | 内容判定 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for check in report["credential_checks"]:
        files = check.get("files")
        if files is not None:
            if check.get("exists"):
                names = ", ".join(
                    f["path"].rsplit("/", 1)[-1] + "=" + str(f["size"]) + "B" for f in files
                )
                verdict = "目录内 " + str(len(files)) + " 个文件：" + names
            else:
                verdict = "目录不存在"
            lines.append(
                "| " + check["profile"] + " | `" + check["path"] + "` | "
                + str(check["exists"]) + " | - | " + verdict + " |"
            )
            continue
        if not check.get("exists"):
            lines.append(
                "| " + check["profile"] + " | `" + check["path"] + "` | False | - | **不存在** |"
            )
            continue
        rows = check.get("rows", {})
        verdict = ", ".join(k + "=" + str(v) for k, v in rows.items()) if rows else "非 sqlite"
        lines.append(
            "| " + check["profile"] + " | `" + check["path"] + "` | True | "
            + str(check["size"]) + "B | " + verdict + " |"
        )

    lines += [
        "",
        "## 完整文件清单（按类别统计）",
        "",
        "| 类别 | 文件数 | 总字节 |",
        "| --- | --- | --- |",
    ]
    by_cat: dict[str, list[dict]] = {}
    for entry in report["paths"]:
        by_cat.setdefault(entry["category"], []).append(entry)
    for cat in sorted(by_cat):
        items = by_cat[cat]
        lines.append(
            "| " + cat + " | " + str(len(items)) + " | "
            + str(sum(i["size"] for i in items)) + " |"
        )
    lines += [
        "",
        "## 复现",
        "",
        "```bash",
        "git rev-parse 'stash@{0}^3'   # drop 之前的 untracked 父提交（本例 07696d7…）",
        "python tools/audit_stash_credentials.py --ref 07696d7 \\",
        "    --json docs/AStockAgent_credential_audit_20261209.json \\",
        "    --md docs/AStockAgent_credential_audit_20261209.md",
        "```",
        "",
        "> stash 对象在 `git gc` 宽限期后可能消失；本报告连同 JSON 已提交，作为冻结证据。",
        "",
    ]
    return "\n".join(lines)


def leak_reasons(check: dict) -> list[str]:
    """判断一项检查是否构成凭据泄漏；返回人类可读原因（空列表=干净）。

    - EdgePush 目录：列出 files 后逐个看 size；非空文件即可能存在 token。
    - Cookies：文件存在本身就说明有持久会话，必须报出；存在且能读出 cookie 行数时带上行数。
    - Login Data / Vpn Tokens：按 sqlite 行数判断（0 行=空壳）。
    """
    reasons: list[str] = []
    files = check.get("files")
    if files is not None:
        non_empty = [f for f in files if int(f.get("size") or 0) > 0]
        if non_empty:
            names = ", ".join(str(f.get("path")) for f in non_empty)
            reasons.append("非空推送文件: " + names)
        return reasons
    rows = check.get("rows") or {}
    positive = {k: v for k, v in rows.items() if v > 0}
    if positive:
        reasons.append("rows=" + json.dumps(positive, ensure_ascii=False))
        return reasons
    if check.get("exists") and str(check.get("path", "")).endswith("Cookies"):
        reasons.append("Cookies 文件存在")
    return reasons


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ref", required=True, help="提交 SHA 或引用")
    parser.add_argument("--root", default=".", help="仓库根目录")
    parser.add_argument("--json", dest="json_out", help="JSON 输出路径")
    parser.add_argument("--md", dest="md_out", help="Markdown 输出路径")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    report = collect(root, args.ref)
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.md_out:
        Path(args.md_out).write_text(render_markdown(report), encoding="utf-8")

    checks = report["credential_checks"]
    leaks = [(c, leak_reasons(c)) for c in checks if leak_reasons(c)]
    print(
        "audit " + report["ref"] + ": " + str(report["path_count"])
        + " profile files, " + str(len(checks)) + " credential checks, leaks="
        + str(len(leaks))
    )
    for check, reasons in leaks:
        print(
            "  LEAK " + check["profile"] + " " + check["path"] + ": "
            + "; ".join(reasons)
        )
    return 1 if leaks else 0


if __name__ == "__main__":
    sys.exit(main())
