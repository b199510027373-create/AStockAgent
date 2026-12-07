"""调度可追溯性巡检：scheduler.log 的 attempt/traceback 与 ledger 孤儿行。

用法（项目根目录）::

    python -m tools.dispatch_traceability audit --since 2026-12-04
    python -m tools.dispatch_traceability audit --json
    python -m tools.dispatch_traceability prune --dry-run
    python -m tools.dispatch_traceability prune --yes --backup data/astock.db.bak-orphans-20261208

``audit`` 使用 SQLite 只读连接（不建表、不迁移）；``prune`` 默认 dry-run，加
``--yes`` 且必须 ``--backup`` 才删除孤儿行并写 tombstone。
退出码：0 无问题，1 发现问题/清理后仍有孤儿，2 参数或环境错误。
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from astock import ledger, scheduler
from astock.data import last_completed_trade_date, load_trade_cal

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


def _trading_days_between(since: str, until: str) -> list[str]:
    """枚举 [since, until] 内的交易日；日历不可用时退回周一至周五近似。"""
    try:
        cal = load_trade_cal()
        open_days = {
            str(pd.Timestamp(value).date())
            for value in cal.loc[cal["is_open"].astype(int) == 1, "cal_date"]
        }
    except Exception:  # noqa: BLE001 - 审计日志不应因日历缓存缺失而整条失败
        open_days = None
    days: list[str] = []
    day = date.fromisoformat(since)
    end = date.fromisoformat(until)
    while day <= end:
        text = day.isoformat()
        if (open_days is not None and text in open_days) or (
            open_days is None and day.weekday() < 5
        ):
            days.append(text)
        day += timedelta(days=1)
    return days


def _default_until() -> str:
    """默认审计到最近一个已收盘交易日；盘前不把当天算成缺口。"""
    try:
        reference = last_completed_trade_date()
    except Exception:  # noqa: BLE001
        reference = None
    if reference is not None:
        return str(pd.Timestamp(reference).date())
    now = datetime.now()
    day = now.date()
    if day.weekday() < 5 and now.hour < 16:
        day -= timedelta(days=1)
    return day.isoformat()


def audit(
    *,
    log_path: Path | str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> dict[str, Any]:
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

    ledger_error = ""
    try:
        jobs = ledger.list_jobs(limit=1000, readonly=True)
        orphans = ledger.find_orphans(readonly=True)
    except (FileNotFoundError, sqlite3.OperationalError) as exc:
        jobs = []
        orphans = []
        ledger_error = str(exc)
    if since:
        jobs = [job for job in jobs if str(job.get("trade_date") or "") >= since]
    max_logged: dict[str, int] = {}
    for item in starts:
        max_logged[item["key"]] = max(max_logged.get(item["key"], 0), item["attempt"])
    missing_attempt_logs: list[dict[str, Any]] = []
    for job in jobs:
        key = str(job["job_key"])
        logged = max_logged.get(key)
        attempts = int(job.get("attempts") or 0)
        if attempts > 0 and logged is None:
            # attempts 已增加但日志没有 attempt 行（截断/轮转/写失败）同样是缺口，
            # 否则「首败无痕」会被 audit 判成无问题（reviewer rev-20261208-001 P1#1）。
            missing_attempt_logs.append(
                {
                    "job_key": key,
                    "attempts": attempts,
                    "logged": 0,
                    "missing": list(range(1, attempts + 1)),
                    "reason": "no_attempt_line",
                }
            )
        elif logged is not None and attempts > logged:
            missing_attempt_logs.append(
                {
                    "job_key": key,
                    "attempts": attempts,
                    "logged": logged,
                    "missing": list(range(logged + 1, attempts + 1)),
                    "reason": "attempt_gap",
                }
            )

    issues: list[str] = []
    if ledger_error:
        issues.append(f"ledger 不可读：{ledger_error}")
    if not path.exists():
        issues.append(f"scheduler.log 不存在：{path}")
    for failure in failures:
        if not failure["has_traceback"]:
            issues.append(
                f"失败 attempt={failure['attempt']} @ {failure['ts']} 缺 traceback"
            )
    for missing in missing_attempt_logs:
        absent = ",".join(str(attempt) for attempt in missing["missing"])
        if missing["reason"] == "no_attempt_line":
            issues.append(
                f"{missing['job_key']} attempts={missing['attempts']} "
                f"但调度日志没有任何 attempt 记录（缺 attempt={absent}）"
            )
        else:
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
    close_jobs.sort(key=lambda job: str(job["trade_date"]))
    coverage: dict[str, Any] | None = None
    if since:
        resolved_until = until or _default_until()
        if since <= resolved_until:
            trading_days = _trading_days_between(since, resolved_until)
            close_dates = {str(job["trade_date"]) for job in close_jobs}
            missing_close_days = [day for day in trading_days if day not in close_dates]
            coverage = {
                "since": since,
                "until": resolved_until,
                "trading_days": trading_days,
                "missing_close_days": missing_close_days,
            }
            for day in missing_close_days:
                issues.append(f"交易日 {day} 无 close job 记录（调度未运行或未落库）")
    return {
        "log_path": str(path),
        "since": since,
        "until": until,
        "attempt_markers": attempt_markers,
        "starts": starts,
        "failures": failures,
        "close_jobs": close_jobs,
        "coverage": coverage,
        "missing_attempt_logs": missing_attempt_logs,
        "orphans": orphans,
        "issues": issues,
        "ok": not issues,
    }


def _backup_db(dest: Path) -> Path:
    """把当前 ledger 完整备份到 dest；源库不存在时抛 FileNotFoundError。"""
    source_path = Path(ledger.DB_PATH)
    if not source_path.exists():
        raise FileNotFoundError(f"ledger 不存在，无法备份：{source_path}")
    if dest.resolve() == source_path.resolve():
        raise ValueError("备份路径不能与源 ledger 相同")
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(source_path.resolve().as_uri() + "?mode=ro", uri=True)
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
    coverage = report.get("coverage")
    if coverage:
        missing = coverage["missing_close_days"]
        print(
            f"  覆盖 {coverage['since']}..{coverage['until']} "
            f"交易日={len(coverage['trading_days'])} 缺 close job={len(missing)}"
            + (f"（{','.join(missing)}）" if missing else "")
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
    audit_parser.add_argument("--until", default=None, help="覆盖度检查截止交易日（默认最近已收盘交易日）")
    audit_parser.add_argument("--json", action="store_true", help="输出 JSON")
    prune_parser = sub.add_parser("prune", help="清理 items/evidence/tracking 孤儿行")
    mode = prune_parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只报告，不删除（默认）")
    mode.add_argument("--yes", action="store_true", help="确认删除并写 tombstone（必须同时 --backup）")
    prune_parser.add_argument("--backup", default=None, help="删除前把 ledger 备份到该路径")
    prune_parser.add_argument("--reason", default="orphan rows pruned", help="tombstone 原因")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "audit":
        report = audit(log_path=args.log, since=args.since, until=args.until)
        _print_audit(report, as_json=args.json)
        return 0 if report["ok"] else 1
    if args.command == "prune":
        dry_run = not args.yes
        if not dry_run:
            if not args.backup:
                print(
                    "错误：prune --yes 必须用 --backup 指定删除前备份路径",
                    file=sys.stderr,
                )
                return 2
            try:
                backup = _backup_db(Path(args.backup))
            except (FileNotFoundError, ValueError, sqlite3.Error) as exc:
                print(f"错误：备份失败：{exc}", file=sys.stderr)
                return 2
            print(f"备份 ledger：{backup}（{backup.stat().st_size} bytes）")
        report = ledger.prune_orphans(dry_run=dry_run, reason=args.reason)
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        if dry_run:
            return 0
        return 0 if not ledger.find_orphans(readonly=True) else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
