"""生成产品文档 v2.0 的事实源：近 20 个实盘交易日窗口 + 示例家族 demo 数字。

只读 SQLite 台账与 advisor demo 上下文，不写业务库；输出
deliverables/product_facts_20261210_20d.json，供 Markdown/PDF 与一致性检查共用。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import numpy as np

from astock.advisor.ips import demo_advisor_context
from astock.stats import newey_west

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "astock.db"
OUT = Path(__file__).resolve().parent / "product_facts_20261210_20d.json"
WINDOW_DAYS = 20


def main() -> int:
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    dates = [
        r[0]
        for r in cur.execute(
            "select distinct data_as_of from runs where source='live' and data_as_of is not null "
            "order by data_as_of desc limit ?",
            (WINDOW_DAYS,),
        )
    ]
    dates.sort()
    start, end = dates[0], dates[-1]

    runs = cur.execute(
        "select run_id, data_as_of, tradable_from, generated_at, status from runs "
        "where source='live' and data_as_of between ? and ? order by data_as_of",
        (start, end),
    ).fetchall()
    run_ids = [r["run_id"] for r in runs]

    ph = ",".join("?" * len(run_ids))
    items = cur.execute(
        f"select run_id, rank, code, name, industry, composite, technical, event, close, ret20, rsi "
        f"from items where run_id in ({ph}) order by run_id, rank",
        run_ids,
    ).fetchall()
    evidence_n = cur.execute(
        f"select count(*) from evidence where run_id in ({ph})", run_ids
    ).fetchone()[0]
    tracking_n = cur.execute(
        f"select count(*) from tracking where run_id in ({ph})", run_ids
    ).fetchone()[0]

    t1_rows = cur.execute(
        "select t.run_id, t.code, t.ret, t.excess, i.rank from tracking t "
        "join items i on i.run_id=t.run_id and i.code=t.code "
        f"where t.horizon=1 and t.run_id in ({ph})",
        run_ids,
    ).fetchall()

    per_date: list[dict] = []
    top: list[float] = []
    rest: list[float] = []
    diffs: list[float] = []
    for run in runs:
        rows = [r for r in t1_rows if r["run_id"] == run["run_id"]]
        if not rows:
            continue
        t2 = [float(r["excess"]) for r in rows if int(r["rank"]) <= 2 and r["excess"] is not None]
        rs = [
            float(r["excess"])
            for r in rows
            if 3 <= int(r["rank"]) <= 5 and r["excess"] is not None
        ]
        if not t2 or not rs:
            continue
        top.append(float(np.mean(t2)))
        rest.append(float(np.mean(rs)))
        diffs.append(float(np.mean(t2) - np.mean(rs)))
        per_date.append(
            {
                "data_as_of": run["data_as_of"],
                "tradable_from": run["tradable_from"],
                "run_id": run["run_id"],
                "n": len(rows),
                "top2_excess_pct": round(float(np.mean(t2)) * 100, 2),
                "rest_excess_pct": round(float(np.mean(rs)) * 100, 2),
                "diff_pp": round((float(np.mean(t2)) - float(np.mean(rs))) * 100, 2),
            }
        )

    nw = newey_west(np.asarray(diffs, dtype=float), horizon=1)
    top_arr = np.asarray(top, dtype=float)
    hit = float(np.mean(top_arr > 0)) if len(top_arr) else float("nan")

    latest = cur.execute(
        "select * from runs where source='live' order by data_as_of desc, generated_at desc limit 1"
    ).fetchone()
    latest_items = cur.execute(
        "select rank, code, name, industry, composite, technical, event, close, ret20, rsi "
        "from items where run_id=? order by rank limit 5",
        (latest["run_id"],),
    ).fetchall()
    latest_ev = cur.execute(
        "select count(*) from evidence where run_id=?", (latest["run_id"],)
    ).fetchone()[0]
    latest_diag = json.loads(latest["diagnostics_json"] or "{}")
    latest_params = json.loads(latest["params_json"] or "{}")

    ctx = demo_advisor_context()
    port = ctx.portfolio
    demo = {
        "family": port.book_name,
        "as_of": port.as_of.isoformat(),
        "total_value": port.total_value,
        "invested_value": port.invested_value,
        "cash_value": port.cash_value,
        "invested_ratio": round(port.invested_value / port.total_value * 100, 2),
        "target_return": ctx.ips.target_return,
        "risk_capacity": ctx.ips.risk_capacity,
        "risk_willingness": ctx.ips.risk_willingness,
        "max_drawdown": ctx.ips.max_drawdown,
        "saa_targets": dict(ctx.policy.saa.targets.items()),
        "rebalance_trigger": ctx.rebalance.trigger_detail,
        "ips_check": {"passed": ctx.ips_check.passed, "liquidity_coverage": ctx.ips_check.liquidity_coverage},
        "goals": [
            {
                "name": g.name,
                "target": g.target_amount,
                "funded": g.funded_value,
                "progress": round(g.progress * 100, 2),
                "remaining": g.remaining,
                "target_date": g.target_date.isoformat(),
            }
            for g in port.goals
        ],
        "source": "astock.advisor.ips.demo_advisor_context()",
    }

    facts = {
        "schema": "product-doc-facts/2",
        "as_of": end,
        "window": {"start": start, "end": end, "days": len(dates)},
        "ledger": {
            "runs_total": cur.execute("select count(*) from runs").fetchone()[0],
            "runs_live_total": cur.execute("select count(*) from runs where source='live'").fetchone()[0],
            "items_total": cur.execute("select count(*) from items").fetchone()[0],
            "evidence_total": cur.execute("select count(*) from evidence").fetchone()[0],
            "tracking_total": cur.execute("select count(*) from tracking").fetchone()[0],
        },
        "window_ledger": {
            "runs_live": len(runs),
            "dates": dates,
            "items": len(items),
            "evidence": evidence_n,
            "tracking": tracking_n,
        },
        "t1": {
            "settled_dates": len(diffs),
            "top2_mean_excess_pct": round(float(np.mean(top)) * 100, 2) if top else None,
            "rest_mean_excess_pct": round(float(np.mean(rest)) * 100, 2) if rest else None,
            "diff_pp": round(float(np.mean(diffs)) * 100, 2) if diffs else None,
            "nw_p": round(float(nw.p), 4) if nw.p is not None and np.isfinite(nw.p) else None,
            "top5_hit_rate": round(hit * 100, 1) if np.isfinite(hit) else None,
            "per_date": per_date,
        },
        "latest": {
            "run_id": latest["run_id"],
            "data_as_of": latest["data_as_of"],
            "tradable_from": latest["tradable_from"],
            "generated_at": latest["generated_at"],
            "candidate_n": latest_diag.get("candidate_n"),
            "weights": latest_params.get("composite_weights"),
            "top5": [dict(r) for r in latest_items],
            "evidence": latest_ev,
        },
        "demo": demo,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    OUT.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: facts[k] for k in ("window", "window_ledger", "t1")}, ensure_ascii=False, indent=2))
    print("demo:", demo)
    print("latest:", facts["latest"]["run_id"], facts["latest"]["data_as_of"],
          [(r["code"], r["name"], r["composite"]) for r in facts["latest"]["top5"]])
    print("->", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
