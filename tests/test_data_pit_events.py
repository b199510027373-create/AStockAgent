from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import time
import unittest
from contextlib import ExitStack, contextmanager, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import requests

from astock import data, events, ledger, pit, recommend
from astock import tushare_client as tc
from astock.contracts import ContractError
from tools import data_health


class FakeTushare:
    def __init__(self, daily: pd.DataFrame, factors: pd.DataFrame | None = None):
        self.daily = daily
        self.factors = factors
        self.calls: list[str] = []

    def query(self, api_name, **kwargs):
        self.calls.append(api_name)
        if api_name == "daily":
            return self.daily.copy()
        if api_name == "adj_factor" and self.factors is not None:
            return self.factors.copy()
        raise AssertionError(f"unexpected api: {api_name}")


class FakeMinuteClient:
    def __init__(self, minute: pd.DataFrame, factors: pd.DataFrame | None = None):
        self.minute = minute
        self.factors = factors
        self.calls: list[str] = []

    def query(self, api_name, **kwargs):
        self.calls.append(api_name)
        if api_name == "rt_min":
            return self.minute.copy()
        if api_name == "adj_factor" and self.factors is not None:
            return self.factors.copy()
        raise AssertionError(f"unexpected api: {api_name}")


class _Response:
    """Tushare HTTP 响应的最小替身。"""

    def __init__(
        self,
        status_code: int = 200,
        payload: dict | None = None,
        *,
        bad_json: bool = False,
    ) -> None:
        self.status_code = status_code
        self.payload = payload
        self.bad_json = bad_json
        self.text = "scripted response"

    def json(self) -> dict:
        if self.bad_json:
            raise ValueError("not json")
        return dict(self.payload or {})


class _ScriptedSession:
    """按顺序返回响应/抛异常，并记录每次 POST 的参数。"""

    def __init__(self, *outcomes: object) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def post(self, url: str, *, json: dict, timeout: float) -> _Response:
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, _Response)
        return outcome


def _ok_payload() -> dict:
    return {
        "code": 0,
        "data": {
            "fields": ["ts_code", "trade_date", "close"],
            "items": [["600519.SH", "20250102", 10.2]],
        },
    }


class DataCacheAndQfqTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.raw = pd.DataFrame(
            {
                "ts_code": ["600519.SH"] * 3,
                "trade_date": pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
                "open": [10.0, 11.0, 12.0],
                "high": [10.5, 11.5, 12.5],
                "low": [9.8, 10.8, 11.8],
                "close": [10.2, 11.2, 12.2],
                "pre_close": [10.0, 10.2, 11.2],
                "vol": [1000, 1100, 1200],
                "amount": [10000, 11000, 12000],
            }
        )
        self.factors = pd.DataFrame(
            {
                "trade_date": pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
                "adj_factor": [1.0, 2.0, 4.0],
            }
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_fetch_daily_qfq_keeps_raw_prices(self):
        fake = FakeTushare(self.raw, self.factors)
        out = data._fetch_daily(fake, "600519.SH", "20250102", "20250106", "qfq")
        self.assertIn("raw_close", out.columns)
        self.assertAlmostEqual(float(out["close"].iloc[-1]), 12.2)
        self.assertAlmostEqual(float(out["raw_close"].iloc[0]), 10.2)
        self.assertAlmostEqual(float(out["raw_close"].iloc[-1]), 12.2)
        self.assertAlmostEqual(float(out["close"].iloc[0]), 10.2 * 0.25)
        self.assertIn("daily", fake.calls)
        self.assertIn("adj_factor", fake.calls)

    def test_load_daily_disk_cache_avoids_second_fetch(self):
        fake = FakeTushare(self.raw, self.factors)
        with (
            patch.object(data, "DAILY_DIR", self.root),
            patch.object(data, "_DAILY_MEM", {}),
            patch.object(data, "_today", return_value=pd.Timestamp("2025-01-10")),
            patch.object(data, "last_open_date", side_effect=lambda x: pd.Timestamp(x)),
        ):
            first = data.load_daily(
                "600519.SH", start="2025-01-02", end="2025-01-06", adj="qfq", client=fake
            )
            self.assertEqual(len(first), 3)
            data._DAILY_MEM.clear()
            fake2 = FakeTushare(self.raw, self.factors)
            second = data.load_daily(
                "600519.SH", start="2025-01-02", end="2025-01-06", adj="qfq", client=fake2
            )
            self.assertEqual(len(second), 3)
            self.assertEqual(fake2.calls, [])

    def test_normalize_minute_units_and_missing_time(self):
        raw = pd.DataFrame(
            {
                "trade_time": ["2025-01-02 09:35:00"],
                "open": ["10"],
                "high": ["10.5"],
                "low": ["9.8"],
                "close": ["10.2"],
                "vol": ["10000"],
                "amount": ["500000"],
            }
        )
        out = data._normalize_minute(raw)
        self.assertEqual(float(out["vol"].iloc[0]), 100.0)
        self.assertEqual(float(out["amount"].iloc[0]), 500.0)
        self.assertEqual(out["trade_date"].iloc[0], pd.Timestamp("2025-01-02"))
        with self.assertRaises(data.TushareError):
            data._normalize_minute(pd.DataFrame({"close": [1.0]}))

    def test_load_adj_factors_cache_and_empty_error(self):
        fake = FakeTushare(self.raw, self.factors)
        with (
            patch.object(data, "_ADJ_MEM", {}),
            patch.object(data, "_today", return_value=pd.Timestamp("2025-01-10")),
        ):
            first = data.load_adj_factors("600519.SH", client=fake)
            self.assertEqual(len(first), 3)
            second = data.load_adj_factors("600519.SH", client=fake)
            self.assertEqual(len(second), 3)
        empty = FakeTushare(self.raw, pd.DataFrame())
        with (
            patch.object(data, "_ADJ_MEM", {}),
            patch.object(data, "_today", return_value=pd.Timestamp("2025-01-10")),
            self.assertRaises(data.DataContractError),
        ):
            data.load_adj_factors("600519.SH", client=empty)

    def test_load_minute_rt_qfq_cache(self):
        minute = pd.DataFrame(
            {
                "time": ["2025-01-02 09:35:00", "2025-01-02 09:40:00"],
                "open": [10.0, 10.2],
                "high": [10.1, 10.3],
                "low": [9.9, 10.1],
                "close": [10.0, 10.2],
                "vol": [1000, 2000],
                "amount": [10000, 20000],
            }
        )
        fake = FakeMinuteClient(minute, self.factors)
        with (
            patch.object(data, "_MINUTE_MEM", {}),
            patch.object(data, "_today", return_value=pd.Timestamp("2025-01-06")),
        ):
            out = data.load_minute("600519.SH", freq="5min", days=1, adj="qfq", client=fake)
            self.assertEqual(len(out), 2)
            self.assertEqual(float(out["vol"].iloc[0]), 10.0)
            self.assertAlmostEqual(float(out["close"].iloc[-1]), 10.2 * 0.25)
            fake2 = FakeMinuteClient(minute, self.factors)
            out2 = data.load_minute("600519.SH", freq="5min", days=1, adj="qfq", client=fake2)
            self.assertEqual(len(out2), 2)
            self.assertEqual(fake2.calls, [])

    def test_load_minute_history_uses_calendar(self):
        minute = pd.DataFrame(
            {
                "time": ["2025-01-02 09:35:00", "2025-01-03 09:35:00"],
                "open": [10.0, 11.0],
                "high": [10.1, 11.1],
                "low": [9.9, 10.9],
                "close": [10.0, 11.0],
                "vol": [1000, 2000],
                "amount": [10000, 20000],
            }
        )
        cal = pd.DataFrame(
            {
                "cal_date": pd.to_datetime(["2025-01-02", "2025-01-03"]),
                "is_open": [1, 1],
            }
        )

        class HistClient(FakeTushare):
            def query(self, api_name, **kwargs):
                if api_name == "stk_mins":
                    return minute.copy()
                if api_name == "rt_min":
                    return pd.DataFrame()
                return super().query(api_name, **kwargs)

        fake = HistClient(minute, self.factors)
        with (
            patch.object(data, "_MINUTE_MEM", {}),
            patch.object(data, "load_trade_cal", return_value=cal),
            patch.object(data, "_today", return_value=pd.Timestamp("2025-01-03")),
        ):
            out = data.load_minute("600519.SH", freq="5min", days=2, adj=None, client=fake)
        self.assertEqual(len(out), 2)
        self.assertEqual(set(pd.to_datetime(out["trade_date"]).dt.date), {pd.Timestamp("2025-01-02").date(), pd.Timestamp("2025-01-03").date()})


class PitSnapshotBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.master = pd.DataFrame(
            {
                "code": ["600519.SH", "000001.SZ", "999999.SZ"],
                "name": ["贵州茅台", "平安银行", "未来上市"],
                "industry": ["白酒", "银行", "其他"],
                "list_date": pd.to_datetime(["2001-01-01", "1991-01-01", "2024-01-01"]),
                "delist_date": pd.to_datetime([None, None, None]),
            }
        )
        self.members = pd.DataFrame(
            {
                "date": pd.to_datetime(["2022-01-10", "2022-01-10", "2022-01-10"]),
                "code": ["600519.SH", "000001.SZ", "999999.SZ"],
                "weight": [1.0, 2.0, 3.0],
            }
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_snapshot_filters_future_listing_and_fills_industry(self):
        with (
            patch.object(pit, "PIT_DIR", self.root),
            patch.object(pit, "index_members", return_value=self.members),
            patch.object(pit, "security_master", return_value=self.master),
            patch.object(pit, "_caps_on", return_value={"600519.SH": 100.0, "000001.SZ": 200.0}),
            patch.object(pit, "sw_industry_on", return_value={"600519.SH": "白酒", "000001.SZ": "银行"}),
            patch.object(
                pit,
                "_bak_industry_on",
                return_value={"600519.SH": ("贵州茅台", "旧行业"), "000001.SZ": ("平安银行", "旧行业")},
            ),
        ):
            snap = pit.build_index_snapshot("000300.SH", start="2022-01-01", end="2022-01-31")
        self.assertEqual(len(snap), 2)
        self.assertEqual(set(snap["code"]), {"600519.SH", "000001.SZ"})
        self.assertEqual(snap["industry_version"].iloc[0], "SW2021")
        self.assertIn("白酒", set(snap["industry"]))
        self.assertEqual(float(snap["total_mv"].max()), 200.0)

    def test_snapshot_inserts_switch_date(self):
        members = pd.DataFrame(
            {
                "date": pd.to_datetime(["2021-12-01", "2021-12-31"]),
                "code": ["600519.SH", "600519.SH"],
                "weight": [1.0, 1.0],
            }
        )
        master = self.master[self.master["code"] == "600519.SH"].copy()
        with (
            patch.object(pit, "PIT_DIR", self.root),
            patch.object(pit, "index_members", return_value=members),
            patch.object(pit, "security_master", return_value=master),
            patch.object(pit, "_caps_on", return_value={"600519.SH": 100.0}),
            patch.object(pit, "sw_industry_on", return_value={"600519.SH": "白酒"}),
            patch.object(pit, "_bak_industry_on", return_value={"600519.SH": ("贵州茅台", "旧行业")}),
        ):
            snap = pit.build_index_snapshot("000300.SH", start="2021-12-01", end="2022-01-31")
        dates = set(pd.to_datetime(snap["date"]).dt.normalize())
        self.assertIn(pd.Timestamp("2021-12-13"), dates)
        switch = snap[pd.to_datetime(snap["date"]).dt.normalize() == pd.Timestamp("2021-12-13")]
        self.assertEqual(switch["industry_version"].iloc[0], "SW2021")
        self.assertEqual(float(switch["weight"].iloc[0]), 1.0)


class FakeEventClient:
    def query(self, api_name, **kwargs):
        if api_name == "news":
            return pd.DataFrame(
                {
                    "datetime": ["2026-11-01 10:00:00"],
                    "title": [f"<b>公司中标</b> 大单 {kwargs.get('src', 'sina')}"],
                    "content": ["内容"],
                    "src": [kwargs.get("src", "sina")],
                }
            )
        if api_name == "anns_d":
            return pd.DataFrame(
                {
                    "ann_date": ["20261101"],
                    "title": ["<p>回购公告</p>"],
                    "url": ["http://example.com/a"],
                    "name": ["贵州茅台"],
                }
            )
        if api_name == "npr":
            return pd.DataFrame(
                {
                    "pubtime": ["2026-11-01"],
                    "title": ["政策支持消费"],
                    "pcode": ["001"],
                    "puborg": ["国务院"],
                    "ptype": ["消费"],
                }
            )
        raise AssertionError(f"unexpected api: {api_name}")

    def query_all(self, api_name, **kwargs):
        if api_name == "report_rc":
            return pd.DataFrame(
                {
                    "report_date": ["20261101"],
                    "report_title": ["买入评级"],
                    "ts_code": ["600519.SH"],
                    "name": ["贵州茅台"],
                    "org_name": ["某券商"],
                    "rating": ["买入"],
                }
            )
        if api_name == "research_report":
            return pd.DataFrame(
                {
                    "trade_date": ["20261101"],
                    "title": ["深度报告"],
                    "ts_code": ["600519.SH"],
                    "name": ["贵州茅台"],
                    "inst_csname": ["某研究所"],
                    "ind_name": ["白酒"],
                    "url": ["http://example.com/r"],
                }
            )
        raise AssertionError(f"unexpected api: {api_name}")


class EventFetchParsingTests(unittest.TestCase):
    def test_fetch_news_parses_and_dedupes(self):
        fake = FakeEventClient()
        with (
            patch.object(events, "get_client", return_value=fake),
            patch.object(events, "_cache_get", return_value=None),
            patch.object(events, "_cache_put", side_effect=lambda key, df: df),
        ):
            out = events.fetch_news(days=2, refresh=True)
        self.assertEqual(len(out), 3)
        self.assertTrue(out["title"].str.contains("公司中标").all())
        self.assertTrue((out["kind"] == "news").all())
        self.assertEqual(out["source"].nunique(), 3)

    def test_fetch_announcements_parses_date_and_kind(self):
        fake = FakeEventClient()
        with (
            patch.object(events, "get_client", return_value=fake),
            patch.object(events, "_cache_get", return_value=None),
            patch.object(events, "_cache_put", side_effect=lambda key, df: df),
        ):
            out = events.fetch_announcements(["600519.SH"], days=30)
        self.assertEqual(len(out), 1)
        self.assertEqual(out["kind"].iloc[0], "announcement")
        self.assertEqual(out["name"].iloc[0], "贵州茅台")
        self.assertIn("回购公告", out["title"].iloc[0])

    def test_fetch_reports_parses_both_sources(self):
        fake = FakeEventClient()
        with (
            patch.object(events, "get_client", return_value=fake),
            patch.object(events, "_cache_get", return_value=None),
            patch.object(events, "_cache_put", side_effect=lambda key, df: df),
        ):
            out = events.fetch_reports(days=7)
        self.assertEqual(len(out), 2)
        self.assertEqual(set(out["kind"]), {"rating", "research"})
        self.assertTrue(out["rating"].astype(str).str.contains("买入").any())

    def test_fetch_policy_parses_source_and_kind(self):
        fake = FakeEventClient()
        with (
            patch.object(events, "get_client", return_value=fake),
            patch.object(events, "_cache_get", return_value=None),
            patch.object(events, "_cache_put", side_effect=lambda key, df: df),
        ):
            out = events.fetch_policy(days=7)
        self.assertEqual(len(out), 1)
        self.assertEqual(out["kind"].iloc[0], "policy")
        self.assertEqual(out["source"].iloc[0], "国务院")


class FakeReportClient:
    """report_rc / research_report 混合返回，可注入空 ts_code 或缺列。"""

    def __init__(self, codes: list[str | None], *, include_ts_code: bool = True):
        self.codes = codes
        self.include_ts_code = include_ts_code

    def query_all(self, api_name, **kwargs):
        n = len(self.codes)
        if api_name == "report_rc":
            data = {
                "report_date": ["20261101"] * n,
                "report_title": [f"个股评级{i}" for i in range(n)],
                "name": ["候选股"] * n,
                "org_name": ["券商"] * n,
                "rating": ["买入"] * n,
            }
            if self.include_ts_code:
                data["ts_code"] = self.codes
            return pd.DataFrame(data)
        if api_name == "research_report":
            return pd.DataFrame(
                {
                    "trade_date": ["20261101"] * n,
                    "title": [f"深度报告{i}" for i in range(n)],
                    "ts_code": self.codes,
                    "name": ["候选股"] * n,
                    "inst_csname": ["研究所"] * n,
                    "ind_name": ["行业"] * n,
                    "url": [""] * n,
                }
            )
        raise AssertionError(f"unexpected api: {api_name}")


class ReportEventContractTests(unittest.TestCase):
    def _fetch(self, client: FakeReportClient) -> pd.DataFrame:
        with (
            patch.object(events, "get_client", return_value=client),
            patch.object(events, "_cache_get", return_value=None),
            patch.object(events, "_cache_put", side_effect=lambda key, df: df),
        ):
            return events.fetch_reports(days=7)

    def test_fetch_reports_drops_blank_ts_code_rows(self):
        out = self._fetch(FakeReportClient(["600519.SH", ""]))
        self.assertEqual(len(out), 2)
        self.assertTrue(out["code"].str.strip().ne("").all())
        self.assertEqual(set(out["kind"]), {"rating", "research"})

    def test_fetch_reports_returns_empty_when_all_codes_blank(self):
        out = self._fetch(FakeReportClient(["", None]))
        self.assertTrue(out.empty)

    def test_fetch_reports_missing_ts_code_column_still_raises(self):
        with self.assertRaises(ContractError):
            self._fetch(FakeReportClient(["600519.SH"], include_ts_code=False))


class AdjCaliberTests(unittest.TestCase):
    """ADR-008 口径：qfq/hfq/none 必须是三种不同算法（评审 P0 回归）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.raw = pd.DataFrame(
            {
                "ts_code": ["600519.SH"] * 3,
                "trade_date": pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
                "open": [10.0, 11.0, 12.0],
                "high": [10.5, 11.5, 12.5],
                "low": [9.8, 10.8, 11.8],
                "close": [10.2, 11.2, 12.2],
                "pre_close": [10.0, 10.2, 11.2],
                "vol": [1000.0, 1100.0, 1200.0],
                "amount": [10000.0, 11000.0, 12000.0],
            }
        )
        self.factors = pd.DataFrame(
            {
                "trade_date": pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
                "adj_factor": [1.0, 2.0, 4.0],
            }
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_fetch_daily_none_keeps_raw_prices(self):
        fake = FakeTushare(self.raw, self.factors)
        out = data._fetch_daily(fake, "600519.SH", "20250102", "20250106", None)
        self.assertNotIn("raw_close", out.columns)
        self.assertAlmostEqual(float(out["close"].iloc[0]), 10.2)
        self.assertAlmostEqual(float(out["close"].iloc[-1]), 12.2)
        # none 口径不需要复权因子
        self.assertEqual(fake.calls, ["daily"])

    def test_fetch_daily_hfq_scales_against_earliest_factor(self):
        fake = FakeTushare(self.raw, self.factors)
        out = data._fetch_daily(fake, "600519.SH", "20250102", "20250106", "hfq")
        # 最早可用交易日（2025-01-02，因子 1.0）是基准，不是"原始因子 1.0"。
        self.assertAlmostEqual(float(out["close"].iloc[0]), 10.2 * 1.0)
        self.assertAlmostEqual(float(out["close"].iloc[-1]), 12.2 * 4.0)
        self.assertAlmostEqual(float(out["raw_close"].iloc[-1]), 12.2)
        self.assertEqual(out.attrs["adjustment"]["adj"], "hfq")
        self.assertEqual(out.attrs["adjustment"]["adj_base"], "2025-01-02")
        self.assertAlmostEqual(out.attrs["adjustment"]["base_factor"], 1.0)

    def test_load_daily_rejects_unknown_adj(self):
        fake = FakeTushare(self.raw, self.factors)
        with self.assertRaises(ValueError):
            data.load_daily("600519.SH", adj="raw", client=fake)

    def test_apply_minute_adj_none_is_identity(self):
        minute = pd.DataFrame(
            {
                "trade_date": pd.to_datetime(["2025-01-06"]),
                "open": [10.0],
                "high": [10.5],
                "low": [9.8],
                "close": [10.2],
                "pre_close": [10.0],
            }
        )
        out = data._apply_minute_adj(minute, self.factors, None)
        self.assertAlmostEqual(float(out["close"].iloc[0]), 10.2)
        hfq = data._apply_minute_adj(minute, self.factors, "hfq")
        self.assertAlmostEqual(float(hfq["close"].iloc[0]), 10.2 * 4.0)


class LatestBarTimeTests(unittest.TestCase):
    """§6.2 唯一时点生产者：取时间最大值、Q7 接受集合竞价/盘后 bar、不依赖行序。"""

    def test_daily_uses_max_date_not_row_order(self):
        df = pd.DataFrame(
            {
                "trade_date": pd.to_datetime(["2024-01-04", "2024-01-02", "2024-01-03"]),
                "close": [1.0, 2.0, 3.0],
            }
        )
        as_of, bar_time = data.latest_bar_time(df)
        self.assertEqual(as_of, "2024-01-04")
        self.assertEqual(bar_time, "2024-01-04 15:00")

    def test_minute_prefers_trade_time_and_accepts_session_edges(self):
        for stamp in ("2024-01-02 09:30", "2024-01-02 11:30", "2024-01-02 13:00", "2024-01-02 15:00"):
            df = pd.DataFrame({"trade_time": pd.to_datetime([stamp])})
            as_of, bar_time = data.latest_bar_time(df, freq="5min")
            self.assertEqual(as_of, "2024-01-02")
            self.assertEqual(bar_time, stamp)

    def test_minute_non_strict_accepts_lunch_break_and_off_hours(self):
        # Q7：渲染层不得因 bar 时段失败；越界只标注 session 并给 note。
        for stamp, expected in (
            ("2024-01-02 11:31", "closed"),
            ("2024-01-02 12:30", "closed"),
            ("2024-01-02 09:29", "pre"),
            ("2024-01-02 15:01", "post"),
        ):
            df = pd.DataFrame({"trade_time": pd.to_datetime([stamp])})
            notes: list[str] = []
            as_of, bar_time = data.latest_bar_time(df, freq="5min", notes=notes)
            self.assertEqual(as_of, "2024-01-02")
            self.assertEqual(bar_time, stamp)
            self.assertEqual(len(notes), 1)
            self.assertIn(f"session={expected}", notes[0])
            with self.assertRaises(ValueError):
                data.latest_bar_time(df, freq="5min", strict=True)

    def test_minute_accepts_auction_and_post_bars_as_latest(self):
        # 2026-11-14 Q7：09:25 集合竞价 / 15:0x 盘后固定价都是合法行情，取时间最大值，不回退前一日。
        df = pd.DataFrame(
            {
                "trade_time": pd.to_datetime(
                    ["2024-01-02 09:25", "2024-01-02 09:35", "2024-01-02 15:01"]
                )
            }
        )
        notes: list[str] = []
        as_of, bar_time = data.latest_bar_time(df, freq="5min", notes=notes)
        self.assertEqual(as_of, "2024-01-02")
        self.assertEqual(bar_time, "2024-01-02 15:01")
        self.assertEqual(len(notes), 1)
        self.assertIn("盘后固定价", notes[0])

        with self.assertRaises(ValueError):
            data.latest_bar_time(df, freq="5min", strict=True)

    def test_minute_auction_only_frame_is_accepted(self):
        df = pd.DataFrame({"trade_time": pd.to_datetime(["2024-01-02 09:25"])})
        notes: list[str] = []
        as_of, bar_time = data.latest_bar_time(df, freq="5min", notes=notes)
        self.assertEqual((as_of, bar_time), ("2024-01-02", "2024-01-02 09:25"))
        self.assertIn("集合竞价", notes[0])
        # 不回退前一日：同一天的下一根 bar 不存在也不会拿别的日期顶替。
        self.assertEqual(bar_time[:10], as_of)

    def test_classify_bar_time_boundaries_and_timezone(self):
        cases = [
            ("2024-01-02 09:14", "closed"),
            ("2024-01-02 09:15", "pre"),
            ("2024-01-02 09:25", "pre"),
            ("2024-01-02 09:29", "pre"),
            ("2024-01-02 09:30", "continuous"),
            ("2024-01-02 11:30", "continuous"),
            ("2024-01-02 11:31", "closed"),
            ("2024-01-02 13:00", "continuous"),
            ("2024-01-02 15:00", "continuous"),
            ("2024-01-02 15:05", "post"),
        ]
        for stamp, expected in cases:
            self.assertEqual(data.classify_bar_time(pd.Timestamp(stamp), "1min"), expected, stamp)
        self.assertEqual(data.classify_bar_time(pd.Timestamp("2024-01-02"), "D"), "close")
        # naive 视为北京时间；aware 先换算再判定（UTC 01:25 = 北京 09:25）。
        aware = pd.Timestamp("2024-01-02 01:25", tz="UTC")
        self.assertEqual(data.classify_bar_time(aware, "1min"), "pre")
        self.assertEqual(data.market_timestamp(aware).hour, 9)

    def test_validate_bar_time_strict_and_lenient(self):
        clean = pd.DataFrame({"trade_time": pd.to_datetime(["2024-01-02 09:31", "2024-01-02 14:59"])})
        self.assertEqual(data.validate_bar_time(clean, freq="1min"), "continuous")
        dirty = pd.DataFrame(
            {"trade_time": pd.to_datetime(["2024-01-02 09:25", "2024-01-02 09:31", "2024-01-02 15:05"])}
        )
        with self.assertRaises(ValueError) as ctx:
            data.validate_bar_time(dirty, freq="1min")
        self.assertIn("pre", str(ctx.exception))
        self.assertIn("post", str(ctx.exception))
        self.assertEqual(data.validate_bar_time(dirty, freq="1min", strict=False), "post")
        daily = pd.DataFrame({"trade_date": pd.to_datetime(["2024-01-02"])})
        self.assertEqual(data.validate_bar_time(daily), "close")

    def test_continuous_bars_excludes_auction_and_post(self):
        df = pd.DataFrame(
            {
                "trade_time": pd.to_datetime(
                    ["2024-01-02 09:25", "2024-01-02 09:31", "2024-01-02 15:05"]
                ),
                "close": [10.0, 10.1, 10.2],
            }
        )
        kept = data.continuous_bars(df, freq="1min")
        self.assertEqual(len(kept), 1)
        self.assertEqual(float(kept["close"].iloc[0]), 10.1)
        self.assertEqual(len(data.continuous_bars(df.iloc[0:0], freq="1min")), 0)

    def test_empty_frame_raises(self):
        with self.assertRaises(ValueError):
            data.latest_bar_time(pd.DataFrame())

    def test_unknown_freq_raises(self):
        df = pd.DataFrame({"trade_date": pd.to_datetime(["2024-01-02"])})
        with self.assertRaises(ValueError):
            data.latest_bar_time(df, freq="1m")


class FakeUniverseClient:
    """多代码 Tushare 替身：按 ``ts_code`` 分发 daily / adj_factor，并记录调用。"""

    def __init__(self, daily: dict[str, pd.DataFrame], factors: dict[str, pd.DataFrame] | None = None):
        self.daily = daily
        self.factors = factors or {}
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def _window(df: pd.DataFrame, start, end) -> pd.DataFrame:
        out = df.copy()
        if start:
            out = out[out["trade_date"] >= pd.Timestamp(start)]
        if end:
            out = out[out["trade_date"] <= pd.Timestamp(end)]
        return out

    def query(self, api_name, **kwargs):
        code = str(kwargs.get("ts_code") or "")
        self.calls.append((api_name, code))
        frame = self.daily.get(code) if api_name == "daily" else self.factors.get(code)
        if frame is None:
            return pd.DataFrame()
        return self._window(frame, kwargs.get("start_date"), kwargs.get("end_date"))


def _universe_frames(codes: tuple[str, ...], days: int = 6) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """构造多代码行情与复权因子（因子 1.0,1.5,2.0,...，每只股票基准不同）。"""
    dates = pd.bdate_range("2025-01-02", periods=days)
    daily: dict[str, pd.DataFrame] = {}
    factors: dict[str, pd.DataFrame] = {}
    for offset, code in enumerate(codes):
        close = np.arange(len(dates), dtype=float) + 10.0 + offset
        daily[code] = pd.DataFrame(
            {
                "ts_code": [code] * len(dates),
                "trade_date": dates,
                "open": close - 0.2,
                "high": close + 0.5,
                "low": close - 0.5,
                "close": close,
                "pre_close": close - 1.0,
                "vol": (np.arange(len(dates), dtype=float) + 1.0) * 1000 + offset * 100,
                "amount": (np.arange(len(dates), dtype=float) + 1.0) * 10000 + offset * 1000,
            }
        )
        factors[code] = pd.DataFrame(
            {"trade_date": dates, "adj_factor": 1.0 + 0.5 * np.arange(len(dates), dtype=float) + offset}
        )
    return daily, factors


class DailyDatasetTests(unittest.TestCase):
    """plan-20261103-011：日线缓存按 trade_date 分区 + 横截面 scan。

    覆盖验收：分区落盘形状、scan 与逐股读取逐值一致、热路径不再联网/逐股 load、
    逐股缓存变化即失效重建、缺口代码回填、``end`` 截止语义、面板 API 兼容。
    """

    CODES = ("000001.SZ", "600519.SH")
    DELISTED = "600000.SH"
    START = "2025-01-02"
    END = "2025-01-09"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.daily, self.factors = _universe_frames(self.CODES)

    def tearDown(self):
        self.tmp.cleanup()

    @contextmanager
    def env(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(data, "DAILY_DIR", self.root))
            stack.enter_context(patch.object(data, "CAL_PATH", self.root / "trade_cal.parquet"))
            stack.enter_context(patch.object(data, "_DAILY_MEM", {}))
            stack.enter_context(patch.object(data, "_DEGRADED", {}))
            stack.enter_context(patch.object(data, "_CAL_CACHE", {}))
            stack.enter_context(patch.object(data, "_today", return_value=pd.Timestamp("2025-01-10")))
            stack.enter_context(
                patch.object(
                    data,
                    "_now",
                    side_effect=lambda: data._today().normalize() + pd.Timedelta(hours=17),
                )
            )
            stack.enter_context(
                patch.object(
                    data,
                    "last_completed_trade_date",
                    side_effect=lambda now=None: data._today().normalize(),
                )
            )
            yield

    def seed(self, codes: tuple[str, ...] | None = None, adj: str | None = "qfq", end: str | None = None) -> None:
        """用真实 load_daily 写逐股缓存（等价旧缓存形态）。"""
        codes = codes or self.CODES
        client = FakeUniverseClient(self.daily, self.factors)
        for code in codes:
            data.load_daily(code, start=self.START, end=end or self.END, adj=adj, client=client)

    def scan(self, codes=None, **kwargs):
        return data.scan_daily(
            list(codes or self.CODES), start=kwargs.pop("start", self.START), end=kwargs.pop("end", self.END), **kwargs
        )

    def with_delisted(self, last_bar: str = "2025-01-03") -> None:
        """在股票池里加一只「退市日早于请求 start」的股票（行情与因子都止于 last_bar）。"""
        self.daily, self.factors = _universe_frames((*self.CODES, self.DELISTED))
        cut = pd.Timestamp(last_bar)
        self.daily[self.DELISTED] = self.daily[self.DELISTED][self.daily[self.DELISTED]["trade_date"] <= cut]
        self.factors[self.DELISTED] = self.factors[self.DELISTED][self.factors[self.DELISTED]["trade_date"] <= cut]

    def with_suspended(self, last_bar: str, days: int = 7) -> str:
        """在股票池里加一只从 ``last_bar`` 之后停牌的股票（行情止于该日）。"""
        code = "300750.SZ"
        self.daily, self.factors = _universe_frames((*self.CODES, code), days=days)
        cut = pd.Timestamp(last_bar)
        self.daily[code] = self.daily[code][self.daily[code]["trade_date"] <= cut]
        self.factors[code] = self.factors[code][self.factors[code]["trade_date"] <= cut]
        return code

    def dataset_dir(self, adj: str = "qfq") -> Path:
        return self.root / "_dataset" / f"adj={data._adj_key(adj)}"

    def read_meta(self, adj: str = "qfq") -> dict:
        return json.loads((self.dataset_dir(adj) / "_meta.json").read_text(encoding="utf-8"))

    # --- 短历史（缓存起点晚于请求起点）------------------------------------
    def truncate_cache(self, code: str, first: str = "2025-01-07", adj: str | None = "qfq") -> None:
        """把逐股缓存截到 ``first`` 之后，模拟「缓存起点晚于请求起点」。"""
        path, meta_path = data._cache_paths(code, adj)
        frame = pd.read_parquet(path)
        frame = frame[frame["trade_date"] >= pd.Timestamp(first)].reset_index(drop=True)
        frame.to_parquet(path, index=False)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["start"] = pd.Timestamp(first).strftime("%Y%m%d")
        meta["rows"] = len(frame)
        meta["fetched_at"] = "2025-01-09"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        data._DAILY_MEM.clear()

    def mark_cache_start_verified(self, code: str, start: str | None = None, adj: str | None = "qfq") -> None:
        """把 meta.start 改回请求起点：模拟当天已按 ``<= start_eff`` 请求验证过。"""
        _, meta_path = data._cache_paths(code, adj)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["start"] = (start or self.START).replace("-", "")
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        data._DAILY_MEM.clear()

    # --- 分区落盘形状 -----------------------------------------------------
    def test_scan_daily_writes_trade_date_partitions(self):
        with self.env():
            self.seed()
            out = self.scan()
        self.assertEqual(len(out), len(self.CODES) * 6)
        builds = sorted(self.dataset_dir().glob("build=*"))
        self.assertEqual(len(builds), 1)
        partitions = sorted(p.name for p in builds[0].glob("trade_date=*"))
        self.assertEqual(
            partitions,
            [f"trade_date={d}" for d in ("20250102", "20250103", "20250106", "20250107", "20250108", "20250109")],
        )
        part_file = next(builds[0].glob("trade_date=*/part-*.parquet"))
        stored = pd.read_parquet(part_file)
        # 分区列由目录名提供，不重复落进文件（否则 scan 时同名列冲突）。
        self.assertNotIn("trade_date", stored.columns)
        self.assertEqual(set(stored["ts_code"]), set(self.CODES))

        meta = self.read_meta()
        self.assertEqual(meta["version"], data.DATASET_VERSION)
        self.assertEqual(meta["adj"], "qfq")
        self.assertEqual(meta["end_eff"], "20250109")
        self.assertEqual(sorted(meta["codes"]), sorted(self.CODES))
        self.assertEqual(meta["rows"], len(out))

    def test_scan_daily_matches_per_code_load_daily(self):
        with self.env():
            self.seed()
            scanned = self.scan()
            per_code = pd.concat(
                [data.load_daily(code, start=self.START, end=self.END, adj="qfq") for code in self.CODES],
                ignore_index=True,
            ).sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
        self.assertEqual(scanned.attrs["adjustment"]["adj_source"], "daily_dataset")
        self.assertEqual(scanned.attrs["adjustment"]["adj"], "qfq")
        self.assertEqual(sorted(scanned.attrs["adjustment"]["adj_bases"]), sorted(self.CODES))
        columns = list(per_code.columns)
        pd.testing.assert_frame_equal(
            scanned[columns].reset_index(drop=True),
            per_code[columns],
            check_dtype=False,
        )

    def test_columns_argument_projects_without_extra_fetch(self):
        with self.env():
            self.seed()
            out = self.scan(columns=["ts_code", "trade_date", "close"])
        self.assertEqual(list(out.columns), ["ts_code", "trade_date", "close"])
        self.assertEqual(len(out), len(self.CODES) * 6)

    # --- 热路径：不再逐股 load / 不联网 -----------------------------------
    def test_warm_scan_reuses_dataset_without_touching_network(self):
        with self.env():
            self.seed()
            first = self.scan()
            build = self.read_meta()["build"]
            data._DAILY_MEM.clear()
            # 热路径既不该联网，也不该逐股 load 拼面板（验收 2：横截面直接 scan）。
            no_per_code = patch.object(data, "load_daily", side_effect=AssertionError("热路径不应逐股 load"))
            with (
                patch.object(data, "_fetch_daily", side_effect=AssertionError("热路径不应联网")),
                no_per_code,
            ):
                second = self.scan()
                data.load_daily_panel(list(self.CODES), start=self.START, end=self.END)
            status = data.dataset_status("qfq")
        self.assertEqual(len(first), len(second))
        self.assertEqual(self.read_meta()["build"], build)  # 没有重建
        self.assertTrue(status["usable"])
        pd.testing.assert_frame_equal(first.reset_index(drop=True), second.reset_index(drop=True), check_dtype=False)

    # --- ADR-011：逐股缓存变化即失效 --------------------------------------
    def test_dataset_is_rebuilt_when_per_code_cache_changes(self):
        with self.env():
            self.seed()
            self.scan()
            first_build = self.read_meta()["build"]

            path, _ = data._cache_paths("000001.SZ", "qfq")
            edited = pd.read_parquet(path)
            edited["vol"] = edited["vol"] * 2
            edited.to_parquet(path, index=False)  # 文件签名变化 → 数据集不可再用

            data._DAILY_MEM.clear()
            out = self.scan()
            status = data.dataset_status("qfq")
        self.assertNotEqual(self.read_meta()["build"], first_build)
        self.assertTrue(status["usable"])
        bumped = out.loc[out["ts_code"] == "000001.SZ", "vol"].to_numpy(dtype=float)
        self.assertTrue(np.allclose(bumped, self.daily["000001.SZ"]["vol"].to_numpy(dtype=float) * 2))

    def test_legacy_per_code_cache_is_migrated_by_scan(self):
        """旧缓存形态（只有逐股 parquet+json，没有 _dataset）可直接迁移。"""
        with self.env():
            self.seed()
            self.assertFalse(self.dataset_dir().exists())
            out = self.scan()
        self.assertTrue((self.dataset_dir() / "_meta.json").exists())
        self.assertEqual(len(out), len(self.CODES) * 6)

    # --- 缺口回填 ---------------------------------------------------------
    def test_missing_code_is_fetched_and_added_to_dataset(self):
        third = "300750.SZ"
        daily, factors = _universe_frames((third,))
        with self.env():
            self.seed()
            self.scan()
            client = FakeUniverseClient(daily, factors)
            with patch.object(data, "get_client", return_value=client):
                out = data.scan_daily([third], start=self.START, end=self.END, adj="qfq")
            status = data.dataset_status("qfq")
        self.assertEqual(set(out["ts_code"]), {third})
        self.assertIn(("daily", third), client.calls)
        # 补齐后重新落盘的数据集覆盖全部已缓存代码，而不是只剩本次请求的那一只。
        self.assertEqual(status["codes"], len(self.CODES) + 1)

    # --- 时间语义 ---------------------------------------------------------
    def test_end_eff_limits_rows_and_is_recorded(self):
        with self.env():
            self.seed()
            # 请求截止更早的日期时，逐股缓存里的 qfq 基准（末行因子）不再匹配，
            # scan 会回退 load_daily 重拉；用替身客户端保证这条回退路径不联网。
            with patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)):
                out = self.scan(end="2025-01-06")
            meta = self.read_meta()
        self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-06"))
        self.assertEqual(meta["end_eff"], "20250106")
        self.assertEqual(meta["end"], "20250106")

    def test_stale_last_bar_from_fresh_cache_is_included(self):
        """按 end_eff 拉过的缓存里最后 bar 更早（停牌/退市）不算缺失，历史行照常入集。"""
        with self.env():
            self.seed(end="2025-01-10")  # 缓存 meta.end=2025-01-10，但行情只到 01-09
            with patch.object(data, "_fetch_daily", side_effect=AssertionError("不该联网重拉")):
                out = self.scan(end="2025-01-10")
            status = data.dataset_status("qfq")
            meta = self.read_meta()
        self.assertEqual(len(out), len(self.CODES) * 6)
        self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-09"))
        self.assertTrue(status["usable"])  # 不再因为最后 bar 早于 end_eff 而永久失效
        self.assertEqual(sorted(status["stale_codes"]), sorted(self.CODES))
        self.assertEqual(list(meta["codes"]), sorted(self.CODES))

    def test_premarket_scan_reuses_completed_dataset_without_network_or_write(self):
        """盘前/周末/节假日：缓存与数据集已覆盖最近完成日时零联网、零写盘。"""
        self.daily, self.factors = _universe_frames(self.CODES, days=7)
        with self.env():
            self.seed(end="2025-01-10")
            self.scan(end="2025-01-10")
            build = self.read_meta()["build"]
            before = {"dataset": data._file_signature(self.dataset_dir() / "_meta.json")}
            before.update({code: data._file_signature(data._cache_paths(code, "qfq")[0]) for code in self.CODES})
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 01:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "load_daily", side_effect=AssertionError("盘前不应逐股补抓")),
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("盘前不应重建")),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("盘前不应联网")),
            ):
                out = self.scan(start="2025-01-02", end="2025-01-13")
                # 显式历史区间不参与 end_eff 夹取。
                self.assertEqual(data._effective_end("2025-01-06"), pd.Timestamp("2025-01-06"))
            status = data.dataset_status("qfq")
            after = {"dataset": data._file_signature(self.dataset_dir() / "_meta.json")}
            after.update({code: data._file_signature(data._cache_paths(code, "qfq")[0]) for code in self.CODES})
            self.assertEqual(self.read_meta()["build"], build)
        self.assertEqual(len(out), len(self.CODES) * 7)
        self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-10"))
        self.assertTrue(status["usable"])
        self.assertEqual(before, after)

    def test_intraday_build_is_not_reused_after_settle(self):
        """15:05 构建（end_eff=今日、末行=昨日）到 16:00 必须重建并补抓到当日新 bar。"""
        self.daily, self.factors = _universe_frames(self.CODES, days=7)
        with self.env():
            self.seed(end="2025-01-09")
            records: dict[str, dict] = {}
            for code in self.CODES:
                path, meta_path = data._cache_paths(code, "qfq")
                cache_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                cache_meta.update(
                    {
                        "end": "20250110",
                        "fetched_at": "2025-01-10",
                        "fetched_at_ts": "2025-01-10T15:05:00",
                    }
                )
                meta_path.write_text(json.dumps(cache_meta, ensure_ascii=False), encoding="utf-8")
                records[code] = {
                    **data._file_signature(path),
                    "rows": 6,
                    "base_factor": cache_meta["base_factor"],
                    "adj_base": cache_meta["adj_base"],
                    "fetched_at": "2025-01-10",
                    "first_date": "20250102",
                    "last_date": "20250109",
                    "last_bar": "20250109",
                    "stale_end": True,
                    "end_confirmed": False,
                }
            self.dataset_dir().mkdir(parents=True, exist_ok=True)
            (self.dataset_dir() / "_meta.json").write_text(
                json.dumps(
                    {
                        "version": data.DATASET_VERSION,
                        "adj": "qfq",
                        "build": "20250110-intraday",
                        "start": "20250102",
                        "end": "20250109",
                        "end_eff": "20250110",
                        "requested_start": "20250102",
                        "built_at": "2025-01-10T15:05:00",
                        "built_day": "2025-01-10",
                        "end_confirmed": False,
                        "codes": records,
                        "excluded": {},
                        "rows": 12,
                        "partition_files": 6,
                        "skipped": {},
                        "root": str(self.dataset_dir()),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            data._DAILY_MEM.clear()
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-10 15:05")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
            ):
                self.assertFalse(data.dataset_status("qfq")["usable"])

            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-10 16:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "get_client", return_value=client),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
            ):
                out = self.scan(start="2025-01-02", end="2025-01-10")
                refetched = [call.args[0] for call in load_spy.call_args_list]
            meta = self.read_meta()
            status = data.dataset_status("qfq")
        self.assertEqual(sorted(refetched), sorted(self.CODES))
        self.assertEqual(len(out), len(self.CODES) * 7)
        self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-10"))
        self.assertEqual(meta["end_eff"], "20250110")
        self.assertEqual(meta["end"], "20250110")
        self.assertTrue(status["usable"])

    def test_base_factor_change_invalidates_dataset_and_refetches(self):
        """逐股 meta 的 base_factor 被改写时必须绕过数据集复用并重新拉取。"""
        with self.env():
            self.seed(end="2025-01-10")
            self.scan(end="2025-01-10")
            first_build = self.read_meta()["build"]
            for code in self.CODES:
                _, meta_path = data._cache_paths(code, "qfq")
                cache_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                cache_meta["base_factor"] = float(cache_meta["base_factor"]) + 1.0
                meta_path.write_text(json.dumps(cache_meta, ensure_ascii=False), encoding="utf-8")
            data._DAILY_MEM.clear()
            self.assertFalse(data.dataset_status("qfq")["usable"])
            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "get_client", return_value=client),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
            ):
                out = self.scan(end="2025-01-10")
                refetched = [call.args[0] for call in load_spy.call_args_list]
            status = data.dataset_status("qfq")
            meta = self.read_meta()
        self.assertEqual(sorted(refetched), sorted(self.CODES))
        self.assertNotEqual(meta["build"], first_build)
        self.assertTrue(status["usable"])
        self.assertEqual(len(out), len(self.CODES) * 6)

    def test_refresh_bypasses_confirmed_dataset_and_refetches(self):
        """refresh=True 不信任已确认数据集，逐股强制重拉。"""
        with self.env():
            self.seed(end="2025-01-10")
            self.scan(end="2025-01-10")
            first_build = self.read_meta()["build"]
            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "get_client", return_value=client),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
            ):
                out = self.scan(end="2025-01-10", refresh=True)
                refetched = [call.args[0] for call in load_spy.call_args_list]
            meta = self.read_meta()
        self.assertEqual(sorted(refetched), sorted(self.CODES))
        self.assertNotEqual(meta["build"], first_build)
        self.assertEqual(len(out), len(self.CODES) * 6)

    def test_late_bar_after_settle_is_refetched_next_day_once(self):
        """17:00 已确认无 bar，次日 08:00 数据源补发昨日 K 线时必须重拉一次。"""
        self.daily, self.factors = _universe_frames(self.CODES, days=7)
        with self.env():
            # 模拟昨日收盘后：缓存请求到 01-10，但行情只到 01-09。
            self.seed(end="2025-01-09")
            for code in self.CODES:
                _, meta_path = data._cache_paths(code, "qfq")
                cache_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                cache_meta.update(
                    {
                        "end": "20250110",
                        "fetched_at": "2025-01-10",
                        "fetched_at_ts": "2025-01-10T17:00:00",
                    }
                )
                meta_path.write_text(json.dumps(cache_meta, ensure_ascii=False), encoding="utf-8")
            data._DAILY_MEM.clear()
            with patch.object(data, "_fetch_daily", side_effect=AssertionError("当天已确认无 bar")):
                self.scan(end="2025-01-10")
            self.assertTrue(data.dataset_status("qfq")["usable"])

            # 次日 08:00：数据源已补发 01-10 的 bar，必须复核并补抓。
            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 08:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "get_client", return_value=client),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
            ):
                out = self.scan(start=self.START, end="2025-01-13")
                refetched = [call.args[0] for call in load_spy.call_args_list]
            status = data.dataset_status("qfq")
            self.assertEqual(sorted(refetched), sorted(self.CODES))
            self.assertEqual(len(out), len(self.CODES) * 7)
            self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-10"))
            self.assertTrue(status["usable"])

            # 同日复核成功后不再重复联网。
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 09:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "load_daily", side_effect=AssertionError("同日不应再次补抓")),
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("同日不应再重建")),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("同日不应再联网")),
            ):
                again = self.scan(start=self.START, end="2025-01-13")
        self.assertEqual(len(again), len(self.CODES) * 7)

    def test_late_bar_after_recheck_is_refetched_next_open_day(self):
        """D 收盘后复核仍无 bar 并写下 end_checked_on=D，D+1 迟到 K 线不得被跳过。"""
        self.daily, self.factors = _universe_frames(self.CODES, days=6)
        with self.env():
            self.seed(end="2025-01-09")
            for code in self.CODES:
                _, meta_path = data._cache_paths(code, "qfq")
                cache_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                cache_meta.update(
                    {
                        "end": "20250110",
                        "fetched_at": "2025-01-10",
                        "fetched_at_ts": "2025-01-10T17:00:00",
                    }
                )
                meta_path.write_text(json.dumps(cache_meta, ensure_ascii=False), encoding="utf-8")
            data._DAILY_MEM.clear()

            # D 17:00 因起始窗口未覆盖而重拉，数据源仍无 D bar：
            # 复核后应写下 end_checked_on=D。
            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-10 17:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "get_client", return_value=client),
            ):
                for code in self.CODES:
                    data.load_daily(code, start="2025-01-01", end="2025-01-10", adj="qfq", client=client)
            for code in self.CODES:
                _, meta_path = data._cache_paths(code, "qfq")
                self.assertEqual(
                    json.loads(meta_path.read_text(encoding="utf-8")).get("end_checked_on"),
                    "2025-01-10",
                )

            # D+1 盘前数据源补发 D bar：end_checked_on=D 不能再被当成已完成。
            self.daily, self.factors = _universe_frames(self.CODES, days=7)
            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 08:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "get_client", return_value=client),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
                patch.object(data, "_fetch_daily", wraps=data._fetch_daily) as fetch_spy,
            ):
                out = self.scan(start=self.START, end="2025-01-13")
                refetched = [call.args[0] for call in load_spy.call_args_list]
                fetched = [call.args[1] for call in fetch_spy.call_args_list]
            self.assertEqual(sorted(refetched), sorted(self.CODES))
            self.assertEqual(sorted(fetched), sorted(self.CODES))
            self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-10"))
            self.assertTrue(data.dataset_status("qfq")["usable"])

            # 同日第二次扫描不再请求。
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 09:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "load_daily", side_effect=AssertionError("同日不应再次补抓")),
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("同日不应再重建")),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("同日不应再联网")),
            ):
                again = self.scan(start=self.START, end="2025-01-13")
        self.assertEqual(len(again), len(self.CODES) * 7)

    def test_suspended_no_bar_recheck_once_per_day(self):
        """次日复核仍无 bar：记下 end_checked_on，当天后续扫描不再重复联网。"""
        with self.env():
            # 17:00 已确认 01-10 无 bar（行情只到 01-09）。
            self.seed(end="2025-01-10")
            self.scan(end="2025-01-10")
            self.assertTrue(data.dataset_status("qfq")["usable"])

            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 08:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "get_client", return_value=client),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
            ):
                out = self.scan(start=self.START, end="2025-01-13")
                refetched = [call.args[0] for call in load_spy.call_args_list]
            self.assertEqual(sorted(refetched), sorted(self.CODES))
            self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-09"))
            self.assertTrue(data.dataset_status("qfq")["usable"])
            for code in self.CODES:
                _, meta_path = data._cache_paths(code, "qfq")
                self.assertEqual(
                    json.loads(meta_path.read_text(encoding="utf-8")).get("end_checked_on"), "2025-01-13"
                )

            # 同日 09:00：已复核过，不再补抓/重建。
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 09:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "load_daily", side_effect=AssertionError("同日不应再次补抓")),
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("同日不应再重建")),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("同日不应再联网")),
            ):
                again = self.scan(start=self.START, end="2025-01-13")

            # D+2 仍请求历史 D：复核边界已过，不应再次重复请求。
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-14")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-14 08:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "load_daily", side_effect=AssertionError("历史区间不应重复补抓")),
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("历史区间不应再重建")),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("历史区间不应再联网")),
            ):
                historical = self.scan(start=self.START, end="2025-01-10")
        self.assertEqual(len(again), len(self.CODES) * 6)
        self.assertEqual(len(historical), len(self.CODES) * 6)

    def test_load_daily_reuses_across_day_when_cache_covers_completed_end(self):
        """load_daily 自身跨日复用：缓存已覆盖最近完成日时盘前零联网。"""
        self.daily, self.factors = _universe_frames(self.CODES, days=7)
        with self.env():
            self.seed(end="2025-01-10")
            before = {code: data._file_signature(data._cache_paths(code, "qfq")[0]) for code in self.CODES}
            data._DAILY_MEM.clear()
            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 01:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "get_client", return_value=client),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("盘前不应联网")),
            ):
                out = data.load_daily("000001.SZ", start=self.START, end="2025-01-13", adj="qfq")
            after = {code: data._file_signature(data._cache_paths(code, "qfq")[0]) for code in self.CODES}
        self.assertEqual(len(out), 7)
        self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-10"))
        self.assertEqual(before, after)

    def test_load_daily_refetches_when_base_factor_changed(self):
        """逐股 meta 的复权基准被改写时，load_daily 必须绕过缓存重拉。"""
        self.daily, self.factors = _universe_frames(self.CODES, days=7)
        with self.env():
            self.seed(end="2025-01-10")
            _, meta_path = data._cache_paths("000001.SZ", "qfq")
            cache_meta = json.loads(meta_path.read_text(encoding="utf-8"))
            original_base = cache_meta["base_factor"]
            cache_meta["base_factor"] = float(original_base) + 1.0
            meta_path.write_text(json.dumps(cache_meta, ensure_ascii=False), encoding="utf-8")
            data._DAILY_MEM.clear()
            client = FakeUniverseClient(self.daily, self.factors)
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-13 01:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                patch.object(data, "get_client", return_value=client),
                patch.object(data, "_fetch_daily", wraps=data._fetch_daily) as fetch_spy,
            ):
                out = data.load_daily("000001.SZ", start=self.START, end="2025-01-13", adj="qfq")
            refreshed = json.loads(meta_path.read_text(encoding="utf-8"))
        self.assertTrue(fetch_spy.called)
        self.assertEqual(len(out), 7)
        self.assertEqual(float(refreshed["base_factor"]), float(original_base))

    def test_weekend_scan_reuses_friday_dataset(self):
        """周六/周日首次扫描：end_eff 落回周五，零联网、零写盘。"""
        self.daily, self.factors = _universe_frames(self.CODES, days=7)
        with self.env():
            self.seed(end="2025-01-10")
            self.scan(end="2025-01-10")
            before = {code: data._file_signature(data._cache_paths(code, "qfq")[0]) for code in self.CODES}
            for day in ("2025-01-11", "2025-01-12"):
                with self.subTest(day=day):
                    with (
                        patch.object(data, "_today", return_value=pd.Timestamp(day)),
                        patch.object(data, "_now", return_value=pd.Timestamp(f"{day} 01:00")),
                        patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                        patch.object(
                            data,
                            "last_open_date",
                            side_effect=lambda d: data.last_completed_trade_date(d),
                        ),
                        patch.object(data, "load_daily", side_effect=AssertionError("周末不应补抓")),
                        patch.object(data, "build_daily_dataset", side_effect=AssertionError("周末不应重建")),
                        patch.object(data, "_fetch_daily", side_effect=AssertionError("周末不应联网")),
                    ):
                        self.assertEqual(data._effective_end(day), pd.Timestamp("2025-01-10"))
                        out = self.scan(start=self.START, end=day)
                    self.assertEqual(len(out), len(self.CODES) * 7)
                    self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-10"))
            after = {code: data._file_signature(data._cache_paths(code, "qfq")[0]) for code in self.CODES}
        self.assertEqual(before, after)

    def test_holiday_scan_reuses_previous_trading_day_dataset(self):
        """节假日（01-29）首次扫描：end_eff 夹到 01-27，复用已落定数据集。"""
        self.daily, self.factors = _universe_frames(self.CODES, days=18)
        with self.env():
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-27")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-27 17:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-27")),
            ):
                self.seed(end="2025-01-27")
                self.scan(end="2025-01-27")
            before = {code: data._file_signature(data._cache_paths(code, "qfq")[0]) for code in self.CODES}
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-29")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-29 01:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-27")),
                patch.object(
                    data,
                    "last_open_date",
                    side_effect=lambda d: data.last_completed_trade_date(d),
                ),
                patch.object(data, "load_daily", side_effect=AssertionError("节假日不应补抓")),
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("节假日不应重建")),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("节假日不应联网")),
            ):
                self.assertEqual(data._effective_end("2025-01-29"), pd.Timestamp("2025-01-27"))
                out = self.scan(start=self.START, end="2025-01-29")
            after = {code: data._file_signature(data._cache_paths(code, "qfq")[0]) for code in self.CODES}
        self.assertEqual(len(out), len(self.CODES) * 18)
        self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-27"))
        self.assertEqual(before, after)

    def test_weekend_does_not_recheck_suspended_gap(self):
        """停牌股周五已确认无 bar：周六/周日沿用周五确认，零联网、零写盘。"""
        suspended = self.with_suspended("2025-01-09", days=7)
        codes = (*self.CODES, suspended)
        with self.env():
            self.seed(codes, end="2025-01-10")
            self.scan(codes, end="2025-01-10")
            cache_meta_path = data._cache_paths(suspended, "qfq")[1]
            cache_path = data._cache_paths(suspended, "qfq")[0]
            before_meta = json.loads(cache_meta_path.read_text(encoding="utf-8"))
            before_sig = data._file_signature(cache_path)
            for day in ("2025-01-11", "2025-01-12"):
                with self.subTest(day=day):
                    with (
                        patch.object(data, "_today", return_value=pd.Timestamp(day)),
                        patch.object(data, "_now", return_value=pd.Timestamp(f"{day} 01:00")),
                        patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-10")),
                        patch.object(
                            data,
                            "last_open_date",
                            side_effect=lambda d: data.last_completed_trade_date(d),
                        ),
                        patch.object(data, "load_daily", side_effect=AssertionError("周末不应补抓")),
                        patch.object(data, "build_daily_dataset", side_effect=AssertionError("周末不应重建")),
                        patch.object(data, "_fetch_daily", side_effect=AssertionError("周末不应联网")),
                    ):
                        out = self.scan(codes, start=self.START, end=day)
                    self.assertEqual(
                        len(out), len(self.CODES) * 7 + len(self.daily[suspended])
                    )
                    self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-10"))
                    self.assertEqual(
                        json.loads(cache_meta_path.read_text(encoding="utf-8")), before_meta
                    )
                    self.assertEqual(data._file_signature(cache_path), before_sig)

    def test_holiday_does_not_recheck_suspended_gap(self):
        """节假日沿用节前最后开市日的停牌确认，零联网、零写盘。"""
        suspended = self.with_suspended("2025-01-24", days=18)
        codes = (*self.CODES, suspended)
        with self.env():
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-27")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-27 17:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-27")),
            ):
                self.seed(codes, end="2025-01-27")
                self.scan(codes, end="2025-01-27")
            cache_meta_path = data._cache_paths(suspended, "qfq")[1]
            cache_path = data._cache_paths(suspended, "qfq")[0]
            before_meta = json.loads(cache_meta_path.read_text(encoding="utf-8"))
            before_sig = data._file_signature(cache_path)
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-29")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-29 01:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-27")),
                patch.object(
                    data,
                    "last_open_date",
                    side_effect=lambda d: data.last_completed_trade_date(d),
                ),
                patch.object(data, "load_daily", side_effect=AssertionError("节假日不应补抓")),
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("节假日不应重建")),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("节假日不应联网")),
            ):
                self.assertEqual(data._effective_end("2025-01-29"), pd.Timestamp("2025-01-27"))
                out = self.scan(codes, start=self.START, end="2025-01-29")
            self.assertEqual(len(out), len(self.CODES) * 18 + len(self.daily[suspended]))
            self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-27"))
            self.assertEqual(json.loads(cache_meta_path.read_text(encoding="utf-8")), before_meta)
            self.assertEqual(data._file_signature(cache_path), before_sig)

    def test_post_holiday_rechecks_suspended_gap_once_then_reuses(self):
        """节后首个开市日复核一次停牌缺口；同日第二次扫描不再请求。"""
        suspended = self.with_suspended("2025-01-24", days=18)
        codes = (*self.CODES, suspended)
        with self.env():
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-01-27")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-01-27 17:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-27")),
            ):
                self.seed(codes, end="2025-01-27")
                self.scan(codes, end="2025-01-27")
            cache_meta_path = data._cache_paths(suspended, "qfq")[1]
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-02-05")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-02-05 08:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-27")),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
                patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)),
            ):
                out = self.scan(codes, start=self.START, end="2025-02-05")
                refetched = [call.args[0] for call in load_spy.call_args_list]
            self.assertEqual(refetched, [suspended])
            cache_meta = json.loads(cache_meta_path.read_text(encoding="utf-8"))
            self.assertEqual(cache_meta["end_checked_on"], "2025-02-05")
            self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-27"))
            with (
                patch.object(data, "_today", return_value=pd.Timestamp("2025-02-05")),
                patch.object(data, "_now", return_value=pd.Timestamp("2025-02-05 09:00")),
                patch.object(data, "last_completed_trade_date", return_value=pd.Timestamp("2025-01-27")),
                patch.object(data, "load_daily", side_effect=AssertionError("同一天不应重复补抓")),
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("同一天不应重建")),
                patch.object(data, "_fetch_daily", side_effect=AssertionError("同一天不应联网")),
            ):
                again = self.scan(codes, start=self.START, end="2025-02-05")
            self.assertEqual(len(again), len(out))
            self.assertEqual(
                json.loads(cache_meta_path.read_text(encoding="utf-8")), cache_meta
            )

    def test_stale_end_gap_is_refetched_once_then_served_from_dataset(self):
        """旧缓存的活跃股补抓一次即入集：不能因为最后 bar 早于 end_eff 就永久缺席。"""
        stale = "600519.SH"
        with self.env():
            self.seed(end="2025-01-09")
            # 000001.SZ 已按 end=2025-01-10 拉过 → 入集；600519.SH 仍停在 01-09 → 补抓。
            self.seed(("000001.SZ",), end="2025-01-10")
            with (
                patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
            ):
                out = self.scan(end="2025-01-10")
                refetched = [c.args[0] for c in load_spy.call_args_list]
                status = data.dataset_status("qfq")
                meta = self.read_meta()
                # 第二次扫描完全走数据集：既不再重建，也不再逐股重拉。
                with (
                    patch.object(data, "build_daily_dataset", side_effect=AssertionError("不该重建")),
                    patch.object(data, "load_daily", side_effect=AssertionError("不该逐股重拉")),
                    patch.object(data, "_fetch_daily", side_effect=AssertionError("不该联网")),
                ):
                    again = self.scan(end="2025-01-10")
        self.assertEqual(refetched, [stale])
        self.assertEqual(set(out["ts_code"]), set(self.CODES))
        self.assertEqual(len(out), len(self.CODES) * 6)
        self.assertEqual(pd.Timestamp(out.loc[out["ts_code"] == stale, "trade_date"].max()), pd.Timestamp("2025-01-09"))
        self.assertTrue(status["usable"])
        self.assertEqual(status["skipped"], {})
        self.assertEqual(sorted(status["stale_codes"]), sorted(self.CODES))
        self.assertIsNotNone(meta["codes"][stale]["last_bar"])
        self.assertTrue(again.equals(out))

    def test_window_without_rows_is_a_gap_and_not_refetched(self):
        """缓存已按本次 end_eff 拉过、区间内确实没行：记 no_rows_in_window，不重拉。"""
        with self.env():
            # 按 end=2025-01-11 拉过（行情到 01-09 就没了）→ 缓存自证覆盖 end_eff。
            self.seed(end="2025-01-11")
            summary = data.build_daily_dataset(list(self.CODES), start="2025-01-11", end="2025-01-11", adj="qfq")
            with (
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
                patch.object(data, "_fetch_daily", side_effect=AssertionError("不该联网")),
            ):
                out = self.scan(start="2025-01-11", end="2025-01-11")
                refetched = list(load_spy.call_args_list)
        self.assertEqual(summary["skipped"], dict.fromkeys(self.CODES, "no_rows_in_window"))
        self.assertEqual({rec["reason"] for rec in summary["excluded"].values()}, {"no_rows_in_window"})
        self.assertTrue(out.empty)
        self.assertEqual(refetched, [])  # 缓存已覆盖 end_eff：区间内没行 ≠ 需要重拉

    def test_stale_cache_with_window_after_last_bar_is_refetched(self):
        """旧缓存 + 请求窗口整个落在最后 bar 之后：必须补抓一次并返回新行。"""
        with self.env():
            # 行情本身有 01-10，但缓存只拉到 01-09（模拟昨日缓存）。
            self.daily, self.factors = _universe_frames(self.CODES, days=7)
            self.seed(end="2025-01-09")
            with (
                patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
            ):
                out = self.scan(start="2025-01-10", end="2025-01-10")
                refetched = [c.args[0] for c in load_spy.call_args_list]
        self.assertEqual(sorted(refetched), sorted(self.CODES))
        self.assertEqual(len(out), len(self.CODES))
        self.assertEqual(pd.Timestamp(out["trade_date"].min()), pd.Timestamp("2025-01-10"))
        self.assertEqual(pd.Timestamp(out["trade_date"].max()), pd.Timestamp("2025-01-10"))

    def test_unfetchable_code_is_recorded_as_gap_not_rebuilt_forever(self):
        """退市早于请求 start 的代码补抓失败 → 记 unfetchable 缺口，不再拖累整个数据集。"""
        codes = (*self.CODES, self.DELISTED)
        self.with_delisted()
        with self.env():
            # 正常股票按 01-10 拉过；退市股缓存停在 01-09，补抓也拿不到新行。
            self.seed(self.CODES, end="2025-01-10")
            self.seed((self.DELISTED,), end="2025-01-09")
            with (
                patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)),
                patch.object(data, "load_daily", wraps=data.load_daily) as load_spy,
            ):
                out = self.scan(codes, start="2025-01-06", end="2025-01-10")
                refetched = [c.args[0] for c in load_spy.call_args_list]
                status = data.dataset_status("qfq")
                meta = self.read_meta()
                # 第二次扫描：缺口代码不再重拉、数据集也不再整池重建。
                with (
                    patch.object(data, "build_daily_dataset", side_effect=AssertionError("不该重建")),
                    patch.object(data, "load_daily", side_effect=AssertionError("不该逐股重拉")),
                    patch.object(data, "_fetch_daily", side_effect=AssertionError("不该联网")),
                ):
                    again = self.scan(codes, start="2025-01-06", end="2025-01-10")
        self.assertEqual(refetched, [self.DELISTED])
        self.assertEqual(set(out["ts_code"]), set(self.CODES))
        self.assertEqual(len(out), len(self.CODES) * 4)  # 01-06..01-09
        self.assertTrue(status["usable"])  # 缺口不再让 wanted⊆codes 恒假
        self.assertEqual(status["unfetchable_codes"], [self.DELISTED])
        self.assertEqual(meta["skipped"], {self.DELISTED: "unfetchable"})
        self.assertEqual(meta["excluded"][self.DELISTED]["reason"], "unfetchable")
        record = meta["excluded"][self.DELISTED]
        self.assertTrue(record["attempted_at"].startswith("2025-01-10T"))
        self.assertIn("T", record["attempted_at"])  # 完整时间戳，不再只是日期
        self.assertEqual(record["failure_kind"], "permanent")  # 「无行情数据」= 永久失败
        self.assertEqual(record["ttl_seconds"], data.DEFAULT_UNFETCHABLE_TTL_SECONDS)
        self.assertIsNone(record["retry_after"])  # 永久失败没有重试时刻
        self.assertIn("无行情数据", record["last_error"])
        details = status["unfetchable_details"][self.DELISTED]
        self.assertEqual(details["failure_kind"], "permanent")
        self.assertEqual(details["attempted_at"], record["attempted_at"])
        self.assertTrue(again.equals(out))

    def test_unfetchable_gap_with_all_codes_does_not_degrade(self):
        """codes=None 时同一缺口也不能整池失败或触发无休止重建。"""
        self.with_delisted()
        with self.env():
            self.seed(self.CODES, end="2025-01-10")
            self.seed((self.DELISTED,), end="2025-01-09")
            with patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)):
                out = data.scan_daily(None, start="2025-01-06", end="2025-01-10", adj="qfq")
                status = data.dataset_status("qfq")
            with (
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("不该重建")),
                patch.object(data, "load_daily", side_effect=AssertionError("不该逐股重拉")),
                patch.object(data, "get_client", side_effect=AssertionError("不该联网")),
            ):
                again = data.scan_daily(None, start="2025-01-06", end="2025-01-10", adj="qfq")
        self.assertEqual(set(out["ts_code"]), set(self.CODES))
        self.assertEqual(len(out), len(self.CODES) * 4)
        self.assertTrue(status["usable"])
        self.assertIn(self.DELISTED, status["unfetchable_codes"])
        self.assertTrue(again.equals(out))

    def test_never_cached_code_becomes_unfetchable_gap(self):
        """根本没有缓存、也没有行情的代码（拼错/未上市）只记一次缺口，不拖累其他代码。"""
        ghost = "300750.SZ"
        with self.env():
            self.seed(self.CODES, end="2025-01-10")
            with patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)):
                out = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
                status = data.dataset_status("qfq")
            with (
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("不该重建")),
                patch.object(data, "load_daily", side_effect=AssertionError("不该逐股重拉")),
                patch.object(data, "get_client", side_effect=AssertionError("不该联网")),
            ):
                again = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
        self.assertEqual(set(out["ts_code"]), set(self.CODES))
        self.assertEqual(len(out), len(self.CODES) * 4)
        self.assertTrue(status["usable"])
        self.assertEqual(status["unfetchable_codes"], [ghost])  # 没有缓存签名也不影响容忍
        self.assertTrue(again.equals(out))

    def test_same_day_rebuild_carries_unfetchable_gap(self):
        """同日重建（缓存被别处刷新）要把当天缺口带进新 meta，不能把整池降级回逐股 load。"""
        ghost = "300750.SZ"
        with self.env():
            self.seed(self.CODES, end="2025-01-10")
            with patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)):
                first = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
            build_before = self.read_meta()["build"]
            # 逐股缓存被改写（文件签名变化）→ 数据集必须重建；当天缺口应被携带。
            cache_file = data._cache_paths(self.CODES[0], "qfq")[0]
            stamp = cache_file.stat().st_mtime_ns
            os.utime(cache_file, ns=(stamp + 1_000_000_000, stamp + 1_000_000_000))
            data._DAILY_MEM.clear()
            with (
                patch.object(data, "load_daily", wraps=data.load_daily) as wrapped,
                patch.object(data, "get_client", side_effect=AssertionError("不该联网")),
            ):
                out = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
            refetched = [call.args[0] for call in wrapped.call_args_list]
            status = data.dataset_status("qfq")
        self.assertTrue(out.equals(first))
        self.assertNotEqual(status["build"], build_before)
        self.assertEqual(refetched, [])  # 缺口缓存没变：当天不再重抓
        self.assertTrue(status["usable"])
        self.assertEqual(status["unfetchable_codes"], [ghost])

    def test_unfetchable_gap_is_retried_on_next_day(self):
        """跨日整份 meta 作废：缺口重新尝试一次，随后当天扫描直接命中数据集。"""
        ghost = "300750.SZ"
        with self.env():
            self.daily, self.factors = _universe_frames((*self.CODES, ghost), days=9)
            self.daily.pop(ghost)  # 该代码没有任何行情
            self.factors.pop(ghost)
            self.seed(self.CODES, end="2025-01-10")
            client = FakeUniverseClient(self.daily, self.factors)
            with patch.object(data, "get_client", return_value=client):
                self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
                with patch.object(data, "_today", return_value=pd.Timestamp("2025-01-13")):
                    with patch.object(data, "load_daily", wraps=data.load_daily) as wrapped:
                        out = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-13")
                    refetched = [call.args[0] for call in wrapped.call_args_list]
                    status = data.dataset_status("qfq")
                    with (
                        patch.object(data, "build_daily_dataset", side_effect=AssertionError("不该重建")),
                        patch.object(data, "load_daily", side_effect=AssertionError("不该逐股重拉")),
                        patch.object(data, "get_client", side_effect=AssertionError("不该联网")),
                    ):
                        again = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-13")
        self.assertEqual(refetched.count(ghost), 1)  # 跨日重试恰好一次
        self.assertEqual(status["built_day"], "2025-01-13")
        self.assertEqual(status["unfetchable_codes"], [ghost])
        self.assertEqual(set(out["ts_code"]), set(self.CODES))
        self.assertEqual(len(out), len(self.CODES) * 6)
        self.assertTrue(status["usable"])
        self.assertTrue(again.equals(out))

    def test_transient_failure_retries_after_ttl_same_day(self):
        """瞬时失败（503）只锁 TTL：同一交易日内 TTL 内不重试，过 TTL 允许再补抓一次。"""
        ghost = "300750.SZ"
        fixed = pd.Timestamp("2025-01-10 09:30:00")
        calls: list[str] = []
        real_load = data.load_daily
        client = FakeUniverseClient(self.daily, self.factors)

        def flaky(code, **kwargs):
            if code == ghost:
                calls.append(code)
                raise data.TushareError("HTTP 503 Service Unavailable")
            # 显式注入替身 client：测试不依赖本机 .env 里的 TUSHARE_TOKEN。
            kwargs.setdefault("client", client)
            return real_load(code, **kwargs)

        with self.env(), patch.dict(os.environ, {"ASTOCK_UNFETCHABLE_TTL_SECONDS": "60"}):
            self.seed(self.CODES, end="2025-01-10")
            with (
                patch.object(data, "_now", return_value=fixed),
                patch.object(data, "load_daily", side_effect=flaky),
            ):
                first = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
                record = self.read_meta()["excluded"][ghost]
                # TTL 内（09:31）：缺口被携带，不重复请求。
                later = fixed + pd.Timedelta(seconds=90)
                with patch.object(data, "_now", return_value=fixed + pd.Timedelta(seconds=30)):
                    again = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
                self.assertEqual(len(calls), 1)
                # 过 TTL（09:31:30）：同一交易日内允许再试一次（仍失败 → 记录刷新）。
                with patch.object(data, "_now", return_value=later):
                    self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
                refreshed = self.read_meta()["excluded"][ghost]
        self.assertEqual(record["failure_kind"], "transient")
        self.assertEqual(record["ttl_seconds"], 60.0)
        self.assertEqual(record["retry_after"], "2025-01-10T09:31:00")
        self.assertEqual(record["attempted_at"], "2025-01-10T09:30:00")
        self.assertEqual(record["last_error"], "TushareError: HTTP 503 Service Unavailable")
        self.assertEqual(len(calls), 2)  # 过 TTL 后恰好重试一次
        self.assertEqual(refreshed["attempted_at"], "2025-01-10T09:31:30")
        self.assertEqual(refreshed["retry_after"], "2025-01-10T09:32:30")
        self.assertEqual(set(first["ts_code"]), set(self.CODES))
        self.assertTrue(again.equals(first))
        self.assertTrue(self.read_meta()["built_day"] == "2025-01-10")

    def test_transient_retry_recovery_rejoins_cross_section(self):
        """瞬时失败在 TTL 后重试成功：代码回到横截面并清掉缺口，之后不再重抓/重建。"""
        ghost = "300750.SZ"
        fixed = pd.Timestamp("2025-01-10 17:00:00")
        calls: list[str] = []
        real_load = data.load_daily
        self.daily, self.factors = _universe_frames((*self.CODES, ghost), days=6)
        client = FakeUniverseClient(self.daily, self.factors)

        def flaky(code, **kwargs):
            if code == ghost:
                calls.append(code)
                if len(calls) == 1:
                    raise data.TushareError("HTTP 503 Service Unavailable")
            kwargs.setdefault("client", client)
            return real_load(code, **kwargs)

        with self.env(), patch.dict(os.environ, {"ASTOCK_UNFETCHABLE_TTL_SECONDS": "60"}):
            self.seed(self.CODES, end="2025-01-10")
            with (
                patch.object(data, "_now", return_value=fixed),
                patch.object(data, "load_daily", side_effect=flaky),
            ):
                first = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
                failed_status = data.dataset_status("qfq")
                failed_meta = self.read_meta()
                self.assertNotIn(ghost, set(first["ts_code"]))
                self.assertEqual(failed_status["unfetchable_codes"], [ghost])
                self.assertIn(ghost, failed_meta["excluded"])
                with patch.object(data, "_now", return_value=fixed + pd.Timedelta(seconds=90)):
                    recovered = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
                recovered_status = data.dataset_status("qfq")
                recovered_meta = self.read_meta()
                with (
                    patch.object(data, "build_daily_dataset", side_effect=AssertionError("恢复后不该重建")),
                    patch.object(data, "load_daily", side_effect=AssertionError("恢复后不该逐股重抓")),
                    patch.object(data, "get_client", side_effect=AssertionError("恢复后不该联网")),
                ):
                    again = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
        self.assertEqual(len(calls), 2)  # 一次 503 + TTL 后一次成功
        self.assertIn(ghost, set(recovered["ts_code"]))
        self.assertEqual(len(first), len(self.CODES) * 4)
        self.assertEqual(len(recovered), 3 * 4)
        self.assertEqual(recovered_status["unfetchable_codes"], [])
        self.assertNotIn(ghost, recovered_meta["excluded"])
        self.assertTrue(again.equals(recovered))

    def test_panel_coverage_keeps_gap_reason_on_second_same_day_run(self):
        """同日二次取面板：被抑制的缺口不重抓，但覆盖度仍显示首次失败的真实原因。"""
        ghost = "300750.SZ"
        with self.env():
            self.seed(self.CODES, end="2025-01-10")
            client = FakeUniverseClient(self.daily, self.factors)
            with patch.object(data, "get_client", return_value=client):
                first: dict = {}
                data.load_daily_panel((*self.CODES, ghost), start="2025-01-06", end="2025-01-10", coverage=first)
                second: dict = {}
                with (
                    patch.object(data, "load_daily", side_effect=AssertionError("当天已确认的缺口不该重抓")),
                    patch.object(data, "build_daily_dataset", side_effect=AssertionError("不该重建")),
                    patch.object(data, "get_client", side_effect=AssertionError("不该联网")),
                ):
                    panel = data.load_daily_panel(
                        (*self.CODES, ghost), start="2025-01-06", end="2025-01-10", coverage=second
                    )
        self.assertEqual(set(panel), set(self.CODES))
        for coverage in (first, second):
            self.assertEqual(coverage["requested_codes"], 3)
            self.assertEqual(coverage["loaded_codes"], 2)
            self.assertEqual(coverage["dropped_codes"], 1)
            self.assertEqual([item["code"] for item in coverage["dropped"]], [ghost])
            self.assertIn("无行情数据", coverage["dropped"][0]["reason"])

    def test_forced_refresh_recovery_rejoins_dataset_and_clears_gap(self):
        """refresh=True 重试当天缺口成功后，新数据必须入数据集而不是继续被旧缺口挡住。"""
        ghost = "300750.SZ"
        with self.env():
            # 先制造永久缺口：ghost 无任何行情，补抓失败后记成 unfetchable。
            self.seed(self.CODES, end="2025-01-10")
            with patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)):
                first = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
            failed_meta = self.read_meta()
            self.assertNotIn(ghost, set(first["ts_code"]))
            self.assertIn(ghost, failed_meta["excluded"])
            self.assertEqual(failed_meta["excluded"][ghost]["failure_kind"], "permanent")

            # 上游恢复：ghost 已有行情，强制刷新应把它抓回并写进数据集。
            self.daily, self.factors = _universe_frames((*self.CODES, ghost), days=6)
            coverage: dict = {}
            with patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)):
                recovered = data.load_daily_panel(
                    (*self.CODES, ghost),
                    start="2025-01-06",
                    end="2025-01-10",
                    refresh=True,
                    coverage=coverage,
                )
                status = data.dataset_status("qfq")
            recovered_meta = self.read_meta()
            # 恢复后的下一次扫描直接命中数据集：不重抓、不重建。
            with (
                patch.object(data, "build_daily_dataset", side_effect=AssertionError("恢复后不该重建")),
                patch.object(data, "load_daily", side_effect=AssertionError("恢复后不该逐股重抓")),
                patch.object(data, "get_client", side_effect=AssertionError("恢复后不该联网")),
            ):
                again = self.scan((*self.CODES, ghost), start="2025-01-06", end="2025-01-10")
        self.assertEqual(set(recovered), {*self.CODES, ghost})
        self.assertEqual(len(again), 3 * 4)
        self.assertIn(ghost, set(again["ts_code"]))
        self.assertEqual(status["unfetchable_codes"], [])
        self.assertNotIn(ghost, recovered_meta["excluded"])
        self.assertEqual(coverage["requested_codes"], 3)
        self.assertEqual(coverage["loaded_codes"], 3)
        self.assertEqual(coverage["dropped_codes"], 0)

    def test_permanent_failure_is_not_retried_after_ttl_same_day(self):
        """永久失败（无行情/退市）不受 TTL 影响：同一交易日内过多久都不重复请求。"""
        codes = (*self.CODES, self.DELISTED)
        self.with_delisted()
        fixed = pd.Timestamp("2025-01-10 09:30:00")
        with self.env(), patch.dict(os.environ, {"ASTOCK_UNFETCHABLE_TTL_SECONDS": "60"}):
            self.seed(self.CODES, end="2025-01-10")
            self.seed((self.DELISTED,), end="2025-01-09")
            with (
                patch.object(data, "_now", return_value=fixed),
                patch.object(data, "get_client", return_value=FakeUniverseClient(self.daily, self.factors)),
                patch.object(data, "load_daily", wraps=data.load_daily) as spy,
            ):
                self.scan(codes, start="2025-01-06", end="2025-01-10")
                self.assertEqual([call.args[0] for call in spy.call_args_list], [self.DELISTED])
                # 同一交易日内过了 TTL（+8h）也不重试永久失败。
                with (
                    patch.object(data, "_now", return_value=fixed + pd.Timedelta(hours=8)),
                    patch.object(data, "load_daily", side_effect=AssertionError("永久失败不应重试")),
                    patch.object(data, "build_daily_dataset", side_effect=AssertionError("不该重建")),
                ):
                    self.scan(codes, start="2025-01-06", end="2025-01-10")
        record = self.read_meta()["excluded"][self.DELISTED]
        self.assertEqual(record["failure_kind"], "permanent")
        self.assertEqual(record["attempted_at"], "2025-01-10T09:30:00")  # 没被刷新

    def test_scan_use_threads_env_defaults_to_serial(self):
        """use_threads 支持 env/auto：默认/auto/serial → 串行，threads → 多线程。"""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ASTOCK_SCAN_USE_THREADS", None)
            self.assertFalse(data._scan_use_threads())
        cases = {
            "auto": False,
            "serial": False,
            "0": False,
            "false": False,
            "off": False,
            "threads": True,
            "1": True,
            "true": True,
            "on": True,
            "bogus": False,  # 未知值回落 auto（串行）
        }
        for raw, expected in cases.items():
            with patch.dict(os.environ, {"ASTOCK_SCAN_USE_THREADS": raw}):
                self.assertEqual(data._scan_use_threads(), expected, raw)

    def test_scan_dataset_passes_env_thread_flag_to_pyarrow(self):
        """_scan_dataset 把 env 策略传给 pyarrow，而不是硬编码 use_threads。"""
        seen: list[bool] = []

        class FakeTable:
            def to_pandas(self):
                return pd.DataFrame({"trade_date": [], "ts_code": []})

        class FakeDataset:
            def to_table(self, filter=None, use_threads=None):
                seen.append(use_threads)
                return FakeTable()

        meta = {"build": "test-build"}
        with patch.object(data.pds, "dataset", return_value=FakeDataset()):
            with patch.dict(os.environ, {"ASTOCK_SCAN_USE_THREADS": "threads"}):
                data._scan_dataset(meta, "qfq", None, pd.Timestamp("2025-01-02"), pd.Timestamp("2025-01-09"))
            os.environ.pop("ASTOCK_SCAN_USE_THREADS", None)
            data._scan_dataset(meta, "qfq", None, pd.Timestamp("2025-01-02"), pd.Timestamp("2025-01-09"))
        self.assertEqual(seen, [True, False])

    def test_empty_window_with_columns_returns_empty_frame(self):
        """空结果 + columns 不能把合法列判成未知列（空帧没有列可校验）。"""
        with self.env():
            self.seed(end="2025-01-11")
            out = self.scan(start="2025-01-11", end="2025-01-11", columns=["close"])
        self.assertTrue(out.empty)

    def test_empty_codes_returns_empty_frame(self):
        """空股票池必须返回空帧：不能让 isin([]) 退化成「不过滤 = 全市场」。"""
        with self.env():
            self.seed()
            self.scan()  # 先建好可用数据集
            no_rebuild = patch.object(data, "build_daily_dataset", side_effect=AssertionError("不该重建"))
            with no_rebuild:
                out = data.scan_daily([], start=self.START, end=self.END, adj="qfq")
        self.assertTrue(out.empty)
        self.assertEqual(out.attrs["adjustment"]["adj"], "qfq")

    def test_columns_keeps_key_columns_and_rejects_unknown(self):
        """列投影不能丢掉 ts_code/trade_date，拼错的列名必须显式报错。"""
        with self.env():
            self.seed()
            projected = self.scan(columns=["close"])
            with self.assertRaises(ValueError):
                self.scan(columns=["volume20"])
        self.assertEqual(list(projected.columns), ["ts_code", "trade_date", "close"])

    def test_raw_caliber_scan_matches_per_code_load(self):
        """adj=None（不复权）走独立数据集根目录，且与逐股读取逐值一致。"""
        with self.env():
            self.seed(adj=None)
            scanned = data.scan_daily(list(self.CODES), start=self.START, end=self.END, adj=None)
            per_code = pd.concat(
                [data.load_daily(code, start=self.START, end=self.END, adj=None) for code in self.CODES],
                ignore_index=True,
            ).sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
            raw_root = self.dataset_dir(None)
            raw_meta = json.loads((raw_root / "_meta.json").read_text(encoding="utf-8"))
            qfq_codes = data._iter_cache_codes("qfq")
        self.assertEqual(raw_meta["adj"], "raw")
        self.assertEqual(qfq_codes, [])  # raw 缓存不会被 qfq 数据集误扫
        self.assertEqual(scanned.attrs["adjustment"]["adj"], "none")  # 与逐股 load_daily 的 adj=None 标注一致
        self.assertEqual(scanned.attrs["adjustment"]["adj_source"], "daily_dataset")
        columns = list(per_code.columns)
        pd.testing.assert_frame_equal(
            scanned[columns].reset_index(drop=True),
            per_code[columns],
            check_dtype=False,
        )

    def test_deleted_build_directory_is_rebuilt_on_scan(self):
        """build 目录被别的进程 cleanup 删掉时重建一次再扫，而不是抛裸 FileNotFoundError。"""
        with self.env():
            self.seed()
            self.scan()
            build_dir = self.dataset_dir() / f"build={self.read_meta()['build']}"
            shutil.rmtree(build_dir)
            data._DAILY_MEM.clear()
            with patch.object(data, "_fetch_daily", side_effect=AssertionError("不该联网")):
                out = self.scan()
            status = data.dataset_status("qfq")
        self.assertEqual(len(out), len(self.CODES) * 6)
        self.assertNotEqual(self.read_meta()["build"], build_dir.name.split("=", 1)[1])
        self.assertTrue(status["usable"])

    def test_unknown_adj_is_rejected(self):
        with self.env(), self.assertRaises(ValueError):
            data.scan_daily(list(self.CODES), adj="raw")

    # --- 面板 API 兼容 ----------------------------------------------------
    def test_load_daily_panel_matches_enriched_load_daily(self):
        with self.env():
            self.seed()
            panel = data.load_daily_panel(list(self.CODES), start=self.START, end=self.END)
            direct = {
                code: data.enrich(data.load_daily(code, start=self.START, end=self.END, adj="qfq"))
                for code in self.CODES
            }
        self.assertEqual(sorted(panel), sorted(self.CODES))
        for code, frame in panel.items():
            with self.subTest(code=code):
                self.assertIn("vol_ma20", frame.columns)  # enrich 指标在位（因子模块依赖）
                self.assertIn("ts_code", frame.columns)
                self.assertEqual(frame.attrs["adjustment"]["adj_source"], "daily")
                self.assertEqual(frame.attrs["adjustment"]["adj_base"], "2025-01-09")
                self.assertAlmostEqual(
                    frame.attrs["adjustment"]["base_factor"],
                    float(self.factors[code]["adj_factor"].iloc[-1]),
                )
                pd.testing.assert_frame_equal(frame, direct[code], check_dtype=False)

    def test_load_daily_panel_empty_codes(self):
        with self.env():
            self.assertEqual(data.load_daily_panel([]), {})

    # --- 短历史诊断（plan-20261130-002）---------------------------------
    def test_truncated_cache_is_flagged_short_history_by_build(self):
        """缓存起点晚于请求起点 → 记 short_history 缺口并带完整上下文。"""
        with self.env():
            self.seed()
            self.truncate_cache("000001.SZ")
            summary = data.build_daily_dataset(list(self.CODES), start=self.START, end=self.END, write=False)
        self.assertIn(data.SHORT_HISTORY_GAP, data.USABLE_GAPS)
        self.assertEqual(summary["skipped"]["000001.SZ"], data.SHORT_HISTORY_GAP)
        record = summary["excluded"]["000001.SZ"]
        self.assertEqual(record["reason"], data.SHORT_HISTORY_GAP)
        self.assertEqual(record["cache_start"], "20250107")
        self.assertEqual(record["requested_start"], "20250102")
        self.assertEqual(record["gap_days"], 3)  # 01-02/01-03/01-06 缺失
        self.assertIn("600519.SH", summary["codes"])  # 完整缓存不受影响

    def test_dataset_status_reports_short_history_pending(self):
        with self.env():
            self.seed()
            self.truncate_cache("000001.SZ")
            data.build_daily_dataset(list(self.CODES), start=self.START, end=self.END)
            status = data.dataset_status("qfq")
        self.assertTrue(status["usable"])
        self.assertEqual(status["short_history_codes"], ["000001.SZ"])
        self.assertEqual(status["short_history"][0]["status"], "pending")
        self.assertEqual(status["short_history"][0]["cache_start"], "20250107")
        self.assertEqual(status["short_history"][0]["requested_start"], "20250102")

    def test_truncated_cache_is_refetched_for_full_window(self):
        """补抓成功 → 返回完整窗口，不再带 short_history 标记。"""
        with self.env():
            self.seed()
            self.truncate_cache("000001.SZ")
            client = FakeUniverseClient(self.daily, self.factors)
            with patch.object(data, "get_client", return_value=client):
                out = self.scan()
            meta = self.read_meta()
        part = out[out["ts_code"] == "000001.SZ"]
        self.assertEqual(pd.Timestamp(part["trade_date"].min()), pd.Timestamp(self.START))
        self.assertEqual(len(part), 6)
        self.assertIn(("daily", "000001.SZ"), client.calls)
        self.assertIsNone(out.attrs.get("short_history"))
        self.assertFalse(meta["codes"]["000001.SZ"].get("short_history"))

    def test_verified_short_history_is_degraded_not_refetched(self):
        """当天已按请求起点验证过（新股/停牌）→ 入集但显式降级，不重复补抓。"""
        with self.env():
            self.seed()
            self.truncate_cache("000001.SZ")
            self.mark_cache_start_verified("000001.SZ")
            summary = data.build_daily_dataset(list(self.CODES), start=self.START, end=self.END, write=False)
            client = FakeUniverseClient(self.daily, self.factors)
            with patch.object(data, "get_client", return_value=client):
                coverage: dict = {}
                panel = data.load_daily_panel(
                    list(self.CODES), start=self.START, end=self.END, coverage=coverage
                )
        record = summary["codes"]["000001.SZ"]
        self.assertTrue(record["short_history"])
        self.assertEqual(record["cache_start"], "20250107")
        self.assertEqual(record["requested_start"], "20250102")
        self.assertEqual(record["gap_days"], 3)
        self.assertNotIn("000001.SZ", summary["skipped"])
        self.assertEqual(len(panel["000001.SZ"]), 3)  # 行情确实从 01-07 开始
        self.assertEqual(len(panel["600519.SH"]), 6)
        self.assertEqual(coverage["short_history"][0]["status"], "degraded")
        self.assertEqual(coverage["short_history"][0]["code"], "000001.SZ")
        self.assertEqual(coverage["dropped_codes"], 0)
        self.assertNotIn(("daily", "000001.SZ"), client.calls)

    def test_resolved_short_history_survives_dataset_rebuild_failure(self):
        """补抓成功但重建抛异常：已解决的不因旧 meta setdefault 复活，异常写诊断。"""
        with self.env():
            self.seed()
            self.truncate_cache("000001.SZ")
            real_build = data.build_daily_dataset
            calls = {"n": 0}

            def flaky(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise RuntimeError("数据集目录不可写")
                return real_build(*args, **kwargs)

            client = FakeUniverseClient(self.daily, self.factors)
            diagnostics: list[dict] = []
            with (
                patch.object(data, "build_daily_dataset", side_effect=flaky),
                patch.object(data, "get_client", return_value=client),
            ):
                out = self.scan(diagnostics=diagnostics)
        self.assertEqual(calls["n"], 2)
        part = out[out["ts_code"] == "000001.SZ"]
        self.assertEqual(pd.Timestamp(part["trade_date"].min()), pd.Timestamp(self.START))
        self.assertEqual(len(part), 6)
        self.assertIsNone(out.attrs.get("short_history"))
        self.assertTrue(any("数据集重建失败" in str(item.get("error")) for item in diagnostics))

    def test_short_history_failure_context_survives_second_scan(self):
        """补抓失败 → 覆盖度显式 dropped；当天二次扫描仍保留起点上下文与真实原因。"""
        class FailingClient(FakeUniverseClient):
            def query(self, api_name, **kwargs):
                code = str(kwargs.get("ts_code") or "")
                if api_name == "daily" and code == "000001.SZ":
                    self.calls.append((api_name, code))
                    raise RuntimeError("连接超时")
                return super().query(api_name, **kwargs)

        with self.env():
            self.seed()
            self.truncate_cache("000001.SZ")
            client = FailingClient(self.daily, self.factors)
            with patch.object(data, "get_client", return_value=client):
                first_coverage: dict = {}
                first_panel = data.load_daily_panel(
                    list(self.CODES), start=self.START, end=self.END, coverage=first_coverage
                )
                second_diagnostics: list[dict] = []
                second_coverage: dict = {}
                second_panel = data.load_daily_panel(
                    list(self.CODES),
                    start=self.START,
                    end=self.END,
                    diagnostics=second_diagnostics,
                    coverage=second_coverage,
                )
        self.assertNotIn("000001.SZ", first_panel)
        self.assertIn("600519.SH", first_panel)
        for coverage in (first_coverage, second_coverage):
            dropped = {item["code"]: item["reason"] for item in coverage["dropped"]}
            self.assertIn("000001.SZ", dropped)
            self.assertIn("连接超时", dropped["000001.SZ"])
            short = {item["code"]: item for item in coverage["short_history"]}
            self.assertEqual(short["000001.SZ"]["status"], "dropped")
            self.assertEqual(short["000001.SZ"]["cache_start"], "20250107")
            self.assertEqual(short["000001.SZ"]["requested_start"], "20250102")
            self.assertIn("连接超时", str(short["000001.SZ"]["reason"]))
        self.assertNotIn("000001.SZ", second_panel)
        self.assertEqual(second_diagnostics, [])  # 当天不再重复请求

    def test_later_request_window_drops_stale_short_history(self):
        """请求窗口变晚后，旧的短历史记录不再冒充本次缺口。"""
        with self.env():
            self.seed()
            self.truncate_cache("000001.SZ")
            self.mark_cache_start_verified("000001.SZ")
            data.build_daily_dataset(list(self.CODES), start=self.START, end=self.END)
            out = data.scan_daily(list(self.CODES), start="2025-01-08", end=self.END)
            meta = self.read_meta()
        self.assertIsNone(out.attrs.get("short_history"))
        part = out[out["ts_code"] == "000001.SZ"]
        self.assertEqual(pd.Timestamp(part["trade_date"].min()), pd.Timestamp("2025-01-08"))
        self.assertTrue(meta["codes"]["000001.SZ"]["short_history"])  # 复用数据集、未重建


class TushareResilienceTests(unittest.TestCase):
    """plan-20261128-004：超时/重试/熔断/告警/健康状态可观测。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.health = patch.object(tc, "HEALTH_PATH", self.root / "tushare_health.json")
        self.health.start()
        self.addCleanup(self.health.stop)
        self.addCleanup(tc.reset_health)
        self.addCleanup(tc.set_alert_sink, None)
        self.alerts: list[dict] = []
        tc.reset_health()
        tc.set_alert_sink(self.alerts.append)

    def tearDown(self):
        self.tmp.cleanup()

    def client(self, session: _ScriptedSession, **kwargs) -> tc.TushareClient:
        options = {
            "token": "test-token",
            "timeout": 0.01,
            "retries": 2,
            "backoff": 0,
            "failure_threshold": 5,
            "cooldown": 60,
        }
        options.update(kwargs)
        client = tc.TushareClient(**options)
        client.session = session  # type: ignore[assignment]
        return client

    def test_timeout_is_retried_and_reported(self):
        session = _ScriptedSession(requests.Timeout("timed out"), requests.Timeout("timed out"))
        client = self.client(session)

        with self.assertRaises(tc.TushareUnavailable) as caught:
            client.query("daily", ts_code="600519.SH")

        self.assertIn("重试 2 次", str(caught.exception))
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0]["timeout"], 0.01)
        record = tc.health_snapshot()["api"]["daily"]
        self.assertEqual(record["calls"], 1)
        self.assertEqual(record["retries"], 1)
        self.assertEqual(record["attempts"], 2)
        self.assertEqual(record["failures"], 1)
        self.assertTrue(record["last_error"])
        self.assertTrue(any(alert["event"] == "api_failure" for alert in self.alerts))

    def test_file_alert_sink_rotates_at_size_limit(self):
        """无人值守时告警 JSONL 不能无限增长：写满后轮转为 .1。"""

        alert_path = self.root / "alerts.jsonl"
        tc.install_file_alert_sink(alert_path, max_bytes=1)
        session = _ScriptedSession(requests.Timeout("timed out"))
        client = self.client(session, retries=1, failure_threshold=5)

        for _ in range(2):
            with self.assertRaises(tc.TushareUnavailable):
                client.query("daily")

        rotated = alert_path.with_name("alerts.jsonl.1")
        self.assertTrue(rotated.exists())
        latest = json.loads(alert_path.read_text(encoding="utf-8").strip().splitlines()[-1])
        self.assertEqual(latest["event"], "api_failure")

    def test_retry_then_success_clears_failure_streak(self):
        session = _ScriptedSession(requests.Timeout("timed out"), _Response(payload=_ok_payload()))
        client = self.client(session, retries=3)

        out = client.query("daily", ts_code="600519.SH")

        self.assertEqual(len(out), 1)
        self.assertEqual(len(session.calls), 2)
        record = tc.health_snapshot()["api"]["daily"]
        self.assertEqual(record["successes"], 1)
        self.assertEqual(record["retries"], 1)
        self.assertEqual(record["consecutive_failures"], 0)

    def test_circuit_breaker_fast_fails_without_network(self):
        session = _ScriptedSession(requests.Timeout("timed out"))
        client = self.client(session, retries=1, failure_threshold=1)

        with self.assertRaises(tc.TushareUnavailable):
            client.query("daily")
        self.assertEqual(len(session.calls), 1)
        self.assertIn("daily", tc.health_snapshot()["open_circuits"])

        with self.assertRaises(tc.TushareUnavailable) as caught:
            client.query("daily")
        self.assertIn("熔断中", str(caught.exception))
        self.assertEqual(len(session.calls), 1)  # 第二次没有发出请求
        self.assertTrue(any(alert["event"] == "circuit_open" for alert in self.alerts))

    def test_permission_error_is_not_retried_or_circuited(self):
        session = _ScriptedSession(_Response(status_code=403))
        client = self.client(session, retries=3, failure_threshold=1)

        with self.assertRaises(tc.TusharePermissionError):
            client.query("stk_mins")

        self.assertEqual(len(session.calls), 1)
        snapshot = tc.health_snapshot()
        self.assertEqual(snapshot["api"]["stk_mins"]["calls"], 1)
        self.assertEqual(snapshot["api"]["stk_mins"]["retries"], 0)
        self.assertEqual(snapshot["api"]["stk_mins"]["param_errors"], 1)
        self.assertEqual(snapshot["api"]["stk_mins"]["failures"], 0)
        self.assertEqual(snapshot["api"]["stk_mins"]["consecutive_failures"], 0)
        self.assertNotIn("stk_mins", snapshot["open_circuits"])
        self.assertTrue(any(alert["event"] == "api_param_error" for alert in self.alerts))

    def test_circuit_threshold_counts_failed_calls_not_http_attempts(self):
        """重试属于同一次调用：默认 retries=3 不应该把阈值放大 3 倍。"""

        session = _ScriptedSession(requests.Timeout("timed out"))
        client = self.client(session, retries=3, failure_threshold=2)

        with self.assertRaises(tc.TushareUnavailable):
            client.query("daily")
        self.assertEqual(tc.health_snapshot()["api"]["daily"]["consecutive_failures"], 1)
        self.assertNotIn("daily", tc.health_snapshot()["open_circuits"])

        with self.assertRaises(tc.TushareUnavailable):
            client.query("daily")
        record = tc.health_snapshot()["api"]["daily"]
        self.assertEqual(record["attempts"], 6)
        self.assertEqual(record["failures"], 2)
        self.assertEqual(record["consecutive_failures"], 2)
        self.assertIn("daily", tc.health_snapshot()["open_circuits"])

    def test_forget_health_removes_disk_state_but_reset_keeps_it(self):
        session = _ScriptedSession(_Response(payload=_ok_payload()))
        self.client(session).query("daily")
        health_path = self.root / "tushare_health.json"
        self.assertTrue(health_path.exists())

        tc.reset_health()
        self.assertTrue(health_path.exists())  # 只清内存，便于新进程从磁盘恢复
        tc.forget_health()
        self.assertFalse(health_path.exists())
        self.assertEqual(tc.health_snapshot()["api"], {})

    def test_panel_exposes_open_circuit_and_last_error(self):
        session = _ScriptedSession(requests.Timeout("timed out"))
        client = self.client(session, retries=1, failure_threshold=1)
        with self.assertRaises(tc.TushareUnavailable):
            client.query("daily")

        with (
            patch.object(data, "DAILY_DIR", self.root / "daily"),
            patch.object(data, "CAL_PATH", self.root / "trade_cal.parquet"),
            patch.object(data, "DEGRADED_PATH", self.root / "degraded_sources.json"),
            patch.object(data, "_DEGRADED", {}),
            patch.object(events, "FRESHNESS_PATH", self.root / "events_freshness.json"),
            patch.object(events, "_FRESHNESS", {}),
        ):
            panel = data.data_freshness_panel(today="2025-01-06")

        row = panel.loc[panel["source"] == "api:daily"].iloc[0]
        self.assertEqual(row["kind"], "api")
        self.assertEqual(row["status"], "degraded")
        self.assertTrue(row["degraded"])
        self.assertIn("timed out", row["detail"])
        self.assertIn("熔断至", row["detail"])

    def test_client_error_400_is_not_retried(self):
        session = _ScriptedSession(_Response(status_code=400))
        client = self.client(session, retries=3)

        with self.assertRaises(tc.TushareError) as caught:
            client.query("daily")

        self.assertNotIsInstance(caught.exception, tc.TushareUnavailable)
        self.assertEqual(len(session.calls), 1)

    def test_rate_limit_body_is_retried(self):
        limited = _Response(payload={"code": 1, "msg": "每分钟最多访问该接口 100 次"})
        session = _ScriptedSession(limited, _Response(payload=_ok_payload()))
        client = self.client(session, retries=2)

        out = client.query("daily")

        self.assertEqual(len(out), 1)
        self.assertEqual(tc.health_snapshot()["api"]["daily"]["retries"], 1)

    def test_health_snapshot_survives_process_restart(self):
        session = _ScriptedSession(_Response(payload=_ok_payload()))
        self.client(session).query("daily")

        payload = json.loads((self.root / "tushare_health.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["api"]["daily"]["successes"], 1)
        self.assertTrue(payload["updated_at"])

        tc.reset_health()  # 模拟新进程：内存清空，从文件恢复
        recovered = tc.health_snapshot()
        self.assertEqual(recovered["api"]["daily"]["successes"], 1)
        self.assertEqual(recovered["schema"], 1)

    def test_health_snapshot_merges_other_persisted_apis(self):
        """本进程只调用过 daily 时，面板仍应看到其它进程落盘的公告/研报状态。"""
        session = _ScriptedSession(_Response(payload=_ok_payload()))
        self.client(session).query("daily")
        (self.root / "tushare_health.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "api": {
                        "anns_d": {
                            "calls": 2,
                            "successes": 2,
                            "last_success_at": "2025-01-06T20:00:00+08:00",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        snapshot = tc.health_snapshot()
        self.assertEqual(snapshot["api"]["daily"]["successes"], 1)
        self.assertEqual(snapshot["api"]["anns_d"]["successes"], 2)


class _BrokenClient:
    def __init__(self, message: str = "network down") -> None:
        self.message = message
        self.calls: list[str] = []

    def query(self, api_name: str, **kwargs):
        self.calls.append(api_name)
        raise tc.TushareUnavailable(f"{api_name}: {self.message}")


class DataDegradationTests(unittest.TestCase):
    """plan-20261128-004：网络失败时显式降级到最后一帧缓存并留痕。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cal = pd.DataFrame(
            {
                "cal_date": pd.to_datetime(
                    ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
                ),
                "is_open": [1, 1, 1, 1],
                "pretrade_date": pd.to_datetime(
                    ["2025-01-02", "2025-01-02", "2025-01-03", "2025-01-06"]
                ),
            }
        )
        (self.root / "daily").mkdir(parents=True, exist_ok=True)
        self.raw = pd.DataFrame(
            {
                "ts_code": ["600519.SH"] * 3,
                "trade_date": pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
                "open": [10.0, 11.0, 12.0],
                "high": [10.5, 11.5, 12.5],
                "low": [9.8, 10.8, 11.8],
                "close": [10.2, 11.2, 12.2],
                "pre_close": [10.0, 10.2, 11.2],
                "vol": [1000, 1100, 1200],
                "amount": [10000, 11000, 12000],
            }
        )
        self.factors = pd.DataFrame(
            {
                "trade_date": pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
                "adj_factor": [1.0, 2.0, 4.0],
            }
        )

    def tearDown(self):
        self.tmp.cleanup()

    @contextmanager
    def env(self, today: str = "2025-01-07"):
        clock = {"today": pd.Timestamp(today)}
        with ExitStack() as stack:
            stack.enter_context(patch.object(data, "DAILY_DIR", self.root / "daily"))
            stack.enter_context(
                patch.object(data, "CAL_PATH", self.root / "trade_cal.parquet")
            )
            stack.enter_context(
                patch.object(data, "DEGRADED_PATH", self.root / "degraded_sources.json")
            )
            stack.enter_context(patch.object(data, "_DEGRADED", {}))
            stack.enter_context(patch.object(data, "_DAILY_MEM", {}))
            stack.enter_context(patch.object(data, "_ADJ_MEM", {}))
            stack.enter_context(patch.object(data, "_MINUTE_MEM", {}))
            stack.enter_context(patch.object(data, "_today", side_effect=lambda: clock["today"]))
            stack.enter_context(
                patch.object(
                    data,
                    "_now",
                    side_effect=lambda: clock["today"].normalize() + pd.Timedelta(hours=17),
                )
            )
            stack.enter_context(
                patch.object(
                    data,
                    "last_completed_trade_date",
                    side_effect=lambda now=None: clock["today"].normalize(),
                )
            )
            stack.enter_context(
                patch.object(data, "last_open_date", side_effect=lambda x: pd.Timestamp(x))
            )
            self.cal.to_parquet(self.root / "trade_cal.parquet", index=False)
            yield clock

    def seed_daily(self, client=None) -> pd.DataFrame:
        return data.load_daily(
            "600519.SH",
            start="2025-01-02",
            end="2025-01-06",
            adj="qfq",
            client=client or FakeTushare(self.raw, self.factors),
        )

    def test_daily_network_failure_degrades_to_last_cache(self):
        with self.env("2025-01-06") as clock:
            seeded = self.seed_daily()
            self.assertEqual(len(seeded), 3)
            meta_path = data._cache_paths("600519.SH", "qfq")[1]
            before = json.loads(meta_path.read_text(encoding="utf-8"))
            clock["today"] = pd.Timestamp("2025-01-07")
            data._DAILY_MEM.clear()

            broken = _BrokenClient()
            out = data.load_daily(
                "600519.SH", start="2025-01-02", end="2025-01-07", adj="qfq", client=broken
            )

            self.assertEqual(len(out), 3)
            self.assertTrue(out.attrs["degraded"])
            self.assertIn("Tushare 取数失败", out.attrs["degraded_reason"])
            self.assertEqual(pd.Timestamp(out.attrs["cache_as_of"]), pd.Timestamp("2025-01-06"))
            self.assertEqual(out.attrs["adjustment"]["adj"], "qfq")
            after = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(after["fetched_at"], before["fetched_at"])  # 降级不刷新缓存
            self.assertEqual(data._DAILY_MEM, {})  # 降级帧不进入内存缓存

            degraded = data.degraded_sources()
            self.assertIn("daily:qfq", degraded)
            self.assertIn("network down", degraded["daily:qfq"]["reason"])

            panel = data.data_freshness_panel(today="2025-01-07")
            row = panel.loc[panel["source"] == "daily:qfq"].iloc[0]
            self.assertEqual(row["status"], "degraded")
            self.assertTrue(row["degraded"])
            self.assertEqual(row["latest"], "2025-01-06")
            self.assertEqual(int(row["gap_days"]), 1)

    def test_daily_failure_without_cache_still_raises(self):
        with self.env("2025-01-07"), self.assertRaises(tc.TushareUnavailable):
            data.load_daily("600519.SH", start="2025-01-02", end="2025-01-07", client=_BrokenClient())

    def test_daily_refresh_bypasses_degradation(self):
        with self.env("2025-01-06") as clock:
            self.seed_daily()
            clock["today"] = pd.Timestamp("2025-01-07")
            with self.assertRaises(tc.TushareUnavailable):
                data.load_daily(
                    "600519.SH",
                    start="2025-01-02",
                    end="2025-01-07",
                    refresh=True,
                    client=_BrokenClient(),
                )
            self.assertNotIn("daily:qfq", data.degraded_sources())

    def test_index_network_failure_degrades_to_last_cache(self):
        index = pd.DataFrame(
            {
                "ts_code": ["000300.SH", "000300.SH"],
                "trade_date": pd.to_datetime(["2025-01-02", "2025-01-03"]),
                "open": [100.0, 101.0],
                "high": [101.0, 102.0],
                "low": [99.0, 100.0],
                "close": [100.5, 101.5],
                "pre_close": [99.5, 100.5],
                "change": [1.0, 1.0],
                "pct_chg": [1.0, 1.0],
                "vol": [1000, 1100],
                "amount": [10000, 11000],
            }
        )

        class IndexClient:
            def query(self, api_name, **kwargs):
                assert api_name == "index_daily"
                return index.copy()

        with self.env("2025-01-03") as clock:
            data.load_index_daily(start="2025-01-02", end="2025-01-03", client=IndexClient())
            clock["today"] = pd.Timestamp("2025-01-07")
            out = data.load_index_daily(start="2025-01-02", end="2025-01-07", client=_BrokenClient())
            self.assertEqual(len(out), 2)
            self.assertTrue(out.attrs["degraded"])
            self.assertIn("index_daily:000300.SH", data.degraded_sources())

            again = data.load_index_daily(
                start="2025-01-02", end="2025-01-07", client=IndexClient()
            )
            self.assertFalse(again.attrs.get("degraded", False))
            self.assertNotIn("index_daily:000300.SH", data.degraded_sources())

    def test_adj_factor_network_failure_reuses_stale_memory(self):
        with self.env("2025-01-06") as clock:
            data.load_adj_factors("600519.SH", client=FakeTushare(self.raw, self.factors))
            key = ("600519.SH", "20250106")
            _, frame = data._ADJ_MEM[key]
            data._ADJ_MEM[key] = (time.time() - 7200, frame)
            clock["today"] = pd.Timestamp("2025-01-07")
            out = data.load_adj_factors("600519.SH", end="20250106", client=_BrokenClient())
            self.assertEqual(len(out), 3)
            self.assertTrue(out.attrs["degraded"])
            self.assertIn("adj_factor:600519.SH", data.degraded_sources())

            data.load_adj_factors(
                "600519.SH", end="20250106", client=FakeTushare(self.raw, self.factors)
            )
            self.assertNotIn("adj_factor:600519.SH", data.degraded_sources())

    def test_minute_network_failure_reuses_stale_memory(self):
        minute = pd.DataFrame(
            {
                "time": ["2025-01-06 09:35:00", "2025-01-06 09:40:00"],
                "open": [10.0, 10.2],
                "high": [10.1, 10.3],
                "low": [9.9, 10.1],
                "close": [10.0, 10.2],
                "vol": [1000, 2000],
                "amount": [10000, 20000],
            }
        )
        with self.env("2025-01-06"):
            data.load_minute(
                "600519.SH",
                freq="5min",
                days=1,
                adj="qfq",
                client=FakeMinuteClient(minute, self.factors),
            )
            key = ("600519.SH", "5min", 1, "qfq")
            _, frame = data._MINUTE_MEM[key]
            data._MINUTE_MEM[key] = (time.time() - 120, frame)

            out = data.load_minute(
                "600519.SH", freq="5min", days=1, adj="qfq", client=_BrokenClient()
            )
            self.assertEqual(len(out), 2)
            self.assertTrue(out.attrs["degraded"])
            self.assertIn("minute:600519.SH:5min", data.degraded_sources())
            self.assertEqual(out.attrs["adjustment"]["adj"], "qfq")

            data.load_minute(
                "600519.SH",
                freq="5min",
                days=1,
                adj="qfq",
                client=FakeMinuteClient(minute, self.factors),
            )
            self.assertNotIn("minute:600519.SH:5min", data.degraded_sources())

    def test_daily_success_after_failure_clears_degraded_registry(self):
        dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"])
        raw = pd.concat(
            [
                self.raw,
                pd.DataFrame(
                    {
                        "ts_code": ["600519.SH"],
                        "trade_date": [dates[-1]],
                        "open": [13.0],
                        "high": [13.5],
                        "low": [12.8],
                        "close": [13.2],
                        "pre_close": [12.2],
                        "vol": [1300],
                        "amount": [13000],
                    }
                ),
            ],
            ignore_index=True,
        )
        factors = pd.DataFrame({"trade_date": dates, "adj_factor": [1.0, 2.0, 4.0, 8.0]})

        with self.env("2025-01-06") as clock:
            self.seed_daily()
            clock["today"] = pd.Timestamp("2025-01-07")
            data._DAILY_MEM.clear()
            broken = data.load_daily(
                "600519.SH", start="2025-01-02", end="2025-01-07", adj="qfq", client=_BrokenClient()
            )
            self.assertTrue(broken.attrs["degraded"])
            self.assertIn("daily:qfq", data.degraded_sources())

            recovered = data.load_daily(
                "600519.SH",
                start="2025-01-02",
                end="2025-01-07",
                adj="qfq",
                client=FakeTushare(raw, factors),
            )
            self.assertFalse(recovered.attrs.get("degraded", False))
            self.assertEqual(len(recovered), 4)
            self.assertNotIn("daily:qfq", data.degraded_sources())

            panel = data.data_freshness_panel(today="2025-01-07")
            row = panel.loc[panel["source"] == "daily:qfq"].iloc[0]
            self.assertEqual(row["status"], "ok")
            self.assertFalse(bool(row["degraded"]))
            check = data.nightly_integrity_check(today="2025-01-07")
            self.assertFalse(
                any("处于降级状态" in issue["message"] for issue in check["issues"])
            )

    def test_repeated_failure_increments_registry_count(self):
        with self.env("2025-01-06") as clock:
            self.seed_daily()
            clock["today"] = pd.Timestamp("2025-01-07")
            data._DAILY_MEM.clear()
            for _ in range(2):
                data.load_daily(
                    "600519.SH",
                    start="2025-01-02",
                    end="2025-01-07",
                    adj="qfq",
                    client=_BrokenClient(),
                )
            record = data.degraded_sources()["daily:qfq"]
            self.assertEqual(record["count"], 2)
            self.assertIn("network down", record["reason"])

    def test_backup_excludes_dataset_directory(self):
        daily = self.root / "daily"
        pd.DataFrame({"a": [1]}).to_parquet(daily / "sample.parquet", index=False)
        dataset_file = daily / "_dataset" / "build=1" / "trade_date=20250106" / "part-000.parquet"
        dataset_file.parent.mkdir(parents=True)
        pd.DataFrame({"a": [2]}).to_parquet(dataset_file, index=False)
        with self.env("2025-01-06"):
            result = data.backup_daily_cache(
                dest=self.root / "backups", keep=2, now="2025-01-06 01:00:00"
            )
            backup = Path(result["path"])
            self.assertEqual(result["files"], 1)
            self.assertGreater(result["bytes"], 0)
            self.assertFalse((backup / "_dataset").exists())
            self.assertTrue((backup / "sample.parquet").exists())

    def test_backup_keeps_newest_copies(self):
        daily = self.root / "daily"
        pd.DataFrame({"a": [1]}).to_parquet(daily / "sample.parquet", index=False)
        with self.env("2025-01-06"):
            for stamp in (
                "2025-01-06 01:00:00",
                "2025-01-06 01:00:01",
                "2025-01-06 01:00:02",
            ):
                result = data.backup_daily_cache(
                    dest=self.root / "backups", keep=2, now=stamp
                )
                self.assertTrue(result["created"], result)
            backups = sorted(path.name for path in (self.root / "backups").iterdir())
            self.assertEqual(len(backups), 2)
            self.assertTrue(all(name.startswith("daily-") for name in backups))
            self.assertEqual(len(result["removed"]), 1)
            self.assertEqual(result["files"], 1)


class ContentFreshnessTests(unittest.TestCase):
    """公告/研报/新闻用内容时间，而不是接口调用时间冒充新鲜度。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.tmp.cleanup)
        self.stack.enter_context(
            patch.object(events, "FRESHNESS_PATH", self.root / "freshness.json")
        )
        self.stack.enter_context(patch.object(events, "_FRESHNESS", {}))
        self.stack.enter_context(patch.object(tc, "HEALTH_PATH", self.root / "health.json"))
        self.stack.enter_context(patch.object(data, "DAILY_DIR", self.root / "daily"))
        self.stack.enter_context(patch.object(data, "CAL_PATH", self.root / "cal.parquet"))
        self.stack.enter_context(
            patch.object(data, "DEGRADED_PATH", self.root / "degraded.json")
        )
        self.stack.enter_context(patch.object(data, "_DEGRADED", {}))
        tc.reset_health()
        self.addCleanup(tc.reset_health)

    def test_empty_pull_keeps_content_latest_and_marks_idle(self):
        frame = pd.DataFrame(
            {"pub_time": ["2025-01-06 10:00:00"], "title": ["公告"]}
        )
        events.record_event_freshness("announcements", frame)
        events.record_event_freshness("announcements", pd.DataFrame())
        record = events.event_freshness()["announcements"]
        self.assertEqual(record["last_rows"], 0)
        self.assertTrue(record["latest"].startswith("2025-01-06"))
        self.assertEqual(record["calls"], 1)

        panel = data.data_freshness_panel(today="2025-01-07")
        row = panel.loc[panel["source"] == "announcements"].iloc[0]
        self.assertEqual(row["status"], "idle")
        self.assertTrue(str(row["latest"]).startswith("2025-01-06"))
        self.assertIn("本次拉取=0 行", row["detail"])

    def test_content_freshness_is_persisted_and_clearable(self):
        frame = pd.DataFrame({"pub_time": ["2025-01-06 10:00:00"], "title": ["研报"]})
        events.record_event_freshness("research", frame)
        payload = json.loads((self.root / "freshness.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["research"]["last_rows"], 1)

        events.clear_event_freshness()
        self.assertFalse((self.root / "freshness.json").exists())


class _FixedDatetime(datetime):
    """让 generate_recommendation 的 15:00 分支可被确定性测试。"""

    current: datetime = datetime(2025, 1, 7, 16, 0)

    @classmethod
    def now(cls, tz=None):
        return cls.current


class RecommendationDegradationTests(unittest.TestCase):
    """降级帧进入推荐主流程时必须留下数据质量标记，不能伪装成正常数据。"""

    def _generate(self, now: datetime, *, degraded: bool):
        frame = pd.DataFrame(
            {
                "ts_code": ["600519.SH"] * 80,
                "trade_date": pd.bdate_range(end="2025-01-06", periods=80),
                "open": [10.0] * 80,
                "high": [10.5] * 80,
                "low": [9.8] * 80,
                "close": [10.2] * 80,
                "vol": [1000] * 80,
                "amount": [10000] * 80,
            }
        )
        if degraded:
            frame.attrs["degraded"] = True
            frame.attrs["degraded_reason"] = "Tushare 取数失败，降级为 2025-01-06 缓存"
            frame.attrs["cache_as_of"] = pd.Timestamp("2025-01-06")
        basic = pd.DataFrame(
            {"ts_code": ["600519.SH"], "name": ["贵州茅台"], "industry": ["白酒"]}
        )
        cal = pd.DataFrame(
            {
                "cal_date": pd.bdate_range("2025-01-02", "2025-01-07"),
                "is_open": [1] * 4,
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

        def fake_load_many(codes, progress=None, diagnostics=None, quality=None):
            if quality is not None and degraded:
                quality["600519.SH"] = {
                    "degraded": True,
                    "reason": "Tushare 取数失败，降级为 2025-01-06 缓存",
                    "cache_as_of": "2025-01-06",
                }
            return {"600519.SH": frame}

        fixed = type("FixedDatetime", (_FixedDatetime,), {"current": now})
        empty = pd.DataFrame()
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            stack.enter_context(patch.object(recommend, "REC_DIR", Path(tmp)))
            stack.enter_context(patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"))
            stack.enter_context(patch.object(recommend, "datetime", fixed))
            stack.enter_context(patch.object(recommend, "parse_universe", return_value=["600519.SH"]))
            stack.enter_context(patch.object(recommend, "stock_basic", return_value=basic))
            stack.enter_context(patch.object(recommend, "load_many", side_effect=fake_load_many))
            stack.enter_context(
                patch.object(
                    recommend,
                    "last_completed_trade_date",
                    return_value=pd.Timestamp("2025-01-07" if now.hour >= 15 else "2025-01-06"),
                )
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
                patch.object(
                    recommend,
                    "_fallback_reason",
                    return_value=("测试理由", [], [], "观望", 0.5),
                )
            )
            stack.enter_context(patch.object(recommend, "_market_snapshot", return_value={}))
            stack.enter_context(
                patch.object(
                    recommend,
                    "_pick_diverse",
                    side_effect=lambda rows, n, max_per_industry=2: rows[:n],
                )
            )
            stack.enter_context(
                patch.object(
                    recommend,
                    "build_run_portfolio",
                    return_value={"digest": {}, "weights": []},
                )
            )
            stack.enter_context(patch.object(recommend, "_report_markdown", return_value=""))
            stack.enter_context(patch.object(recommend, "_evidence_markdown", return_value=""))
            stack.enter_context(
                patch.object(recommend, "next_open_date", return_value=pd.Timestamp("2025-01-08"))
            )
            result = recommend.generate_recommendation(
                universe_text="600519.SH", top_n=1, candidate_n=1, use_llm=False
            )
            payload = json.loads((Path(tmp) / "latest.json").read_text(encoding="utf-8"))
        return result, payload

    def test_generate_allows_all_degraded_after_close_and_marks_payload(self):
        """16:00 全池降级：放行但必须留下 stale_guard/data_quality 证据。"""

        result, payload = self._generate(datetime(2025, 1, 7, 16, 0), degraded=True)

        self.assertEqual(len(result.table), 1)
        self.assertTrue(payload["data_quality"]["market_degraded"])
        self.assertTrue(payload["diagnostics"]["stale_data"])
        self.assertEqual(
            payload["diagnostics"]["stale_guard"], "bypassed_all_degraded"
        )
        self.assertTrue(payload["diagnostics"]["accepted_degraded_stale"])
        self.assertEqual(payload["table"][0]["数据质量"], "降级")
        self.assertIn("陈旧守卫已放行", payload["status_line"])

    def test_generate_before_close_does_not_bypass_stale_guard(self):
        result, payload = self._generate(datetime(2025, 1, 7, 10, 0), degraded=True)

        self.assertEqual(len(result.table), 1)
        self.assertFalse(payload["diagnostics"]["accepted_degraded_stale"])
        self.assertEqual(payload["diagnostics"]["stale_guard"], "enforced")

    def test_generate_blocks_stale_non_degraded_data_after_close(self):
        with self.assertRaises(recommend.StaleDataError):
            self._generate(datetime(2025, 1, 7, 16, 0), degraded=False)

    def test_save_marks_degraded_rows_and_item_detail(self):
        row = {
            "code": "600519.SH",
            "name": "贵州茅台",
            "industry": "白酒",
            "composite": 80.0,
            "technical_score": 80.0,
            "technical_raw": 80.0,
            "technical_rank": 90.0,
            "event_score": 70.0,
            "close": 10.0,
            "ret20": 0.1,
            "rsi": 50.0,
            "reason": "测试",
            "action": "技术面中性",
            "data_quality": "degraded",
            "cache_as_of": "2025-01-06",
            "degraded_reason": "Tushare 取数失败，降级为 2025-01-06 缓存",
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(recommend, "REC_DIR", Path(tmp)),
            patch.object(ledger, "DB_PATH", Path(tmp) / "ledger.db"),
        ):
            _, json_path = recommend._save(
                [row],
                "震荡",
                {},
                {"600519.SH": []},
                "2025-01-07",
                "2025-01-08",
                "rec_degraded",
                "2025-01-07T18:00:00",
                diagnostics={
                    "market_degraded": False,
                    "degraded_codes": [{"code": "600519.SH"}],
                },
            )
            payload = json.loads(Path(json_path).read_text(encoding="utf-8"))

        self.assertEqual(payload["table"][0]["数据质量"], "降级")
        self.assertEqual(payload["table"][0]["缓存截至"], "2025-01-06")
        detail = payload["items_detail"]["600519.SH"]
        self.assertEqual(detail["data_quality"], "degraded")
        self.assertEqual(detail["cache_as_of"], "2025-01-06")
        self.assertIn("Tushare", detail["degraded_reason"])
        self.assertFalse(payload["data_quality"]["market_degraded"])
        self.assertEqual(payload["data_quality"]["degraded_codes"][0]["code"], "600519.SH")

    def test_load_many_reports_degraded_quality_without_failing_code(self):
        frame = pd.DataFrame(
            {
                "ts_code": ["600519.SH"],
                "trade_date": pd.to_datetime(["2025-01-06"]),
                "open": [10.0],
                "high": [10.5],
                "low": [9.8],
                "close": [10.2],
                "vol": [1000],
                "amount": [10000],
            }
        )
        frame.attrs["degraded"] = True
        frame.attrs["degraded_reason"] = "network down"
        frame.attrs["cache_as_of"] = pd.Timestamp("2025-01-06")
        quality: dict[str, dict] = {}
        with patch.object(recommend, "load_daily", return_value=frame), patch.object(
            recommend, "enrich", side_effect=lambda value: value
        ), patch.object(recommend, "_thread_client", return_value=None):
            out = recommend.load_many(["600519.SH"], quality=quality)
        self.assertIn("600519.SH", out)
        self.assertTrue(quality["600519.SH"]["degraded"])
        self.assertIn("network down", quality["600519.SH"]["reason"])


class DataHealthCliTests(unittest.TestCase):
    """运维入口必须能从一条命令看到面板并触发夜间校验。"""

    def test_panel_command_prints_rows(self):
        panel = pd.DataFrame(
            [
                {
                    "source": "daily:qfq",
                    "kind": "market",
                    "label": "日线 qfq",
                    "latest": "2025-01-06",
                    "expected": "2025-01-06",
                    "gap_days": 0,
                    "status": "ok",
                    "degraded": False,
                    "detail": "",
                    "checked_at": "2025-01-06T20:00:00",
                }
            ],
            columns=data.FRESHNESS_COLUMNS,
        )
        out = io.StringIO()
        with (
            patch.object(data_health, "install_file_alert_sink"),
            patch.object(data, "data_freshness_panel", return_value=panel),
            redirect_stdout(out),
        ):
            code = data_health.main(["panel", "--json"])
        self.assertEqual(code, 0)
        self.assertIn("daily:qfq", out.getvalue())

    def test_check_command_exit_code_reflects_failure(self):
        result = {
            "status": "fail",
            "errors": 1,
            "warnings": 0,
            "expected_latest": "2025-01-06",
            "issues": [{"severity": "error", "section": "market", "message": "broken"}],
        }
        out = io.StringIO()
        with (
            patch.object(data_health, "install_file_alert_sink"),
            patch.object(data, "nightly_integrity_check", return_value=result),
            redirect_stdout(out),
        ):
            code = data_health.main(["check", "--probe"])
        self.assertEqual(code, 1)
        self.assertIn("broken", out.getvalue())


class NightlyIntegrityTests(unittest.TestCase):
    """plan-20261128-004：夜间完整性校验覆盖行情/公告/研报关键表。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.daily = self.root / "daily"
        self.daily.mkdir(parents=True)
        frame = pd.DataFrame(
            {
                "ts_code": ["600519.SH"],
                "trade_date": pd.to_datetime(["2025-01-06"]),
                "open": [10.0],
                "high": [10.5],
                "low": [9.8],
                "close": [10.2],
                "vol": [1000],
                "amount": [10000],
            }
        )
        frame.to_parquet(self.daily / "600519_SH_qfq_v3.parquet", index=False)
        (self.daily / "600519_SH_qfq_v3.json").write_text(
            json.dumps(
                {
                    "base_factor": 4.0,
                    "adj_base": "20250106",
                    "fetched_at": "2025-01-06",
                }
            ),
            encoding="utf-8",
        )
        self.cal = pd.DataFrame(
            {
                "cal_date": pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]),
                "is_open": [1, 1, 1],
                "pretrade_date": pd.to_datetime(["2025-01-02", "2025-01-02", "2025-01-03"]),
            }
        )
        self.patches = [
            patch.object(data, "DAILY_DIR", self.daily),
            patch.object(data, "CAL_PATH", self.root / "trade_cal.parquet"),
            patch.object(data, "DEGRADED_PATH", self.root / "degraded_sources.json"),
            patch.object(data, "_DEGRADED", {}),
            patch.object(data, "_DAILY_MEM", {}),
            patch.object(
                data, "_today", side_effect=lambda: pd.Timestamp("2025-01-06")
            ),
            patch.object(events, "FRESHNESS_PATH", self.root / "freshness.json"),
            patch.object(events, "_FRESHNESS", {}),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.cal.to_parquet(self.root / "trade_cal.parquet", index=False)
        tc.reset_health()
        self.health = patch.object(tc, "HEALTH_PATH", self.root / "tushare_health.json")
        self.health.start()
        self.addCleanup(self.health.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_nightly_check_covers_market_calendar_and_pull_sources(self):
        class ProbeClient:
            def __init__(self):
                self.calls: list[str] = []

            def query(self, api_name, **kwargs):
                self.calls.append(api_name)
                if api_name == "anns_d":
                    return pd.DataFrame({"ts_code": ["000001.SZ"], "ann_date": ["20250106"]})
                return pd.DataFrame()

        probe = ProbeClient()
        result = data.nightly_integrity_check(
            today="2025-01-06", probe=True, client=probe
        )

        self.assertEqual(result["expected_latest"], "2025-01-06")
        self.assertEqual(result["sections"]["market"]["files"], 1)
        self.assertEqual(result["sections"]["market"]["rows"], 1)
        self.assertEqual(result["sections"]["calendar"]["available"], True)
        self.assertEqual(result["sections"]["pull"]["announcements"]["status"], "missing")
        self.assertEqual(result["sections"]["pull"]["research"]["status"], "missing")
        self.assertEqual(probe.calls, ["anns_d", "report_rc"])
        self.assertEqual(result["sections"]["pull"]["probe"]["anns_d"]["rows"], 1)
        self.assertEqual(result["sections"]["pull"]["probe"]["report_rc"]["rows"], 0)
        self.assertFalse(
            any("report_rc" in issue["message"] and "0 行" in issue["message"]
                for issue in result["issues"])
        )
        self.assertIn("research", {issue["section"] for issue in result["issues"]})
        self.assertIn(result["status"], ("warn", "fail"))

    def test_nightly_api_severity_distinguishes_circuit_from_streak(self):
        """连续失败但未熔断是 warning；真正熔断才是 error。"""

        (self.root / "tushare_health.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "api": {
                        "daily": {
                            "calls": 4,
                            "failures": 1,
                            "consecutive_failures": 1,
                            "last_error": "timed out",
                            "last_failure_at": "2025-01-06T20:00:00+08:00",
                        },
                        "stk_mins": {
                            "calls": 4,
                            "failures": 3,
                            "consecutive_failures": 3,
                            "last_error": "timed out",
                            "last_failure_at": "2025-01-06T20:01:00+08:00",
                            "circuit_open_until": "2099-01-01T00:00:00+08:00",
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        result = data.nightly_integrity_check(today="2025-01-06")
        api_issues = [issue for issue in result["issues"] if issue["section"] == "api"]
        daily = next(issue for issue in api_issues if "daily" in issue["message"])
        minutes = next(issue for issue in api_issues if "stk_mins" in issue["message"])
        self.assertEqual(daily["severity"], "warning")
        self.assertIn("连续失败 1 次（未熔断）", daily["message"])
        self.assertEqual(minutes["severity"], "error")
        self.assertIn("已熔断", minutes["message"])

    def test_nightly_unknown_message_says_content_timestamp_missing(self):
        """有接口成功记录但没有内容时间戳时，不能误报“没有成功拉取记录”。"""

        (self.root / "tushare_health.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "api": {
                        "anns_d": {
                            "calls": 1,
                            "successes": 1,
                            "last_success_at": "2025-01-06T20:00:00+08:00",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        result = data.nightly_integrity_check(today="2025-01-06")
        issue = next(
            item for item in result["issues"] if item["section"] == "announcements"
        )
        self.assertIn("未接入内容时间戳", issue["message"])
        self.assertNotIn("没有可观测的成功拉取记录", issue["message"])

    def test_nightly_check_detects_corrupt_cache_and_probe_failure(self):
        (self.daily / "broken.parquet").write_bytes(b"not parquet")
        result = data.nightly_integrity_check(
            today="2025-01-06", probe=True, client=_BrokenClient()
        )
        self.assertEqual(result["status"], "fail")
        sections = {issue["section"] for issue in result["issues"]}
        self.assertIn("market", sections)
        self.assertIn("probe", sections)
        self.assertEqual(result["sections"]["pull"]["probe"]["anns_d"]["ok"], False)

    def test_nightly_check_without_calendar_fails(self):
        (self.root / "trade_cal.parquet").unlink()
        result = data.nightly_integrity_check(today="2025-01-06")
        self.assertEqual(result["status"], "fail")
        self.assertIn("calendar", {issue["section"] for issue in result["issues"]})


if __name__ == "__main__":
    unittest.main()
