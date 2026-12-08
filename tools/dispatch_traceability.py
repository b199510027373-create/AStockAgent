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
_PID_RE = re.compile(r"pid=(?P<pid>\d+)")
_RECOVERY_RE = re.compile(r"恢复中断任务：(?P<key>\S+) -> failed")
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


def _open_session(
    sessions: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """返回仍处于打开状态的最后一次尝试（未终止且未判定悬挂）。"""
    for session in reversed(sessions):
        if session["terminal"] is None and not session["dangling"]:
            return session
    return None


def _new_session(
    marker_ts: str | None,
    pid: str | None,
    key: str | None = None,
    attempt: int | None = None,
    ts: str | None = None,
) -> dict[str, Any]:
    return {
        "marker_ts": marker_ts,
        "pid": pid,
        "key": key,
        "attempt": attempt,
        "attempt_ts": ts,
        "terminal": None,
        "terminal_ts": None,
        "dangling": False,
        "dangling_reason": None,
    }


def _close_as_dangling(session: dict[str, Any], reason: str) -> None:
    if session["marker_ts"] is None:
        # 旧日志没有「调度尝试开始」，无法证明进程被杀，不做悬挂判定。
        return
    session["dangling"] = True
    session["dangling_reason"] = reason


def _attach_terminal(
    sessions: list[dict[str, Any]], kind: str, attempt: int | None, ts: str
) -> None:
    """把终止行挂到当前尝试；失败行按 attempt 精确匹配。"""
    current = _open_session(sessions)
    if current is not None and (attempt is None or current["attempt"] in (None, attempt)):
        current["terminal"] = kind
        current["terminal_ts"] = ts
        current["dangling"] = False
        current["dangling_reason"] = None
        return
    if attempt is None:
        return
    for session in reversed(sessions):
        if session["attempt"] == attempt and (
            session["terminal"] is None or session["dangling"]
        ):
            session["terminal"] = kind
            session["terminal_ts"] = ts
            session["dangling"] = False
            session["dangling_reason"] = None
            return


def _attach_recovery(sessions: list[dict[str, Any]], key: str, ts: str) -> None:
    """恢复中断任务的日志是该 job 上一次尝试的终止记录。"""
    for session in reversed(sessions):
        if session["key"] == key and (
            session["terminal"] is None or session["dangling"]
        ):
            session["terminal"] = "recovery"
            session["terminal_ts"] = ts
            session["dangling"] = False
            session["dangling_reason"] = None
            return


def _terminal_kind(message: str) -> str | None:
    """run_once 生命周期内的终止行；成功/失败/跳过/恢复都必须能闭合一次尝试。"""
    if _FAIL_RE.search(message):
        return "failure"
    if message.startswith("完成："):
        return "success"
    if "任务已完成（" in message:
        return "skip_completed"
    if "数据未更新" in message:
        return "stale"
    if "台账预检失败" in message:
        return "skip_ledger_precheck"
    if "读取任务状态失败" in message:
        return "skip_read_job"
    if "写入 running 状态失败" in message:
        return "skip_save_running"
    if "无法确定最近交易日" in message:
        return "skip_no_trade_date"
    if message.startswith("恢复中断任务："):
        return "recovery"
    return None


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
    sessions: list[dict[str, Any]] = []
    recovery_keys: set[str] = set()
    for entry in read_entries(path):
        if since and entry["ts"][:10] < since:
            continue
        message = entry["message"]
        if "调度尝试开始" in message:
            attempt_markers += 1
            previous = _open_session(sessions)
            if previous is not None:
                _close_as_dangling(
                    previous,
                    "no_attempt_line" if previous["attempt"] is None else "no_terminal",
                )
            pid_match = _PID_RE.search(message)
            sessions.append(
                _new_session(
                    marker_ts=entry["ts"],
                    pid=pid_match.group("pid") if pid_match else None,
                )
            )
            continue
        start = _START_RE.search(message)
        if start:
            data = {
                "ts": entry["ts"],
                "key": start.group("key"),
                "late_by": int(start.group("late")),
                "attempt": int(start.group("attempt")),
            }
            starts.append(data)
            current = _open_session(sessions)
            if current is None:
                sessions.append(
                    _new_session(
                        marker_ts=None,
                        pid=None,
                        key=data["key"],
                        attempt=data["attempt"],
                        ts=entry["ts"],
                    )
                )
            elif current["attempt"] is None:
                current["key"] = data["key"]
                current["attempt"] = data["attempt"]
                current["attempt_ts"] = entry["ts"]
            else:
                _close_as_dangling(current, "no_terminal_before_next_attempt")
                sessions.append(
                    _new_session(
                        marker_ts=None,
                        pid=None,
                        key=data["key"],
                        attempt=data["attempt"],
                        ts=entry["ts"],
                    )
                )
            continue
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
            _attach_terminal(sessions, "failure", int(failed.group("attempt")), entry["ts"])
            continue
        kind = _terminal_kind(message)
        if kind == "recovery":
            recovery = _RECOVERY_RE.search(message)
            if recovery:
                recovery_keys.add(recovery.group("key"))
                _attach_recovery(sessions, recovery.group("key"), entry["ts"])
        elif kind is not None:
            _attach_terminal(sessions, kind, None, entry["ts"])
    for session in sessions:
        if session["terminal"] is None and not session["dangling"]:
            _close_as_dangling(
                session,
                "no_attempt_line" if session["attempt"] is None else "no_terminal",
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
    seen_attempts: dict[str, set[int]] = {}
    for item in starts:
        seen_attempts.setdefault(item["key"], set()).add(item["attempt"])
    missing_attempt_logs: list[dict[str, Any]] = []
    for job in jobs:
        key = str(job["job_key"])
        attempts = int(job.get("attempts") or 0)
        if attempts <= 0:
            continue
        seen = seen_attempts.get(key, set())
        missing_attempts = [
            attempt for attempt in range(1, attempts + 1) if attempt not in seen
        ]
        if not missing_attempts:
            continue
        missing_attempt_logs.append(
            {
                "job_key": key,
                "attempts": attempts,
                "logged": max(seen) if seen else 0,
                "missing": missing_attempts,
                "reason": "no_attempt_line" if not seen else "attempt_gap",
            }
        )
    failure_attempts = {
        (session["key"], session["attempt"])
        for session in sessions
        if session["terminal"] == "failure"
    }
    failed_without_failure: list[dict[str, Any]] = []
    for job in jobs:
        key = str(job["job_key"])
        attempts = int(job.get("attempts") or 0)
        if job.get("status") != "failed" or attempts <= 0 or key not in seen_attempts:
            continue
        if (key, attempts) in failure_attempts or key in recovery_keys:
            continue
        failed_without_failure.append(
            {
                "job_key": key,
                "attempts": attempts,
                "reason": "failed_without_failure_line",
            }
        )

    dangling_attempts = [
        {
            "ts": session["marker_ts"],
            "pid": session["pid"],
            "reason": session["dangling_reason"],
        }
        for session in sessions
        if session["dangling"]
    ]

    issues: list[str] = []
    if ledger_error:
        issues.append(f"ledger 不可读：{ledger_error}")
    if not path.exists():
        issues.append(f"scheduler.log 不存在：{path}")
    for dangling in dangling_attempts:
        phase = "attempt 行" if dangling["reason"] == "no_attempt_line" else "终止结果"
        issues.append(
            f"调度尝试 {dangling['ts']}（pid={dangling['pid'] or '-'}）未闭合，"
            f"缺{phase}，无法排除进程被杀"
        )
    for failure in failures:
        if not failure["has_traceback"]:
            issues.append(
                f"失败 attempt={failure['attempt']} @ {failure['ts']} 缺 traceback"
            )
    for item in failed_without_failure:
        issues.append(
            f"{item['job_key']} 状态 failed（attempts={item['attempts']}）"
            f"但日志没有「失败（attempt={item['attempts']}）」traceback，"
            "也没有「恢复中断任务」记录"
        )
    for gap in missing_attempt_logs:
        absent = ",".join(str(attempt) for attempt in gap["missing"])
        if gap["reason"] == "no_attempt_line":
            issues.append(
                f"{gap['job_key']} attempts={gap['attempts']} "
                f"但调度日志没有任何 attempt 记录（缺 attempt={absent}）"
            )
        else:
            issues.append(
                f"{gap['job_key']} attempts={gap['attempts']} "
                f"但调度日志缺 attempt={absent}（已记录={gap['logged']}）"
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
        "dangling_attempts": dangling_attempts,
        "failed_without_failure": failed_without_failure,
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
        f"失败={len(report['failures'])} 悬挂={len(report['dangling_attempts'])} "
        f"failed无失败行={len(report['failed_without_failure'])} "
        f"孤儿={len(report['orphans'])}"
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
