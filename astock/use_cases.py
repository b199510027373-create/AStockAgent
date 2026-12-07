"""用例层：推荐/跟踪的统一入口与结果契约（ADR-002）。

交互层（Gradio 页面、调度器脚本）只调用本模块，拿到 :class:`RunResult` 后
直接消费 ``payload``；不再自己拼装表格、报告、证据链或统计量。

``status`` 语义：

- ``success``：用例完成，结果可用。
- ``stale``：能拿到结果，但数据未更新/前向收益尚未产生，需要等数据源刷新。
- ``failed``：没有可用结果（未生成、台账无记录、计算异常等）。

``stale`` / ``failed`` 必须在 ``diagnostics["message"]`` 里给出可读诊断，
UI 会把它直接展示给用户。
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from . import ledger
from .config import BASE_DIR
from .contracts import ContractError
from .data import last_completed_trade_date
from .recommend import (
    StaleDataError,
    generate_recommendation,
    normalize_table,
)
from .stats import benjamini_hochberg
from .track import (
    ALPHA_LEVEL,
    MIN_EFFECTIVE_N,
    AlphaBanner,
    alpha_banner_error_markdown,
    alpha_banner_markdown,
    alpha_banner_snapshot,
    compute_tracking,
    nav_figure,
    nav_status_text,
    portfolio_nav,
    significance_table,
    track_figure,
)

__all__ = [
    "HISTORY_COLUMNS",
    "LIVE_TRADING_DAY_GATE",
    "REPORT_RELPATH",
    "RUN_STATUSES",
    "ResearchReview",
    "RunResult",
    "auto_review",
    "report_markdown",
    "review",
    "review_snapshot",
    "run_alpha_banner",
    "run_recommendation",
    "run_recommendation_history",
    "run_selected_recommendation",
    "run_tracking",
    "sample_split",
    "write_report",
]

RUN_STATUSES = ("success", "stale", "failed")
RECOMMEND_COLUMNS = (
    "排名",
    "代码",
    "名称",
    "行业",
    "综合分",
    "技术分位",
    "技术分",
    "事件分",
    "收盘",
    "20日%",
    "RSI",
    "技术面",
    "理由",
)
HISTORY_COLUMNS = (
    "run_id",
    "data_as_of",
    "tradable_from",
    "generated_at",
    "source",
    "status",
    "items",
)


@dataclass
class RunResult:
    """用例层统一返回值。

    Attributes:
        run_id: 推荐批次 id；没有批次（失败/未生成）时为空字符串。
        status: ``success`` / ``stale`` / ``failed``。
        payload: 交互层可直接消费的结果（DataFrame/字符串/图等）。
        diagnostics: 诊断信息；stale/failed 必含可读 ``message``。
    """

    run_id: str
    status: str
    payload: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in RUN_STATUSES:
            raise ValueError(
                f"非法 RunResult.status={self.status!r}，只允许 {RUN_STATUSES}"
            )
        self.run_id = str(self.run_id or "")
        if not isinstance(self.payload, dict):
            raise TypeError("RunResult.payload 必须是 dict")
        if not isinstance(self.diagnostics, dict):
            raise TypeError("RunResult.diagnostics 必须是 dict")
        if self.status in ("stale", "failed"):
            message = str(self.diagnostics.get("message") or "").strip()
            if not message:
                raise ValueError(
                    f"status={self.status} 必须在 diagnostics['message'] 中给出可读诊断"
                )

    @property
    def ok(self) -> bool:
        return self.status == "success"

    @property
    def message(self) -> str:
        return str(self.diagnostics.get("message") or "")


# ---------------------------------------------------------------------------
# 推荐：生成与历史读取共用同一套渲染
# ---------------------------------------------------------------------------


def _empty_recommend_payload() -> dict[str, Any]:
    return {
        "table": pd.DataFrame(columns=list(RECOMMEND_COLUMNS)),
        "report": "",
        "generation_status": "",
        "evidence_md": "",
        "files": None,
        "csv_path": None,
        "json_path": None,
        "status_text": "",
        "status_line": "",
        "data_as_of": "",
        "tradable_from": "",
        "generated_at": "",
        "source": "",
        "run_id": "",
        "read_source": "ledger",
        "diagnostics": {},
        "params": {},
        "batch_md": "",
    }


def _history_report(payload: dict[str, Any]) -> str:
    return (
        "### SQLite 推荐记录\n"
        f"- run_id：`{payload.get('run_id') or ''}`\n"
        f"- data_as_of：`{payload.get('data_as_of') or ''}`\n"
        f"- tradable_from：`{payload.get('tradable_from') or ''}`\n"
        f"- generated_at：`{payload.get('generated_at') or ''}`\n"
        f"- source：`{payload.get('source') or ''}`\n"
    )


def _evidence_markdown_from_ledger(evidence: Any) -> str:
    """把台账证据（list，带 code）或生成证据（dict[code, list]）渲染成 Markdown。"""
    grouped: dict[str, list[dict]] = {}
    if isinstance(evidence, dict):
        for code, items in evidence.items():
            grouped[str(code)] = [ev for ev in (items or []) if isinstance(ev, dict)]
    elif isinstance(evidence, list):
        for ev in evidence:
            if not isinstance(ev, dict):
                continue
            grouped.setdefault(str(ev.get("code") or ""), []).append(ev)

    lines = ["### 证据链", ""]
    shown = 0
    for code, items in grouped.items():
        if shown >= 30:
            break
        if code:
            lines.append(f"**{code}**")
        for ev in items:
            if shown >= 30:
                break
            title = str(ev.get("title") or "")
            if ev.get("url"):
                title = f"[{title}]({ev['url']})"
            date = str(ev.get("pub_time") or "")[:10]
            lines.append(
                f"- {date} · {ev.get('kind', '')} · {title}（{ev.get('source', '')}）"
            )
            shown += 1
        lines.append("")
    if shown == 0:
        lines.append("暂无证据记录。")
    return "\n".join(lines)


def _diagnostics_markdown(diagnostics: Any) -> list[str]:
    """把台账里的批次 diagnostics 渲染成页面可读的明细，避免整段 JSON。"""
    if not isinstance(diagnostics, dict) or not diagnostics:
        return ["- 台账未记录 diagnostics（该批次可能由旧版本或 JSON 导入生成）。"]
    lines: list[str] = []
    for key in sorted(diagnostics):
        value = diagnostics[key]
        if key == "candidate_pool" and isinstance(value, (list, tuple)):
            lines.append(f"- `{key}`：{len(value)} 项")
        elif isinstance(value, (list, tuple)):
            if not value:
                lines.append(f"- `{key}`：0 项")
            else:
                head = ", ".join(str(x)[:80] for x in list(value)[:5])
                suffix = f" …（共 {len(value)} 项）" if len(value) > 5 else ""
                lines.append(f"- `{key}`：{head}{suffix}")
        elif isinstance(value, dict):
            lines.append(f"- `{key}`：{len(value)} 项")
        else:
            lines.append(f"- `{key}`：{str(value)[:200]}")
    if len(lines) > 40:
        lines = [*lines[:40], f"- …其余 {len(lines) - 40} 项已省略"]
    return lines


def _batch_markdown(
    payload: dict[str, Any],
    *,
    status: str,
    diagnostics: dict[str, Any],
) -> str:
    """批次身份、新鲜度与 diagnostics 的统一展示块（生成与历史读取共用）。"""
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        return ""
    lines = [
        "### 批次信息（SQLite 台账）",
        f"- run_id：`{run_id}`",
        f"- data_as_of：`{payload.get('data_as_of') or '—'}`",
        f"- tradable_from：`{payload.get('tradable_from') or '—'}`",
        f"- generated_at：`{payload.get('generated_at') or '—'}`",
        f"- source：`{payload.get('source') or '—'}`",
        f"- 读取来源：`{payload.get('read_source') or 'ledger'}`",
        f"- 状态：`{status}`",
    ]
    if diagnostics.get("expected_trade_date"):
        lines.append(f"- expected_trade_date：`{diagnostics['expected_trade_date']}`")
    lines.extend(["", "<details><summary>diagnostics（台账记录）</summary>", ""])
    lines.extend(_diagnostics_markdown(payload.get("diagnostics")))
    lines.extend(["", "</details>"])
    generation_status = str(payload.get("generation_status") or "").strip()
    if generation_status:
        lines.extend(
            [
                "",
                "<details><summary>生成摘要（台账记录）</summary>",
                "",
                generation_status,
                "",
                "</details>",
            ]
        )
    if payload.get("json_path"):
        lines.extend(
            [
                "",
                (
                    f"> JSON 归档：`{payload['json_path']}`"
                    "（仅归档下载，页面主读源为 SQLite 台账）"
                ),
            ]
        )
    return "\n".join(lines)


def _render_recommendation(
    payload: dict[str, Any],
    *,
    status: str,
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    """推荐用例的唯一渲染出口（生成、最新、指定 run_id 都走这里）。"""
    table = payload.get("table")
    if not isinstance(table, pd.DataFrame):
        table = pd.DataFrame(table or [])
    if table.empty and not len(table.columns):
        table = pd.DataFrame(columns=list(RECOMMEND_COLUMNS))
    # ADR-010 C1（兼容映射）：旧批次的「建议」/旧动作词在此统一映射为研究语义并列。
    table = normalize_table(table)

    report = str(payload.get("report") or "")
    if not report and payload.get("run_id"):
        # 只有真正读到了批次才补台账摘要；失败/未生成时留空，避免伪造“SQLite 记录”。
        report = _history_report(payload)
    evidence_md = str(payload.get("evidence_md") or "")
    if not evidence_md and payload.get("run_id"):
        evidence_md = _evidence_markdown_from_ledger(payload.get("evidence"))

    csv_path = payload.get("csv_path") or None
    json_path = payload.get("json_path") or None
    files = [str(x) for x in (csv_path, json_path) if x] or None

    base = str(payload.get("status_line") or "")
    message = str(diagnostics.get("message") or "").strip()
    if status == "failed":
        status_text = f"❌ {message}"
    elif status == "stale":
        status_text = f"⚠️ {message}"
        if base:
            status_text += f"\n\n{base}"
    else:
        status_text = base or f"已加载 {len(table)} 条推荐"
        # 对勾/警告由渲染器按 status 统一添加，status_line 只保留事实描述。
        if not status_text.lstrip().startswith(("✅", "⚠️", "❌")):
            status_text = f"✅ {status_text}"
        if diagnostics.get("calendar_error"):
            status_text += "\n\n⚠️ 交易日历不可用，未校验数据新鲜度。"

    # 分位口径披露（ADR-010 C1）：表格列名固定为「技术分位」，同屏给出池大小 N，
    # 避免跨 candidate_n 批次把不同基准的数值直接比较。
    basis_n = int(
        (diagnostics or {}).get("candidate_n")
        or (payload.get("params") or {}).get("candidate_n")
        or len(table)
        or 0
    )
    if basis_n and "技术分位" in table.columns:
        status_text += f"\n\n> 分位基准：候选池（N={basis_n}），数值为综合分在池内的 rank(pct)。"

    batch_md = _batch_markdown(payload, status=status, diagnostics=diagnostics)

    return {
        "table": table,
        "report": report,
        "generation_status": str(payload.get("generation_status") or ""),
        "evidence_md": evidence_md,
        "files": files,
        "csv_path": csv_path,
        "json_path": json_path,
        "status_text": status_text,
        "status_line": base,
        "data_as_of": str(payload.get("data_as_of") or ""),
        "tradable_from": str(payload.get("tradable_from") or ""),
        "generated_at": str(payload.get("generated_at") or ""),
        "source": str(payload.get("source") or ""),
        "run_id": str(payload.get("run_id") or ""),
        "read_source": str(payload.get("read_source") or "ledger"),
        "diagnostics": payload.get("diagnostics") or {},
        "params": payload.get("params") or {},
        "batch_md": batch_md,
    }


def _failed_recommendation(message: str, *, reason: str) -> RunResult:
    diagnostics = {"reason": reason, "message": message}
    payload = _render_recommendation(
        _empty_recommend_payload(), status="failed", diagnostics=diagnostics
    )
    return RunResult("", "failed", payload, diagnostics)


def _ledger_view(
    run: dict[str, Any],
    *,
    mode: str,
    now: datetime | None = None,
) -> RunResult:
    run_id = str(run.get("run_id") or "")
    data_as_of = str(run.get("data_as_of") or run.get("as_of") or "")
    tradable_from = str(run.get("tradable_from") or "")
    rows = [
        {
            "排名": item.get("rank"),
            "代码": item.get("code"),
            "名称": item.get("name"),
            "行业": item.get("industry"),
            "综合分": item.get("composite"),
            "技术分位": item.get("percentile"),
            "技术分": item.get("technical"),
            "事件分": item.get("event"),
            "收盘": item.get("close"),
            "20日%": item.get("ret20"),
            "RSI": item.get("rsi"),
            "技术面": item.get("action"),
            "理由": item.get("reason"),
        }
        for item in (run.get("items") or [])
    ]
    payload = {
        "table": pd.DataFrame(rows, columns=list(RECOMMEND_COLUMNS)),
        "report": str(run.get("report_md") or ""),
        "generation_status": str(run.get("status_line") or ""),
        "evidence": run.get("evidence") or [],
        "csv_path": run.get("csv_path"),
        "json_path": run.get("json_path"),
        "data_as_of": data_as_of,
        "tradable_from": tradable_from,
        "generated_at": str(run.get("generated_at") or ""),
        "source": str(run.get("source") or ""),
        "run_id": run_id,
        "read_source": "ledger",
        "diagnostics": (
            run.get("diagnostics") if isinstance(run.get("diagnostics"), dict) else {}
        ),
        "params": run.get("params") if isinstance(run.get("params"), dict) else {},
    }
    if mode == "generate":
        payload["status_line"] = (
            f"已生成并写入 SQLite 台账 {run_id}；从台账读取 data_as_of={data_as_of}，"
            f"tradable_from={tradable_from}；{len(rows)} 条推荐。"
        )
    else:
        payload["status_line"] = (
            f"已从 SQLite 读取 {run_id}；data_as_of={data_as_of}，"
            f"tradable_from={tradable_from}；{len(rows)} 条推荐。"
        )

    batch = payload["diagnostics"]
    diagnostics: dict[str, Any] = {
        "reason": {
            "generate": "generated",
            "latest": "ledger_latest",
        }.get(mode, "ledger_run"),
        "message": "",
        "data_as_of": data_as_of,
        "tradable_from": tradable_from,
        "run_id": run_id,
        "read_source": "ledger",
        "batch_diagnostics": batch,
    }
    if batch.get("candidate_n") not in (None, ""):
        with contextlib.suppress(TypeError, ValueError):
            diagnostics["candidate_n"] = int(batch["candidate_n"])

    now = now or datetime.now()
    stale = False
    expected = None
    if mode == "generate" and "stale_data" in batch:
        # 生成批次的新鲜度结论已在生成时计算并随台账持久化；此处直接采用，
        # 避免用读取时刻的日历重算导致同一批次出现两种口径。
        stale = bool(batch.get("stale_data"))
        persisted_expected = batch.get("expected_trade_date")
        if persisted_expected:
            try:
                diagnostics["expected_trade_date"] = pd.Timestamp(
                    persisted_expected
                ).strftime("%Y-%m-%d")
            except (TypeError, ValueError):
                diagnostics["expected_trade_date"] = str(persisted_expected)
        diagnostics["freshness_source"] = "generation"
        if not data_as_of:
            stale = True
            diagnostics["message"] = (
                "该推荐记录缺少 data_as_of，无法确认数据新鲜度；请重新生成后再使用。"
            )
        elif stale:
            expected_text = diagnostics.get("expected_trade_date") or "最近交易日"
            diagnostics["message"] = (
                f"数据未更新：data_as_of={data_as_of} < expected={expected_text}；"
                "本次结果仅供参考，建议等数据源更新后重新生成。"
            )
    else:
        try:
            expected = last_completed_trade_date(now)
        except Exception as exc:  # noqa: BLE001 - 日历不可用时不应阻断历史读取
            diagnostics["calendar_error"] = f"{type(exc).__name__}: {exc}"

        if expected is not None:
            diagnostics["expected_trade_date"] = pd.Timestamp(expected).strftime(
                "%Y-%m-%d"
            )
        diagnostics["freshness_source"] = "calendar"
        if not data_as_of:
            stale = True
            diagnostics["message"] = (
                "该推荐记录缺少 data_as_of，无法确认数据新鲜度；请重新生成后再使用。"
            )
        elif expected is None:
            # 日历不可用时无法确认新鲜度：保持 success，由渲染器附加“未校验”提示。
            diagnostics["freshness_checked"] = False
        else:
            try:
                as_of_ts = pd.Timestamp(data_as_of)
            except (TypeError, ValueError):  # 数据日期缺失/非法时按过期处理
                stale = True
                diagnostics["message"] = (
                    f"该推荐记录 data_as_of={data_as_of} 无法解析，无法确认数据新鲜度；"
                    "请重新生成后再使用。"
                )
            else:
                # 与生成侧 recommend.py 同口径：落后于最近交易日即 stale，不加收盘时间门限。
                stale = as_of_ts < pd.Timestamp(expected)
                if stale:
                    diagnostics["message"] = (
                        f"最近一次推荐 data_as_of={data_as_of} 早于最近交易日 "
                        f"{pd.Timestamp(expected):%Y-%m-%d}；历史结果仅供参考，请重新生成。"
                    )
    diagnostics["stale_data"] = stale
    status = "stale" if stale else "success"
    view = _render_recommendation(payload, status=status, diagnostics=diagnostics)
    return RunResult(run_id, status, view, diagnostics)


def run_recommendation(
    mode: str = "generate",
    *,
    run_id: str | None = None,
    universe_text: str = "",
    top_n: int = 5,
    candidate_n: int = 15,
    news_days: int = 7,
    use_llm: bool = True,
    progress=None,
    now: datetime | None = None,
) -> RunResult:
    """推荐用例统一入口。

    Args:
        mode: ``generate`` 生成新批次并立即从台账读回；``latest`` 读取台账
            最近一批；``run`` 按 ``run_id`` 读取指定批次。
        run_id: ``mode="run"`` 时必填。
        now: 仅历史读取用于判断数据是否落后；生成路径的流水线不使用此参数，
            批次新鲜度以生成时写入台账的 diagnostics 为准。
    """
    if mode not in ("generate", "latest", "run"):
        raise ValueError(f"未知 mode={mode!r}，只支持 generate/latest/run")
    if mode == "run" and not run_id:
        raise ValueError("mode='run' 时必须提供 run_id")

    if mode == "generate":
        try:
            rec = generate_recommendation(
                universe_text=universe_text,
                top_n=top_n,
                candidate_n=candidate_n,
                news_days=news_days,
                use_llm=use_llm,
                progress=progress,
            )
        except StaleDataError as exc:
            diagnostics = {
                "reason": "stale_data",
                "message": str(exc),
                "stale_data": True,
                "data_as_of": None,
                "expected_trade_date": None,
            }
            payload = _render_recommendation(
                _empty_recommend_payload(), status="stale", diagnostics=diagnostics
            )
            return RunResult("", "stale", payload, diagnostics)
        except ContractError as exc:
            return _failed_recommendation(f"契约校验失败：{exc}", reason="contract")
        except Exception as exc:  # noqa: BLE001 - 用例边界统一转 failed
            return _failed_recommendation(
                f"生成失败：{type(exc).__name__}: {exc}", reason="generate_error"
            )
        try:
            run = ledger.get_run(rec.run_id)
        except Exception as exc:  # noqa: BLE001 - 生成已落盘，但台账读取失败
            return _failed_recommendation(
                f"生成已归档 JSON（{rec.json_path}），但读取台账失败："
                f"{type(exc).__name__}: {exc}",
                reason="ledger_read_after_generate",
            )
        if not run:
            return _failed_recommendation(
                f"生成完成但 SQLite 台账中缺少 run_id={rec.run_id}；页面不从 JSON 读取，"
                "请执行 `python -m astock.ledger sync` 后重试"
                f"（JSON 归档：{rec.json_path}）。",
                reason="ledger_missing_after_generate",
            )
        return _ledger_view(run, mode="generate", now=now)

    try:
        run = ledger.latest_run() if mode == "latest" else ledger.get_run(str(run_id))
    except Exception as exc:  # noqa: BLE001 - 台账故障也走统一 failed 诊断
        return _failed_recommendation(
            f"读取台账失败：{type(exc).__name__}: {exc}", reason="ledger_error"
        )
    if not run:
        message = (
            "台账里还没有推荐记录。先运行一次生成，或执行 `python -m astock.ledger sync`。"
            if mode == "latest"
            else f"台账里找不到 run_id={run_id} 的推荐记录。"
        )
        return _failed_recommendation(message, reason="not_found")
    return _ledger_view(run, mode=mode, now=now)


def _history_payload(
    rows: list[dict[str, Any]], *, status_text: str
) -> dict[str, Any]:
    table = (
        pd.DataFrame(rows, columns=list(HISTORY_COLUMNS))
        if rows
        else pd.DataFrame(columns=list(HISTORY_COLUMNS))
    )
    run_ids = [str(row.get("run_id")) for row in rows if row.get("run_id")]
    return {"history": table, "run_ids": run_ids, "status_text": status_text}


def run_recommendation_history(limit: int = 50) -> RunResult:
    """历史批次列表（只读 ledger，不触发任何生成流水线）。"""
    try:
        rows = ledger.list_runs(limit=limit)
    except Exception as exc:  # noqa: BLE001 - 台账故障转统一 failed 诊断
        message = f"读取台账失败：{type(exc).__name__}: {exc}"
        diagnostics = {"reason": "ledger_list_error", "message": message}
        return RunResult(
            "",
            "failed",
            _history_payload([], status_text=f"❌ {message}"),
            diagnostics,
        )
    if not rows:
        message = (
            "台账里还没有推荐记录（空状态）。先点击「生成今日推荐」，"
            "或执行 `python -m astock.ledger sync` 导入历史 JSON；"
            "页面不会为了补列表而重跑流水线。"
        )
        diagnostics = {"reason": "ledger_list_empty", "message": message}
        return RunResult(
            "",
            "success",
            _history_payload([], status_text=f"ℹ️ {message}"),
            diagnostics,
        )
    list_diagnostics: dict[str, Any] = {
        "reason": "ledger_list",
        "message": "",
        "count": len(rows),
    }
    return RunResult(
        "",
        "success",
        _history_payload(
            rows,
            status_text=(
                f"✅ 已显示最近 {len(rows)} 个批次（上限 {limit}）；"
                "选择 run_id 后点「加载所选批次」查看详情与证据链。"
            ),
        ),
        list_diagnostics,
    )


def run_selected_recommendation(run_id: str | None) -> RunResult:
    """按用户下拉选择读取指定批次；空选择给出明确提示，不猜测最近一批。"""
    selected = str(run_id or "").strip()
    if not selected:
        return _failed_recommendation(
            "请先在下拉框选择一个 run_id，再点「加载所选批次」。",
            reason="missing_run_id",
        )
    return run_recommendation(mode="run", run_id=selected)


# ---------------------------------------------------------------------------
# 跟踪：把净值、显著性、图表编排收敛到用例层
# ---------------------------------------------------------------------------


def _empty_tracking_payload(status_text: str = "") -> dict[str, Any]:
    return {
        "detail": pd.DataFrame(),
        "summary": pd.DataFrame(),
        "nav": pd.DataFrame(),
        "dropped": pd.DataFrame(),
        "significance": pd.DataFrame(),
        "nav_figure": None,
        "excess_figure": None,
        "status_text": status_text,
    }


def _format_dates(detail: pd.DataFrame) -> pd.DataFrame:
    if detail.empty:
        return detail
    out = detail.copy()
    for col in ("推荐日", "入场日"):
        if col in out.columns:
            out[col] = pd.to_datetime(out[col]).dt.strftime("%Y-%m-%d")
    return out


def _usable_t1(detail: pd.DataFrame) -> int:
    if detail.empty or "超额T+1" not in detail.columns:
        return 0
    return int(pd.to_numeric(detail["超额T+1"], errors="coerce").notna().sum())


def run_tracking() -> RunResult:
    """跟踪用例统一入口：返回逐条记录、分组统计、净值图与显著性表。"""
    try:
        detail, summary, track_status = compute_tracking()
    except Exception as exc:  # noqa: BLE001 - 用例边界统一转 failed
        message = f"跟踪计算失败：{type(exc).__name__}: {exc}"
        failed_diagnostics = {
            "reason": "compute_error",
            "message": message,
            "error_type": type(exc).__name__,
        }
        payload = _empty_tracking_payload(f"❌ {message}")
        return RunResult("", "failed", payload, failed_diagnostics)

    if detail.empty:
        message = track_status or "暂无历史推荐。先运行一次「每日推荐」，或等收盘后的自动任务生成。"
        failed_diagnostics = {"reason": "no_tracking_data", "message": message}
        payload = _empty_tracking_payload(f"❌ {message}")
        return RunResult("", "failed", payload, failed_diagnostics)

    usable = _usable_t1(detail)
    t1_rows = 0
    if "T+1" in detail.columns:
        t1_rows = int(pd.to_numeric(detail["T+1"], errors="coerce").notna().sum())
    latest_as_of = ""
    if "推荐日" in detail.columns:
        try:
            latest_as_of = pd.Timestamp(detail["推荐日"].max()).strftime("%Y-%m-%d")
        except (TypeError, ValueError):  # 日期列非法时退回原始字符串
            latest_as_of = str(detail["推荐日"].max())

    nav_error = ""
    try:
        nav, dropped = portfolio_nav(detail)
        nav_status = nav_status_text(nav, dropped)
        nav_chart = nav_figure(nav)
    except Exception as exc:  # noqa: BLE001 - 净值失败不拖垮分组统计
        nav, dropped = pd.DataFrame(), pd.DataFrame()
        nav_error = f"净值计算失败：{type(exc).__name__}: {exc}（下方表格不受影响）"
        nav_status = nav_error
        try:
            nav_chart = nav_figure(pd.DataFrame())
        except Exception:  # noqa: BLE001 - 净值图是展示增强，失败只降级为无图
            nav_chart = None

    diagnostics: dict[str, Any] = {
        "reason": "tracked" if usable else "awaiting_forward_data",
        "message": "",
        "records": len(detail),
        "usable_t1": usable,
        "latest_as_of": latest_as_of,
    }
    if nav_error:
        diagnostics["nav_error"] = nav_error

    status = "success"
    message = ""
    if usable == 0:
        status = "stale"
        if t1_rows:
            message = (
                "已有 T+1 个股收益，但缺沪深300 基准数据，超额统计暂不可用；"
                "等基准数据补齐后再刷新。"
            )
            diagnostics["reason"] = "awaiting_benchmark"
            diagnostics["bench_missing"] = True
        else:
            message = (
                f"已有 {len(detail)} 条推荐记录，但还没有 T+1 收盘数据；"
                "等下一个交易日收盘后再刷新。"
            )
        diagnostics["message"] = message

    significant = pd.DataFrame()
    try:
        significant = significance_table(detail)
    except Exception as exc:  # noqa: BLE001 - 统计失败仍保留逐条记录
        diagnostics["significance_error"] = f"{type(exc).__name__}: {exc}"

    try:
        excess_chart = track_figure(summary)
    except Exception as exc:  # noqa: BLE001 - 净值图是展示增强，失败只降级为无图并记 diagnostics
        excess_chart = None
        diagnostics["figure_error"] = f"{type(exc).__name__}: {exc}"

    status_text = f"{nav_status}\n\n{track_status}"
    if status == "stale":
        status_text = f"⚠️ {message}\n\n{status_text}"
    payload = {
        "detail": _format_dates(detail),
        "summary": summary,
        "nav": nav,
        "dropped": dropped,
        "significance": significant,
        "nav_figure": nav_chart,
        "excess_figure": excess_chart,
        "status_text": status_text,
    }
    return RunResult("", status, payload, diagnostics)


# ---------------------------------------------------------------------------
# 「无显著 alpha」横幅：实时聚合 ledger，UI 只消费
# ---------------------------------------------------------------------------


def run_alpha_banner() -> RunResult:
    """推荐页顶部横幅：数字全部来自 ledger + stats，不允许 UI 侧硬编码。"""
    try:
        banner = alpha_banner_snapshot()
        banner_md = alpha_banner_markdown(banner)
    except Exception as exc:  # noqa: BLE001 - 用例边界统一转 failed
        message = f"{type(exc).__name__}: {exc}"
        failed_payload = {
            "banner_md": alpha_banner_error_markdown(message),
            "banner_state": "error",
            "banner": None,
        }
        return RunResult(
            "",
            "failed",
            failed_payload,
            {"reason": "banner_error", "message": f"横幅统计失败：{message}"},
        )

    payload: dict[str, Any] = {
        "banner_md": banner_md,
        "banner_state": banner.state,
        "banner": banner,
        "horizon": banner.horizon,
        "live_days": banner.live_days,
        "independent_windows": banner.independent_windows,
        "effective_n": banner.effective_n,
        "p_value": banner.p_value,
    }
    diagnostics: dict[str, Any] = {
        "reason": "banner",
        "state": banner.state,
        "live_days": banner.live_days,
        "trustworthy": banner.trustworthy,
    }
    return RunResult("", "success", payload, diagnostics)


# ---------------------------------------------------------------------------
# 实盘样本复核（plan-20261103-014）：实盘批次积累到 20+ 个交易日后重跑 Top2−其余 的显著性。
#
# 研究结论（``docs/AStockAgent_research_conclusions_v1.3.md``）给出的是
# 「alpha 仍未证明」，而该结论只在样本增长后才会过期。这里把「什么时候该复核、
# 复核什么、如何区分实盘与技术分回填」固化成可重复执行的用例：
#
# * 门槛：实盘 **交易日** 批次 ≥ LIVE_TRADING_DAY_GATE（同一天多次重跑只算一个
#   批次，避免重跑把样本量灌水）；
# * 统计：每个 horizon 复用 ``track.alpha_banner_snapshot``，即 Newey-West
#   （lag=horizon−1）+ Student-t，有效独立样本 < 10 时 p 置空（ADR-006）；
#   **不在这里手写任何 p 值**（STAT-01）；
# * 多重检验：三个 horizon 同时检验，p 可计算者一起做 BH（STAT-01）；
# * 样本口径：只有 ``source=live`` 的推荐批次进入显著性检验，技术分回填批次
#   单独计数并在报告里显式标注「不计入显著性」。
#
# 调度器在每个收盘批次成功后调用 ``auto_review``：门槛达到且台账已推进时写一份
# 报告，未达到时安静返回，不产生任何副作用。
# ---------------------------------------------------------------------------

#: 实盘交易日批次门槛：研究结论只在样本量翻倍后复核才有意义。
LIVE_TRADING_DAY_GATE = 20
#: 复核覆盖的 horizon（与横幅/跟踪页一致）。
REVIEW_HORIZONS: tuple[int, ...] = (1, 5, 20)
#: 生成的复核报告默认落点。
REPORT_RELPATH = Path("docs") / "AStockAgent_live_sample_review.md"

class SampleSplit:
    """实盘批次与技术分回填批次的分离计数。"""

    def __init__(
        self,
        *,
        live_runs: int = 0,
        live_days: int = 0,
        live_records: int = 0,
        backfill_runs: int = 0,
        backfill_days: int = 0,
        backfill_records: int = 0,
    ) -> None:
        self.live_runs = live_runs
        self.live_days = live_days
        self.live_records = live_records
        self.backfill_runs = backfill_runs
        self.backfill_days = backfill_days
        self.backfill_records = backfill_records

    def as_dict(self) -> dict[str, int]:
        return {
            "live_runs": self.live_runs,
            "live_days": self.live_days,
            "live_records": self.live_records,
            "backfill_runs": self.backfill_runs,
            "backfill_days": self.backfill_days,
            "backfill_records": self.backfill_records,
        }


def sample_split(batches: Iterable[dict]) -> SampleSplit:
    """按 ``source`` 拆分台账批次，同一天多次重跑只算一个交易日批次。

    ``batches`` 是 ``ledger.recommendation_batches`` 的返回值：``source`` 为
    ``live`` 或 ``backfill_technical``，``rows`` 为该批推荐记录。
    """
    live_days: set[str] = set()
    backfill_days: set[str] = set()
    counts = {
        "live_runs": 0,
        "live_records": 0,
        "backfill_runs": 0,
        "backfill_records": 0,
    }
    for batch in batches or []:
        source = str(batch.get("source") or "live")
        is_live = source == "live"
        day = str(batch.get("as_of") or "").strip()
        rows = batch.get("rows") or []
        if is_live:
            counts["live_runs"] += 1
            counts["live_records"] += len(rows)
            if day:
                live_days.add(day)
        else:
            counts["backfill_runs"] += 1
            counts["backfill_records"] += len(rows)
            if day:
                backfill_days.add(day)
    return SampleSplit(
        live_runs=counts["live_runs"],
        live_days=len(live_days),
        live_records=counts["live_records"],
        backfill_runs=counts["backfill_runs"],
        backfill_days=len(backfill_days),
        backfill_records=counts["backfill_records"],
    )


@dataclass(frozen=True)
class HorizonReview:
    """单个 horizon 的复核结果：统计量来自 track，BH 校正来自 stats。"""

    horizon: int
    banner: AlphaBanner
    p_adjusted: float | None

    @property
    def testable(self) -> bool:
        return self.banner.p_value is not None

    @property
    def significant(self) -> bool:
        return self.p_adjusted is not None and self.p_adjusted < ALPHA_LEVEL

    @property
    def verdict(self) -> str:
        if not self.testable:
            return "样本不足，隐藏 p"
        if self.significant:
            return "BH 后显著"
        return "不显著"


@dataclass(frozen=True)
class ResearchReview:
    """一次复核的完整结果。"""

    as_of: str
    gate: int
    split: SampleSplit
    horizons: tuple[HorizonReview, ...]
    latest_live_date: str | None = None

    @property
    def due(self) -> bool:
        return self.split.live_days >= self.gate

    @property
    def verdict(self) -> str:
        if not self.due:
            return "pending_gate"
        if any(h.significant for h in self.horizons):
            return "significant"
        return "no_alpha"

    @property
    def verdict_text(self) -> str:
        if self.verdict == "pending_gate":
            return (
                f"实盘交易日 {self.split.live_days}/{self.gate}，复核门槛未达"
                "（同一天多次重跑只算一次），本轮不更新研究结论。"
            )
        if self.verdict == "significant":
            return (
                f"实盘交易日 {self.split.live_days}/{self.gate}，"
                "BH 校正后仍有显著差异；需同时复核多重检验与样本独立性（见报告 §3）。"
            )
        return (
            f"实盘交易日 {self.split.live_days}/{self.gate}，"
            "样本达标后仍无显著 alpha，维持「alpha 仍未证明」。"
        )


def review(
    split: SampleSplit,
    banners: Sequence[AlphaBanner],
    *,
    gate: int = LIVE_TRADING_DAY_GATE,
    as_of: str | None = None,
) -> ResearchReview:
    """把台账样本构成与各 horizon 横幅聚合成一次复核结果。"""
    adjusted = benjamini_hochberg([banner.p_value for banner in banners])
    horizons = tuple(
        HorizonReview(horizon=banner.horizon, banner=banner, p_adjusted=adj)
        for banner, adj in zip(banners, adjusted)
    )
    latest = next(
        (b.latest_live_date for b in banners if b.latest_live_date),
        None,
    )
    return ResearchReview(
        as_of=as_of or date.today().isoformat(),
        gate=max(1, int(gate)),
        split=split,
        horizons=horizons,
        latest_live_date=latest,
    )


def review_snapshot(
    *,
    gate: int = LIVE_TRADING_DAY_GATE,
    horizons: Sequence[int] = REVIEW_HORIZONS,
    as_of: str | None = None,
) -> ResearchReview:
    """读取 ledger 并完成一次复核；DB 错误向上抛给调用方。"""
    batches = ledger.recommendation_batches(2000)
    banners = [alpha_banner_snapshot(horizon=int(h)) for h in horizons]
    return review(sample_split(batches), banners, gate=gate, as_of=as_of)


def _format_p(value: float | None) -> str:
    if value is None:
        return "—"
    if value < 0.0001:
        return "<0.0001"
    return f"{value:.4f}"


def _format_pp(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:+.2f}%"


def _format_eff(value: float) -> str:
    return f"{value:.1f}"


def report_markdown(review_result: ResearchReview) -> str:
    """生成可提交进 docs/ 的复核报告（Markdown）。"""
    split = review_result.split
    latest = review_result.latest_live_date or "—"
    marker = _review_marker(review_result)
    gate_line = (
        f"实盘 **{split.live_days}** 个交易日（门槛 {review_result.gate} 个实盘交易日），"
        + (
            "**已达到**，本轮已重跑显著性。"
            if review_result.due
            else "**未达到**，本轮只更新样本台账，不产生新结论。"
        )
    )
    lines = [
        f"# 实盘样本复核报告（门槛：{review_result.gate} 个实盘交易日）",
        "",
        marker,
        "",
        f"- 复核日期：{review_result.as_of}",
        f"- 最新实盘推荐日：{latest}",
        f"- 门槛：{gate_line}",
        "- 数据来源：`data/astock.db`（gitignored），数字由 `astock.use_cases` 实时聚合，不人工录入。",
        (
            "- 口径：Top2（rank ≤ 2）当日平均超额 − 其余当日平均超额，逐日差值做 Newey-West"
            "（lag = horizon − 1）+ Student-t；有效独立样本 < 10 时隐藏 p（ADR-006）。"
        ),
        "",
        "## 1. 样本构成（实盘 vs 技术分回填）",
        "",
        "| 来源 | 批次（run） | 交易日 | 推荐记录 | 是否进入显著性检验 |",
        "| --- | --- | --- | --- | --- |",
        f"| 实盘（source=live） | {split.live_runs} | {split.live_days} | {split.live_records} | 是 |",
        (
            f"| 技术分回填（source=backfill_technical） | {split.backfill_runs} | "
            f"{split.backfill_days} | {split.backfill_records} | 否（事件分固定，见 v1.3 §1） |"
        ),
        "",
        "> 同一天多次重跑只算一个交易日批次，避免重跑把样本量灌水。",
        "",
        "## 2. 各 horizon 的 Top2 − 其余 检验",
        "",
        (
            "| 口径 | 已结算交易日 | 待结算 live 交易日 | 独立窗口 | 有效独立样本 | Top2 | 其余 | "
            "差值 | NW p | BH 后 p | 判读 |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in review_result.horizons:
        banner = item.banner
        diff = None
        if banner.top2_mean is not None and banner.rest_mean is not None:
            diff = banner.top2_mean - banner.rest_mean
        lines.append(
            f"| T+{banner.horizon} | {banner.live_days} | {banner.pending_days} | "
            f"{banner.independent_windows} | "
            f"{_format_eff(banner.effective_n)} | {_format_pp(banner.top2_mean)} | "
            f"{_format_pp(banner.rest_mean)} | {_format_pp(diff)} | {_format_p(banner.p_value)} | "
            f"{_format_p(item.p_adjusted)} | {item.verdict} |"
        )
    lines += [
        "",
        (
            "p 缺失即「有效独立样本 < 10」，按 ADR-006 不展示、也不参与 BH；"
            "未结算的推荐日计入「待结算 live 交易日」，不进入统计。"
        ),
        "",
    ]
    if not review_result.due:
        lines += [
            (
                f"> **门槛未达（{split.live_days}/{review_result.gate} 个实盘交易日）**："
                "上表的 p、BH 后 p 与判读都是**门槛前描述性诊断**，不构成结论更新；"
                "正式结论在实盘交易日达到门槛后由 `auto_review` 重跑生成。"
            ),
            "",
        ]
    lines += [
        "## 3. 多重检验与样本独立性",
        "",
        (
            "- 同一批数据同时检验 T+1/T+5/T+20 三个 horizon，属于多重比较；"
            "报告对 p 可计算的 horizon 一起做 BH（m = 参与个数），"
            f"显著性以 **BH 后 p < {ALPHA_LEVEL}** 为准。"
        ),
        (
            "- 重叠窗口：T+5 相邻交易日共享 4 天收益，T+20 共享 19 天；"
            "有效独立样本 = 已结算交易日 / horizon（ADR-006），未做额外膨胀校正。"
        ),
        (
            "- 样本独立性：同一天多次重跑已去重；同一交易日内的股票间相关性未单独建模，"
            "因此结论只对该推荐池内的历史样本成立。"
        ),
        (
            "- 实盘与技术分回填批次不合并统计：回填批次的事件分固定，会人为压低差异，"
            "混入后既不满足独立性也不满足同口径。"
        ),
        "",
        "## 4. 结论状态",
        "",
        f"- **{review_result.verdict_text}**",
        "",
    ]
    significant = [f"T+{h.banner.horizon}" for h in review_result.horizons if h.significant]
    if review_result.due and significant:
        lines += [
            "本轮出现显著结果：",
            "",
            (
                f"- 显著 horizon：{', '.join(significant)}（BH 后 p < "
                f"{ALPHA_LEVEL}）；请同时确认有效独立样本是否 ≥ {MIN_EFFECTIVE_N}、"
                "是否由单一交易日驱动，并检查更换 horizon 组合后结论是否稳定。"
            ),
            "",
        ]
    elif not review_result.due:
        lines += [
            (
                "本轮是门槛前描述性快照：§2 的数字只用于描述样本走向，不作为结论发布；"
                "结论保持不变，待实盘交易日达到门槛后由 `auto_review` 重跑。"
            ),
            "",
        ]
    lines += [
        "## 5. 如何重跑",
        "",
        "```bash",
        "python -m astock.jobs --research-review            # 达到门槛时写报告",
        "python -m astock.jobs --research-review --force    # 强制写一份当前描述性快照",
        "```",
        "",
        (
            "调度器在每个收盘批次成功后自动调用 `use_cases.auto_review()`；"
            "门槛未达时静默返回，台账推进后自动重跑，无需人工触发。"
        ),
        "",
    ]
    return "\n".join(lines)


def default_report_path() -> Path:
    return Path(BASE_DIR) / REPORT_RELPATH


def _already_recorded(path: Path, review_result: ResearchReview) -> bool:
    """现有报告与本次结果的正文逐字一致，才算「已经记录过」。

    只比 marker 的 gate/live_days/latest 会漏掉结算推进：``refresh_tracking``
    会让「已结算交易日 / 有效独立样本 / p」变化，而这三个字段都不变，报告就会
    静默停在旧数字上（该报告是研究结论的引用证据，过期比不生成更危险）。
    """
    try:
        return path.read_text(encoding="utf-8") == report_markdown(review_result)
    except OSError:
        return False


def write_report(review_result: ResearchReview, path: Path | None = None) -> Path:
    """把复核报告写到 ``docs/``（或调用方指定路径）。"""
    target = Path(path) if path else default_report_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report_markdown(review_result), encoding="utf-8")
    return target


CONCLUSIONS_RELPATH = "docs/AStockAgent_research_conclusions_v1.3.md"


def default_conclusions_path() -> Path:
    return Path(BASE_DIR) / CONCLUSIONS_RELPATH


def _review_marker(review_result: ResearchReview) -> str:
    split = review_result.split
    latest = review_result.latest_live_date or "—"
    return (
        f"<!-- research-review as_of={review_result.as_of} "
        f"gate={review_result.gate} live_days={split.live_days} "
        f"latest={latest if latest != '—' else ''} -->"
    )


def conclusions_section(review_result: ResearchReview) -> str:
    """生成结论页 §1.1（实盘样本复核）整节 Markdown。

    与 ``report_markdown`` 共用同一个 ``ResearchReview``：marker、样本表、
    逐 horizon 数字都从这里取，避免报告与结论页各写一份而漂移
    （评审 iss-mxdd7nyl-723687：达标后 auto_review 每天重写报告，
    静态 §1.1 必然落后）。
    """
    split = review_result.split
    due = review_result.due
    horizons = review_result.horizons
    cols = " | ".join(f"T+{item.banner.horizon}" for item in horizons)

    def _cell(fn) -> str:
        return " | ".join(fn(item) for item in horizons)

    def _diff(item: HorizonReview) -> str:
        banner = item.banner
        if banner.top2_mean is None or banner.rest_mean is None:
            return "—"
        return _format_pp(banner.top2_mean - banner.rest_mean)

    def _p_cell(item: HorizonReview) -> str:
        if item.banner.p_value is None:
            return "—"
        return f"{_format_p(item.banner.p_value)}（{_format_p(item.p_adjusted)}）"

    title = (
        "## 1.1 实盘样本复核"
        f"（{review_result.as_of}，{'门槛已达标的实盘快照' if due else '门槛前描述性快照'}）"
    )
    lines = [
        title,
        "",
        "> 本节与 `docs/AStockAgent_live_sample_review.md` 由同一份 `ResearchReview` 生成：",
        "> 调度器在每个收盘批次成功后调用 `use_cases.auto_review()` 重跑并同步覆盖本节，",
        "> `python -m astock.jobs --research-review --force` 可手动触发当前快照。",
        "> 数字实时聚合自 `data/astock.db`，不人工录入；本节表格与报告由",
        "> `tests/test_research_semantics.py::LiveSampleReviewSyncTests` 校验逐项一致（防止结论过期）。",
        "",
        _review_marker(review_result),
        "",
        "台账现状（实盘与技术分回填分开计数，二者**不合并**做显著性）：",
        "",
        "| 来源 | 批次（run） | 交易日 | 推荐记录 | 进入显著性检验 |",
        "|---|---:|---:|---:|---|",
        (
            f"| 实盘（`source=live`） | {split.live_runs} | {split.live_days} | "
            f"{split.live_records} | 是 |"
        ),
        (
            f"| 技术分回填（`source=backfill_technical`） | {split.backfill_runs} | "
            f"{split.backfill_days} | {split.backfill_records} | 否（事件分固定 50） |"
        ),
        "",
        (
            f"- 实盘交易日 **{split.live_days}/{review_result.gate}**："
            + (
                "复核门槛已达标，本轮已重跑显著性并更新结论。"
                if due
                else "复核门槛未达，本节只是描述性快照，不构成结论更新。"
            )
        ),
        (
            f"- 同一天多次重跑只算一个交易日批次（{split.live_runs} 个 run → "
            f"{split.live_days} 个交易日），避免重跑把样本量灌水。"
        ),
        "",
        f"| 分组（实盘、日期层面） | {cols} |",
        f"|---|{'---:|' * len(horizons)}",
        f"| 已结算交易日 | {_cell(lambda i: str(i.banner.live_days))} |",
        f"| 待结算 live 交易日 | {_cell(lambda i: str(i.banner.pending_days))} |",
        f"| 有效独立样本 | {_cell(lambda i: _format_eff(i.banner.effective_n))} |",
        f"| Top2 平均超额 | {_cell(lambda i: _format_pp(i.banner.top2_mean))} |",
        f"| 其余平均超额 | {_cell(lambda i: _format_pp(i.banner.rest_mean))} |",
        f"| Top2 − 其余 | {_cell(_diff)} |",
        f"| NW p（BH 后 p） | {_cell(_p_cell)} |",
        f"| 判读 | {_cell(lambda i: i.verdict)} |",
        "",
        (
            "样本达标后的描述性快照（正式结论见 `AStockAgent_live_sample_review.md` §4 与完整报告）："
            if due
            else "门槛前的描述性快照（不构成结论更新；完整报告见 `AStockAgent_live_sample_review.md`）："
        ),
        "",
    ]
    for item in horizons:
        banner = item.banner
        lines.append(
            f"- T+{banner.horizon}：差值 {_diff(item)}，NW p {_format_p(banner.p_value)}，"
            f"BH 后 p {_format_p(item.p_adjusted)}；判读：{item.verdict}。"
        )
    lines += [
        (
            "- 多重检验：同一批数据同时检验 T+1/T+5/T+20，p 可计算者一起做 BH；"
            "显著性以 BH 后 p<0.05 为准。"
        ),
        (
            "- 样本独立性：重叠窗口按 horizon 折算有效独立样本（T+5 相邻日共享 4 天、T+20 共享 19 天），"
            "同交易日重跑已去重；单日内股票间相关性未建模，结论仅对该推荐池历史样本成立。"
        ),
        "- 实盘与技术分回填批次不合并统计：回填批次事件分固定，混入会人为压低差异且不满足同口径。",
        f"- 结论：{review_result.verdict_text}",
    ]
    return "\n".join(lines)


def _replace_conclusions_section(text: str, section: str) -> str:
    """把结论页里 ``## 1.1`` 到 ``## 2.`` 之间的内容替换成生成稿。"""
    start = text.index("## 1.1")
    end = text.index("## 2.", start)
    return text[:start] + section.rstrip() + "\n\n" + text[end:]


