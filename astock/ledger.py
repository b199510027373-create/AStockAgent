from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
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
CREATE TABLE IF NOT EXISTS run_tombstones (
    run_id TEXT PRIMARY KEY,
    reason TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_asof ON runs(data_as_of);
CREATE INDEX IF NOT EXISTS idx_items_code ON items(code);
CREATE INDEX IF NOT EXISTS idx_evidence_code ON evidence(code);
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


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _connect_readonly() -> sqlite3.Connection:
    """只读连接：不建表、不迁移，供巡检/审计工具使用。

    ``mode=ro`` 与 ``query_only`` 双保险：即便调用方误写 SQL 也会被 SQLite 拒绝，
    保证 audit 对备份库/旧库不产生任何结构或数据副作用。
    """
    path = _db_path()
    if not path.exists():
        raise FileNotFoundError(f"ledger 不存在：{path}")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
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
def _read(*, readonly: bool = False):
    conn = _connect_readonly() if readonly else _connect()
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
    readonly: bool = False,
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
    with _read(readonly=readonly) as conn:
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


def _tombstoned_ids() -> set[str]:
    with _read() as conn:
        return {
            str(row["run_id"])
            for row in conn.execute("SELECT run_id FROM run_tombstones")
        }


_ORPHAN_SQL = """
    SELECT run_id, SUM(items) AS items, SUM(evidence) AS evidence,
           SUM(tracking) AS tracking
      FROM (
            SELECT run_id, 1 AS items, 0 AS evidence, 0 AS tracking FROM items
            UNION ALL
            SELECT run_id, 0 AS items, 1 AS evidence, 0 AS tracking FROM evidence
            UNION ALL
            SELECT run_id, 0 AS items, 0 AS evidence, 1 AS tracking FROM tracking
      )
     GROUP BY run_id
    HAVING run_id NOT IN (SELECT run_id FROM runs)
     ORDER BY run_id
"""


def _orphan_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(_ORPHAN_SQL).fetchall()


def find_orphans(*, readonly: bool = False) -> list[dict[str, Any]]:
    """列出仍有 items/evidence/tracking 行、但 runs 表已无对应行的 run_id。

    正常写入是同一事务（``save_run``），不会产生孤儿行；它们只会来自手工/脚本
    回滚 runs 时漏删子表（2026-12-05 回滚 12-04 重复 run 即此情况）。
    ``readonly=True`` 供 audit 使用，不建表/迁移，对备份库无副作用。
    """
    with _read(readonly=readonly) as conn:
        rows = _orphan_rows(conn)
    return [dict(row) for row in rows]


def prune_orphans(
    *,
    dry_run: bool = True,
    reason: str = "orphan rows pruned",
) -> dict[str, Any]:
    """清理孤儿行；默认 dry-run。真正删除时为 run_id 写 tombstone。

    tombstone 让 ``sync_json_dir`` 不再从历史 JSON 把已回滚的批次重新导入——
    2026-12-05 的 ``recommend_20261205_202422_3ce2c8cb.json`` 仍在磁盘上，没有
    tombstone 时一次 ``python -m astock.ledger sync`` 就会复活同名重复 run。

    竞态防护：孤儿判定与删除在同一写事务内完成，且 DELETE 再带
    ``NOT EXISTS (runs.run_id = 子表.run_id)`` 保护。即使另一连接在判定后、
    删除前用同一 run_id 调 ``save_run`` 写回明细，也不会被误删。
    """
    if dry_run:
        rows = find_orphans(readonly=True)
        return {
            "dry_run": True,
            "run_ids": [str(row["run_id"]) for row in rows],
            "orphans": rows,
            "deleted": {"items": 0, "evidence": 0, "tracking": 0},
            "pruned": False,
        }
    report: dict[str, Any] = {
        "dry_run": False,
        "run_ids": [],
        "orphans": [],
        "deleted": {"items": 0, "evidence": 0, "tracking": 0},
    }
    created_at = datetime.now().isoformat(timespec="seconds")
    with transaction() as conn:
        rows = [dict(row) for row in _orphan_rows(conn)]
        run_ids = [str(row["run_id"]) for row in rows]
        report["run_ids"] = run_ids
        report["orphans"] = rows
        if not run_ids:
            report["pruned"] = False
            return report
        placeholders = ",".join("?" for _ in run_ids)
        for table in ("items", "evidence", "tracking"):
            cursor = conn.execute(
                f"""DELETE FROM {table}
                     WHERE run_id IN ({placeholders})
                       AND NOT EXISTS (
                           SELECT 1 FROM runs r WHERE r.run_id = {table}.run_id
                       )""",
                run_ids,
            )
            report["deleted"][table] = cursor.rowcount
        for run_id in run_ids:
            conn.execute(
                """INSERT OR REPLACE INTO run_tombstones (run_id, reason, created_at)
                   SELECT ?,?,?
                    WHERE NOT EXISTS (SELECT 1 FROM runs WHERE run_id=?)""",
                (run_id, reason, created_at, run_id),
            )
    report["pruned"] = True
    return report


def sync_json_dir(path: Path | str | None = None) -> int:
    """One-shot import of existing recommendation JSON files.

    只接收通过 ``RecommendationRun`` 契约校验的 ``schema_version == 2`` 批次
    （DATA-01）。旧文件没有该字段时不再补 ``legacy_*`` run_id 入账——那样会写入
    schema_version/tradable_from 为 NULL 的行，ledger 无法自证数据口径；残缺的 v2
    文件（缺 tradable_from/diagnostics、table/evidence 形状不对）同理拒在库外，
    逐条告警后跳过，不影响其余文件迁移。tombstone 中的 run_id 视为已明确回滚，
    即使 JSON 仍可解析也不重新入库。
    """
    folder = Path(path or REC_DIR)
    if not folder.exists():
        return 0
    tombstoned = _tombstoned_ids()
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
            if str(payload["run_id"]) in tombstoned:
                logger.warning(
                    "skip tombstoned recommendation JSON %s: %s",
                    payload["run_id"],
                    file,
                )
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
