"""从 SQLite 台账与界面实测值汇总产品事实，输出三份材料共用的数字源。

用法::

    .venv\\Scripts\\python.exe deliverables/collect_facts.py

输出 ``deliverables/product_facts_20261201.json``。界面类数字（跟踪页净值、横幅样本）
来自 2026-12-01 19:5x 的真实界面截图，与 SQLite 计数分开标注，避免混用。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "astock.db"
OUT = ROOT / "deliverables" / "product_facts_20261201.json"


def main() -> int:
    con = sqlite3.connect(DB)
    cur = con.cursor()

    def one(sql: str):
        return cur.execute(sql).fetchone()

    latest = one(
        "select run_id,data_as_of,tradable_from,generated_at,source,status "
        "from runs where kind='recommendation' order by generated_at desc limit 1"
    )
    top = cur.execute(
        "select rank,code,name,composite,technical,event from items where run_id=? order by rank",
        (latest[0],),
    ).fetchall()
    settled = dict(
        cur.execute(
            "select horizon, sum(case when ret is not null then 1 else 0 end) from tracking group by horizon"
        ).fetchall()
    )
    facts = {
        "schema": "astock-product-facts/v1",
        "captured_at": datetime.now().strftime("%Y-%m-%dT%H:%M"),
        "as_of": latest[1],
        "app_url": "http://127.0.0.1:7861",
        "ledger": {
            "runs": one("select count(*) from runs")[0],
            "live_runs": one("select count(*) from runs where source='live'")[0],
            "backfill_runs": one("select count(*) from runs where source='backfill_technical'")[0],
            "live_trade_dates": one(
                "select count(distinct data_as_of) from runs where source='live'"
            )[0],
            "items": one("select count(*) from items")[0],
            "evidence": one("select count(*) from evidence")[0],
            "tracking": one("select count(*) from tracking")[0],
            "settled": {
                "T+1": settled.get(1, 0),
                "T+5": settled.get(5, 0),
                "T+20": settled.get(20, 0),
            },
        },
        "latest_recommendation": {
            "run_id": latest[0],
            "data_as_of": latest[1],
            "tradable_from": latest[2],
            "generated_at": latest[3],
            "source": latest[4],
            "status": latest[5],
            "top5": [
                {
                    "rank": r[0],
                    "code": r[1],
                    "name": r[2],
                    "composite": r[3],
                    "technical": r[4],
                    "event": r[5],
                }
                for r in top
            ],
        },
        # 以下为 2026-12-01 界面实测值（见 deliverables/screenshots/*.png）
        "ui": {
            "t5_live_days": 10,
            "t5_independent_windows": "≈2",
            "t5_p_hidden": True,
            "tracking_batches": 51,
            "tracking_records": 255,
            "tracking_live_records": 80,
            "tracking_backfill_records": 175,
            "nav_batches": 49,
            "nav_trading_days": 61,
            "nav_start": "2026-08-31",
            "nav_end": "2026-12-01",
            "top5_cum_return": "+8.27%",
            "csi300_cum_return": "-10.52%",
            "excess_pp": "+18.79pp",
        },
        "research": {
            "live_trading_days": 15,
            "gate": 20,
            "t1_excess": "+0.11pp",
            "t1_p": 0.7897,
            "t5_excess": "+0.86pp",
            "t5_p": "hidden",
            "report": "docs/AStockAgent_live_sample_review.md",
        },
        "universe": {"stocks": 49, "tabs": 13},
    }
    OUT.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(facts, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
