from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sqlite3
import warnings
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .config import BASE_DIR
from .contracts import normalize_action, validate_recommendation_run

logger = logging.getLogger(__name__)

DB_PATH = Path(os.getenv("ASTOCK_DB_PATH") or (BASE_DIR / "data" / "astock.db"))
REC_DIR = BASE_DIR / "data" / "recommendations"

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    schema_version INTEGER,
    kind TEXT,
    data_as_of TEXT,
    tradable_from TEXT,
    generated_at TEXT,
    source TEXT,
    status TEXT,
    error TEXT,
    params_json TEXT,
    diagnostics_json TEXT,
    details_json TEXT,
    report_md TEXT,
    status_line TEXT,
    json_path TEXT,
    csv_path TEXT
);
CREATE TABLE IF NOT EXISTS items (
    run_id TEXT NOT NULL,
    rank INTEGER,
    code TEXT,
    name TEXT,
    industry TEXT,
    composite REAL,
    technical REAL,
    event REAL,
    percentile REAL,
    close REAL,
    ret20 REAL,
    rsi REAL,
    action TEXT,
    reason TEXT,
    PRIMARY KEY (run_id, rank)
);
CREATE TABLE IF NOT EXISTS evidence (
    run_id TEXT NOT NULL,
    code TEXT,
    evidence_id TEXT,
    kind TEXT,
    pub_time TEXT,
    title TEXT,
    url TEXT,
    source TEXT,
    content TEXT,
    PRIMARY KEY (run_id, code, kind, pub_time, title)
);
CREATE TABLE IF NOT EXISTS jobs (
    job_key TEXT PRIMARY KEY,
    trade_date TEXT,
    slot TEXT,
    status TEXT,
    attempts INTEGER DEFAULT 0,
    started_at TEXT,
    finished_at TEXT,
    error TEXT,
    late_by_min REAL,
    run_id TEXT,
    as_of TEXT
);
CREATE TABLE IF NOT EXISTS tracking (
    run_id TEXT NOT NULL,
    code TEXT,
    horizon INTEGER,
    entry_date TEXT,
    exit_date TEXT,
    ret REAL,
    excess REAL,
    computed_at TEXT,
    PRIMARY KEY (run_id, code, horizon)
);
CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    schema_version INTEGER,
    title TEXT NOT NULL,
    question TEXT NOT NULL,
    as_of TEXT NOT NULL,
    data_as_of TEXT NOT NULL,
    horizon TEXT NOT NULL,
    status TEXT NOT NULL,
    recommendation TEXT,
    confirmed_by TEXT,
    confirmed_at TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT,
    no_auto_trade INTEGER NOT NULL DEFAULT 1,
    brief_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_options (
    decision_id TEXT NOT NULL,
    option_id TEXT NOT NULL,
    title TEXT,
    action TEXT,
    is_do_nothing INTEGER NOT NULL DEFAULT 0,
    summary TEXT,
    ips_status TEXT,
    cost_total_bps REAL,
    cost_amount REAL,
    expected_return REAL,
    option_json TEXT,
    PRIMARY KEY (decision_id, option_id)
);
CREATE TABLE IF NOT EXISTS decision_outcomes (
    outcome_id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL,
    as_of TEXT NOT NULL,
    verdict TEXT NOT NULL,
    realized_return REAL,
    benchmark_return REAL,
    excess_return REAL,
    attribution TEXT,
    lessons TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_forecasts (
    forecast_id TEXT NOT NULL,
    decision_id TEXT NOT NULL,
    statement TEXT NOT NULL,
    probability REAL NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL,
    resolution TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (decision_id, forecast_id)
);
CREATE TABLE IF NOT EXISTS decision_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT,
    payload_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_asof ON runs(data_as_of);
CREATE INDEX IF NOT EXISTS idx_items_code ON items(code);
CREATE INDEX IF NOT EXISTS idx_evidence_code ON evidence(code);
CREATE INDEX IF NOT EXISTS idx_decisions_asof ON decisions(as_of);
CREATE INDEX IF NOT EXISTS idx_decision_outcomes_decision ON decision_outcomes(decision_id);
CREATE INDEX IF NOT EXISTS idx_decision_forecasts_decision ON decision_forecasts(decision_id);
"""


def _db_path() -> Path:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return DB_PATH


JOB_STATUSES = ("pending", "running", "success", "stale", "failed")

_JOB_FIELDS = (
    "trade_date",
    "slot",
    "status",
    "attempts",
    "started_at",
    "finished_at",
    "error",
    "late_by_min",
    "run_id",
    "as_of",
)


_FORECAST_COLUMNS = (
    "forecast_id",
    "decision_id",
    "statement",
    "probability",
    "due_date",
    "status",
    "resolution",
    "resolved_at",
    "created_at",
)

_FORECAST_TABLE_DDL = """
CREATE TABLE decision_forecasts (
    forecast_id TEXT NOT NULL,
    decision_id TEXT NOT NULL,
    statement TEXT NOT NULL,
    probability REAL NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL,
    resolution TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (decision_id, forecast_id)
)
"""


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return {str(row[0]) for row in rows}


def _primary_key_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    info = list(conn.execute(f"PRAGMA table_info({table})"))
    return [
        str(row["name"])
        for row in sorted(info, key=lambda item: item["pk"])
        if row["pk"]
    ]


def _backup_before_forecast_migration(conn: sqlite3.Connection) -> Path:
    source = _db_path()
    backup = source.with_name(source.name + ".pre-forecast-migration.bak")
    target = sqlite3.connect(backup)
    try:
        conn.backup(target)
    finally:
        target.close()
    return backup


def _insert_forecast_rows(conn: sqlite3.Connection, rows: list[dict]) -> int:
    columns = ", ".join(_FORECAST_COLUMNS)
    placeholders = ", ".join("?" for _ in _FORECAST_COLUMNS)
    conn.executemany(
        f"INSERT INTO decision_forecasts ({columns}) VALUES ({placeholders})",
        [tuple(row[column] for column in _FORECAST_COLUMNS) for row in rows],
    )
    return len(rows)


def _recover_legacy_forecasts(conn: sqlite3.Connection, backup: Path) -> None:
    """合并非原子迁移留下的 _v1 表；内容冲突时拒绝静默覆盖。"""
    columns = ", ".join(_FORECAST_COLUMNS)
    legacy_rows = [
        dict(row)
        for row in conn.execute(f"SELECT {columns} FROM decision_forecasts_v1")
    ]
    existing = {
        (str(row["decision_id"]), str(row["forecast_id"])): row
        for row in conn.execute(f"SELECT {columns} FROM decision_forecasts")
    }
    missing: list[dict] = []
    for row in legacy_rows:
        key = (str(row["decision_id"]), str(row["forecast_id"]))
        current = existing.get(key)
        if current is None:
            missing.append(row)
            continue
        if any(current[column] != row[column] for column in _FORECAST_COLUMNS):
            raise RuntimeError(
                "检测到未完成的决策预测迁移：decision_forecasts_v1 与 "
                f"decision_forecasts 在 {key} 上内容不一致。数据库与迁移前备份保留在 "
                f"{backup}；请先备份，人工比对/合并冲突行后重试，不会自动丢弃旧预测。"
            )
    restored = _insert_forecast_rows(conn, missing)
    conn.execute("DROP TABLE decision_forecasts_v1")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_decision_forecasts_decision "
        "ON decision_forecasts(decision_id)"
    )
    warnings.warn(
        f"已从未完成的迁移中恢复 {restored} 条预测并移除 decision_forecasts_v1；"
        f"迁移前备份：{backup}",
        RuntimeWarning,
        stacklevel=2,
    )


def _migrate(conn: sqlite3.Connection) -> None:
    """旧库就地补列（CREATE TABLE IF NOT EXISTS 不会改旧表）。"""
    run_columns = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
    for column, ddl in (
        ("details_json", "TEXT"),
        ("report_md", "TEXT"),
        ("status_line", "TEXT"),
    ):
        if column not in run_columns:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {column} {ddl}")
    item_columns = {row["name"] for row in conn.execute("PRAGMA table_info(items)")}
    for column, ddl in (
        ("percentile", "REAL"),
        ("close", "REAL"),
        ("ret20", "REAL"),
        ("rsi", "REAL"),
    ):
        if column not in item_columns:
            conn.execute(f"ALTER TABLE items ADD COLUMN {column} {ddl}")
    evidence_columns = {row["name"] for row in conn.execute("PRAGMA table_info(evidence)")}
    if evidence_columns and "evidence_id" not in evidence_columns:
        conn.execute("ALTER TABLE evidence ADD COLUMN evidence_id TEXT")
    job_columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
    if job_columns and "as_of" not in job_columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN as_of TEXT")

    tables = _table_names(conn)
    has_legacy = "decision_forecasts_v1" in tables
    if "decision_forecasts" not in tables:
        if has_legacy:
            raise RuntimeError(
                "检测到 decision_forecasts 缺失但 decision_forecasts_v1 存在；"
                f"数据库：{_db_path()}。请先备份并人工恢复，不会自动删除旧预测。"
            )
        return
    pk_columns = _primary_key_columns(conn, "decision_forecasts")
    if pk_columns == ["decision_id", "forecast_id"]:
        if not has_legacy:
            return
        conn.commit()
        backup = _backup_before_forecast_migration(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            _recover_legacy_forecasts(conn, backup)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return
    if has_legacy:
        raise RuntimeError(
            "检测到冲突的决策预测迁移状态：旧主键 decision_forecasts 与 "
            f"decision_forecasts_v1 同时存在。数据库：{_db_path()}；"
            "请先备份并人工核对，不会自动删除任何表。"
        )

    # v1 把 forecast_id 当全局主键；Brief 只保证单份内唯一。重建为复合主键。
    conn.commit()
    backup = _backup_before_forecast_migration(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DROP INDEX IF EXISTS idx_decision_forecasts_decision")
        conn.execute("ALTER TABLE decision_forecasts RENAME TO decision_forecasts_v1")
        conn.execute(_FORECAST_TABLE_DDL)
        columns = ", ".join(_FORECAST_COLUMNS)
        conn.execute(
            f"INSERT INTO decision_forecasts ({columns}) "
            f"SELECT {columns} FROM decision_forecasts_v1"
        )
        conn.execute("DROP TABLE decision_forecasts_v1")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_decision_forecasts_decision "
            "ON decision_forecasts(decision_id)"
        )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.error("decision_forecasts 主键迁移失败，已回滚；迁移前备份：%s", backup)
        raise


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


@contextmanager
def transaction():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _json(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, default=str)


def normalize_pub_time(value: Any) -> str:
    """Normalize an evidence publication time to one ISO representation.

    The same evidence arrives as a pandas ``Timestamp`` during generation, an
    ISO string from the JSON archive and a space-separated string from legacy
    ledger rows.  The id hash must see identical bytes in all three cases,
    otherwise the id written to JSON and the id backfilled from an old row
    diverge.
    """
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return ""
    try:
        return datetime.fromisoformat(text).isoformat()
    except ValueError:
        return text


def make_evidence_id(run_id: str, code: str, ev: dict) -> str:
    """Deterministic evidence id shared by JSON, ledger and the detail page.

    Lives in the platform layer so ``ledger.get_run`` can backfill old rows
    without importing the domain module (ARCH-02).  The identity tuple matches
    ``evidence``'s primary key, so a re-saved batch keeps the same ids.
    """
    raw = "|".join(
        (
            str(run_id or ""),
            str(code or ""),
            str(ev.get("kind") or ""),
            normalize_pub_time(ev.get("pub_time")),
            str(ev.get("title") or ""),
        )
    )
    return "ev_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _opt_float(value: Any) -> float | None:
    """台账 REAL 列：缺省/占位符（如「—」）一律存 NULL。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@contextmanager
def _read():
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()


def save_run(payload: dict, json_path: str | None = None, csv_path: str | None = None) -> str | None:
    """Persist one recommendation payload. Idempotent by run_id."""
    run_id = str(payload.get("run_id") or "").strip()
    if not run_id:
        return None
    table = payload.get("table") or []
    evidence = payload.get("evidence") or {}
    with transaction() as conn:
        conn.execute("DELETE FROM items WHERE run_id=?", (run_id,))
        conn.execute("DELETE FROM evidence WHERE run_id=?", (run_id,))
        conn.execute(
            """INSERT OR REPLACE INTO runs
               (run_id, schema_version, kind, data_as_of, tradable_from, generated_at,
                source, status, error, params_json, diagnostics_json, details_json,
                report_md, status_line, json_path, csv_path)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                run_id,
                payload.get("schema_version"),
                payload.get("kind", "recommendation"),
                payload.get("data_as_of") or payload.get("as_of"),
                payload.get("tradable_from"),
                payload.get("generated_at"),
                payload.get("source", "live"),
                payload.get("status", "success"),
                payload.get("error"),
                _json(payload.get("params")),
                _json(payload.get("diagnostics")),
                _json(payload.get("items_detail")),
                payload.get("report_md"),
                payload.get("status_line"),
                json_path,
                csv_path,
            ),
        )
        for row in table:
            conn.execute(
                """INSERT OR REPLACE INTO items
                   (run_id, rank, code, name, industry, composite, technical, event,
                    percentile, close, ret20, rsi, action, reason)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    row.get("排名"),
                    row.get("代码"),
                    row.get("名称"),
                    row.get("行业"),
                    row.get("综合分"),
                    row.get("技术分"),
                    row.get("事件分"),
                    _opt_float(row.get("技术分位")),
                    _opt_float(row.get("收盘")),
                    _opt_float(row.get("20日%")),
                    _opt_float(row.get("RSI")),
                    normalize_action(row.get("技术面") or row.get("建议")),
                    row.get("理由"),
                ),
            )
        for code, items in evidence.items():
            for ev in items or []:
                conn.execute(
                    """INSERT OR REPLACE INTO evidence
                       (run_id, code, evidence_id, kind, pub_time, title, url, source, content)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        run_id,
                        code,
                        ev.get("evidence_id"),
                        ev.get("kind"),
                        normalize_pub_time(ev.get("pub_time")),
                        ev.get("title"),
                        ev.get("url"),
                        ev.get("source"),
                        ev.get("content"),
                    ),
                )
    return run_id


def save_job(
    job_key: str,
    *,
    trade_date: str | None = None,
    slot: str | None = None,
    status: str = "pending",
    attempts: int = 0,
    started_at: str | None = None,
    finished_at: str | None = None,
    error: str | None = None,
    late_by_min: float | None = None,
    run_id: str | None = None,
    as_of: str | None = None,
) -> None:
    if status not in JOB_STATUSES:
        raise ValueError(f"unknown job status: {status!r}")
    with transaction() as conn:
        conn.execute(
            """INSERT INTO jobs
               (job_key, trade_date, slot, status, attempts, started_at, finished_at,
                error, late_by_min, run_id, as_of)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(job_key) DO UPDATE SET
                 trade_date=excluded.trade_date, slot=excluded.slot,
                 status=excluded.status, attempts=excluded.attempts,
                 started_at=excluded.started_at, finished_at=excluded.finished_at,
                 error=excluded.error, late_by_min=excluded.late_by_min,
                 run_id=excluded.run_id, as_of=excluded.as_of""",
            (
                job_key,
                trade_date,
                slot,
                status,
                int(attempts or 0),
                started_at,
                finished_at,
                error,
                late_by_min,
                run_id,
                as_of,
            ),
        )


def update_job(job_key: str, **fields: Any) -> bool:
    """部分更新一行 job；只写调用方明确给出的列，返回是否命中。"""
    unknown = set(fields) - set(_JOB_FIELDS)
    if unknown:
        raise ValueError(f"unknown job fields: {sorted(unknown)}")
    if "status" in fields and fields["status"] not in JOB_STATUSES:
        raise ValueError(f"unknown job status: {fields['status']!r}")
    if not fields:
        return get_job(job_key) is not None
    assignments = ", ".join(f"{name}=?" for name in fields)
    values = [fields[name] for name in fields]
    values.append(job_key)
    with transaction() as conn:
        cur = conn.execute(f"UPDATE jobs SET {assignments} WHERE job_key=?", values)
        return cur.rowcount > 0


def list_jobs(
    *,
    status: str | None = None,
    slot: str | None = None,
    limit: int = 200,
) -> list[dict]:
    sql = "SELECT * FROM jobs"
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        if status not in JOB_STATUSES:
            raise ValueError(f"unknown job status: {status!r}")
        clauses.append("status=?")
        params.append(status)
    if slot is not None:
        clauses.append("slot=?")
        params.append(slot)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY trade_date DESC, slot DESC LIMIT ?"
    params.append(max(1, int(limit)))
    with _read() as conn:
        return [dict(row) for row in conn.execute(sql, params)]


def latest_success_job(slot: str = "close") -> dict | None:
    with _read() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE status='success' AND slot=? "
            "ORDER BY trade_date DESC LIMIT 1",
            (slot,),
        ).fetchone()
        return dict(row) if row else None


def get_job(job_key: str) -> dict | None:
    with _read() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE job_key=?", (job_key,)).fetchone()
        return dict(row) if row else None


def _tracking_for_run(conn: sqlite3.Connection, run_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT t.run_id, t.code, t.horizon, t.entry_date, t.exit_date,
               t.ret, t.excess, t.computed_at, i.rank, i.name, i.composite
        FROM tracking t
        LEFT JOIN items i ON i.run_id = t.run_id AND i.code = t.code
        WHERE t.run_id = ?
        ORDER BY t.horizon, i.rank
        """,
        (run_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def batch_tracking(run_id: str) -> list[dict]:
    """Tracking rows of one batch, joined with the item's rank/name."""
    with _read() as conn:
        return _tracking_for_run(conn, run_id)


def get_run(run_id: str) -> dict | None:
    with _read() as conn:
        run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not run:
            return None
        out = dict(run)
        out["params"] = json.loads(out.pop("params_json") or "{}")
        out["diagnostics"] = json.loads(out.pop("diagnostics_json") or "{}")
        out["items_detail"] = json.loads(out.pop("details_json", None) or "{}")
        out["items"] = [dict(x) for x in conn.execute(
            "SELECT * FROM items WHERE run_id=? ORDER BY rank", (run_id,)
        )]
        evidence = [dict(x) for x in conn.execute(
            "SELECT * FROM evidence WHERE run_id=?", (run_id,)
        )]
        missing = [ev for ev in evidence if not ev.get("evidence_id")]
        if missing:
            # 旧库没有 evidence_id 列值：用与写入端相同的确定性 id 补齐。
            for ev in missing:
                ev["evidence_id"] = make_evidence_id(
                    run_id, str(ev.get("code") or ""), ev
                )
        out["evidence"] = evidence
        out["tracking"] = _tracking_for_run(conn, run_id)
        return out


def latest_run() -> dict | None:
    with _read() as conn:
        row = conn.execute(
            "SELECT run_id FROM runs ORDER BY generated_at DESC LIMIT 1"
        ).fetchone()
    return get_run(row["run_id"]) if row else None


def list_runs(limit: int = 50) -> list[dict]:
    with _read() as conn:
        rows = conn.execute(
            "SELECT r.run_id, r.data_as_of, r.tradable_from, r.generated_at, "
            "r.source, r.status, COUNT(i.rank) AS items "
            "FROM runs r LEFT JOIN items i ON i.run_id = r.run_id "
            "GROUP BY r.run_id ORDER BY r.generated_at DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        return [dict(x) for x in rows]


def recommendation_batches(limit: int = 500) -> list[dict]:
    """Load recommendation runs + items in the shape tracker expects."""
    with _read() as conn:
        runs = conn.execute(
            "SELECT run_id, data_as_of, tradable_from, generated_at, source "
            "FROM runs ORDER BY generated_at DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        out = []
        for run in runs:
            items = conn.execute(
                "SELECT rank, code, name, industry, composite, technical, event, percentile, action, reason "
                "FROM items WHERE run_id=? ORDER BY rank",
                (run["run_id"],),
            ).fetchall()
            if not items:
                continue
            out.append(
                {
                    "path": None,
                    "run_id": run["run_id"],
                    "as_of": run["data_as_of"],
                    "tradable_from": run["tradable_from"],
                    "generated_at": run["generated_at"] or "",
                    "source": run["source"] or "live",
                    "rows": [
                        {
                            "排名": r["rank"],
                            "代码": r["code"],
                            "名称": r["name"],
                            "行业": r["industry"],
                            "综合分": r["composite"],
                            "技术分位": r["percentile"],
                            "技术分": r["technical"],
                            "事件分": r["event"],
                            "技术面": r["action"],
                            "理由": r["reason"],
                        }
                        for r in items
                    ],
                }
            )
        return out


def tracking_rows(horizon: int = 5) -> list[dict]:
    """Read realised forward returns of one horizon for live runs only.

    The alpha banner aggregates these rows with :mod:`astock.stats`; it never
    reloads prices, so the banner stays cheap and matches the tracking tab.
    ``rank`` comes from the run items so Top2 vs rest can be split without
    re-reading the recommendation payload.
    """
    with _read() as conn:
        rows = conn.execute(
            """
            SELECT t.run_id, r.data_as_of, t.code, t.entry_date, t.exit_date,
                   t.ret, t.excess, i.rank
            FROM tracking t
            JOIN runs r ON r.run_id = t.run_id
            LEFT JOIN items i ON i.run_id = t.run_id AND i.code = t.code
            WHERE t.horizon = ? AND COALESCE(r.source, 'live') = 'live'
            ORDER BY r.data_as_of, t.run_id, i.rank
            """,
            (int(horizon),),
        ).fetchall()
        return [dict(row) for row in rows]


def tracking_run_ids(horizon: int = 5, *, complete_only: bool = False) -> set[str]:
    """Run ids that already have tracking rows for one horizon.

    ``complete_only`` keeps only runs whose realised excess is non-null, so the
    incremental settlement can re-try runs whose T+5 window has not matured yet.
    """
    sql = "SELECT DISTINCT run_id FROM tracking WHERE horizon = ?"
    if complete_only:
        sql += " AND excess IS NOT NULL"
    with _read() as conn:
        rows = conn.execute(sql, (int(horizon),)).fetchall()
    return {str(row["run_id"]) for row in rows}


def live_run_dates(limit: int = 500) -> list[str]:
    """Distinct data_as_of dates of live recommendation runs, newest first."""
    with _read() as conn:
        rows = conn.execute(
            "SELECT data_as_of FROM runs "
            "WHERE COALESCE(source, 'live') = 'live' AND data_as_of IS NOT NULL "
            "GROUP BY data_as_of ORDER BY data_as_of DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    return [str(row["data_as_of"]) for row in rows]


def save_tracking(run_id: str, rows: list[dict]) -> None:
    """rows: code, horizon, entry_date, exit_date, ret, excess."""
    now = datetime.now().isoformat(timespec="seconds")
    with transaction() as conn:
        for row in rows:
            conn.execute(
                """INSERT OR REPLACE INTO tracking
                   (run_id, code, horizon, entry_date, exit_date, ret, excess, computed_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    row.get("code"),
                    row.get("horizon"),
                    row.get("entry_date"),
                    row.get("exit_date"),
                    row.get("ret"),
                    row.get("excess"),
                    now,
                ),
            )


def sync_json_dir(path: Path | str | None = None) -> int:
    """One-shot import of existing recommendation JSON files.

    只接收通过 ``RecommendationRun`` 契约校验的 ``schema_version == 2`` 批次
    （DATA-01）。旧文件没有该字段时不再补 ``legacy_*`` run_id 入账——那样会写入
    schema_version/tradable_from 为 NULL 的行，ledger 无法自证数据口径；残缺的 v2
    文件（缺 tradable_from/diagnostics、table/evidence 形状不对）同理拒在库外，
    逐条告警后跳过，不影响其余文件迁移。
    """
    folder = Path(path or REC_DIR)
    if not folder.exists():
        return 0
    count = 0
    for file in sorted(folder.glob("recommend_*.json")):
        try:
            payload = json.loads(file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                logger.warning("skip recommendation JSON (not an object): %s", file)
                continue
            schema_version = payload.get("schema_version")
            if schema_version != 2:
                logger.warning(
                    "skip legacy recommendation JSON without schema_version=2 (got %r): %s",
                    schema_version,
                    file,
                )
                continue
            if not str(payload.get("run_id") or "").strip():
                logger.warning("skip recommendation JSON without run_id: %s", file)
                continue
            # 完整契约校验：缺字段/形状不对的文件不能以 NULL 口径入库。
            payload = validate_recommendation_run(payload, source=str(file))
            if save_run(payload, json_path=str(file)):
                count += 1
        except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
            # 单个历史 JSON 损坏/写库失败（磁盘、约束）跳过，不影响其余迁移
            logger.warning("skip unreadable recommendation JSON %s: %s", file, exc)
            continue
    return count


def stats() -> dict:
    with _read() as conn:
        return {
            "runs": conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "items": conn.execute("SELECT COUNT(*) FROM items").fetchone()[0],
            "evidence": conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0],
            "jobs": conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            "tracking": conn.execute("SELECT COUNT(*) FROM tracking").fetchone()[0],
        }


# --- Decision Room / Memory -------------------------------------------------
#
# Decision Brief、方案、预测、复盘与审计事件都落在同一个 ledger 里。这里只负责
# 持久化与查询，不提供任何下单接口；`save_decision` 还会拒绝带下单字段的 payload。

DECISION_STATUSES = ("draft", "confirmed", "rejected")
OUTCOME_VERDICTS = ("as_expected", "mixed", "against")
FORECAST_STATUSES = ("open", "hit", "miss", "void")
_EXECUTION_KEYS = frozenset(
    {"orders", "order", "executions", "execution", "fills", "trades", "trade_instructions"}
)


def _assert_no_execution_keys(value: Any) -> None:
    """决策记录只允许研究/审计字段，任何下单字段都直接拒绝。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in _EXECUTION_KEYS:
                raise ValueError(f"decision payload 不得包含下单字段：{key!r}")
            _assert_no_execution_keys(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_no_execution_keys(item)


def _timestamp(value: Any = None) -> str:
    """Return an ISO-8601 timestamp normalized to aware UTC."""
    if value is None:
        return datetime.now(UTC).isoformat(timespec="seconds")
    if isinstance(value, str):
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"时间必须是带时区的 ISO-8601：{value!r}") from exc
        value = parsed
    if not isinstance(value, datetime):
        raise TypeError("时间必须是 datetime 或 ISO-8601 字符串")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("时间必须带时区，naive datetime 会被拒绝")
    return value.astimezone(UTC).isoformat(timespec="seconds")


def _append_decision_event(
    conn: sqlite3.Connection,
    decision_id: str,
    event_type: str,
    actor: str,
    payload: dict | None = None,
) -> None:
    conn.execute(
        """INSERT INTO decision_events
           (decision_id, event_type, actor, payload_json, created_at)
           VALUES (?,?,?,?,?)""",
        (
            decision_id,
            event_type,
            actor,
            _json(payload or {}),
            _timestamp(),
        ),
    )


def save_decision(
    payload: dict,
    *,
    confirmed_by: str | None = None,
    confirmed_at: str | None = None,
) -> str:
    """写入一份 Decision Brief（draft 或用户确认后的 confirmed）。

    * 同一 ``decision_id`` 不可重复写入，已确认决策不可改写；
    * ``confirmed`` 必须带确认人；``no_auto_trade`` 必须为 True；
    * 预测自动以 ``open`` 状态进入预测台账。
    """
    if not isinstance(payload, dict):
        raise TypeError("decision payload 必须是 dict")
    _assert_no_execution_keys(payload)
    decision_id = str(payload.get("decision_id") or "").strip()
    if not decision_id:
        raise ValueError("decision_id is required")
    status = str(payload.get("status") or "draft")
    if status not in DECISION_STATUSES:
        raise ValueError(f"unknown decision status: {status!r}")
    if payload.get("no_auto_trade") is not True:
        raise ValueError("no_auto_trade 必须为 True：系统不得自动下单")
    actor = str(confirmed_by or payload.get("confirmed_by") or "").strip()
    stamp = _timestamp(confirmed_at or payload.get("confirmed_at"))
    if status == "confirmed" and not actor:
        raise ValueError("confirmed decision 必须记录 confirmed_by")
    for field in ("title", "question", "as_of", "data_as_of", "horizon", "created_at"):
        if not str(payload.get(field) or "").strip():
            raise ValueError(f"decision payload 缺少 {field}")
    options = payload.get("options") or []
    forecasts = payload.get("forecasts") or []
    if not isinstance(options, list) or not isinstance(forecasts, list):
        raise TypeError("options/forecasts 必须是 list")
    brief_json = json.dumps(payload, ensure_ascii=False, default=str)
    with transaction() as conn:
        existing = conn.execute(
            "SELECT status FROM decisions WHERE decision_id=?", (decision_id,)
        ).fetchone()
        if existing:
            raise ValueError(f"decision 已存在于 ledger，不可改写：{decision_id}")
        conn.execute(
            """INSERT INTO decisions
               (decision_id, schema_version, title, question, as_of, data_as_of, horizon,
                status, recommendation, confirmed_by, confirmed_at, created_at, created_by,
                no_auto_trade, brief_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                decision_id,
                payload.get("schema_version"),
                str(payload.get("title") or ""),
                str(payload.get("question") or ""),
                str(payload.get("as_of") or ""),
                str(payload.get("data_as_of") or ""),
                str(payload.get("horizon") or ""),
                status,
                str(payload.get("recommendation_id") or ""),
                actor or None,
                stamp if status == "confirmed" else None,
                _timestamp(payload.get("created_at")),
                str(payload.get("created_by") or ""),
                1,
                brief_json,
            ),
        )
        for option in options:
            if not isinstance(option, dict):
                raise TypeError("每个 option 必须是 dict")
            option_id = str(option.get("option_id") or "").strip()
            if not option_id:
                raise ValueError("option_id is required")
            cost = option.get("cost") or {}
            if not isinstance(cost, dict):
                raise TypeError("option.cost 必须是 dict")
            total_bps = _opt_float(cost.get("total_bps"))
            if total_bps is None:
                total_bps = sum(
                    _opt_float(cost.get(name)) or 0.0
                    for name in ("fee_bps", "tax_bps", "slippage_bps", "impact_bps", "opportunity_bps")
                )
            expected = _opt_float(option.get("expected_return"))
            if expected is None:
                scenarios = option.get("scenarios") or []
                expected = sum(
                    (_opt_float(item.get("probability")) or 0.0)
                    * (_opt_float(item.get("expected_return")) or 0.0)
                    for item in scenarios
                    if isinstance(item, dict)
                )
            ips_fit = option.get("ips_fit") or {}
            conn.execute(
                """INSERT INTO decision_options
                   (decision_id, option_id, title, action, is_do_nothing, summary,
                    ips_status, cost_total_bps, cost_amount, expected_return, option_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    decision_id,
                    option_id,
                    str(option.get("title") or ""),
                    str(option.get("action") or ""),
                    1 if option.get("action") == "do_nothing" else 0,
                    str(option.get("summary") or ""),
                    str(ips_fit.get("status") or "") if isinstance(ips_fit, dict) else "",
                    total_bps,
                    _opt_float(cost.get("absolute_amount")),
                    expected,
                    json.dumps(option, ensure_ascii=False, default=str),
                ),
            )
        for forecast in forecasts:
            if not isinstance(forecast, dict):
                raise TypeError("每个 forecast 必须是 dict")
            forecast_id = str(forecast.get("forecast_id") or "").strip()
            if not forecast_id:
                raise ValueError("forecast_id is required")
            probability = _opt_float(forecast.get("probability"))
            if probability is None:
                raise ValueError(f"forecast {forecast_id} 缺少 probability")
            try:
                conn.execute(
                    """INSERT INTO decision_forecasts
                       (forecast_id, decision_id, statement, probability, due_date, status,
                        resolution, resolved_at, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        forecast_id,
                        decision_id,
                        str(forecast.get("statement") or ""),
                        probability,
                        str(forecast.get("due_date") or ""),
                        "open",
                        None,
                        None,
                        _timestamp(payload.get("created_at")),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"forecast 重复：{decision_id}/{forecast_id}"
                ) from exc
        _append_decision_event(
            conn,
            decision_id,
            status,
            actor,
            {"status": status, "options": len(options), "forecasts": len(forecasts)},
        )
    return decision_id


def get_decision(decision_id: str) -> dict | None:
    """读取一份决策及其方案、预测、复盘与审计事件。"""
    with _read() as conn:
        row = conn.execute(
            "SELECT * FROM decisions WHERE decision_id=?", (decision_id,)
        ).fetchone()
        if not row:
            return None
        out = dict(row)
        out["brief"] = json.loads(out.pop("brief_json") or "{}")
        out["options"] = [
            json.loads(item["option_json"] or "{}")
            for item in conn.execute(
                "SELECT option_json FROM decision_options WHERE decision_id=? ORDER BY rowid",
                (decision_id,),
            )
        ]
        out["forecasts"] = [
            dict(item)
            for item in conn.execute(
                "SELECT * FROM decision_forecasts WHERE decision_id=? ORDER BY due_date, forecast_id",
                (decision_id,),
            )
        ]
        out["outcomes"] = [
            dict(item)
            for item in conn.execute(
                "SELECT * FROM decision_outcomes WHERE decision_id=? ORDER BY as_of, created_at",
                (decision_id,),
            )
        ]
        out["events"] = [
            dict(item)
            for item in conn.execute(
                "SELECT * FROM decision_events WHERE decision_id=? ORDER BY event_id",
                (decision_id,),
            )
        ]
        return out


def list_decisions(limit: int = 50) -> list[dict]:
    with _read() as conn:
        rows = [
            dict(item)
            for item in conn.execute(
                """SELECT decision_id, title, question, status, as_of, data_as_of, horizon,
                          recommendation, confirmed_by, confirmed_at, created_at
                   FROM decisions ORDER BY as_of DESC, created_at DESC LIMIT ?""",
                (max(1, int(limit)),),
            ).fetchall()
        ]
        option_rows = [
            dict(item)
            for item in conn.execute(
                "SELECT decision_id, option_id, title, action, is_do_nothing, ips_status, "
                "cost_total_bps, cost_amount, expected_return FROM decision_options"
            ).fetchall()
        ]
    grouped: dict[str, list[dict]] = {}
    for option in option_rows:
        grouped.setdefault(str(option.pop("decision_id")), []).append(option)
    for row in rows:
        row["options"] = grouped.get(str(row["decision_id"]), [])
    return rows


def save_decision_outcome(payload: dict, *, today: date | None = None) -> str:
    """追加一次结果复盘；只有已确认决策可复盘，记录不可覆盖。

    ``today`` 仅用于测试注入，默认取系统日期；``as_of`` 必须是不晚于今天的
    ``YYYY-MM-DD`` 日期，避免未来结果提前进入 Memory。
    """
    if not isinstance(payload, dict):
        raise TypeError("outcome payload 必须是 dict")
    decision_id = str(payload.get("decision_id") or "").strip()
    if not decision_id:
        raise ValueError("decision_id is required")
    verdict = str(payload.get("verdict") or "")
    if verdict not in OUTCOME_VERDICTS:
        raise ValueError(f"unknown outcome verdict: {verdict!r}")
    as_of = str(payload.get("as_of") or "").strip()
    if not as_of:
        raise ValueError("outcome as_of is required")
    try:
        as_of_day = date.fromisoformat(as_of)
    except ValueError as exc:
        raise ValueError(f"outcome as_of 必须是 YYYY-MM-DD：{as_of!r}") from exc
    if as_of_day.isoformat() != as_of:
        raise ValueError(f"outcome as_of 必须是 YYYY-MM-DD：{as_of!r}")
    if as_of_day > (today or date.today()):
        raise ValueError("outcome as_of 不能晚于今天")
    realized = _opt_float(payload.get("realized_return"))
    benchmark = _opt_float(payload.get("benchmark_return"))
    if realized is None or benchmark is None:
        raise ValueError("outcome 需要 realized_return 与 benchmark_return")
    attribution = str(payload.get("attribution") or "").strip()
    lessons = str(payload.get("lessons") or "").strip()
    if not attribution or not lessons:
        raise ValueError("outcome 必须写归因与教训")
    created_at = _timestamp(payload.get("created_at"))
    computed_excess = realized - benchmark
    supplied_excess = _opt_float(payload.get("excess_return"))
    if supplied_excess is not None and abs(supplied_excess - computed_excess) > 1e-9:
        raise ValueError("excess_return 与 realized_return - benchmark_return 不一致")
    excess = computed_excess
    outcome_id = str(payload.get("outcome_id") or "").strip()
    if not outcome_id:
        raw = f"{decision_id}|{as_of}|{created_at}|{realized}|{benchmark}"
        outcome_id = "out_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    with transaction() as conn:
        decision = conn.execute(
            "SELECT status FROM decisions WHERE decision_id=?", (decision_id,)
        ).fetchone()
        if not decision:
            raise ValueError(f"decision 不存在：{decision_id}")
        if decision["status"] != "confirmed":
            raise ValueError("只有已确认决策可以写复盘")
        try:
            conn.execute(
                """INSERT INTO decision_outcomes
                   (outcome_id, decision_id, as_of, verdict, realized_return, benchmark_return,
                    excess_return, attribution, lessons, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    outcome_id,
                    decision_id,
                    as_of,
                    verdict,
                    realized,
                    benchmark,
                    excess,
                    attribution,
                    lessons,
                    created_at,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"outcome 已存在：{outcome_id}") from exc
        _append_decision_event(
            conn,
            decision_id,
            "outcome_recorded",
            str(payload.get("recorded_by") or ""),
            {"outcome_id": outcome_id, "verdict": verdict, "excess_return": excess},
        )
    return outcome_id


def list_decision_outcomes(
    decision_id: str | None = None,
    limit: int | None = 200,
) -> list[dict]:
    sql = "SELECT * FROM decision_outcomes"
    params: list[Any] = []
    if decision_id is not None:
        sql += " WHERE decision_id=?"
        params.append(decision_id)
    sql += " ORDER BY as_of DESC, created_at DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(max(1, int(limit)))
    with _read() as conn:
        return [dict(item) for item in conn.execute(sql, params).fetchall()]


def get_decision_forecast(
    forecast_id: str,
    decision_id: str | None = None,
) -> dict | None:
    sql = "SELECT * FROM decision_forecasts WHERE forecast_id=?"
    params: list[Any] = [forecast_id]
    if decision_id is not None:
        sql += " AND decision_id=?"
        params.append(decision_id)
    with _read() as conn:
        rows = conn.execute(sql, params).fetchall()
    if not rows:
        return None
    if len(rows) > 1:
        raise ValueError(f"forecast_id 在多个决策中重复，需指定 decision_id：{forecast_id}")
    return dict(rows[0])


def list_decision_forecasts(
    decision_id: str | None = None,
    status: str | None = None,
    limit: int | None = 200,
) -> list[dict]:
    if status is not None and status not in FORECAST_STATUSES:
        raise ValueError(f"unknown forecast status: {status!r}")
    sql = "SELECT * FROM decision_forecasts"
    clauses: list[str] = []
    params: list[Any] = []
    if decision_id is not None:
        clauses.append("decision_id=?")
        params.append(decision_id)
    if status is not None:
        clauses.append("status=?")
        params.append(status)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY due_date, forecast_id"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(max(1, int(limit)))
    with _read() as conn:
        return [dict(item) for item in conn.execute(sql, params).fetchall()]


def resolve_decision_forecast(
    forecast_id: str,
    *,
    decision_id: str,
    status: str,
    resolution: str,
    resolved_at: str | None = None,
) -> bool:
    """结算一条 open 预测；已结算的不能再次结算。"""
    if status not in ("hit", "miss", "void"):
        raise ValueError(f"unknown forecast resolution: {status!r}")
    text = str(resolution or "").strip()
    if not text:
        raise ValueError("预测结算必须写依据")
    stamp = _timestamp(resolved_at)
    with transaction() as conn:
        row = conn.execute(
            """SELECT status FROM decision_forecasts
               WHERE decision_id=? AND forecast_id=?""",
            (decision_id, forecast_id),
        ).fetchone()
        if not row:
            raise ValueError(f"forecast 不存在：{decision_id}/{forecast_id}")
        if row["status"] != "open":
            raise ValueError(f"forecast 已结算：{decision_id}/{forecast_id}")
        cur = conn.execute(
            """UPDATE decision_forecasts
               SET status=?, resolution=?, resolved_at=?
               WHERE decision_id=? AND forecast_id=? AND status='open'""",
            (status, text, stamp, decision_id, forecast_id),
        )
        if cur.rowcount == 0:
            raise ValueError(f"forecast 已结算：{decision_id}/{forecast_id}")
        _append_decision_event(
            conn,
            decision_id,
            "forecast_resolved",
            "",
            {"forecast_id": forecast_id, "status": status},
        )
    return True


def decision_stats() -> dict:
    with _read() as conn:
        by_status = {
            str(row["status"]): row["n"]
            for row in conn.execute(
                "SELECT status, COUNT(*) AS n FROM decisions GROUP BY status"
            )
        }
        return {
            "decisions": conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0],
            "by_status": by_status,
            "options": conn.execute("SELECT COUNT(*) FROM decision_options").fetchone()[0],
            "outcomes": conn.execute("SELECT COUNT(*) FROM decision_outcomes").fetchone()[0],
            "forecasts": conn.execute("SELECT COUNT(*) FROM decision_forecasts").fetchone()[0],
            "forecasts_open": conn.execute(
                "SELECT COUNT(*) FROM decision_forecasts WHERE status='open'"
            ).fetchone()[0],
            "events": conn.execute("SELECT COUNT(*) FROM decision_events").fetchone()[0],
        }



def main() -> None:
    parser = argparse.ArgumentParser(description="AStockAgent SQLite ledger")
    parser.add_argument("action", choices=["init", "sync", "stats", "list"])
    parser.add_argument("--path", default=None)
    args = parser.parse_args()
    if args.action == "init":
        with _read():
            pass
        print(f"initialized {_db_path()}")
    elif args.action == "sync":
        print(f"imported {sync_json_dir(args.path)} runs")
    elif args.action == "stats":
        print(json.dumps(stats(), ensure_ascii=False, indent=2))
    elif args.action == "list":
        for row in list_runs(20):
            print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
