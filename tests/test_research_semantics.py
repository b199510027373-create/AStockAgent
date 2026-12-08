"""ADR-010 C1/C2 回归：研究语义动作词、候选池分位与旧批次兼容映射。"""

import ast
import io
import json
import math
import os
import tempfile
import time
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from astock import (
    contracts,
    events,
    jobs,
    ledger,
    recommend,
    scheduler,
    scoring,
    use_cases,
)
from astock.track import AlphaBanner

ROOT = Path(recommend.__file__).resolve().parents[1]


class _FixedDatetime(datetime):
    """让 generate_recommendation 的 15:00 分支可被确定性测试。"""

    current: datetime = datetime(2026, 11, 30, 16, 0)

    @classmethod
    def now(cls, tz=None):
        return cls.current


class ActionVocabularyTests(unittest.TestCase):
    def test_legacy_words_map_to_research_semantics(self):
        self.assertEqual(contracts.normalize_action("关注"), "技术面强")
        self.assertEqual(contracts.normalize_action("观察"), "技术面中性")
        self.assertEqual(contracts.normalize_action("回避"), "技术面弱")

    def test_research_values_and_blanks_are_preserved(self):
        for value in contracts.RESEARCH_ACTIONS:
            self.assertEqual(contracts.normalize_action(value), value)
        for value in (None, "", "  ", "nan", "None", float("nan")):
            self.assertEqual(contracts.normalize_action(value), "")

    def test_unknown_value_passes_through(self):
        self.assertEqual(contracts.normalize_action("跑赢大盘"), "跑赢大盘")


class ActionShortTests(unittest.TestCase):
    def test_short_label_strips_research_prefix(self):
        self.assertEqual(contracts.action_short("技术面强"), "强")
        self.assertEqual(contracts.action_short("技术面中性"), "中性")
        # 旧批次动作词先归一化，再取短标签。
        self.assertEqual(contracts.action_short("回避"), "弱")
        self.assertEqual(contracts.action_short(None), "")


class PercentileBasisTests(unittest.TestCase):
    def test_live_and_backfill_share_the_candidate_pool_basis(self):
        rows = [{"composite": float(i), "code": f"{i:06d}"} for i in range(40)]

        # live 与 backfill 都走 assign_percentiles：先截断到候选池，再在池内排名。
        pool = recommend.assign_percentiles(rows, 15)

        self.assertEqual(len(pool), 15)
        self.assertEqual(pool[0]["code"], "000039")
        expected = recommend.pool_percentile([r["composite"] for r in pool])
        self.assertEqual([r["percentile"] for r in pool], expected)
        self.assertEqual(pool[0]["percentile"], 100.0)
        self.assertAlmostEqual(pool[-1]["percentile"], round(100 / 15, 1))
        # 候选池外的行不参与分位，也不会被误标（池 = 综合分前 15 = rows[25:]）。
        self.assertFalse(any("percentile" in r for r in rows[:25]))



    def test_percentile_is_monotonic_and_bounded(self):
        ranked = recommend.pool_percentile([50.0, 60.0, 70.0, 90.0])
        self.assertEqual(len(ranked), 4)
        self.assertTrue(all(0.0 <= x <= 100.0 for x in ranked))
        self.assertEqual(ranked, sorted(ranked))
        self.assertEqual(ranked[0], 25.0)
        self.assertEqual(ranked[-1], 100.0)

    def test_non_finite_scores_yield_none(self):
        ranked = recommend.pool_percentile([float("nan"), 60.0, float("inf")])
        self.assertIsNone(ranked[0])
        self.assertIsNone(ranked[2])
        self.assertTrue(math.isfinite(ranked[1]))


class NormalizeTableTests(unittest.TestCase):
    def test_legacy_table_is_mapped_and_percentile_filled(self):
        legacy = pd.DataFrame(
            [
                {
                    "排名": 1,
                    "代码": "600519.SH",
                    "名称": "贵州茅台",
                    "行业": "白酒",
                    "综合分": 82.0,
                    "技术分": 80.0,
                    "事件分": 86.0,
                    "建议": "关注",
                    "理由": "旧批次",
                }
            ]
        )
        table = recommend.normalize_table(legacy)
        self.assertNotIn("建议", table.columns)
        self.assertIn("技术分位", table.columns)
        self.assertEqual(table.iloc[0]["技术面"], "技术面强")
        self.assertEqual(table.iloc[0]["技术分位"], recommend.MISSING_PERCENTILE)
        self.assertLess(
            list(table.columns).index("技术分位"), list(table.columns).index("技术分")
        )

    def test_new_table_keeps_numeric_percentile(self):
        table = recommend.normalize_table(
            pd.DataFrame(
                [{"排名": 1, "综合分": 82.0, "技术分位": 92.4, "技术面": "技术面中性"}]
            )
        )
        self.assertEqual(table.iloc[0]["技术分位"], 92.4)
        self.assertEqual(table.iloc[0]["技术面"], "技术面中性")


def _row(**overrides) -> dict:
    row = {
        "code": "600519.SH",
        "name": "贵州茅台",
        "industry": "白酒",
        "composite": 82.0,
        "percentile": 92.0,
        "technical_score": 80.0,
        "event_score": 86.0,
        "action": "技术面强",
        "close": 1500.0,
        "ret20": 0.032,
        "rsi": 58.0,
        "reason": "趋势向上",
    }
    row.update(overrides)
    return row


class ReportMarkdownTests(unittest.TestCase):
    def test_report_shows_research_action_and_percentile(self):
        text = recommend._report_markdown(
            [_row()], "震荡", {}, "2026-11-06", "2026-11-09", candidate_n=15
        )
        # 句内用短标签，避免「技术面：技术面强」的前缀重复。
        self.assertIn("**技术面**：强", text)
        self.assertNotIn("技术面：技术面强", text)
        # 分位口径写进文案：候选池内 rank(pct)，展示时带 N。
        self.assertIn("候选池分位（N=15）：92%", text)
        self.assertNotIn("**建议**", text)
        # 免责声明保留：合规文案不属于投资动作词。
        self.assertIn("不构成投资建议", text)

    def test_report_handles_missing_percentile(self):
        text = recommend._report_markdown(
            [_row(percentile=None, action="关注")], "震荡", {}, "2026-11-06", candidate_n=15
        )
        self.assertIn("**技术面**：强", text)
        self.assertIn("候选池分位（N=15）：—", text)
        self.assertNotIn("关注", text)

    def test_percentile_basis_label_always_names_the_pool(self):
        self.assertEqual(recommend.percentile_basis(15), "候选池分位（N=15）")