def _conclusions_recorded(path: Path, review_result: ResearchReview) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    try:
        expected = _replace_conclusions_section(text, conclusions_section(review_result))
    except ValueError:  # 缺 §1.1 或 §2. 锚点：视为未记录，交给写入方覆盖
        return False
    return text == expected


def write_conclusions(review_result: ResearchReview, path: Path | None = None) -> Path:
    """用同一份复核结果覆写结论页 §1.1（报告与结论页同步的唯一入口）。"""
    target = Path(path) if path else default_conclusions_path()
    text = target.read_text(encoding="utf-8")
    target.write_text(
        _replace_conclusions_section(text, conclusions_section(review_result)),
        encoding="utf-8",
    )
    return target


def auto_review(
    *,
    path: Path | None = None,
    conclusions_path: Path | None = None,
    gate: int = LIVE_TRADING_DAY_GATE,
) -> str | None:
    """调度器钩子：门槛达到且台账已推进时重跑，并同步报告与结论页 §1.1。

    返回写入说明；门槛未达或两份产物都已是最新时返回 ``None``。任何异常由调用方
    （调度器）记录，不得影响推荐任务状态。
    """
    review_result = review_snapshot(gate=gate)
    if not review_result.due:
        return None
    target = Path(path) if path else default_report_path()
    conclusions_target = (
        Path(conclusions_path) if conclusions_path else default_conclusions_path()
    )
    if _already_recorded(target, review_result) and _conclusions_recorded(
        conclusions_target, review_result
    ):
        return None
    written = write_report(review_result, target)
    write_conclusions(review_result, conclusions_target)
    return f"实盘复核已重跑（{review_result.verdict}）：{written}"

