"""调度可追溯性巡检：scheduler.log 的 attempt/traceback 与 ledger 孤儿行。

用法（项目根目录）::

    python -m tools.dispatch_traceability audit --since 2026-12-04
    python -m tools.dispatch_traceability audit --json
    python -m tools.dispatch_traceability prune --dry-run
    python -m tools.dispatch_traceability prune --yes --backup data/astock.db.bak-orphans-20261208

``audit`` 只读；``prune`` 默认 dry-run，加 ``--yes`` 才删除孤儿行并写 tombstone。
退出码：0 无问题，1 发现问题/清理后仍有孤儿，2 参数或环境错误。
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

from astock import ledger, scheduler

_TS_RE = re.compile(r"^\[(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] (?P<msg>.*)$")
_START_RE = re.compile(
    r"开始自动生成每日推荐（(?P<key>[^，]+)，late_by=(?P<late>-?\d+)m，attempt=(?P<attempt>\d+)）"
)
_FAIL_RE = re.compile(r"失败（attempt=(?P<attempt>\d+)）：")
_ERROR_RE = re.compile(r"\b\w+(?:Error|Exception):")


def read_entries(path: Path) -> list[dict[str, Any]]:
    """把 scheduler.log 切成「带时间戳的一行 + 其后的 traceback 续行」块。"""
    entries: list[dict[str, Any]] = []
    if not path.exists():
        return entries
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = _TS_RE.match(line)
        if match:
            entries.append(
                {"ts": match.group("ts"), "message": match.group("msg"), "lines": []}
            )
        elif entries:
            entries[-1]["lines"].append(line)
    return entries


def audit(*, log_path: Path | str | None = None, since: str | None = None) -> dict[str, Any]:
    path = Path(log_path) if log_path is not None else scheduler.LOG_PATH
    starts: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    attempt_markers = 0
    for entry in read_entries(path):
        if since and entry["ts"][:10] < since:
            continue
        message = entry["message"]
        if "调度尝试开始" in message:
            attempt_markers += 1
        start = _START_RE.search(message)
        if start:
            starts.append(
                {
                    "ts": entry["ts"],
                    "key": start.group("key"),
                    "late_by": int(start.group("late")),
                    "attempt": int(start.group("attempt")),
                }
            )
        failed = _FAIL_RE.search(message)
        if failed:
            block = "\n".join([message, *entry["lines"]])
            error = next(
                (
                    line.strip()
                    for line in reversed(entry["lines"])
                    if _ERROR_RE.search(line)
                ),
                "",
            )
            failures.append(
                {
                    "ts": entry["ts"],
                    "attempt": int(failed.group("attempt")),
                    "has_traceback": "Traceback (most recent call last)" in block,
                    "error": error,
                }
            )

    jobs = ledger.list_jobs(limit=1000)
    if since:
        jobs = [job for job in jobs if str(job.get("trade_date") or "") >= since]
    max_logged: dict[str, int] = {}
    for item in starts:
        max_logged[item["key"]] = max(max_logged.get(item["key"], 0), item["attempt"])
    missing_attempt_logs = []
    for job in jobs:
        logged = max_logged.get(str(job["job_key"]))
        attempts = int(job.get("attempts") or 0)
        if logged is not None and attempts > logged:
            missing_attempt_logs.append(
                {
                    "job_key": job["job_key"],
                    "attempts": attempts,
                    "logged": logged,
                    "missing": list(range(logged + 1, attempts + 1)),
                }
            )

    orphans = ledger.find_orphans()
    issues: list[str] = []
    if not path.exists():
        issues.append(f"scheduler.log 不存在：{path}")
    for failure in failures:
        if not failure["has_traceback"]:
            issues.append(
                f"失败 attempt={failure['attempt']} @ {failure['ts']} 缺 traceback"
            )
    for missing in missing_attempt_logs:
        absent = ",".join(str(attempt) for attempt in missing["missing"])
        issues.append(
            f"{missing['job_key']} attempts={missing['attempts']} "
            f"但调度日志只到 attempt={missing['logged']}（缺 attempt={absent}）"
        )
    for orphan in orphans:
        issues.append(
            f"孤儿行 {orphan['run_id']}: items={orphan['items']} "
            f"evidence={orphan['evidence']} tracking={orphan['tracking']}"
        )

    close_jobs = [
        {
            "trade_date": job.get("trade_date"),
            "status": job.get("status"),
            "attempts": job.get("attempts"),
            "run_id": job.get("run_id"),
        }
        for job in jobs
        if job.get("slot") == "close"
    ]
    return {
        "log_path": str(path),
        "since": since,
        "attempt_markers": attempt_markers,
        "starts": starts,
        "failures": failures,
        "close_jobs": sorted(close_jobs, key=lambda job: str(job["trade_date"])),
        "missing_attempt_logs": missing_attempt_logs,
        "orphans": orphans,
        "issues": issues,
        "ok": not issues,
    }


def _backup_db(dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(ledger.DB_PATH)
    target = sqlite3.connect(dest)
    try:
        with target:
            source.backup(target)
    finally:
        target.close()
        source.close()
    return dest


def _print_audit(report: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return
    print(
        f"日志={report['log_path']} since={report['since'] or '-'} "
        f"调度尝试开始={report['attempt_markers']} 启动={len(report['starts'])} "
        f"失败={len(report['failures'])} 孤儿={len(report['orphans'])}"
    )
    for job in report["close_jobs"]:
        print(
            f"  close {job['trade_date']} status={job['status']} "
            f"attempts={job['attempts']} run_id={job['run_id'] or '-'}"
        )
    for failure in report["failures"]:
        flag = "traceback=yes" if failure["has_traceback"] else "traceback=NO"
        print(f"  失败 attempt={failure['attempt']} @ {failure['ts']} {flag} {failure['error']}")
    for issue in report["issues"]:
        print(f"[ISSUE] {issue}")
    print("结论：无问题" if report["ok"] else "结论：发现问题")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AStockAgent 调度可追溯性巡检")
    sub = parser.add_subparsers(dest="command", required=True)
    audit_parser = sub.add_parser("audit", help="只读巡检 scheduler.log 与 ledger")
    audit_parser.add_argument("--log", default=None, help="scheduler.log 路径")
    audit_parser.add_argument("--since", default=None, help="只看该日期（YYYY-MM-DD）起的记录")
    audit_parser.add_argument("--json", action="store_true", help="输出 JSON")
    prune_parser = sub.add_parser("prune", help="清理 items/evidence/tracking 孤儿行")
    prune_parser.add_argument("--dry-run", action="store_true", help="只报告，不删除（默认）")
    prune_parser.add_argument("--yes", action="store_true", help="确认删除并写 tombstone")
    prune_parser.add_argument("--backup", default=None, help="删除前把 ledger 备份到该路径")
    prune_parser.add_argument("--reason", default="orphan rows pruned", help="tombstone 原因")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "audit":
        report = audit(log_path=args.log, since=args.since)
        _print_audit(report, as_json=args.json)
        return 0 if report["ok"] else 1
    if args.command == "prune":
        dry_run = not args.yes
        if not dry_run and args.backup:
            print(f"备份 ledger：{_backup_db(Path(args.backup))}")
        report = ledger.prune_orphans(dry_run=dry_run, reason=args.reason)
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        if dry_run:
            return 0
        return 0 if not ledger.find_orphans() else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