class PersistedPoolSnapshotTests(unittest.TestCase):
    """落盘 JSON 必须能自证分位：table 只有入选行，复算依赖 diagnostics.candidate_pool。"""

    def test_saved_json_pool_snapshot_reproduces_table_percentiles(self):
        rows = [
            _row(code=f"{i:06d}", name=f"股票{i}", composite=float(i), percentile=None)
            for i in range(20)
        ]
        pool = recommend.assign_percentiles(rows, 15)
        diagnostics = {
            "candidate_n": len(pool),
            "percentile_basis": "candidate_pool",
            "candidate_pool": [
                {"code": r["code"], "composite": float(r["composite"])} for r in pool
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(recommend, "REC_DIR", Path(tmp)),
                # _save 经 ledger.save_run 落库；隔离，避免假批次写进真实 data/astock.db。
                patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
            ):
                _, json_path = recommend._save(
                    pool[:5],
                    "震荡",
                    {},
                    {},
                    "2026-11-06",
                    "2026-11-09",
                    "rec_pool",
                    "2026-11-06T18:00:00",
                    params={"candidate_n": 15},
                    diagnostics=diagnostics,
                )
            payload = json.loads(Path(json_path).read_text(encoding="utf-8"))

        snapshot = payload["diagnostics"]["candidate_pool"]
        self.assertEqual(len(snapshot), 15)
        recomputed = recommend.pool_percentile([p["composite"] for p in snapshot])
        by_code = {p["code"]: pct for p, pct in zip(snapshot, recomputed)}
        self.assertEqual(len(payload["table"]), 5)
        for row in payload["table"]:
            # 用落盘的池快照复算，逐行与 table 的技术分位一致（可审计）。
            self.assertEqual(row["技术分位"], by_code[row["代码"]])

    def test_pool_label_uses_actual_pool_size_when_fewer_rows_than_candidate_n(self):
        rows = [{"composite": float(i), "code": f"{i:06d}"} for i in range(8)]
        pool = recommend.assign_percentiles(rows, 15)
        self.assertEqual(len(pool), 8)
        # backfill 的 market/params 用 len(pool) 生成 N，不能写死 candidate_n=15。
        self.assertEqual(recommend.percentile_basis(len(pool)), "候选池分位（N=8）")
        self.assertEqual(
            [r["percentile"] for r in pool],
            recommend.pool_percentile([r["composite"] for r in pool]),
        )


class LatestContextTests(unittest.TestCase):
    """app 的「最新批次摘要」不能拼出「技术面技术面强」，旧批次也要归一化。"""

    def test_context_shortens_action_and_keeps_percentile(self):
        try:
            import app as app_module
        except Exception as exc:  # pragma: no cover - optional heavy import
            raise unittest.SkipTest(f"app import failed: {exc}") from exc

        payload = {
            "diagnostics": {"candidate_n": 12},
            "params": {"candidate_n": 15},
            "table": [
                {
                    "代码": "600519.SH",
                    "名称": "贵州茅台",
                    "综合分": 91.0,
                    "技术分位": 92.0,
                    "技术面": "技术面强",
                    "理由": "趋势向上",
                },
                {
                    "代码": "000001.SZ",
                    "名称": "平安银行",
                    "综合分": 80.0,
                    "建议": "关注",
                    "理由": "旧批次",
                },
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            rec_dir = Path(tmp) / "data" / "recommendations"
            rec_dir.mkdir(parents=True)
            (rec_dir / "latest.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            with patch.object(app_module, "BASE_DIR", tmp):
                text = app_module._latest_recommendation_context()

        self.assertNotIn("技术面技术面", text)
        self.assertIn("技术面：强｜趋势向上", text)
        self.assertIn("技术面：强｜旧批次", text)
        # N 以实际池大小（diagnostics.candidate_n）为准，而不是 UI 上限 15。
        self.assertIn("候选池分位(N=12)92.0%", text)


class LedgerCompatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ledger.db"
        self.patch = patch.object(ledger, "DB_PATH", self.db)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_old_database_gains_new_columns(self):
        import sqlite3

        conn = sqlite3.connect(self.db)
        conn.executescript(
            """CREATE TABLE runs (
                   run_id TEXT PRIMARY KEY, schema_version INTEGER, kind TEXT,
                   data_as_of TEXT, tradable_from TEXT, generated_at TEXT,
                   source TEXT, status TEXT, error TEXT, params_json TEXT,
                   diagnostics_json TEXT, json_path TEXT, csv_path TEXT);
               CREATE TABLE items (
                   run_id TEXT, rank INTEGER, code TEXT, name TEXT, industry TEXT,
                   composite REAL, technical REAL, event REAL, action TEXT, reason TEXT,
                   PRIMARY KEY (run_id, rank));"""
        )
        conn.close()
        conn = ledger._connect()
        try:
            run_columns = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
            item_columns = {row["name"] for row in conn.execute("PRAGMA table_info(items)")}
        finally:
            conn.close()
        self.assertIn("report_md", run_columns)
        self.assertIn("status_line", run_columns)
        self.assertIn("percentile", item_columns)
        self.assertIn("close", item_columns)
        self.assertIn("ret20", item_columns)
        self.assertIn("rsi", item_columns)

    def test_legacy_action_word_is_saved_as_research_semantics(self):
        payload = {
            "run_id": "rec_legacy",
            "generated_at": "2026-11-06T18:00:00",
            "data_as_of": "2026-11-06",
            "table": [{"排名": 1, "代码": "600519.SH", "名称": "贵州茅台",
                       "行业": "白酒", "综合分": 82.0, "技术分": 80.0,
                       "事件分": 86.0, "技术分位": "—", "建议": "回避",
                       "理由": "旧批次"}],
        }
        ledger.save_run(payload)
        items = ledger.get_run("rec_legacy")["items"]
        self.assertEqual(items[0]["action"], "技术面弱")
        self.assertIsNone(items[0]["percentile"])


class RenderCompatTests(unittest.TestCase):
    def test_ledger_view_maps_legacy_action_and_missing_percentile(self):
        run = {
            "run_id": "rec_hist",
            "data_as_of": "2026-11-06",
            "tradable_from": "2026-11-09",
            "generated_at": "2026-11-06T18:00:00",
            "items": [
                {"rank": 1, "code": "600519.SH", "name": "贵州茅台", "industry": "白酒",
                 "composite": 82.0, "percentile": None, "technical": 80.0,
                 "event": 86.0, "action": "关注", "reason": "旧批次"}
            ],
        }
        result = use_cases._ledger_view(run, mode="latest")
        table = result.payload["table"]
        self.assertNotIn("建议", table.columns)
        self.assertEqual(table.iloc[0]["技术面"], "技术面强")
        self.assertEqual(table.iloc[0]["技术分位"], recommend.MISSING_PERCENTILE)


class SiteWideVocabularyTests(unittest.TestCase):
    """全站回归：运行时代码不得再出现投资动作词或买卖建议措辞。"""

    def _sources(self):
        files = [*sorted((ROOT / "astock").rglob("*.py")), ROOT / "app.py"]
        return [p for p in files if p.is_file()]

    def _strings(self, path: Path):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                yield node.value

    def test_no_action_words_outside_compat_mapping(self):
        # contracts.py 是旧建议词兼容映射的唯一出口。
        # astock/advisor/shell.py 的「观察」是 ADR-019 §2.2 规定的四模式之一
        # （观察/分析/决策/复盘），属于工作台状态名，不是对个股的「建议：观察」，
        # 因此按模式词白名单放行；若未来新增动作词仍需走 contracts.py 映射。
        allowed = {ROOT / "astock" / "contracts.py", ROOT / "astock" / "advisor" / "shell.py"}
        offenders = []
        for path in self._sources():
            if path in allowed:
                continue
            for text in self._strings(path):
                for word in ("关注", "观察", "回避"):
                    if word in text:
                        offenders.append(f"{path.relative_to(ROOT)}: {word}")
        self.assertEqual(offenders, [])

    def test_no_trade_instruction_phrases(self):
        offenders = []
        for path in self._sources():
            for text in self._strings(path):
                for phrase in ("建议买入", "建议卖出", "给操作建议"):
                    if phrase in text:
                        offenders.append(f"{path.relative_to(ROOT)}: {phrase}")
        self.assertEqual(offenders, [])

    def test_prompts_use_research_semantics(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("你是A股投顾", source)
        self.assertNotIn("给操作建议", source)
        self.assertGreaterEqual(source.count("不给出买卖"), 3)


class FactorContributionTests(unittest.TestCase):
    """因子贡献必须能逐条复算技术分，而不是只给一个总分。"""

    @staticmethod
    def _frame(*, rsi: float = 60.0, vol_ratio: float = 1.5) -> pd.DataFrame:
        n = 130
        close = pd.Series([10.0 + i * 0.1 for i in range(n)])
        return pd.DataFrame(
            {
                "close": close,
                "high": close,
                "vol": 1000.0 * vol_ratio,
                "ma20": close.rolling(20).mean(),
                "ma60": close.rolling(60).mean(),
                "ma120": close.rolling(120).mean(),
                "rsi14": rsi,
                "dif": 0.5,
                "dea": 0.2,
                "macd_hist": 0.3,
                "atr14": close * 0.01,
                "vol_ma20": 1000.0,
            }
        )

    def test_contributions_replay_score_and_clip(self):
        result = recommend.technical_score(self._frame())
        self.assertIsNotNone(result)
        # 50 + 8 + 8 + 5 + 4 + 7 + 3 + 5 + 4 + 5 + 3 = 102 → 截断到 100。
        self.assertEqual(result["score_before_clip"], 102.0)
        self.assertEqual(result["technical_score"], 100.0)
        self.assertEqual(
            round(sum(c["delta"] for c in result["contributions"]), 1), 100.0
        )
        clip = [c for c in result["contributions"] if c["factor"] == "clip"]
        self.assertEqual(len(clip), 1)
        self.assertEqual(clip[0]["delta"], -2.0)

    def test_no_clip_when_score_inside_band(self):
        result = recommend.technical_score(self._frame(rsi=85.0, vol_ratio=1.0))
        self.assertIsNotNone(result)
        self.assertEqual(result["score_before_clip"], 85.0)
        self.assertEqual(result["technical_score"], 85.0)
        self.assertFalse(
            any(c["factor"] == "clip" for c in result["contributions"])
        )
        self.assertEqual(
            round(sum(c["delta"] for c in result["contributions"]), 1), 85.0
        )


class EvidenceIdTests(unittest.TestCase):
    def test_id_is_deterministic_and_traceable(self):
        ev = {
            "kind": "announcement",
            "pub_time": "2026-11-27 09:00:00",
            "title": "关于回购的公告",
        }
        first = recommend.make_evidence_id("rec_1", "600519.SH", ev)
        second = recommend.make_evidence_id("rec_1", "600519.SH", dict(ev))
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("ev_"))
        self.assertEqual(len(first), 15)
        self.assertNotEqual(
            first, recommend.make_evidence_id("rec_2", "600519.SH", ev)
        )
        self.assertNotEqual(
            first, recommend.make_evidence_id("rec_1", "000001.SZ", ev)
        )


class _EvidenceChainFixtures(unittest.TestCase):
    @staticmethod
    def _run() -> dict:
        items = [
            {
                "rank": 1, "code": "600519.SH", "name": "贵州茅台", "industry": "白酒",
                "composite": 85.1, "percentile": 92.0, "technical": 84.6,
                "event": 86.0, "action": "技术面强", "close": 1500.0,
                "ret20": 0.032, "rsi": 58.0, "reason": "趋势向上",
            },
            {
                "rank": 2, "code": "000001.SZ", "name": "平安银行", "industry": "银行",
                "composite": 74.0, "percentile": 61.0, "technical": 70.0,
                "event": 81.0, "action": "技术面中性", "close": 11.0,
                "ret20": 0.01, "rsi": 55.0, "reason": "震荡偏多",
            },
            {
                "rank": 3, "code": "600036.SH", "name": "招商银行", "industry": "银行",
                "composite": 70.0, "percentile": 40.0, "technical": 68.0,
                "event": 74.0, "action": "技术面中性", "close": 35.0,
                "ret20": -0.01, "rsi": 48.0, "reason": "震荡",
            },
        ]
        return {
            "run_id": "rec_demo",
            "data_as_of": "2026-11-27",
            "tradable_from": "2026-11-30",
            "generated_at": "2026-11-27T18:00:00",
            "source": "live",
            "diagnostics": {"candidate_n": 3, "technical_rank_n": 3},
            "items": items,
            "items_detail": {
                "600519.SH": {
                    "scores": {
                        "composite": 85.1, "technical": 84.6, "technical_raw": 78.0,
                        "technical_rank": 90.0, "score_before_clip": 80.0,
                        "event": 86.0, "percentile": 92.0,
                    },
                    "weights": {"technical": 0.65, "event": 0.35},
                    "technical_blend": {"absolute": 0.45, "rank": 0.55},
                    "factor_contributions": [
                        {"factor": "base", "label": "基础分", "delta": 50.0,
                         "value": None, "unit": "", "detail": "起始 50 分"},
                        {"factor": "ma20", "label": "站上MA20", "delta": 8.0,
                         "value": 0.02, "unit": "ratio", "detail": "收盘 / MA20"},
                        {"factor": "ma60", "label": "站上MA60", "delta": 5.0,
                         "value": 0.04, "unit": "ratio", "detail": "收盘 / MA60"},
                        {"factor": "macd_hist", "label": "MACD 红柱", "delta": 7.0,
                         "value": 0.3, "unit": "", "detail": "MACD 柱 > 0"},
                        {"factor": "rsi", "label": "RSI 中性偏强", "delta": 5.0,
                         "value": 58.0, "unit": "", "detail": "45 ≤ RSI ≤ 70"},
                        {"factor": "ret20", "label": "20日动量为正", "delta": 5.0,
                         "value": 0.032, "unit": "ratio", "detail": "ret20 > 0"},
                        {"factor": "clip", "label": "技术分截断", "delta": -2.0,
                         "value": 80.0, "unit": "", "detail": "80.0 → 78.0"},
                    ],
                    "signals": {"close": 1500.0, "trend": "多头"},
                    "event_stats": {"n": 2},
                }
            },
            "evidence": [
                {"code": "600519.SH", "kind": "announcement",
                 "pub_time": "2026-11-27T09:00:00", "title": "回购公告",
                 "source": "交易所", "url": "", "content": "",
                 "evidence_id": "ev_abc123456789"},
            ],
            "tracking": [
                {"code": "600519.SH", "rank": 1, "horizon": 5, "ret": 0.03,
                 "excess": 0.01, "entry_date": "2026-11-30",
                 "exit_date": "2026-12-05"},
            ],
        }


class RecommendationDetailTests(_EvidenceChainFixtures):
    def test_detail_exposes_data_as_of_factors_evidence_and_peers(self):
        detail = recommend.recommendation_detail(self._run(), "600519.SH")
        self.assertIsNotNone(detail)
        self.assertEqual(detail["data_as_of"], "2026-11-27")
        self.assertEqual(detail["tradable_from"], "2026-11-30")
        self.assertEqual(detail["rank"], 1)
        self.assertEqual(detail["batch_size"], 3)
        self.assertEqual(detail["peer"]["n"], 3)
        self.assertEqual(detail["peer"]["same_industry_rank"], 1)
        self.assertEqual(detail["peer"]["same_industry_count"], 1)
        self.assertEqual(len(detail["peer"]["top"]), 3)
        self.assertEqual(
            [c["factor"] for c in detail["factor_contributions"]],
            ["base", "ma20", "ma60", "macd_hist", "rsi", "ret20", "clip"],
        )
        scores = detail["scores"]
        self.assertAlmostEqual(
            sum(c["delta"] for c in detail["factor_contributions"]), 78.0
        )
        self.assertAlmostEqual(
            scores["technical"],
            0.45 * scores["technical_raw"] + 0.55 * scores["technical_rank"],
            places=1,
        )
        self.assertAlmostEqual(
            scores["composite"],
            0.65 * scores["technical"] + 0.35 * scores["event"],
            places=1,
        )
        self.assertEqual(detail["evidence"][0]["evidence_id"], "ev_abc123456789")
        self.assertEqual(detail["tracking"]["5"]["ret"], 0.03)

        markdown = recommend.recommendation_detail_markdown(
            self._run(), "600519.SH"
        )
        self.assertIn("rec_demo", markdown)
        self.assertIn("2026-11-27", markdown)
        self.assertIn("因子贡献", markdown)
        self.assertIn("ev_abc123456789", markdown)
        self.assertIn("同批入选对比", markdown)
        self.assertIn("0.45×技术原始分 78.0", markdown)
        self.assertIn("0.55×加载标的分位 90.0（全池 N=3", markdown)
        self.assertIn("综合分分位 92.0%（候选池 N=3）", markdown)
        self.assertIn("综合分位", markdown)
        self.assertNotIn("批内排名分", markdown)
        self.assertIn("展示技术 84.6", markdown)
        self.assertIn("80.0 → 78.0", markdown)
        self.assertNotIn("截断前合计", markdown)

    def test_old_batch_degrades_without_fake_factors(self):
        run = self._run()
        run.pop("items_detail")
        old = {
            "code": "600519.SH", "kind": "news",
            "pub_time": "2026-11-27T08:00:00", "title": "旧新闻", "source": "媒体",
        }
        run["evidence"] = [old]
        detail = recommend.recommendation_detail(run, "600519.SH")
        self.assertEqual(detail["factor_contributions"], [])
        self.assertTrue(detail["notes"])
        self.assertTrue(detail["evidence"][0]["evidence_id"].startswith("ev_"))
        self.assertIsNone(detail["scores"]["score_before_clip"])

    def test_missing_code_returns_none(self):
        self.assertIsNone(recommend.recommendation_detail(self._run(), "999999.SZ"))
        self.assertIsNone(recommend.recommendation_detail(None, "600519.SH"))
        self.assertIn("未找到", recommend.recommendation_detail_markdown(
            self._run(), "999999.SZ"
        ))


class BatchReviewTests(_EvidenceChainFixtures):
    def _tracking(self) -> list[dict]:
        rows = []
        for code, rank, horizon, ret, excess in (
            ("600519.SH", 1, 1, 0.02, 0.01),
            ("000001.SZ", 2, 1, 0.00, -0.01),
            ("600519.SH", 1, 5, 0.03, 0.01),
            ("000001.SZ", 2, 5, -0.01, -0.02),
            ("600519.SH", 1, 20, -0.03, -0.04),
            ("000001.SZ", 2, 20, 0.02, 0.01),
            ("600036.SH", 3, 5, 0.10, 0.09),  # TopN 之外，不参与
        ):
            rows.append(
                {"code": code, "rank": rank, "horizon": horizon, "ret": ret,
                 "excess": excess, "entry_date": "2026-11-30",
                 "exit_date": "2026-12-05"}
            )
        return rows

    def test_topn_metrics_and_settled_horizon_drawdown(self):
        review = recommend.batch_review(
            self._run(), tracking=self._tracking(), top_n=2, price_frames={}
        )
        self.assertEqual(review["topn_size"], 2)
        self.assertEqual(review["settled_total"], 6)
        by_horizon = {row["horizon"]: row for row in review["horizons"]}
        self.assertEqual(by_horizon[5]["samples"], 2)
        self.assertAlmostEqual(by_horizon[5]["mean_ret"], 0.01)
        self.assertAlmostEqual(by_horizon[5]["mean_excess"], -0.005)
        self.assertAlmostEqual(by_horizon[5]["hit_rate"], 0.5)
        self.assertEqual(by_horizon[5]["coverage"], 1.0)
        self.assertEqual(review["drawdown"]["caliber"], "settled_horizons")
        self.assertAlmostEqual(review["drawdown"]["value"], -0.0149, places=4)

    def test_daily_nav_drawdown_from_price_frames(self):
        run = self._run()
        run["tradable_from"] = "2026-11-20"
        dates = pd.to_datetime(["2026-11-20", "2026-11-23", "2026-11-24"])
        frames = {
            "A": pd.DataFrame(
                {"trade_date": dates, "open": [100.0, 101.0, 102.0],
                 "close": [100.0, 110.0, 90.0]}
            ),
            "B": pd.DataFrame(
                {"trade_date": dates, "open": [50.0, 51.0, 52.0],
                 "close": [50.0, 55.0, 45.0]}
            ),
        }
        review = recommend.batch_review(
            run, tracking=self._tracking(), top_n=2, price_frames=frames
        )
        drawdown = review["drawdown"]
        self.assertEqual(drawdown["caliber"], "daily_nav")
        self.assertEqual(drawdown["n_codes"], 2)
        self.assertAlmostEqual(drawdown["value"], -0.1818, places=4)

    def test_daily_nav_drawdown_includes_entry_day_drop(self):
        run = self._run()
        run["tradable_from"] = "2026-11-20"
        dates = pd.to_datetime(["2026-11-20", "2026-11-23"])
        frames = {
            "600519.SH": pd.DataFrame(
                {"trade_date": dates, "open": [100.0, 90.0], "close": [90.0, 90.0]}
            ),
            "000001.SZ": pd.DataFrame(
                {"trade_date": dates, "open": [100.0, 90.0], "close": [90.0, 90.0]}
            ),
        }
        review = recommend.batch_review(
            run, tracking=self._tracking(), top_n=2, price_frames=frames
        )
        drawdown = review["drawdown"]
        self.assertEqual(drawdown["caliber"], "daily_nav")
        self.assertAlmostEqual(drawdown["value"], -0.1, places=4)
        self.assertFalse(drawdown["partial"])
        self.assertEqual(review["skipped_codes"], drawdown["skipped_codes"])
        self.assertEqual(review["skipped_codes"], [])

    def test_settled_horizon_drawdown_includes_entry_baseline(self):
        tracking = [
            {"code": "600519.SH", "rank": 1, "horizon": 1, "ret": -0.10,
             "excess": -0.10, "entry_date": "2026-11-30", "exit_date": "2026-12-01"},
            {"code": "000001.SZ", "rank": 2, "horizon": 1, "ret": -0.10,
             "excess": -0.10, "entry_date": "2026-11-30", "exit_date": "2026-12-01"},
        ]
        review = recommend.batch_review(
            self._run(), tracking=tracking, top_n=2, price_frames={}
        )
        drawdown = review["drawdown"]
        self.assertEqual(drawdown["caliber"], "settled_horizons")
        self.assertAlmostEqual(drawdown["value"], -0.1, places=4)
        self.assertEqual(drawdown["start"], "T+0")
        self.assertEqual(drawdown["observations"], 2)

    def test_daily_drawdown_reports_skipped_entry_bar(self):
        run = self._run()
        run["tradable_from"] = "2026-11-20"
        frames = {
            "600519.SH": pd.DataFrame(
                {
                    "trade_date": pd.to_datetime(["2026-11-19", "2026-11-23"]),
                    "open": [100.0, 90.0],
                    "close": [100.0, 90.0],
                }
            ),
            "000001.SZ": pd.DataFrame(
                {
                    "trade_date": pd.to_datetime(["2026-11-20", "2026-11-23"]),
                    "open": [100.0, 90.0],
                    "close": [90.0, 90.0],
                }
            ),
        }
        review = recommend.batch_review(
            run, tracking=self._tracking(), top_n=2, price_frames=frames
        )
        drawdown = review["drawdown"]
        self.assertEqual(
            drawdown["skipped_codes"],
            [{"code": "600519.SH", "reason": "missing_entry_bar"}],
        )
        self.assertEqual(drawdown["gap_codes"], ["600519.SH"])
        self.assertTrue(drawdown["partial"])
        self.assertEqual(review["skipped_codes"], drawdown["skipped_codes"])
        markdown = recommend.batch_review_markdown(run, review)
        self.assertIn("跳过：600519.SH(missing_entry_bar)", markdown)
        self.assertIn("缺口 1 只", markdown)

    def test_review_markdown_lists_topn_and_hit_rate(self):
        review = recommend.batch_review(
            self._run(), tracking=self._tracking(), top_n=2, price_frames={}
        )
        markdown = recommend.batch_review_markdown(self._run(), review)
        self.assertIn("批次复盘", markdown)
        self.assertIn("T+5", markdown)
        self.assertIn("命中率", markdown)
        self.assertIn("回撤", markdown)
        self.assertIn("不构成 alpha 声明", markdown)


class BriefExportTests(_EvidenceChainFixtures):
    def test_brief_contains_traceable_ids_and_topn(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = recommend.export_batch_brief(self._run(), out_dir=tmp)
            self.assertTrue(Path(path).exists())
            text = Path(path).read_text(encoding="utf-8")
        self.assertIn("单批简报", text)
        self.assertIn("rec_demo", text)
        self.assertIn("2026-11-27", text)
        self.assertIn("因子贡献", text)
        self.assertIn("ev_abc123456789", text)
        self.assertIn("T+5", text)
        self.assertIn("run_id", text)
        self.assertIn("evidence_id", text)
        self.assertIn("综合分位", text)


class RunIdTraceabilityTests(_EvidenceChainFixtures):
    """UI 只传 run_id 时，详情/复盘/简报都从 ledger 读回同一批证据。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db_patch = patch.object(ledger, "DB_PATH", self.dir / "ledger.db")
        self.rec_patch = patch.object(recommend, "REC_DIR", self.dir)
        self.db_patch.start()
        self.rec_patch.start()

    def tearDown(self):
        self.rec_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    def _persist(self) -> dict:
        run = self._run()
        table = [
            {
                "排名": x["rank"],
                "代码": x["code"],
                "名称": x["name"],
                "行业": x["industry"],
                "综合分": x["composite"],
                "技术分位": x["percentile"],
                "技术分": x["technical"],
                "事件分": x["event"],
                "收盘": x.get("close"),
                "20日%": x.get("ret20"),
                "RSI": x.get("rsi"),
                "技术面": x.get("action"),
                "理由": x.get("reason"),
            }
            for x in run["items"]
        ]
        evidence: dict[str, list[dict]] = {}
        for ev in run.get("evidence") or []:
            evidence.setdefault(ev["code"], []).append(ev)
        payload = dict(run)
        payload["schema_version"] = 2
        payload["table"] = table
        payload["evidence"] = evidence
        ledger.save_run(
            payload,
            json_path=str(self.dir / f"recommend_{run['run_id']}.json"),
        )
        ledger.save_tracking(run["run_id"], run.get("tracking") or [])
        return run

    def test_detail_wrapper_reads_ledger_by_run_id(self):
        self._persist()
        text = recommend.run_detail_markdown("rec_demo", "600519.SH")
        self.assertIn("rec_demo", text)
        self.assertIn("2026-11-27", text)
        self.assertIn("2026-11-30", text)
        self.assertIn("因子贡献", text)
        self.assertIn("ev_abc123456789", text)
        self.assertIn("同批入选对比", text)
        self.assertIn("0.45×技术原始分 78.0", text)
        self.assertIn("未找到批次", recommend.run_detail_markdown("rec_missing", "600519.SH"))

    def test_review_wrapper_reads_tracking_by_run_id(self):
        self._persist()
        with patch.object(recommend, "_review_price_frames", return_value=({}, [])):
            text = recommend.run_review_markdown("rec_demo")
        self.assertIn("批次复盘", text)
        self.assertIn("rec_demo", text)
        self.assertIn("T+5", text)
        self.assertIn("命中率", text)
        self.assertIn("回撤", text)
        self.assertIn("不构成 alpha 声明", text)
        self.assertIn("未找到批次", recommend.run_review_markdown("rec_missing"))

    def test_export_wrapper_writes_traceable_brief_and_keeps_rank_order(self):
        self._persist()
        with patch.object(recommend, "_review_price_frames", return_value=({}, [])):
            path = recommend.export_run_brief("rec_demo")
        self.assertTrue(Path(path).exists())
        text = Path(path).read_text(encoding="utf-8")
        self.assertIn("单批简报", text)
        self.assertIn("rec_demo", text)
        self.assertIn("ev_abc123456789", text)
        self.assertIn("run_id", text)
        self.assertIn("evidence_id", text)
        self.assertIn("不改变推荐排序，不声明 alpha", text)
        self.assertLess(
            text.index("| 1 | `600519.SH`"), text.index("| 2 | `000001.SZ`")
        )
        with self.assertRaises(ValueError):
            recommend.export_run_brief("rec_missing")


class EvidenceIdNormalizationTests(unittest.TestCase):
    def test_pub_time_representations_share_one_id(self):
        base = {
            "kind": "announcement",
            "title": "回购公告",
            "source": "交易所",
        }
        ids = {
            ledger.make_evidence_id(
                "rec_1", "600519.SH", {**base, "pub_time": pub_time}
            )
            for pub_time in (
                "2026-11-27T09:00:00",
                "2026-11-27 09:00:00",
                pd.Timestamp("2026-11-27 09:00:00"),
            )
        }
        self.assertEqual(len(ids), 1)
        self.assertRegex(ids.pop(), r"^ev_[0-9a-f]{12}$")


class OldLedgerBackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patch = patch.object(ledger, "DB_PATH", self.dir / "ledger.db")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_old_evidence_row_gets_same_id_as_archive(self):
        with ledger.transaction() as conn:
            conn.execute(
                "INSERT INTO runs (run_id, schema_version, generated_at, data_as_of, "
                "tradable_from, source, status) VALUES (?,?,?,?,?,?,?)",
                (
                    "rec_old", 2, "2026-11-27T18:00:00", "2026-11-27",
                    "2026-11-30", "live", "success",
                ),
            )
            # 旧库写入的是空格分隔时间，且 evidence_id 为空。
            conn.execute(
                "INSERT INTO evidence (run_id, code, kind, pub_time, title, source) "
                "VALUES (?,?,?,?,?,?)",
                (
                    "rec_old", "600519.SH", "announcement",
                    "2026-11-27 09:00:00", "回购公告", "交易所",
                ),
            )
        run = ledger.get_run("rec_old")
        self.assertIsNotNone(run)
        self.assertEqual(run["items_detail"], {})
        expected = ledger.make_evidence_id(
            "rec_old",
            "600519.SH",
            {
                "kind": "announcement",
                "pub_time": "2026-11-27T09:00:00",
                "title": "回购公告",
            },
        )
        self.assertEqual(run["evidence"][0]["evidence_id"], expected)


class ReviewWindowTests(unittest.TestCase):
    def test_window_is_bounded_and_failures_are_visible(self):
        run = _EvidenceChainFixtures._run()
        run["tradable_from"] = "2026-11-20"
        ends: list[pd.Timestamp] = []

        def fake_load(code, start=None, end=None, adj=None):
            ends.append(pd.Timestamp(end))
            if code == "000001.SZ":
                raise RuntimeError("日线缺失")
            dates = pd.bdate_range("2026-11-20", periods=5)
            return pd.DataFrame(
                {
                    "trade_date": dates,
                    "open": [100.0] * 5,
                    "close": [100.0, 101.0, 99.0, 102.0, 100.0],
                }
            )

        with patch.object(recommend, "load_daily", side_effect=fake_load):
            review = recommend.batch_review(run, tracking=[], top_n=2)

        self.assertTrue(ends)
        limit = pd.Timestamp("2026-11-20") + pd.offsets.BDay(20)
        self.assertTrue(all(end <= limit for end in ends))
        failed = review["drawdown"]["failed_codes"]
        self.assertEqual([x["code"] for x in failed], ["000001.SZ"])
        self.assertIn("日线缺失", failed[0]["error"])
        self.assertEqual(review["drawdown"]["window"]["end"], ends[0].date().isoformat())


class ArchitectureLayeringTests(unittest.TestCase):
    def test_ledger_does_not_import_recommend(self):
        tree = ast.parse(Path(ledger.__file__).read_text(encoding="utf-8"))
        modules = [
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        ]
        self.assertFalse(any(m == "recommend" or m.endswith(".recommend") for m in modules))


class BriefWeightsTests(_EvidenceChainFixtures):
    def test_brief_uses_recorded_weights(self):
        run = self._run()
        detail = run["items_detail"]["600519.SH"]
        detail["weights"] = {"technical": 0.70, "event": 0.30}
        detail["scores"]["composite"] = 0.70 * 84.6 + 0.30 * 86.0
        review = recommend.batch_review(
            run, tracking=self._tracking_for_brief(), top_n=2, price_frames={}
        )
        with tempfile.TemporaryDirectory() as tmp:
            text = Path(
                recommend.export_batch_brief(run, review=review, out_dir=tmp)
            ).read_text(encoding="utf-8")
        self.assertIn("0.70×技术 84.6", text)
        self.assertIn("0.30×事件 86.0", text)

    @staticmethod
    def _tracking_for_brief() -> list[dict]:
        return [
            {"code": "600519.SH", "rank": 1, "horizon": 5, "ret": 0.03,
             "excess": 0.01, "entry_date": "2026-11-30", "exit_date": "2026-12-05"},
        ]


class MomentumZeroTests(_EvidenceChainFixtures):
    def test_ret20_zero_is_flat_not_negative(self):
        frame = FactorContributionTests._frame()
        close = frame["close"].copy()
        close.iloc[-1] = close.iloc[-21]
        frame["close"] = close
        result = recommend.technical_score(frame)
        self.assertIsNotNone(result)
        self.assertEqual(result["ret20"], 0.0)
        row = next(c for c in result["contributions"] if c["factor"] == "ret20")
        self.assertEqual(row["delta"], -3.0)
        self.assertIn("持平", row["label"])


class SaveRoundtripTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patches = [
            patch.object(recommend, "REC_DIR", self.dir),
            patch.object(ledger, "DB_PATH", self.dir / "ledger.db"),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.tmp.cleanup()

    def _rows(self) -> list[dict]:
        return [
            {
                "code": "600519.SH", "name": "贵州茅台", "industry": "白酒",
                "composite": 82.0, "technical_score": 80.0, "technical_raw": 78.0,
                "technical_rank": 90.0, "score_before_clip": 80.0,
                "event_score": 86.0, "percentile": 92.0, "close": 1500.0,
                "ret20": 0.032, "ret60": 0.05, "rsi": 58.0, "vol_ratio": 1.3,
                "atr_pct": 0.02, "drawdown": -0.05, "trend": "多头",
                "action": "技术面强", "reason": "趋势向上",
                "contributions": [
                    {"factor": "base", "label": "基础分", "delta": 50.0,
                     "value": None, "unit": "", "detail": "起始 50 分"},
                    {"factor": "ma20", "label": "站上MA20", "delta": 8.0,
                     "value": 0.02, "unit": "ratio", "detail": "收盘 / MA20"},
                ],
                "stats": {"n": 2}, "confidence": 0.8,
            }
        ]

    def _evidence(self) -> dict:
        return {
            "600519.SH": [
                {"kind": "announcement", "pub_time": "2026-11-27T09:00:00",
                 "title": "回购公告", "source": "交易所", "url": "",
                 "content": ""}
            ]
        }

    def test_json_and_ledger_keep_evidence_ids_and_items_detail(self):
        csv_path, json_path = recommend._save(
            self._rows(), "A股", {}, self._evidence(),
            "2026-11-27", "2026-11-30", "rec_roundtrip_001",
            "2026-11-27T18:00:00", diagnostics={"candidate_n": 3},
        )
        self.assertTrue(Path(csv_path).exists())
        payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
        evidence_id = payload["evidence"]["600519.SH"][0]["evidence_id"]
        self.assertTrue(evidence_id.startswith("ev_"))
        self.assertEqual(
            payload["items_detail"]["600519.SH"]["evidence_ids"], [evidence_id]
        )

        run = ledger.get_run("rec_roundtrip_001")
        self.assertIsNotNone(run)
        self.assertEqual(run["evidence"][0]["evidence_id"], evidence_id)
        self.assertEqual(
            run["items_detail"]["600519.SH"]["factor_contributions"][1]["factor"],
            "ma20",
        )
        self.assertEqual(run["tracking"], [])

        detail = recommend.recommendation_detail(run, "600519.SH")
        self.assertEqual(detail["evidence"][0]["evidence_id"], evidence_id)
        self.assertEqual(detail["data_as_of"], "2026-11-27")


class UIEvidenceChainTests(unittest.TestCase):
    def test_context_outputs_extend_without_breaking_six_tuple(self):
        from astock import recommend_ui

        payload = {
            "run_id": "rec_ui",
            "table": pd.DataFrame([{"代码": "600519.SH"}, {"代码": "000001.SZ"}]),
            "status_text": "ok", "report": "", "evidence_md": "", "files": None,
            "batch_md": "",
        }
        result = use_cases.RunResult(
            run_id="rec_ui", status="success", payload=payload, diagnostics={}
        )
        outputs = recommend_ui._context_outputs(result)
        self.assertEqual(len(outputs), 8)
        self.assertEqual(outputs[0], "ok")
        self.assertEqual(outputs[6], "rec_ui")
        self.assertEqual(outputs[7]["choices"], ["600519.SH", "000001.SZ"])
        self.assertEqual(recommend_ui._outputs(result), outputs[:6])


class EventScoringCalibrationTests(unittest.TestCase):
    def test_events_reexports_the_single_point_implementation(self):
        self.assertIs(events.score_events, scoring.score_events)
        self.assertIs(events.sentiment, scoring.sentiment)

    def test_run_params_carry_event_scoring_snapshot(self):
        params = recommend._build_run_params(5, 15, 7, True)
        snapshot = params["event_scoring"]
        self.assertEqual(snapshot["version"], scoring.EVENT_SCORING_VERSION)
        self.assertEqual(snapshot["type_weights"], scoring.EVENT_TYPE_WEIGHTS)
        self.assertEqual(snapshot["rating_weight"], scoring.EVENT_RATING_WEIGHT)
        self.assertEqual(snapshot["policy_bonus"], scoring.EVENT_POLICY_BONUS)
        self.assertEqual(snapshot["calibration"]["samples"], scoring.CALIBRATION_SAMPLE_COUNT)
        self.assertFalse(snapshot["calibration"]["llm_used"])
        self.assertEqual(
            snapshot["calibration"]["evaluation"], scoring.CALIBRATION_EVALUATION
        )
        self.assertEqual(snapshot["calibration"]["holdout"], scoring.CALIBRATION_HOLDOUT)
        self.assertEqual(snapshot["calibration"]["holdout"]["folds"], 5)
        self.assertEqual(snapshot["calibration"]["holdout"]["n_items"], 153)
        self.assertEqual(snapshot["calibration"]["holdout"]["n_cases"], 51)
        # 校准方法与先验必须可审计，且不能宣称独立人工标注（rev-20261130-008 P2）。
        self.assertEqual(snapshot["calibration"]["method"], "synthetic_labels_grid_search")
        self.assertEqual(snapshot["calibration"]["prior"], scoring.calibration_prior_params())
        self.assertEqual(
            snapshot["calibration"]["prior"]["type_weights"],
            {"公告": 1.0, "研报": 1.0, "新闻": 1.0, "政策": 1.0},
        )
        protocol = snapshot["calibration"]["label_protocol"]
        self.assertEqual(protocol["annotators"], 1)
        self.assertFalse(protocol["double_annotation"])
        self.assertFalse(protocol["isolated_from_scoring_dictionary"])
        self.assertEqual(protocol["rule_consistent_items"], 151)
        # 未知类型沿用 legacy 0.7，不能静默变成 0.8（rev-20261130-008 P2）。
        self.assertEqual(snapshot["default_type_weight"], 0.7)
        self.assertEqual(snapshot["default_type_weight"], scoring.EVENT_DEFAULT_TYPE_WEIGHT)
        # 快照必须能直接 JSON 落盘，且不携带动作/置信度字段（ADR-009）。
        payload = json.dumps(params, ensure_ascii=False)
        self.assertNotIn('"action"', payload)
        self.assertNotIn('"confidence"', payload)

    def test_scoring_module_does_not_import_llm(self):
        tree = ast.parse((ROOT / "astock" / "scoring.py").read_text(encoding="utf-8"))
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.append(node.module or "")
        self.assertFalse(
            [name for name in imported if "llm" in name.lower() or "openai" in name.lower()]
        )

    def test_labeled_samples_cover_classes_and_volume(self):
        samples = scoring.load_labeled_samples()
        self.assertGreaterEqual(len(samples), 100)
        self.assertEqual(len(samples), scoring.CALIBRATION_SAMPLE_COUNT)
        labels = {sample["label"] for sample in samples}
        self.assertEqual(labels, {-1, 0, 1})
        self.assertGreaterEqual(sum(1 for sample in samples if sample["label"] == 0), 20)
        cases = {sample["case_id"] for sample in samples}
        self.assertEqual(len(cases), scoring.CALIBRATION_CASE_COUNT)
        for case_id in cases:
            items = [sample for sample in samples if sample["case_id"] == case_id]
            self.assertEqual(len(items), 3, case_id)
            self.assertEqual(len({sample["case_strength"] for sample in items}), 1, case_id)

    def test_calibrated_weights_improve_accuracy_and_ic(self):
        samples = scoring.load_labeled_samples()
        legacy = scoring.evaluate_event_config(
            samples, scoring.legacy_event_config(), now="2026-11-28"
        )
        current = scoring.evaluate_event_config(samples, now="2026-11-28")
        self.assertEqual(current["type_weights"], scoring.EVENT_TYPE_WEIGHTS)
        self.assertGreaterEqual(current["item_accuracy"], 0.95)
        self.assertGreaterEqual(current["case_accuracy"], 0.95)
        self.assertIsNotNone(current["ic"])
        self.assertGreater(current["item_accuracy"], legacy["item_accuracy"])
        self.assertGreater(current["case_accuracy"], legacy["case_accuracy"])
        self.assertGreater(current["ic"], legacy["ic"])

    def test_weight_override_changes_aggregation(self):
        evidence = [
            {"kind": "公告", "title": "公司签订重大合同", "pub_time": "2026-11-28"},
            {"kind": "政策", "title": "公司业绩预减", "pub_time": "2026-11-28"},
        ]
        announcement_heavy = {"type_weights": {"公告": 2.0, "政策": 0.1}}
        policy_heavy = {"type_weights": {"公告": 0.1, "政策": 2.0}}
        high, _ = scoring.score_events(evidence, config=announcement_heavy, now="2026-11-28")
        low, _ = scoring.score_events(evidence, config=policy_heavy, now="2026-11-28")
        self.assertGreater(high, 50.0)
        self.assertLess(low, 50.0)

    def test_ranking_comparison_reports_before_and_after(self):
        candidates = [
            {
                "code": "600001.SH",
                "name": "公告驱动",
                "technical_score": 90.0,
                "evidence": [
                    {"kind": "公告", "title": "公司签订5亿元重大合同", "pub_time": "2026-11-27"},
                    {"kind": "新闻", "title": "公司召开投资者交流会", "pub_time": "2026-11-27"},
                ],
            },
            {
                "code": "600002.SH",
                "name": "新闻驱动",
                "technical_score": 90.0,
                "evidence": [
                    {"kind": "新闻", "title": "公司股价涨停", "pub_time": "2026-11-27"},
                    {"kind": "新闻", "title": "公司签订大额合同", "pub_time": "2026-11-27"},
                    {"kind": "公告", "title": "关于召开临时股东大会的通知", "pub_time": "2026-11-27"},
                ],
            },
            {
                "code": "600003.SH",
                "name": "研报驱动",
                "technical_score": 90.0,
                "evidence": [
                    {"kind": "研报", "title": "维持买入评级", "rating": "买入", "pub_time": "2026-11-27"}
                ],
            },
            {
                "code": "600004.SH",
                "name": "中性事件",
                "technical_score": 90.0,
                "evidence": [
                    {"kind": "公告", "title": "关于召开临时股东大会的通知", "pub_time": "2026-11-27"}
                ],
            },
        ]
        result = scoring.compare_event_rankings(candidates, now="2026-11-27")
        rows = {row["code"]: row for row in result["rows"]}
        self.assertEqual(len(rows), 4)
        self.assertIsNotNone(result["rank_correlation"])
        self.assertEqual(result["top_n_overlap"], 4)
        # 公告权重上调、新闻权重下调后，公告驱动应超过新闻驱动。
        self.assertGreater(rows["600001.SH"]["event_score_new"], rows["600001.SH"]["event_score_old"])
        self.assertLess(rows["600002.SH"]["event_score_new"], rows["600002.SH"]["event_score_old"])
        self.assertLess(rows["600001.SH"]["rank_new"], rows["600002.SH"]["rank_new"])
        self.assertGreater(rows["600001.SH"]["rank_old"], rows["600002.SH"]["rank_old"])
        self.assertEqual(rows["600001.SH"]["rank_delta"], 1)

    def test_case_strength_definition_and_explicit_overrides(self):
        samples = scoring.load_labeled_samples()
        cases: dict[str, list[dict]] = {}
        for sample in samples:
            cases.setdefault(sample["case_id"], []).append(sample)
        overrides = {
            "c46": 0.9,
            "c47": 0.2,
            "c48": 0.5,
            "c49": -0.9,
            "c50": -0.2,
            "c51": -0.6,
        }
        for case_id, items in cases.items():
            strength = items[0]["case_strength"]
            if case_id in overrides:
                self.assertEqual(strength, overrides[case_id], case_id)
                continue
            expected = items[0]["label"] * sum(item["strength"] for item in items) / 9.0
            self.assertAlmostEqual(strength, expected, places=3, msg=case_id)

    def test_calibration_top_config_matches_committed_constants(self):
        samples = scoring.load_labeled_samples()
        result = scoring.calibrate_event_weights(samples, now="2026-11-28", top_k=1)
        self.assertEqual(result["config"]["type_weights"], scoring.EVENT_TYPE_WEIGHTS)
        self.assertEqual(result["config"]["rating_weight"], scoring.EVENT_RATING_WEIGHT)
        self.assertEqual(result["config"]["policy_bonus"], scoring.EVENT_POLICY_BONUS)
        self.assertEqual(result["metrics"]["item_accuracy"], 0.9869)
        self.assertEqual(result["metrics"]["case_accuracy"], 0.9804)
        # 同分先验固定为等权，且必须是显式参数而非读取当前常量（P1）。
        self.assertEqual(result["prior"], scoring.calibration_prior_params())

    def test_calibration_choice_ignores_current_constants(self):
        """monkeypatch event_scoring_config 返回不同常量时，选择结果不得改变。"""
        samples = scoring.load_labeled_samples()[:18]
        base = scoring.calibrate_event_weights(samples, now="2026-11-28", top_k=1)
        bogus = {
            "version": "bogus",
            "type_weights": {"公告": 0.8, "研报": 0.8, "新闻": 1.0, "政策": 0.8},
            "rating_weight": 0.0,
            "policy_bonus": 0.05,
            "time_decay_days": 45.0,
            "neutral_score": 50.0,
            "default_type_weight": 0.7,
            "positive_threshold": 50.0,
            "negative_threshold": 50.0,
        }
        with patch.object(scoring, "event_scoring_config", return_value=bogus):
            alternative = scoring.calibrate_event_weights(samples, now="2026-11-28", top_k=1)
        self.assertEqual(alternative["config"]["type_weights"], base["config"]["type_weights"])
        self.assertEqual(alternative["config"]["rating_weight"], base["config"]["rating_weight"])
        self.assertEqual(alternative["config"]["policy_bonus"], base["config"]["policy_bonus"])
        self.assertEqual(alternative["prior"], base["prior"])

    def test_labels_are_rule_generated_with_documented_overrides(self):
        """标签来源可审计：item 标签 151/153 与词表规则一致，仅 c17/c36 人工覆盖。"""
        samples = scoring.load_labeled_samples()
        mismatches = []
        for sample in samples:
            pos, neg = scoring.sentiment(sample["title"])
            rule_label = 1 if pos > neg else -1 if neg > pos else 0
            if rule_label != sample["item_label"]:
                mismatches.append((sample["case_id"], sample["kind"]))
        self.assertEqual(sorted(mismatches), [("c17", "新闻"), ("c36", "政策")])
        self.assertEqual(
            len(samples) - len(mismatches),
            scoring.CALIBRATION_LABEL_PROTOCOL["rule_consistent_items"],
        )

    def test_ranking_fixture_reproduces_report_comparison(self):
        scenarios = scoring.load_ranking_scenarios(
            ROOT / "docs/calibration/ranking_comparison_v1.json"
        )
        real = next(item for item in scenarios if item["id"] == "real_batch_20261127")
        result = scoring.compare_event_rankings(
            real["candidates"], now=real["now"], top_n=real["top_n"]
        )
        self.assertEqual(result["rank_correlation"], 0.8)
        self.assertEqual(result["top_n_overlap"], 5)
        rows = {row["code"]: row for row in result["rows"]}
        self.assertEqual(rows["688981.SH"]["rank_old"], 2)
        self.assertEqual(rows["688981.SH"]["rank_new"], 1)
        self.assertAlmostEqual(rows["688981.SH"]["event_score_old"], 76.2)
        self.assertAlmostEqual(rows["688981.SH"]["event_score_new"], 77.5)

        synthetic = next(item for item in scenarios if item["id"] == "synthetic_10")
        shift = scoring.compare_event_rankings(
            synthetic["candidates"], now=synthetic["now"], top_n=synthetic["top_n"]
        )
        self.assertEqual(shift["rank_correlation"], 0.8909)
        self.assertEqual(shift["top_n_overlap"], 4)

    def test_cli_compare_emits_ranking_payload(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = scoring.main(
                [
                    "--compare",
                    str(ROOT / "docs/calibration/ranking_comparison_v1.json"),
                ]
            )
        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(set(payload), {"real_batch_20261127", "synthetic_10"})
        self.assertEqual(payload["real_batch_20261127"]["top_n_overlap"], 5)

    def test_grouped_holdout_runs_on_small_case_set(self):
        samples = scoring.load_labeled_samples()[:6]
        result = scoring.grouped_holdout_event_config(samples, folds=2, now="2026-11-28")
        self.assertEqual(result["folds"], 2)
        self.assertEqual(result["n_items"], 6)
        self.assertEqual(result["n_cases"], 2)
        self.assertIn("legacy", result)
        self.assertEqual(len(result["fold_metrics"]), 2)
        for fold in result["fold_metrics"]:
            self.assertIn("legacy_item_accuracy", fold)
            self.assertIn("legacy_case_accuracy", fold)
            self.assertIn("legacy_case_ic", fold)

        skipped = scoring.grouped_holdout_event_config(samples[:3], folds=2, now="2026-11-28")
        self.assertEqual(skipped["folds"], 0)
        self.assertIn("skipped", skipped)

    def test_full_grouped_holdout_matches_frozen_constants(self):
        """全量 153 条复算留出，防止 CALIBRATION_HOLDOUT 手抄后与实现脱节。"""
        result = scoring.grouped_holdout_event_config(
            scoring.load_labeled_samples(), now="2026-11-28"
        )
        for key in ("folds", "n_items", "n_cases", "item_accuracy", "case_accuracy", "macro_f1"):
            self.assertEqual(result[key], scoring.CALIBRATION_HOLDOUT[key], key)
        self.assertEqual(result["case_ic"], scoring.CALIBRATION_HOLDOUT["case_ic"])
        self.assertEqual(result["item_ic"], scoring.CALIBRATION_HOLDOUT["item_ic"])
        self.assertEqual(
            result["legacy"]["item_accuracy"],
            scoring.CALIBRATION_HOLDOUT["legacy_item_accuracy"],
        )
        self.assertEqual(
            result["legacy"]["case_accuracy"],
            scoring.CALIBRATION_HOLDOUT["legacy_case_accuracy"],
        )
        self.assertEqual(result["legacy"]["case_ic"], scoring.CALIBRATION_HOLDOUT["legacy_case_ic"])
        self.assertEqual(sum(fold["test_items"] for fold in result["fold_metrics"]), 153)
        self.assertEqual(result["prior"], scoring.calibration_prior_params())
        for fold in result["fold_metrics"]:
            self.assertGreaterEqual(fold["item_accuracy"], fold["legacy_item_accuracy"])
            self.assertGreaterEqual(fold["case_accuracy"], fold["legacy_case_accuracy"])
        fold4 = next(fold for fold in result["fold_metrics"] if fold["fold"] == 4)
        self.assertEqual(fold4["item_accuracy"], fold4["legacy_item_accuracy"])
        self.assertEqual(fold4["case_accuracy"], fold4["legacy_case_accuracy"])
        # fold4 在训练 case 上选出的配置不同于全样本常量，证明留出折未被全样本常量污染。
        self.assertNotEqual(fold4["selected"]["type_weights"], scoring.EVENT_TYPE_WEIGHTS)

    def test_ranking_scenario_loader_rejects_invalid_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ranking.json"
            path.write_text('{"scenarios": []}', encoding="utf-8")
            with self.assertRaises(ValueError):
                scoring.load_ranking_scenarios(path)
            path.write_text('{"scenarios": [{"id": "x"}]}', encoding="utf-8")
            with self.assertRaises(ValueError):
                scoring.load_ranking_scenarios(path)

    def test_score_events_handles_empty_and_malformed_evidence(self):
        score, stats = scoring.score_events([])
        self.assertEqual(score, 50.0)
        self.assertEqual(stats["n"], 0)

        score, stats = scoring.score_events(
            [
                {"kind": "公告", "title": "", "pub_time": "not-a-date", "rating": "未知评级"},
                {"kind": "未知类型", "title": "公司公告", "pub_time": None},
                {"kind": "研报", "title": "公司公告", "rating": "未知评级", "pub_time": "2026-11-28"},
            ],
            now="2026-11-28",
        )
        self.assertEqual(stats["n"], 3)
        self.assertGreaterEqual(score, 0.0)
        self.assertLessEqual(score, 100.0)

    def test_unknown_event_kind_uses_legacy_default_weight(self):
        """未知类型沿用 legacy 0.7；以双事件加权均值验证，单事件会抵消权重。"""
        self.assertEqual(scoring.EVENT_DEFAULT_TYPE_WEIGHT, 0.7)
        evidence = [
            {"kind": "未知类型", "title": "公司业绩预增", "pub_time": "2026-11-28"},
            {"kind": "公告", "title": "公司业绩预减", "pub_time": "2026-11-28"},
        ]
        score, _ = scoring.score_events(evidence, now="2026-11-28")
        expected = (0.7 * 100.0 + 1.2 * 0.0) / (0.7 + 1.2)
        self.assertEqual(score, round(expected, 1))

    def test_calibration_grid_selects_config_from_samples(self):
        samples = scoring.load_labeled_samples()[:12]
        result = scoring.calibrate_event_weights(samples, now="2026-11-28", top_k=1)
        self.assertEqual(result["grid_points"], 648)
        self.assertEqual(len(result["top"]), 1)
        self.assertIn("item_accuracy", result["metrics"])
        self.assertIn("公告", result["config"]["type_weights"])

    def test_label_loader_rejects_invalid_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "labels.csv"
            path.write_text(
                "case_id,label,case_strength,item_label,kind,title,rating,strength\n"
                "c1,2,1.0,1,公告,公司签订重大合同,,1.0\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                scoring.load_labeled_samples(path)

    def test_cli_emits_auditable_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "labels.csv"
            path.write_text(
                "case_id,label,case_strength,item_label,kind,title,rating,strength\n"
                "c1,1,1.0,1,公告,公司签订重大合同,,1.0\n"
                "c1,1,1.0,0,公告,公司召开股东大会,,1.0\n"
                "c1,1,1.0,-1,公告,公司业绩预减,,1.0\n",
                encoding="utf-8",
            )
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = scoring.main(["--labels", str(path), "--now", "2026-11-28"])

        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload["samples"], 3)
        self.assertEqual(payload["method"], "synthetic_labels_grid_search")
        self.assertEqual(payload["prior"], scoring.calibration_prior_params())
        self.assertEqual(payload["label_protocol"]["annotators"], 1)
        selected = payload["selected"]["type_weights"]
        self.assertEqual(set(selected), set(scoring.EVENT_TYPE_WEIGHTS))
        self.assertTrue(all(0.0 < float(value) <= 1.2 for value in selected.values()))
        self.assertIn("legacy", payload)
        self.assertIn("calibrated", payload)


class PortfolioLayerTests(unittest.TestCase):
    """plan-20261128-003：约束型组合层的权重、约束、换手成本与可复现证据。"""

    @staticmethod
    def _holdings(
        n: int,
        *,
        betas: list[float] | None = None,
        industries: list[str] | None = None,
        vols: list[float] | None = None,
        total_mv: float | None = 1_000_000.0,
    ) -> list[dict]:
        return [
            {
                "code": f"{index:06d}.SZ",
                "name": f"股票{index}",
                "industry": industries[index] if industries else f"行业{index}",
                "total_mv": total_mv,
                "vol": vols[index] if vols else 0.20,
                "beta": betas[index] if betas else 1.0,
            }
            for index in range(n)
        ]

    def test_single_name_cap_clips_and_leaves_cash(self):
        block = recommend.build_portfolio(self._holdings(4))
        weights = [row["weight"] for row in block["weights"]]
        self.assertAlmostEqual(max(weights), 0.2, places=6)
        self.assertAlmostEqual(sum(weights), 0.8, places=6)
        self.assertAlmostEqual(block["exposures"]["after"]["cash"], 0.2, places=6)
        self.assertTrue(block["constraints"]["binding"]["single_name"])
        self.assertEqual(block["constraints"]["status"]["cash"], "constraints_bind")

    def test_equal_weight_inside_cap_keeps_full_investment(self):
        block = recommend.build_portfolio(self._holdings(10))
        weights = [row["weight"] for row in block["weights"]]
        self.assertAlmostEqual(sum(weights), 1.0, places=6)
        self.assertAlmostEqual(max(weights), 0.1, places=6)
        self.assertFalse(any(block["constraints"]["binding"].values()))
        self.assertFalse(block["constraints"]["binding"]["vol_target"])
        self.assertIn(
            "未触发（等权组合本身满足全部上限与波动率目标）",
            recommend._portfolio_markdown(block),
        )

    def test_industry_cap_binds(self):
        block = recommend.build_portfolio(self._holdings(4, industries=["银行"] * 4))
        after = block["exposures"]["after"]
        self.assertAlmostEqual(after["industries"]["银行"], 0.4, places=6)
        self.assertAlmostEqual(after["gross"], 0.4, places=6)
        self.assertAlmostEqual(after["cash"], 0.6, places=6)
        self.assertTrue(block["constraints"]["binding"]["industry"])

    def test_small_cap_bucket_caps_gross(self):
        block = recommend.build_portfolio(self._holdings(6, total_mv=300_000.0))
        after = block["exposures"]["after"]
        self.assertEqual(after["cap_buckets"], {"small": 0.3})
        self.assertAlmostEqual(after["gross"], 0.3, places=6)
        self.assertTrue(block["constraints"]["binding"]["market_cap"])

    def test_beta_band_transfer_lands_inside_band(self):
        betas = [0.6, 0.7, 0.8, 0.9, 1.6, 1.7, 1.8, 1.9]
        block = recommend.build_portfolio(self._holdings(8, betas=betas))
        after = block["exposures"]["after"]
        self.assertAlmostEqual(after["beta"], 1.2, places=6)
        self.assertEqual(block["constraints"]["status"]["beta"], "ok")
        self.assertAlmostEqual(after["gross"], 1.0, places=6)

    def test_beta_band_marks_relaxed_when_cap_blocks_it(self):
        betas = [1.0, 1.2, 1.4, 1.6, 1.8, 2.0]
        block = recommend.build_portfolio(self._holdings(6, betas=betas))
        self.assertEqual(block["constraints"]["status"]["beta"], "relaxed")
        self.assertGreater(block["exposures"]["after"]["beta"], 1.2)

    def test_vol_target_scales_gross_down_without_leverage(self):
        block = recommend.build_portfolio(self._holdings(5, vols=[0.5] * 5))
        after = block["exposures"]["after"]
        self.assertLess(block["volatility"]["scale"], 1.0)
        self.assertAlmostEqual(after["vol"], 0.15, places=6)
        self.assertAlmostEqual(after["gross"], 0.670820, places=6)
        self.assertAlmostEqual(after["cash"], 0.329180, places=5)
        self.assertTrue(block["constraints"]["binding"]["vol_target"])
        self.assertEqual(block["constraints"]["status"]["vol_target"], "binding")
        markdown = recommend._portfolio_markdown(block)
        self.assertIn("触发", markdown)
        self.assertIn("波动率目标", markdown)

    def test_turnover_cap_hits_but_hard_caps_win(self):
        previous = {"000000.SZ": 0.5, "000001.SZ": 0.5}
        block = recommend.build_portfolio(self._holdings(5), previous_weights=previous)
        turnover = block["turnover"]
        self.assertTrue(turnover["capped"])
        self.assertTrue(turnover["forced_by_constraints"])
        self.assertEqual(turnover["status"], "relaxed")
        self.assertGreater(turnover["one_way"], turnover["max_turnover"])
        self.assertAlmostEqual(
            turnover["cost_pct"],
            round(turnover["traded_notional"] * turnover["cost_bps"] / 10_000.0, 6),
            places=6,
        )
        weights = [row["weight"] for row in block["weights"]]
        self.assertLessEqual(max(weights), 0.2 + 1e-9)
        self.assertAlmostEqual(sum(weights), 1.0, places=6)

    def test_turnover_blend_stays_inside_caps(self):
        previous = {f"{index:06d}.SZ": 0.2 for index in range(5)}
        block = recommend.build_portfolio(self._holdings(10), previous_weights=previous)
        turnover = block["turnover"]
        self.assertTrue(turnover["capped"])
        self.assertFalse(turnover["forced_by_constraints"])
        self.assertEqual(turnover["status"], "capped")
        self.assertAlmostEqual(turnover["one_way"], 0.3, places=6)
        self.assertAlmostEqual(turnover["blend_alpha"], 0.6, places=6)
        weights = [row["weight"] for row in block["weights"]]
        self.assertLessEqual(max(weights), 0.2 + 1e-9)

    def test_turnover_without_previous_uses_cash_basis(self):
        block = recommend.build_portfolio(self._holdings(5))
        turnover = block["turnover"]
        self.assertEqual(turnover["basis"], "cash")
        self.assertEqual(turnover["basis_source"], "cash")
        self.assertFalse(turnover["capped"])
        self.assertAlmostEqual(turnover["one_way"], 0.5, places=6)
        self.assertEqual(turnover["status"], "ok")

    def test_previous_names_outside_topn_are_sold(self):
        block = recommend.build_portfolio(
            self._holdings(5), previous_weights={"999999.SZ": 1.0}
        )
        turnover = block["turnover"]
        self.assertEqual(turnover["dropped_codes"], ["999999.SZ"])
        self.assertGreater(turnover["one_way"], 0.5)
        self.assertEqual(turnover["status"], "relaxed")
        self.assertAlmostEqual(
            sum(row["weight"] for row in block["weights"]), 0.3, places=6
        )

    def test_replay_reproduces_digest_and_weights(self):
        block = recommend.build_portfolio(
            self._holdings(6, betas=[0.8, 0.9, 1.0, 1.1, 1.3, 1.5]),
            params={"max_turnover": 0.2},
            previous_weights={"000000.SZ": 0.4, "000001.SZ": 0.3},
        )
        replayed = recommend.replay_portfolio(block)
        self.assertEqual(replayed["digest"], block["digest"])
        self.assertEqual(
            [row["weight"] for row in replayed["weights"]],
            [row["weight"] for row in block["weights"]],
        )

    def test_weights_keep_topn_order_and_ranks(self):
        holdings = self._holdings(6)
        holdings[0], holdings[3] = holdings[3], holdings[0]
        block = recommend.build_portfolio(holdings)
        self.assertEqual(
            [row["code"] for row in block["weights"]],
            [item["code"] for item in holdings],
        )
        self.assertEqual([row["rank"] for row in block["weights"]], [1, 2, 3, 4, 5, 6])

    def test_missing_market_cap_and_beta_degrade_explicitly(self):
        block = recommend.build_portfolio(
            [{"code": "600000.SH", "name": "浦发银行", "industry": "银行"}]
        )
        constraints = block["constraints"]
        self.assertEqual(constraints["status"]["market_cap"], "unavailable")
        # 完全拿不到 beta：明确记为 unavailable（不是 partial / 更不是按 1.0 顶替）。
        self.assertEqual(constraints["status"]["beta"], "unavailable")
        self.assertIsNone(constraints["beta_portfolio"])
        self.assertIn("未做 beta 校验", recommend._portfolio_markdown(block, level=2))
        self.assertEqual(constraints["cap_unknown"], ["600000.SH"])
        self.assertEqual(constraints["beta_missing"], ["600000.SH"])
        self.assertAlmostEqual(block["exposures"]["after"]["gross"], 0.2, places=6)

    def test_no_mean_variance_optimizer_imported(self):
        source = (ROOT / "astock" / "recommend.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.append(node.module or "")
        forbidden = [
            name
            for name in imported
            if "scipy" in name or "cvxpy" in name or "optimize" in name or "riskfolio" in name
        ]
        self.assertEqual(forbidden, [])
        self.assertNotIn("mean_variance", source)
        self.assertIn("不使用均值方差或风险平价优化器", source)

    def test_portfolio_nav_is_static_weight_index(self):
        dates = pd.bdate_range("2026-11-02", periods=4)
        frames = {
            "000000.SZ": pd.DataFrame({"trade_date": dates, "close": [10.0, 11.0, 11.0, 12.1]}),
            "000001.SZ": pd.DataFrame({"trade_date": dates, "close": [20.0, 18.0, 18.0, 17.1]}),
        }
        nav = recommend.portfolio_nav(
            {"000000.SZ": 0.6, "000001.SZ": 0.4}, frames, lookback=10
        )
        self.assertEqual(nav["basis"], "static_weight_index")
        self.assertEqual(len(nav["points"]), 3)
        self.assertAlmostEqual(nav["points"][0]["portfolio"], 1.02, places=6)
        self.assertAlmostEqual(nav["points"][0]["baseline"], 1.0, places=6)
        # 逐日按静态权重加总收益：0.02、0、0.04 → 累计 1.0608。
        self.assertAlmostEqual(nav["points"][2]["portfolio"], 1.0608, places=6)
        self.assertAlmostEqual(nav["portfolio_total"], 0.0608, places=6)

    def test_build_run_portfolio_ties_weights_and_nav_to_one_run(self):
        dates = pd.bdate_range("2026-09-01", periods=40)
        daily_map = {
            f"{index:06d}.SZ": pd.DataFrame(
                {
                    "trade_date": dates,
                    "close": [10.0 + 0.01 * index * step + 0.05 * step for step in range(40)],
                }
            )
            for index in range(3)
        }
        rows = [
            {"code": code, "name": f"股票{index}", "industry": f"行业{index}"}
            for index, code in enumerate(daily_map)
        ]
        with (
            patch.object(recommend, "_market_caps", return_value=({}, "unavailable")),
            patch.object(
                recommend,
                "_previous_weights_detail",
                return_value=(None, None, None, "missing", None),
            ),
            patch.object(recommend, "_index_returns", return_value=None),
        ):
            block = recommend.build_run_portfolio(rows, daily_map, "2026-11-06", "rec_pf")
        self.assertEqual(block["run_id"], "rec_pf")
        self.assertEqual(block["data_as_of"], "2026-11-06")
        self.assertEqual(block["constraints"]["status"]["market_cap"], "unavailable")
        self.assertEqual(block["constraints"]["status"]["benchmark"], "unavailable")
        weights = {row["code"]: float(row["weight"]) for row in block["weights"]}
        self.assertAlmostEqual(sum(weights.values()), 0.6, places=6)
        same = recommend.portfolio_nav(weights, daily_map, lookback=60)
        self.assertEqual(
            [point["portfolio"] for point in same["points"]],
            [point["portfolio"] for point in block["nav"]["points"]],
        )

    def test_saved_run_persists_portfolio_and_view_traces_same_run(self):
        block = recommend.build_portfolio(self._holdings(5))
        block["run_id"] = "rec_portfolio"
        block["data_as_of"] = "2026-11-06"
        rows = [
            _row(code=row["code"], name=row["name"], industry=row["industry"])
            for row in block["weights"]
        ]
        with (
            tempfile.TemporaryDirectory() as tmp, patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            _, json_path = recommend._save(
                rows,
                "震荡",
                {},
                {},
                "2026-11-06",
                "2026-11-09",
                "rec_portfolio",
                "2026-11-06T18:00:00",
                portfolio=block,
            )
            payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
            view = recommend.portfolio_view_markdown("rec_portfolio")
            latest = recommend.portfolio_view_markdown(None)
        self.assertEqual(payload["portfolio"]["digest"], block["digest"])
        self.assertEqual(payload["portfolio"]["run_id"], "rec_portfolio")
        self.assertIn("rec_portfolio", view)
        self.assertIn(block["digest"], view)
        self.assertIn("约束前后对比", view)
        self.assertIn("不使用均值方差/风险平价优化器", view)
        self.assertIn("rec_portfolio", latest)
        replayed = recommend.replay_portfolio(payload["portfolio"])
        self.assertEqual(replayed["digest"], block["digest"])

    def test_ui_portfolio_view_matches_persisted_run(self):
        from astock import recommend_ui

        block = recommend.build_portfolio(self._holdings(5))
        rows = [
            _row(code=row["code"], name=row["name"], industry=row["industry"])
            for row in block["weights"]
        ]
        with (
            tempfile.TemporaryDirectory() as tmp, patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            recommend._save(
                rows,
                "震荡",
                {},
                {},
                "2026-11-06",
                "2026-11-09",
                "rec_ui_pf",
                "2026-11-06T18:00:00",
                portfolio=block,
            )
            view = recommend_ui.load_portfolio("rec_ui_pf")
            empty = recommend_ui.load_portfolio("")
        self.assertIn("组合层（约束型）", view)
        self.assertIn("约束前后对比", view)
        self.assertIn(block["digest"], view)
        self.assertIn("组合层（约束型）", empty)

    def test_missing_vol_is_reported_as_unavailable_not_zero(self):
        block = recommend.build_portfolio(
            [{"code": "600000.SH", "name": "浦发银行", "industry": "银行"}]
        )
        after = block["exposures"]["after"]
        self.assertIsNone(after["vol"])
        self.assertEqual(after["risk_model"], "unavailable")
        constraints = block["constraints"]
        self.assertEqual(constraints["status"]["vol_target"], "unavailable")
        self.assertEqual(constraints["vol_missing"], ["600000.SH"])
        text = recommend._portfolio_markdown(block, level=2)
        self.assertIn("未做波动率目标校验", text)
        self.assertIn("年化波动率 | — | —", text)

    def test_partial_vol_missing_is_flagged_as_lower_bound(self):
        holdings = self._holdings(2, vols=[0.20, 0.20])
        holdings[1]["vol"] = None
        block = recommend.build_portfolio(holdings)
        after = block["exposures"]["after"]
        self.assertEqual(after["risk_model"], "partial")
        self.assertEqual(after["vol_missing"], ["000001.SZ"])
        # 仅按可用个票估算：0.2（单票上限）× 0.20 = 0.04，属于下界；缺失票不能当 0 报成正常值。
        self.assertAlmostEqual(after["vol"], 0.04, places=6)
        self.assertEqual(block["constraints"]["status"]["vol_target"], "partial")
        text = recommend._portfolio_markdown(block, level=2)
        self.assertIn("按可用个票估算（下界）", text)

    def test_replay_restores_partial_nan_covariance(self):
        holdings = self._holdings(3, vols=[0.2, 0.3, 0.25])
        codes = [item["code"] for item in holdings]
        matrix = pd.DataFrame(
            [
                [0.04, 0.01, 0.02],
                [0.01, 0.09, 0.03],
                [0.02, float("nan"), 0.0625],
            ],
            index=codes,
            columns=codes,
        )
        block = recommend.build_portfolio(holdings, cov=matrix)
        self.assertEqual(block["exposures"]["after"]["risk_model"], "diagonal")
        self.assertIsNone(block["inputs"]["cov"][codes[2]][codes[1]])
        replayed = recommend.replay_portfolio(block)
        self.assertEqual(replayed["digest"], block["digest"])
        self.assertEqual(
            [row["weight"] for row in replayed["weights"]],
            [row["weight"] for row in block["weights"]],
        )
        self.assertEqual(
            replayed["exposures"]["after"]["vol"], block["exposures"]["after"]["vol"]
        )
        self.assertEqual(
            replayed["constraints"]["status"]["vol_target"],
            block["constraints"]["status"]["vol_target"],
        )

    def test_industry_and_small_caps_hold_together(self):
        # 行业 B 的三只小市值股票同时受行业上限与小市值档上限约束：
        # 裁剪释放的权重不能被塞回已满的行业 A，否则会静默撑破行业上限。
        holdings = self._holdings(5, industries=["A", "A", "B", "B", "B"])
        for index in (2, 3, 4):
            holdings[index]["total_mv"] = 300_000.0
        block = recommend.build_portfolio(holdings)
        constraints = block["constraints"]
        after = block["exposures"]["after"]
        self.assertEqual(constraints["breaches"], [])
        self.assertEqual(constraints["status"]["hard_caps"], "ok")
        self.assertLessEqual(after["industries"]["A"], 0.4 + 1e-6)
        self.assertLessEqual(after["industries"]["B"], 0.4 + 1e-6)
        self.assertLessEqual(after["cap_buckets"]["small"], 0.3 + 1e-6)
        self.assertAlmostEqual(after["gross"], 0.7, places=6)

    def test_vol_and_covariance_follow_vol_lookback(self):
        dates = pd.bdate_range("2026-08-03", periods=60)
        closes = [10.0 * (1.002**step) for step in range(40)]
        closes += [closes[-1] * (1.01 ** (step - 39)) for step in range(40, 60)]
        daily_map = {"000000.SZ": pd.DataFrame({"trade_date": dates, "close": closes})}
        rows = [{"code": "000000.SZ", "name": "股票0", "industry": "行业0"}]
        seen: dict[str, int] = {}

        def _fake_cov(series_map, lookback):
            seen["cov"] = int(lookback)
            return None

        def _fake_index(as_of, lookback):
            seen["index"] = int(lookback)
            return None

        with (
            patch.object(recommend, "_covariance", _fake_cov),
            patch.object(recommend, "_index_returns", _fake_index),
            patch.object(recommend, "_market_caps", return_value=({}, "unavailable")),
            patch.object(
                recommend,
                "_previous_weights_detail",
                return_value=(None, None, None, "missing", None),
            ),
        ):
            block = recommend.build_run_portfolio(
                rows,
                daily_map,
                "2026-11-06",
                "rec_lookback",
                params={"vol_lookback": 20, "beta_lookback": 120},
            )
        self.assertEqual(seen["cov"], 20)
        self.assertEqual(seen["index"], 120)
        returns = pd.Series(closes).pct_change().dropna().tail(20)
        expected = float(returns.std(ddof=1) * math.sqrt(252))
        self.assertAlmostEqual(block["weights"][0]["vol"], expected, places=5)

    def test_turnover_basis_records_previous_run_and_ignores_mtime(self):
        with (
            tempfile.TemporaryDirectory() as tmp, patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            for run_id, as_of in (
                ("rec_20261101T000000_aaaaaaaa", "2026-11-01"),
                ("rec_20261102T000000_bbbbbbbb", "2026-11-02"),
            ):
                block = recommend.build_portfolio(self._holdings(3))
                block["run_id"] = run_id
                block["data_as_of"] = as_of
                rows = [
                    _row(code=row["code"], name=row["name"], industry=row["industry"])
                    for row in block["weights"]
                ]
                recommend._save(
                    rows,
                    "震荡",
                    {},
                    {},
                    as_of,
                    as_of,
                    run_id,
                    f"{as_of}T18:00:00",
                    portfolio=block,
                )
            paths = list(Path(tmp).glob("recommend_*.json"))
            self.assertEqual(len(paths), 2)
            older = next(
                path
                for path in paths
                if json.loads(path.read_text(encoding="utf-8"))["run_id"]
                == "rec_20261101T000000_aaaaaaaa"
            )
            # 打乱 mtime：若按文件时间排序就会取错批次。
            os.utime(older, (time.time() + 10_000, time.time() + 10_000))
            weights, previous_run_id, previous_data_as_of = recommend._previous_weights(
                "rec_20261103T000000_cccccccc"
            )
        self.assertTrue(weights)
        self.assertEqual(previous_run_id, "rec_20261102T000000_bbbbbbbb")
        self.assertEqual(previous_data_as_of, "2026-11-02")

    def test_build_run_portfolio_records_previous_run_for_turnover(self):
        daily_map = {
            f"{index:06d}.SZ": pd.DataFrame(
                {
                    "trade_date": pd.bdate_range("2026-09-01", periods=40),
                    "close": [10.0 + 0.1 * step for step in range(40)],
                }
            )
            for index in range(2)
        }
        rows = [
            {"code": code, "name": f"股票{index}", "industry": f"行业{index}"}
            for index, code in enumerate(daily_map)
        ]
        previous = {"000000.SZ": 0.6, "000001.SZ": 0.4}
        with (
            patch.object(recommend, "_market_caps", return_value=({}, "unavailable")),
            patch.object(recommend, "_index_returns", return_value=None),
            patch.object(
                recommend,
                "_previous_weights_detail",
                return_value=(previous, "rec_prev", "2026-11-05", "ledger", None),
            ),
        ):
            block = recommend.build_run_portfolio(rows, daily_map, "2026-11-06", "rec_next")
        turnover = block["turnover"]
        self.assertTrue(turnover["previous_available"])
        self.assertEqual(turnover["previous_run_id"], "rec_prev")
        self.assertEqual(turnover["previous_data_as_of"], "2026-11-05")
        self.assertEqual(turnover["basis_source"], "ledger")
        self.assertEqual(block["inputs"]["previous_run_id"], "rec_prev")
        self.assertEqual(block["inputs"]["previous_data_as_of"], "2026-11-05")
        replayed = recommend.replay_portfolio(block)
        self.assertEqual(replayed["turnover"]["previous_run_id"], "rec_prev")

    def test_missing_beta_is_skipped_and_zero_stays_zero(self):
        block = recommend.build_portfolio(self._holdings(3, betas=[0.0, 1.0, 1.0]))
        self.assertAlmostEqual(block["exposures"]["after"]["beta"], 2.0 / 3.0, places=6)
        holdings = self._holdings(3, betas=[0.0, 1.0, 1.0])
        holdings[2]["beta"] = None
        block = recommend.build_portfolio(holdings)
        self.assertAlmostEqual(block["exposures"]["after"]["beta"], 0.5, places=6)
        self.assertEqual(block["constraints"]["beta_missing"], ["000002.SZ"])
        # 区间内但缺 beta：状态 partial，报告说明缺失者不参与 beta 计算。
        in_band = self._holdings(3, betas=[0.9, 1.0, 1.0])
        in_band[2]["beta"] = None
        in_band_block = recommend.build_portfolio(in_band)
        self.assertEqual(in_band_block["constraints"]["status"]["beta"], "partial")
        text = recommend._portfolio_markdown(in_band_block, level=2)
        self.assertIn("不参与组合 beta", text)
        self.assertNotIn("按 beta=1.0 参与计算", text)

    def test_missing_beta_name_does_not_move_on_shift(self):
        # 只平移有 beta 的个票：缺失 beta 的权重必须原样保留，与报告口径一致。
        weights = {"A": 0.1, "B": 0.4, "C": 0.2, "M": 0.2}
        betas = {"A": 0.3, "B": 1.8, "C": 1.5, "M": None}
        shifted = recommend._shift_beta(weights, betas, 0.8, 1.2, 0.5)
        self.assertAlmostEqual(shifted["M"], 0.2, places=9)
        self.assertGreater(shifted["A"], 0.1)
        self.assertLess(shifted["B"], 0.4)
        self.assertAlmostEqual(sum(shifted.values()), sum(weights.values()), places=9)
        self.assertLessEqual(recommend._weighted_beta(shifted, betas), 1.2 + 1e-9)

    def test_beta_status_discloses_relaxed_and_missing(self):
        # beta 缺失不能把“已越出目标区间”掩盖成 partial。
        holdings = self._holdings(3, betas=[0.0, 1.0, None])
        block = recommend.build_portfolio(holdings)
        status = block["constraints"]["status"]
        self.assertEqual(status["beta"], "relaxed")
        self.assertFalse(block["constraints"]["beta_in_band"])
        self.assertAlmostEqual(block["constraints"]["beta_portfolio"], 0.5, places=6)
        text = recommend._portfolio_markdown(block, level=2)
        self.assertIn("缺少 beta 历史", text)
        self.assertIn("未能落在目标区间", text)
        self.assertIn("组合 beta 0.50", text)

    def test_cov_snapshot_covers_all_holdings_for_replay(self):
        # cov 只覆盖部分个票（新股/停牌没有 20 个收益）时，快照仍须是完整矩阵：
        # 否则 replay 会把“整行 null”补出来，digest 与权重就不可复现。
        holdings = self._holdings(3, vols=[0.2, 0.3, 0.25])
        codes = [item["code"] for item in holdings]
        matrix = pd.DataFrame(
            [[0.04, 0.01], [0.01, 0.09]],
            index=codes[:2],
            columns=codes[:2],
        )
        block = recommend.build_portfolio(holdings, cov=matrix)
        self.assertEqual(list(block["inputs"]["cov"]), codes)
        self.assertIsNone(block["inputs"]["cov"][codes[2]][codes[0]])
        self.assertEqual(block["constraints"]["status"]["risk_model"], "diagonal")
        replayed = recommend.replay_portfolio(block)
        self.assertEqual(replayed["digest"], block["digest"])
        self.assertEqual(
            [row["weight"] for row in replayed["weights"]],
            [row["weight"] for row in block["weights"]],
        )
        self.assertEqual(
            replayed["exposures"]["after"]["vol"], block["exposures"]["after"]["vol"]
        )

    def test_same_block_receivers_share_block_room(self):
        # 两个接收方同属一个 block：释放的权重超过该 block 余量时不能各拿一份全额余量。
        weights = {"S1": 0.4, "S2": 0.4, "M1": 0.2, "M2": 0.0}
        group_of = {"S1": "g", "S2": "g", "M1": "m", "M2": "m"}
        block_of = {"S1": "a", "S2": "a", "M1": "blk", "M2": "blk"}
        out = recommend._cap_groups(
            weights,
            group_of,
            {"g": 0.4},
            0.5,
            block_of=block_of,
            block_caps={"blk": 0.3},
        )
        self.assertAlmostEqual(out["S1"] + out["S2"], 0.4, places=9)
        self.assertLessEqual(out["M1"] + out["M2"], 0.3 + 1e-9)

    def test_turnover_basis_ignores_future_and_backfilled_runs(self):
        run_ids = {
            index: f"rec_202601{46 - index:02d}T000000_{index:08x}" for index in range(1, 46)
        }
        with (
            tempfile.TemporaryDirectory() as tmp, patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            for index, run_id in run_ids.items():
                path = Path(tmp) / f"recommend_{index:04d}.json"
                payload = {
                    "run_id": run_id,
                    "data_as_of": f"2026-01{index:02d}",
                    "portfolio": {"weights": [{"code": "000001.SZ", "weight": index / 100}]},
                }
                path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                ledger.save_run(payload, json_path=str(path))
            # 未来批次：JSON 存在但没有台账行，不得成为基准。
            (Path(tmp) / "recommend_orphan.json").write_text(
                json.dumps(
                    {
                        "run_id": "rec_20991231T000000_orphan",
                        "data_as_of": "2099-12-31",
                        "portfolio": {"weights": [{"code": "000001.SZ", "weight": 0.9}]},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            # 回填批次：run_id 落在 run_ids[1] 与当前批次之间，台账能选中，
            # 必须由 source 过滤显式跳过；否则它会以 0.95 权重成为基准。
            backfill_id = "rec_20260150T000000_backfill"
            backfill_path = Path(tmp) / "recommend_backfill.json"
            backfill_payload = {
                "run_id": backfill_id,
                "data_as_of": "2099-01-01",
                "source": "backfill_technical",
                "portfolio": {"weights": [{"code": "000001.SZ", "weight": 0.95}]},
            }
            backfill_path.write_text(
                json.dumps(backfill_payload, ensure_ascii=False), encoding="utf-8"
            )
            ledger.save_run(backfill_payload, json_path=str(backfill_path))
            weights, previous_run_id, previous_data_as_of = recommend._previous_weights(
                "rec_20260199T000000_current0"
            )
        self.assertEqual(previous_run_id, run_ids[1])
        self.assertEqual(previous_data_as_of, "2026-0101")
        self.assertAlmostEqual(weights["000001.SZ"], 0.01, places=9)

    def test_previous_weights_reads_ledger_path_not_recommend_dir(self):
        with (
            tempfile.TemporaryDirectory() as tmp, patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            archive = Path(tmp) / "archive"
            archive.mkdir()
            old_id = "rec_20261101T000000_aaaaaaaa"
            archived = archive / "archived.json"
            archived.write_text(
                json.dumps(
                    {
                        "run_id": old_id,
                        "data_as_of": "2026-11-01",
                        "portfolio": {"weights": [{"code": "000001.SZ", "weight": 0.4}]},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            ledger.save_run(
                {
                    "run_id": old_id,
                    "data_as_of": "2026-11-01",
                    "portfolio": {"weights": [{"code": "000001.SZ", "weight": 0.4}]},
                },
                json_path=str(archived),
            )
            # 推荐目录里的孤儿 JSON 权重更“新”，旧实现会误选它。
            (Path(tmp) / "recommend_orphan.json").write_text(
                json.dumps(
                    {
                        "run_id": "rec_20261102T000000_orphan",
                        "data_as_of": "2026-11-02",
                        "portfolio": {"weights": [{"code": "000001.SZ", "weight": 0.9}]},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            weights, previous_run_id, previous_data_as_of = recommend._previous_weights(
                "rec_20261103T000000_current0"
            )
        self.assertEqual(previous_run_id, old_id)
        self.assertEqual(previous_data_as_of, "2026-11-01")
        self.assertAlmostEqual(weights["000001.SZ"], 0.4, places=9)

    def test_previous_weights_reports_missing_and_unavailable(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            missing = recommend._previous_weights_detail(
                "rec_20261103T000000_current0"
            )
            self.assertEqual(missing[:3], (None, None, None))
            self.assertEqual(missing[3], "missing")
            self.assertIsNone(missing[4])
            with patch.object(
                recommend, "transaction", side_effect=RuntimeError("db locked")
            ):
                unavailable = recommend._previous_weights_detail(
                    "rec_20261103T000000_current0"
                )
        self.assertEqual(unavailable[:3], (None, None, None))
        self.assertEqual(unavailable[3], "unavailable")
        self.assertIn("db locked", unavailable[4] or "")

    def test_portfolio_markdown_distinguishes_missing_and_unavailable_basis(self):
        holdings = [
            {
                "code": "000001.SZ",
                "name": "股票一",
                "industry": "银行",
                "total_mv": 1e7,
                "vol": 0.2,
                "beta": 1.0,
            },
            {
                "code": "000002.SZ",
                "name": "股票二",
                "industry": "医药",
                "total_mv": 1e7,
                "vol": 0.2,
                "beta": 1.0,
            },
        ]
        missing = recommend.build_portfolio(holdings, basis_source="missing")
        missing_md = recommend._portfolio_markdown(missing)
        self.assertIn("上一批次权重：无", missing_md)
        self.assertNotIn("台账不可用", missing_md)
        unavailable = recommend.build_portfolio(
            holdings,
            basis_source="unavailable",
            basis_error="RuntimeError: db locked",
        )
        unavailable_md = recommend._portfolio_markdown(unavailable)
        self.assertIn("上一批次权重：台账不可用", unavailable_md)
        self.assertIn("RuntimeError: db locked", unavailable_md)
        self.assertEqual(
            unavailable["turnover"]["basis_error"], "RuntimeError: db locked"
        )

    def test_index_and_caps_contract_errors_are_not_swallowed(self):
        with (
            patch.object(
                recommend,
                "load_index_daily",
                side_effect=contracts.ContractError("IndexDaily", "缺少 close"),
            ),
            self.assertRaises(contracts.ContractError),
        ):
            recommend._index_returns("2026-11-06", 60)
        with (
            patch(
                "astock.pit._caps_on",
                side_effect=contracts.ContractError("MarketCap", "缺少 total_mv"),
            ),
            self.assertRaises(contracts.ContractError),
        ):
            recommend._market_caps("2026-11-06")

    def _generate(self, *, fail_portfolio: bool, caps_contract_error: bool = False):
        """跑一次真实 generate_recommendation：组合层成功/失败两条路径。"""
        codes = ["000001.SZ", "000002.SZ", "000003.SZ"]
        closes = [10.0 + 0.1 * step for step in range(80)]
        frame = pd.DataFrame(
            {
                "trade_date": pd.bdate_range(end="2026-11-27", periods=80),
                "open": closes,
                "high": [value + 0.5 for value in closes],
                "low": [value - 0.5 for value in closes],
                "close": closes,
                "vol": [1000] * 80,
                "amount": [10000] * 80,
            }
        )
        daily_map = dict.fromkeys(codes, frame)
        basic = pd.DataFrame(
            {
                "ts_code": codes,
                "name": ["股票一", "股票二", "股票三"],
                "industry": ["行业一", "行业二", "行业三"],
            }
        )
        cal = pd.DataFrame(
            {
                "cal_date": pd.bdate_range("2026-09-01", "2026-12-01"),
                "is_open": [1] * len(pd.bdate_range("2026-09-01", "2026-12-01")),
            }
        )
        score = {
            "technical_score": 80.0,
            "close": 10.2,
            "ret20": 0.1,
            "ret60": 0.2,
            "rsi": 50.0,
            "vol_ratio": 1.0,
            "atr_pct": 0.02,
            "drawdown": -0.05,
            "trend": "up",
        }
        empty = pd.DataFrame()
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            stack.enter_context(patch.object(recommend, "REC_DIR", Path(tmp)))
            stack.enter_context(patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"))
            stack.enter_context(
                patch.object(
                    recommend,
                    "datetime",
                    type("FixedDatetime", (_FixedDatetime,), {"current": datetime(2026, 11, 30, 16, 0)}),
                )
            )
            stack.enter_context(patch.object(recommend, "parse_universe", return_value=codes))
            stack.enter_context(patch.object(recommend, "stock_basic", return_value=basic))
            stack.enter_context(
                patch.object(
                    recommend,
                    "load_many",
                    side_effect=lambda codes, progress=None, diagnostics=None, quality=None: daily_map,
                )
            )
            stack.enter_context(
                patch.object(recommend, "last_completed_trade_date", return_value=None)
            )
            stack.enter_context(patch.object(recommend, "load_trade_cal", return_value=cal))
            stack.enter_context(patch.object(recommend, "technical_score", return_value=score))
            stack.enter_context(patch.object(recommend, "fetch_announcements", return_value=empty))
            stack.enter_context(patch.object(recommend, "fetch_reports", return_value=empty))
            stack.enter_context(patch.object(recommend, "fetch_news", return_value=empty))
            stack.enter_context(patch.object(recommend, "fetch_major_news", return_value=empty))
            stack.enter_context(patch.object(recommend, "fetch_policy", return_value=empty))
            stack.enter_context(patch.object(recommend, "evidence_for_stock", return_value=[]))
            stack.enter_context(patch.object(recommend, "score_events", return_value=(50.0, {})))
            stack.enter_context(
                patch.object(recommend, "_fallback_reason", return_value=("测试理由", [], [], "观望", 0.5))
            )
            stack.enter_context(patch.object(recommend, "_market_snapshot", return_value={}))
            stack.enter_context(
                patch.object(
                    recommend,
                    "_pick_diverse",
                    side_effect=lambda rows, n, max_per_industry=2: rows[:n],
                )
            )
            if caps_contract_error:
                stack.enter_context(
                    patch.object(
                        recommend,
                        "_market_caps",
                        side_effect=contracts.ContractError("MarketCap", "缺少 total_mv"),
                    )
                )
            else:
                stack.enter_context(
                    patch.object(recommend, "_market_caps", return_value=({}, "unavailable"))
                )
            stack.enter_context(patch.object(recommend, "_index_returns", return_value=None))
            stack.enter_context(patch.object(recommend, "next_open_date", return_value=pd.Timestamp("2026-12-01")))
            stack.enter_context(patch.object(recommend, "_report_markdown", return_value=""))
            stack.enter_context(patch.object(recommend, "_evidence_markdown", return_value=""))
            if fail_portfolio:
                stack.enter_context(
                    patch.object(recommend, "build_run_portfolio", side_effect=RuntimeError("boom"))
                )
            result = recommend.generate_recommendation(
                universe_text=",".join(codes), top_n=3, candidate_n=3, use_llm=False
            )
            payload = json.loads((Path(tmp) / "latest.json").read_text(encoding="utf-8"))
            view = recommend.portfolio_view_markdown(payload["run_id"])
        return result, payload, view

    def test_generate_persists_portfolio_for_same_run_and_replays(self):
        result, payload, view = self._generate(fail_portfolio=False)
        self.assertEqual(len(result.table), 3)
        block = payload["portfolio"]
        self.assertEqual(payload["diagnostics"]["portfolio"]["status"], "ok")
        self.assertEqual(payload["diagnostics"]["portfolio"]["digest"], block["digest"])
        self.assertAlmostEqual(
            payload["diagnostics"]["portfolio"]["weights_sum"],
            sum(row["weight"] for row in block["weights"]),
            places=9,
        )
        self.assertEqual([row["code"] for row in block["weights"]],
                         [row["code"] for row in result.items])
        replayed = recommend.replay_portfolio(block)
        self.assertEqual(replayed["digest"], block["digest"])
        self.assertEqual(
            {row["code"]: row["weight"] for row in replayed["weights"]},
            {row["code"]: row["weight"] for row in block["weights"]},
        )
        self.assertIn(block["digest"], view)

    def test_generate_portfolio_failure_is_isolated_from_recommendation(self):
        result, payload, view = self._generate(fail_portfolio=True)
        self.assertEqual(len(result.table), 3)
        self.assertNotIn("portfolio", payload)
        self.assertEqual(
            payload["diagnostics"]["portfolio"],
            {"status": "failed", "error": "RuntimeError: boom"},
        )
        self.assertIn("生成失败", view)
        self.assertIn("RuntimeError: boom", view)

    def test_generate_records_market_cap_contract_error(self):
        result, payload, view = self._generate(
            fail_portfolio=False, caps_contract_error=True
        )
        self.assertEqual(len(result.table), 3)
        self.assertNotIn("portfolio", payload)
        diagnostics = payload["diagnostics"]["portfolio"]
        self.assertEqual(diagnostics["status"], "failed")
        self.assertIn("ContractError", diagnostics["error"])
        self.assertIn("MarketCap", diagnostics["error"])
        self.assertIn("生成失败", view)

    def test_portfolio_view_reports_generation_failure(self):
        with (
            tempfile.TemporaryDirectory() as tmp, patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            recommend._save(
                [_row()],
                "震荡",
                {},
                {},
                "2026-11-06",
                "2026-11-09",
                "rec_failed_pf",
                "2026-11-06T18:00:00",
                diagnostics={"portfolio": {"status": "failed", "error": "ValueError: boom"}},
            )
            view = recommend.portfolio_view_markdown("rec_failed_pf")
        self.assertIn("生成失败", view)
        self.assertIn("ValueError: boom", view)
        self.assertNotIn("plan-20261128-003 之前", view)

    def test_save_without_portfolio_keeps_payload_shape(self):
        with (
            tempfile.TemporaryDirectory() as tmp, patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            _, json_path = recommend._save(
                [_row()],
                "震荡",
                {},
                {},
                "2026-11-06",
                "2026-11-09",
                "rec_no_pf",
                "2026-11-06T18:00:00",
            )
            payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
        self.assertNotIn("portfolio", payload)
        self.assertEqual(payload["schema_version"], 2)

    def test_report_markdown_embeds_portfolio_section(self):
        block = recommend.build_portfolio(self._holdings(5, vols=[0.5] * 5))
        block["run_id"] = "rec_report"
        block["digest"] = "pf_report"
        text = recommend._report_markdown(
            [_row()], "震荡", {}, "2026-11-06", "2026-11-09", candidate_n=15, portfolio=block
        )
        self.assertIn("## 组合层（约束型）", text)
        self.assertIn("约束前后对比", text)
        self.assertIn("换手与成本", text)
        self.assertIn("rec_report", text)
        self.assertNotIn("关注", text)
class LiveSampleReviewTests(unittest.TestCase):
    """plan-20261103-014：实盘 20+ 批次复核（门槛、live/回填分离、BH、自动重跑）。"""

    @staticmethod
    def _banner(
        horizon: int,
        *,
        p: float | None = None,
        effective: float = 12.0,
        live_days: int = 25,
        top2: float = 1.0,
        rest: float = 0.2,
        latest: str = "2026-11-27",
    ) -> AlphaBanner:
        state = "insufficient" if p is None else "no_alpha"
        return AlphaBanner(
            state=state,
            horizon=horizon,
            live_days=live_days,
            independent_windows=max(1, live_days // horizon),
            effective_n=effective,
            p_value=p,
            top2_mean=top2,
            rest_mean=rest,
            latest_live_date=latest,
        )

    @staticmethod
    def _batches(live_days: int = 14, backfill_days: int = 35, *, reruns: int = 2):
        """live 每个交易日重跑 ``reruns`` 次，验证批次只按交易日去重。"""
        out = []
        for i in range(live_days):
            for _ in range(reruns):
                out.append(
                    {
                        "as_of": f"2026-10-{i + 1:02d}",
                        "source": "live",
                        "rows": [{"rank": 1}, {"rank": 2}, {"rank": 3}],
                    }
                )
        for i in range(backfill_days):
            out.append(
                {
                    "as_of": f"2026-08-{i + 1:02d}",
                    "source": "backfill_technical",
                    "rows": [{"rank": 1}, {"rank": 2}],
                }
            )
        return out

    def _pending_review(self, split):
        banners = [self._banner(h, p=None) for h in use_cases.REVIEW_HORIZONS]
        return use_cases.review(split, banners, as_of="2026-11-30")

    @staticmethod
    def _conclusions_doc(live_days: int = 19, gate: int = 20) -> str:
        """一份带 §1.1 / §2 锚点的旧结论页，供同步用例覆写 §1.1。"""
        return (
            "# 研究结论 v1.3\n\n"
            "## 1.1 实盘样本复核（旧快照）\n\n"
            f"<!-- research-review as_of=2026-11-01 gate={gate} "
            f"live_days={live_days} latest=2026-11-01 -->\n\n"
            "| 来源 | 批次（run） | 交易日 | 推荐记录 | 进入显著性检验 |\n"
            "|---|---:|---:|---:|---|\n"
            f"| 实盘（`source=live`） | 1 | {live_days} | 1 | 是 |\n\n"
            "## 2. PIT 因子 IC\n\n旧内容必须保留。\n"
        )

    def test_gate_counts_distinct_live_trading_days(self):
        split = use_cases.sample_split(self._batches(live_days=14, reruns=2))
        # 28 个 live run 只算 14 个交易日批次：重跑不得把样本量灌水。
        self.assertEqual((split.live_runs, split.live_days), (28, 14))
        self.assertEqual((split.backfill_runs, split.backfill_days), (35, 35))
        self.assertEqual(split.live_records, 14 * 2 * 3)
        self.assertFalse(use_cases.review(split, []).due)

    def test_backfill_batches_never_enter_significance(self):
        banners = [self._banner(h, p=None) for h in use_cases.REVIEW_HORIZONS]
        result = use_cases.review(
            use_cases.sample_split(self._batches(live_days=12)), banners
        )
        # 门槛看 live 交易日，不看回填批次：35 个回填批次也不能让复核开始。
        self.assertFalse(result.due)
        self.assertEqual(result.verdict, "pending_gate")
        self.assertTrue(all(not h.testable for h in result.horizons))

    def test_report_separates_live_and_backfill_samples(self):
        split = use_cases.sample_split(self._batches(live_days=14))
        text = use_cases.report_markdown(self._pending_review(split))
        self.assertIn("| 实盘（source=live） | 28 | 14 | 84 | 是 |", text)
        self.assertIn("| 技术分回填（source=backfill_technical） | 35 | 35 | 70 |", text)
        self.assertIn("否（事件分固定", text)
        self.assertIn("同一天多次重跑只算一个交易日批次", text)
        # 门槛口径统一为「实盘交易日」：标题、表头都不再出现「20+ 批次」的旧说法。
        self.assertIn("个实盘交易日", text)
        self.assertIn("待结算 live 交易日", text)
        self.assertNotIn("20+ 批次", text)

    def test_bh_adjusts_only_the_horizons_with_a_p_value(self):
        banners = [
            self._banner(1, p=0.03),
            self._banner(5, p=None, effective=1.8),
            self._banner(20, p=None, effective=0.0),
        ]
        result = use_cases.review(
            use_cases.sample_split(self._batches(live_days=20)), banners
        )
        by_horizon = {h.horizon: h for h in result.horizons}
        # m = 1（只有 T+1 的 p 可计算），BH 不改变单个 p。
        self.assertAlmostEqual(by_horizon[1].p_adjusted, 0.03)
        self.assertIsNone(by_horizon[5].p_adjusted)
        self.assertIsNone(by_horizon[20].p_adjusted)
        self.assertFalse(by_horizon[5].testable)
        self.assertTrue(by_horizon[1].significant)

    def test_bh_can_extinguish_a_raw_significant_result(self):
        banners = [self._banner(1, p=0.05), self._banner(5, p=0.04), self._banner(20, p=0.03)]
        result = use_cases.review(
            use_cases.sample_split(self._batches(live_days=25)),
            banners,
            as_of="2026-11-30",
        )
        # 三个 horizon 同时检验（m=3）：BH 后 p 都抬到 0.05，不能宣称显著 alpha。
        self.assertEqual([round(h.p_adjusted, 4) for h in result.horizons], [0.05, 0.05, 0.05])
        self.assertEqual(result.verdict, "no_alpha")
        self.assertIn("alpha 仍未证明", use_cases.report_markdown(result))

    def test_significant_result_must_discuss_independence(self):
        banners = [
            self._banner(1, p=0.0004),
            self._banner(5, p=0.0003),
            self._banner(20, p=None),
        ]
        result = use_cases.review(
            use_cases.sample_split(self._batches(live_days=30)),
            banners,
            as_of="2026-11-30",
        )
        self.assertEqual(result.verdict, "significant")
        text = use_cases.report_markdown(result)
        self.assertIn("多重检验与样本独立性", text)
        self.assertIn("显著 horizon：T+1, T+5", text)
        self.assertIn("有效独立样本", text)
        # 达标分支的进度前缀不能被静默删掉（评审 iss-mxdd7uj9）。
        self.assertIn("实盘交易日 30/20", text)
        self.assertNotIn("复核门槛未达", text)

    def test_auto_review_skips_below_the_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "review.md"
            with patch.object(
                use_cases,
                "review_snapshot",
                return_value=self._pending_review(
                    use_cases.sample_split(self._batches(live_days=14))
                ),
            ):
                self.assertIsNone(use_cases.auto_review(path=target))
            self.assertFalse(target.exists())

    def test_auto_review_writes_once_per_ledger_state(self):
        split = use_cases.sample_split(self._batches(live_days=21))
        banners = [self._banner(h, p=0.5) for h in use_cases.REVIEW_HORIZONS]
        due = use_cases.review(split, banners, as_of="2026-11-30")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "review.md"
            conclusions = Path(tmp) / "conclusions.md"
            conclusions.write_text(self._conclusions_doc(20, 20), encoding="utf-8")
            with patch.object(use_cases, "review_snapshot", return_value=due):
                first = use_cases.auto_review(
                    path=target, conclusions_path=conclusions
                )
                self.assertIsNotNone(first)
                self.assertIn("实盘复核已重跑", first)
                self.assertTrue(target.exists())
                # 同一台账状态再次调度不得重复写（幂等），台账推进后才重跑。
                self.assertIsNone(
                    use_cases.auto_review(path=target, conclusions_path=conclusions)
                )

                advanced = use_cases.review(
                    use_cases.sample_split(self._batches(live_days=22)),
                    banners,
                    as_of="2026-12-01",
                )
            with patch.object(use_cases, "review_snapshot", return_value=advanced):
                self.assertIsNotNone(
                    use_cases.auto_review(path=target, conclusions_path=conclusions)
                )
            section = conclusions.read_text(encoding="utf-8")
            self.assertIn("live_days=22", section)
            self.assertIn("实盘交易日 22/20", section)


    def test_cli_research_review_forces_a_snapshot(self):
        split = use_cases.sample_split(self._batches(live_days=14))
        pending = self._pending_review(split)
        self.assertFalse(pending.due)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "review.md"
            conclusions = Path(tmp) / "conclusions.md"
            conclusions.write_text(self._conclusions_doc(14, 20), encoding="utf-8")
            with (
                patch.object(use_cases, "review_snapshot", return_value=pending),
                patch.object(use_cases, "default_report_path", return_value=target),
                patch.object(
                    use_cases, "default_conclusions_path", return_value=conclusions
                ),
            ):
                self.assertEqual(jobs._research_review(force=True), 0)
            text = target.read_text(encoding="utf-8")
            section = conclusions.read_text(encoding="utf-8")
        self.assertIn("research-review as_of=2026-11-30", text)
        self.assertIn("未达到", text)
        self.assertIn("live_days=14", section)
        self.assertIn("复核门槛未达", section)

    def test_scheduler_close_success_triggers_auto_review(self):
        from datetime import datetime

        fake = use_cases.RunResult(
            "rec_review", "success", {"data_as_of": "2026-11-02"}, {}
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.object(ledger, "DB_PATH", root / "ledger.db"),
                patch.object(scheduler, "STATE_PATH", root / "state.json"),
                patch.object(scheduler, "LOG_PATH", root / "scheduler.log"),
                patch.object(scheduler, "LOCK_PATH", root / "scheduler.lock"),
                patch.object(scheduler, "ALERTS_PATH", root / "alerts.jsonl"),
                patch.object(scheduler, "refresh_tracking", return_value=(0, "skip")),
                patch.object(
                    scheduler,
                    "last_completed_trade_date",
                    return_value=pd.Timestamp("2026-11-02"),
                ),
                patch.object(scheduler, "run_recommendation", return_value=fake),
                patch.object(
                    scheduler.use_cases, "auto_review", return_value="复核已重跑"
                ) as review_mock,
            ):
                scheduler.run_once(slot="close", now=datetime(2026, 11, 2, 16, 40))
        review_mock.assert_called_once_with()

    def test_scheduler_review_failure_does_not_fail_the_job(self):
        from datetime import datetime

        fake = use_cases.RunResult(
            "rec_review2", "success", {"data_as_of": "2026-11-02"}, {}
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.object(ledger, "DB_PATH", root / "ledger.db"),
                patch.object(scheduler, "STATE_PATH", root / "state.json"),
                patch.object(scheduler, "LOG_PATH", root / "scheduler.log"),
                patch.object(scheduler, "LOCK_PATH", root / "scheduler.lock"),
                patch.object(scheduler, "ALERTS_PATH", root / "alerts.jsonl"),
                patch.object(scheduler, "refresh_tracking", return_value=(0, "skip")),
                patch.object(
                    scheduler,
                    "last_completed_trade_date",
                    return_value=pd.Timestamp("2026-11-02"),
                ),
                patch.object(scheduler, "run_recommendation", return_value=fake),
                patch.object(
                    scheduler.use_cases,
                    "auto_review",
                    side_effect=RuntimeError("report io error"),
                ),
            ):
                scheduler.run_once(slot="close", now=datetime(2026, 11, 2, 16, 40))
                job = ledger.get_job("2026-11-02:close")
        self.assertEqual(job["status"], "success")


    def test_pending_gate_report_is_descriptive_not_a_conclusion(self):
        split = use_cases.sample_split(self._batches(live_days=14))
        banners = [
            self._banner(h, p=0.0004, live_days=12) for h in use_cases.REVIEW_HORIZONS
        ]
        result = use_cases.review(split, banners, as_of="2026-11-30")
        self.assertFalse(result.due)
        text = use_cases.report_markdown(result)
        # p 值仍可见（描述性诊断），但必须显式声明不构成结论更新，且不发布「显著」结论。
        self.assertIn("| T+1 | 12 | 0 |", text)
        self.assertIn("门槛前描述性诊断", text)
        self.assertIn("门槛前描述性快照", text)
        self.assertNotIn("本轮出现显著结果", text)

    def test_review_snapshot_reaches_gate_on_real_ledger(self):
        """验收 1 主路径：真实临时库 → review_snapshot → due 与报告。"""

        def save(run_id: str, day: str, source: str, codes: tuple[str, ...]) -> None:
            ledger.save_run(
                {
                    "run_id": run_id,
                    "data_as_of": day,
                    "tradable_from": day,
                    "generated_at": f"{day}T16:40:00",
                    "source": source,
                    "table": [
                        {"排名": i, "代码": code, "名称": code}
                        for i, code in enumerate(codes, start=1)
                    ],
                }
            )

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            ledger, "DB_PATH", Path(tmp) / "ledger.db"
        ):
            save("live-1", "2026-10-01", "live", ("600001.SH", "600002.SH", "600003.SH"))
            save("live-2", "2026-10-02", "live", ("600001.SH", "600002.SH", "600003.SH"))
            save("backfill-1", "2026-09-01", "backfill_technical", ("600519.SH",))

            result = use_cases.review_snapshot(gate=2, as_of="2026-11-30")
            self.assertEqual(result.split.live_days, 2)
            self.assertEqual(result.split.live_runs, 2)
            self.assertEqual(result.split.backfill_days, 1)
            self.assertEqual(result.split.backfill_runs, 1)
            self.assertTrue(result.due)
            reached = use_cases.report_markdown(result)
            self.assertIn("**已达到**", reached)
            # 达标分支的结论行必须带上实盘交易日进度，否则读图者无法判断样本量。
            self.assertIn("实盘交易日 2/2", reached)
            self.assertNotIn("复核门槛未达", reached)

            # 同日重跑：run 数增加但交易日仍为 2，不得把样本量灌水。
            save("live-2-rerun", "2026-10-02", "live", ("600001.SH", "600002.SH", "600003.SH"))
            again = use_cases.review_snapshot(gate=2, as_of="2026-11-30")
            self.assertEqual(again.split.live_runs, 3)
            self.assertEqual(again.split.live_days, 2)
            self.assertTrue(again.due)

    def test_auto_review_rewrites_when_settlement_advances(self):
        split = use_cases.sample_split(self._batches(live_days=21))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "review.md"
            conclusions = Path(tmp) / "conclusions.md"
            conclusions.write_text(self._conclusions_doc(20, 20), encoding="utf-8")

            def settled_banners(live_days: int, p: float) -> list[AlphaBanner]:
                return [
                    self._banner(h, p=p, live_days=live_days)
                    for h in use_cases.REVIEW_HORIZONS
                ]

            first = use_cases.review(
                split, settled_banners(12, 0.5), as_of="2026-11-30"
            )
            advanced = use_cases.review(
                split, settled_banners(13, 0.6), as_of="2026-11-30"
            )
            with patch.object(use_cases, "review_snapshot", return_value=first):
                self.assertIsNotNone(
                    use_cases.auto_review(path=target, conclusions_path=conclusions)
                )
            # gate / live_days / latest 都没变，只有结算推进（已结算日数与 p 变化）：
            # 报告必须重写，不能静默停在旧数字。
            with patch.object(use_cases, "review_snapshot", return_value=advanced):
                self.assertIsNotNone(
                    use_cases.auto_review(path=target, conclusions_path=conclusions)
                )
            self.assertIn("| T+1 | 13 | 0 |", target.read_text(encoding="utf-8"))
            # 结算推进后 §1.1 的数字也必须跟着走，不能只更新报告。
            self.assertIn("| 已结算交易日 | 13 | 13 | 13 |", conclusions.read_text(encoding="utf-8"))

    def test_auto_review_advances_conclusions_to_next_close(self):
        """模拟 12-08 收盘：live_days=21 时报告与 §1.1 必须同步前移（评审 P1#2）。"""
        banners = [self._banner(h, p=0.5) for h in use_cases.REVIEW_HORIZONS]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "review.md"
            conclusions = Path(tmp) / "conclusions.md"
            conclusions.write_text(self._conclusions_doc(20, 20), encoding="utf-8")

            r20 = use_cases.review(
                use_cases.sample_split(self._batches(live_days=20)),
                banners,
                as_of="2026-12-07",
            )
            r21 = use_cases.review(
                use_cases.sample_split(self._batches(live_days=21)),
                banners,
                as_of="2026-12-08",
            )
            with patch.object(use_cases, "review_snapshot", return_value=r20):
                self.assertIsNotNone(
                    use_cases.auto_review(path=target, conclusions_path=conclusions)
                )
            before = conclusions.read_text(encoding="utf-8")
            self.assertIn("live_days=20", before)

            with patch.object(use_cases, "review_snapshot", return_value=r21):
                self.assertIsNotNone(
                    use_cases.auto_review(path=target, conclusions_path=conclusions)
                )
            after = conclusions.read_text(encoding="utf-8")
            self.assertIn("live_days=21", after)
            self.assertIn("实盘交易日 21/20", after)
            self.assertNotIn("复核门槛未达", after)
            # §2 与其他章节不能被 §1.1 的覆写吞掉。
            self.assertIn("## 2. PIT 因子 IC", after)
            self.assertIn("旧内容必须保留。", after)



DOC_CONCLUSIONS = ROOT / "docs" / "AStockAgent_research_conclusions_v1.3.md"
DOC_REPORT = ROOT / "docs" / "AStockAgent_live_sample_review.md"


def _cells(line: str):
    """把 `| a | b |` 拆成去空白的单元格。"""
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _norm(text: str) -> str:
    """统一正负号与加粗，表格才能逐格比对。"""
    return text.replace("−", "-").replace("**", "").strip()


class LiveSampleReviewSyncTests(unittest.TestCase):
    """plan-20261103-014：结论页 / 报告 / 推荐页文案不得停在上一次快照。

    断言对象是两份**入库产物**（docs/AStockAgent_live_sample_review.md 与结论页 §1.1），
    不依赖 data/astock.db，CI 与本机判定一致；台账是否已推进由 auto_review 的用例负责。
    """

    @staticmethod
    def _marker(markdown: str):
        for line in markdown.splitlines():
            if line.startswith("<!-- research-review"):
                return line.strip()
        return None

    @classmethod
    def _marker_fields(cls, markdown: str):
        marker = cls._marker(markdown)
        if marker is None:
            return {}
        body = marker.removeprefix("<!--").removesuffix("-->").strip()
        return dict(part.split("=", 1) for part in body.split() if "=" in part)

    @staticmethod
    def _report_horizons(markdown: str):
        """报告 §2 的逐 horizon 行：去掉口径列后的单元格。"""
        rows = {}
        for line in markdown.splitlines():
            if line.startswith("| T+"):
                cells = [_norm(c) for c in _cells(line)]
                rows[cells[0]] = cells[1:]
        return rows

    def _doc_section(self) -> str:
        text = DOC_CONCLUSIONS.read_text(encoding="utf-8")
        start = text.index("## 1.1")
        return text[start : text.index("## 2.", start)]

    def _doc_horizons(self):
        """§1.1 是转置表（列=horizon），转成 {指标: {horizon: 值}}。"""
        horizons = None
        table = {}
        for line in self._doc_section().splitlines():
            if not line.startswith("|"):
                continue
            cells = [_norm(c) for c in _cells(line)]
            if horizons is None:
                if "T+1" in cells:
                    horizons = cells[1:]
                continue
            if cells[0].startswith("---"):
                continue
            table[cells[0]] = dict(zip(horizons, cells[1:]))
        return table

    def _report_rows_for(self, markdown: str, source: str):
        rows = [
            [_norm(c) for c in _cells(line)]
            for line in markdown.splitlines()
            if line.startswith("|") and source in line
        ]
        return rows

    def test_conclusions_section_matches_published_report(self):
        report = DOC_REPORT.read_text(encoding="utf-8")
        section = self._doc_section()

        marker = self._marker(report)
        self.assertIsNotNone(marker, "复核报告缺少 research-review 快照标记")
        self.assertIn(marker, section, "§1.1 缺少与复核报告一致的快照标记")

        for source in ("source=live", "source=backfill_technical"):
            report_rows = self._report_rows_for(report, source)
            self.assertEqual(len(report_rows), 1, f"复核报告缺少 {source} 样本行")
            doc_rows = self._report_rows_for(section, source)
            self.assertEqual(len(doc_rows), 1, f"§1.1 应有且仅有一行 {source} 样本")
            self.assertEqual(
                doc_rows[0][1:4],
                report_rows[0][1:4],
                f"§1.1 {source} 的批次/交易日/记录数与报告不一致",
            )

        report_horizons = self._report_horizons(report)
        doc_horizons = self._doc_horizons()
        for horizon in ("T+1", "T+5", "T+20"):
            self.assertIn(horizon, report_horizons)
            # 报告列：已结算 | 待结算 | 独立窗口 | 有效独立样本 | Top2 | 其余 | 差值 | NW p | BH 后 p | 判读
            settled, pending, _windows, effective, top2, rest, diff, nw, bh, verdict = (
                report_horizons[horizon]
            )
            expected = {
                "已结算交易日": settled,
                "待结算 live 交易日": pending,
                "有效独立样本": effective,
                "Top2 平均超额": top2,
                "其余平均超额": rest,
                "Top2 - 其余": diff,
                "判读": verdict,
            }
            for label, want in expected.items():
                self.assertIn(label, doc_horizons, f"§1.1 缺少 {label} 行")
                self.assertEqual(
                    doc_horizons[label].get(horizon),
                    want,
                    f"§1.1 {label} / {horizon} 与报告不一致",
                )
            got_p = doc_horizons["NW p（BH 后 p）"].get(horizon)
            if nw == "—":
                self.assertEqual(got_p, "—", f"§1.1 {horizon} 应隐藏 p")
            else:
                self.assertIn(nw, got_p, f"§1.1 {horizon} NW p 与报告不一致")
                self.assertIn(bh, got_p, f"§1.1 {horizon} BH 后 p 与报告不一致")

    def test_published_report_is_internally_consistent(self):
        report = DOC_REPORT.read_text(encoding="utf-8")
        fields = self._marker_fields(report)
        self.assertTrue(
            {"as_of", "gate", "live_days", "latest"}.issubset(fields),
            f"快照标记字段不全：{fields}",
        )
        live_rows = self._report_rows_for(report, "source=live")
        self.assertEqual(len(live_rows), 1)
        self.assertEqual(
            live_rows[0][2], fields["live_days"], "报告样本表的实盘交易日与快照标记不一致"
        )
        self.assertIn(f"实盘交易日 {fields['live_days']}/{fields['gate']}", report)
        self.assertIn(f"复核日期：{fields['as_of']}", report)

    def test_gate_wording_follows_published_report(self):
        report = DOC_REPORT.read_text(encoding="utf-8")
        section = self._doc_section()
        fields = self._marker_fields(report)
        self.assertIn("gate", fields, "复核报告缺少门槛字段")
        gate = int(fields["gate"])
        live_days = int(fields["live_days"])
        self.assertIn(f"{live_days}/{gate}", section, "§1.1 未写明实盘交易日进度")
        self.assertIn(
            f"实盘交易日 {live_days}/{gate}",
            report,
            "报告 §4 的结论状态与快照标记不一致",
        )
        doc_horizons = self._doc_horizons()
        if live_days < gate:
            self.assertIn("复核门槛未达", section)
            self.assertNotIn("BH 后显著", section, "门槛未达时不得在 §1.1 写出显著性结论")
            for horizon in ("T+1", "T+5", "T+20"):
                verdict = doc_horizons["判读"][horizon]
                self.assertIn(
                    verdict,
                    {"不显著", "样本不足，隐藏 p"},
                    f"门槛未达时 {horizon} 的判读只能是描述性结论，实际是 {verdict}",
                )
        else:
            self.assertNotIn("复核门槛未达", section, "门槛已达标，§1.1 仍写着未达门槛")

    def test_research_note_points_to_live_sources_without_stale_progress(self):
        from astock import recommend_ui

        note = recommend_ui.RESEARCH_NOTE
        for needle in (
            "20 个交易日",
            "NW",
            "AStockAgent_live_sample_review.md",
            "AStockAgent_research_conclusions_v1.3.md",
        ):
            self.assertIn(needle, note, f"推荐页静态提示缺少 {needle}")
        self.assertNotIn("/20", note, "静态文案不得写死进度数字（会随快照过期）")
        for claim in ("BH 后显著", "显著跑赢", "已证明"):
            self.assertNotIn(claim, note, f"静态文案不得宣称 {claim}")


if __name__ == "__main__":
    unittest.main()
