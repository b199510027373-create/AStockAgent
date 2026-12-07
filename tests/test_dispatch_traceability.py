"""调度可追溯性巡检工具（tools/dispatch_traceability.py）的解析与判定。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from astock import ledger
from tools import dispatch_traceability as trace


class DispatchTraceabilityAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.log_path = self.root / "scheduler.log"
        self.patch = patch.object(ledger, "DB_PATH", self.root / "test.db")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _write_log(self, text: str) -> Path:
        self.log_path.write_text(text, encoding="utf-8")
        return self.log_path

    def _job(self, *, attempts: int = 2) -> None:
        ledger.save_job(
            "2026-12-07:close",
            trade_date="2026-12-07",
            slot="close",
            status="success",
            attempts=attempts,
            run_id="rec_ok",
        )

    def test_attempt_markers_and_traceback_pass(self):
        self._job(attempts=2)
        log = self._write_log(
            "[2026-12-07 16:45:00] 调度尝试开始（force=False，slot=auto，pid=1）\n"
            "[2026-12-07 16:45:01] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=1）\n"
            "[2026-12-07 16:45:02] 失败（attempt=1）：Traceback (most recent call last):\n"
            '  File "x.py", line 1, in <module>\n'
            "RuntimeError: boom\n"
            "[2026-12-07 16:50:00] 调度尝试开始（force=False，slot=auto，pid=1）\n"
            "[2026-12-07 16:50:01] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=2）\n"
            "[2026-12-07 16:50:02] 完成：success\n"
        )

        report = trace.audit(log_path=log)

        self.assertTrue(report["ok"], report["issues"])
        self.assertEqual(report["attempt_markers"], 2)
        self.assertEqual(len(report["starts"]), 2)
        self.assertEqual(report["failures"][0]["has_traceback"], True)
        self.assertEqual(report["failures"][0]["error"], "RuntimeError: boom")
        self.assertEqual(report["missing_attempt_logs"], [])

    def test_missing_traceback_and_attempt_gap_are_flagged(self):
        self._job(attempts=3)
        log = self._write_log(
            "[2026-12-07 16:45:01] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=1）\n"
            "[2026-12-07 16:45:02] 失败（attempt=1）：\n"
            "[2026-12-07 16:50:00] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=2）\n"
            "[2026-12-07 16:50:02] 完成：success\n"
        )

        report = trace.audit(log_path=log)

        self.assertFalse(report["ok"])
        self.assertEqual(report["failures"][0]["has_traceback"], False)
        self.assertEqual(
            report["missing_attempt_logs"],
            [
                {
                    "job_key": "2026-12-07:close",
                    "attempts": 3,
                    "logged": 2,
                    "missing": [3],
                    "reason": "attempt_gap",
                }
            ],
        )
        self.assertTrue(any("缺 traceback" in issue for issue in report["issues"]))
        self.assertTrue(any("attempt=3" in issue for issue in report["issues"]))

    def test_attempts_without_any_attempt_line_is_flagged(self):
        """attempts 已加但日志没有 attempt 行（截断/写失败）必须报缺口，不能假阴性。"""
        self._job(attempts=2)
        log = self._write_log("[2026-12-07 16:50:02] 完成：success\n")

        report = trace.audit(log_path=log, since="2026-12-07", until="2026-12-07")

        self.assertFalse(report["ok"])
        self.assertEqual(
            report["missing_attempt_logs"],
            [
                {
                    "job_key": "2026-12-07:close",
                    "attempts": 2,
                    "logged": 0,
                    "missing": [1, 2],
                    "reason": "no_attempt_line",
                }
            ],
        )
        self.assertTrue(any("没有任何 attempt 记录" in issue for issue in report["issues"]))

    def test_zero_attempts_without_log_line_is_not_a_gap(self):
        self._job(attempts=0)
        log = self._write_log("[2026-12-07 16:50:02] 完成：success\n")

        report = trace.audit(log_path=log, since="2026-12-07", until="2026-12-07")

        self.assertEqual(report["missing_attempt_logs"], [])
        self.assertTrue(report["ok"], report["issues"])

    def test_missing_close_day_is_flagged(self):
        self._job(attempts=1)
        log = self._write_log(
            "[2026-12-07 16:45:01] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=1）\n"
        )
        with patch.object(
            trace,
            "_trading_days_between",
            return_value=["2026-12-04", "2026-12-07", "2026-12-08"],
        ):
            report = trace.audit(log_path=log, since="2026-12-04", until="2026-12-08")

        self.assertFalse(report["ok"])
        self.assertEqual(
            report["coverage"]["missing_close_days"], ["2026-12-04", "2026-12-08"]
        )
        self.assertTrue(any("2026-12-04 无 close job" in issue for issue in report["issues"]))

    def test_audit_is_readonly_and_does_not_migrate_old_schema(self):
        self._job(attempts=1)
        with ledger.transaction() as conn:
            conn.execute("DROP TABLE run_tombstones")
        before = Path(ledger.DB_PATH).read_bytes()
        log = self._write_log(
            "[2026-12-07 16:45:01] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=1）\n"
        )

        report = trace.audit(log_path=log, since="2026-12-07", until="2026-12-07")

        self.assertTrue(report["ok"], report["issues"])
        self.assertEqual(Path(ledger.DB_PATH).read_bytes(), before)
        with ledger._read(readonly=True) as conn:
            tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        self.assertNotIn("run_tombstones", tables)

    def test_orphan_rows_are_flagged(self):
        with ledger.transaction() as conn:
            conn.execute(
                "INSERT INTO items (run_id, rank, code) VALUES ('rec_orphan', 1, '600519.SH')"
            )
        log = self._write_log(
            "[2026-12-07 16:45:01] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=1）\n"
        )

        report = trace.audit(log_path=log)

        self.assertFalse(report["ok"])
        self.assertEqual(report["orphans"][0]["run_id"], "rec_orphan")
        self.assertTrue(any("孤儿行 rec_orphan" in issue for issue in report["issues"]))

    def test_since_filters_old_entries_and_jobs(self):
        self._job(attempts=2)
        log = self._write_log(
            "[2026-12-01 16:45:01] 开始自动生成每日推荐（2026-12-01:close，late_by=5m，attempt=1）\n"
            "[2026-12-01 16:45:02] 失败（attempt=1）：\n"
            "[2026-12-07 16:45:01] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=1）\n"
            "[2026-12-07 16:45:02] 开始自动生成每日推荐（2026-12-07:close，late_by=5m，attempt=2）\n"
        )

        with patch.object(trace, "_trading_days_between", return_value=["2026-12-07"]):
            report = trace.audit(log_path=log, since="2026-12-04")

        self.assertEqual(len(report["starts"]), 2)
        self.assertEqual(report["failures"], [])
        self.assertEqual(report["missing_attempt_logs"], [])
        self.assertTrue(report["ok"], report["issues"])


class DispatchTraceabilityCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patch = patch.object(ledger, "DB_PATH", self.root / "test.db")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _orphan(self) -> None:
        with ledger.transaction() as conn:
            conn.execute(
                "INSERT INTO items (run_id, rank, code) VALUES ('rec_orphan', 1, '600519.SH')"
            )

    def test_prune_yes_requires_backup_and_keeps_rows(self):
        self._orphan()

        code = trace.main(["prune", "--yes"])

        self.assertEqual(code, 2)
        self.assertEqual(len(ledger.find_orphans(readonly=True)), 1)

    def test_prune_yes_and_dry_run_are_mutually_exclusive(self):
        self._orphan()
        with self.assertRaises(SystemExit) as ctx:
            trace.main(["prune", "--yes", "--dry-run"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(len(ledger.find_orphans(readonly=True)), 1)

    def test_prune_yes_with_backup_deletes_and_writes_tombstone(self):
        self._orphan()
        backup = self.root / "backup.db"

        code = trace.main(["prune", "--yes", "--backup", str(backup)])

        self.assertEqual(code, 0)
        self.assertTrue(backup.exists())
        self.assertEqual(ledger.find_orphans(readonly=True), [])
        self.assertIn("rec_orphan", ledger._tombstoned_ids())

    def test_backup_refuses_when_ledger_missing(self):
        with self.assertRaises(FileNotFoundError):
            trace._backup_db(self.root / "backup.db")


if __name__ == "__main__":
    unittest.main()
