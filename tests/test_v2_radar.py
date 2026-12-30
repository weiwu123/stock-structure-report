"""Unit tests for Radar v2 pipeline, paper-trading parity, and intraday sentinel guards."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

import build_v2_data as b2
import intraday_sentinel as sentinel
import paper_trade_sim as pts
import weekly_v2_advisor as advisor


def _make_pair(
    ticker: str = "TEST",
    px: float = 100.0,
    sup: float = 99.0,
    res: float = 108.0,
    c_stop: float = 98.0,
    c_tgt: float = 105.0,
    c_tgt2: float | None = 112.0,
    atr: float = 6.0,
    boss1d: str = "bull",
    align1d: str = "三刀多排",
    hist_stat: str = "歷史同態「順勢回踩」(n=18) 1d:56%/+0.4% 3d:61%/+1.2% 5d:67%/+2.3%",
    bucket: str = "bull_entry",
):
    plan = {
        "entry_low": sup,
        "entry_high": sup * 1.015,
        "chart_entry": px,
        "chart_stop": c_stop,
        "chart_target": c_tgt,
    }
    if c_tgt2 is not None:
        plan["target2"] = c_tgt2
    dao = {
        "trade_date": "2026-12-29",
        "symbols": {
            ticker: {
                "price": px,
                "bucket": bucket,
                "primary_tag": "順勢回踩",
                "hist_stat": hist_stat,
                "plan": plan,
                "m60": {"boss": {"code": "bull"}, "dual_slope": {"code": "both_up"}, "ma20": 99.5},
                "m1d": {"boss": {"code": boss1d}, "align": align1d, "atr": atr},
            }
        },
    }
    struct = {
        "as_of_date": "2026-12-29",
        "symbols": {
            ticker: {
                "price": px,
                "support": sup,
                "resistance": res,
                "ma20": 99.0,
                "ma200": 90.0,
                "breakdown": False,
                "narrow": False,
            }
        },
    }
    return dao, struct


class RadarV2Tests(unittest.TestCase):
    def test_v21_sync_blocks_daily_bear_and_allows_soft_history_warning(self):
        # 1. Daily bear MUST be blocked in both v2 and v2.1 (regression test for inverted boolean bug)
        dao_bear, st_bear = _make_pair(ticker="BEAR", boss1d="bear", align1d="三刀空排")
        _, sigs_bear = pts.evaluate_snapshot_signals(dao_bear, st_bear)
        self.assertEqual(len(sigs_bear), 1)
        self.assertTrue(sigs_bear[0]["v1_sync"])
        self.assertFalse(sigs_bear[0]["v2_true_sync"])
        self.assertFalse(sigs_bear[0]["v21_sync"])

        # 2. Clean daily bull with only low historical win rate is blocked in strict v2, allowed in v2.1
        low_hist = "歷史同態「順勢回踩」(n=15) 1d:40%/-0.2% 3d:40%/-0.4% 5d:40%/-0.5%"
        dao_hist, st_hist = _make_pair(ticker="HIST", hist_stat=low_hist)
        _, sigs_hist = pts.evaluate_snapshot_signals(dao_hist, st_hist)
        self.assertEqual(len(sigs_hist), 1)
        self.assertFalse(sigs_hist[0]["v2_true_sync"])
        self.assertTrue(sigs_hist[0]["v21_sync"])

    def test_swing_rr_with_target2_under_1_2x_atr_widening(self):
        # Target 1 (+5.0) < 1.2*ATR (7.2), so T1 R:R is 0.69, but Target 2 (+12.0) gives swing R:R 1.67 >= 1.0
        dao_ok, st_ok = _make_pair(ticker="MRVLX", px=100.0, c_stop=98.0, c_tgt=105.0, c_tgt2=112.0, res=104.0, atr=6.0)
        _, sigs_ok = pts.evaluate_snapshot_signals(dao_ok, st_ok)
        self.assertTrue(sigs_ok[0]["v21_sync"])
        self.assertGreaterEqual(sigs_ok[0]["swing_rr"], 1.0)

        # Even Target 2 (+5.5) and resistance (+4.0) < 1.2*ATR (7.2) -> swing R:R 0.76 < 1.0 -> blocked in v2.1
        dao_cap, st_cap = _make_pair(ticker="PLTRX", px=100.0, c_stop=98.0, c_tgt=104.5, c_tgt2=105.5, res=104.0, atr=6.0)
        _, sigs_cap = pts.evaluate_snapshot_signals(dao_cap, st_cap)
        self.assertFalse(sigs_cap[0]["v21_sync"])
        self.assertLess(sigs_cap[0]["swing_rr"], 1.0)

    def test_sentinel_ny_session_gate_holidays_and_half_days(self):
        # Built-in holiday check works even when extras JSON is empty (e.g. 2027-01-01 15:00 UTC = 10:00 EST)
        dt_holiday = datetime(2027, 1, 1, 15, 0, tzinfo=timezone.utc)
        ok, reason, info = sentinel.ny_session_gate(dt_holiday, extras={})
        self.assertFalse(ok)
        self.assertIn("holiday", reason)
        self.assertFalse(info["is_trading_day"])

        # Half-day (2026-12-24): 18:30 UTC = 13:30 EST -> after 12:55 ET early close cutoff
        dt_half_after = datetime(2026, 12, 24, 18, 30, tzinfo=timezone.utc)
        ok2, reason2, _ = sentinel.ny_session_gate(dt_half_after, extras={})
        self.assertFalse(ok2)
        self.assertIn("after RTH", reason2)

        # Pre-open on normal trading day (2026-12-30 14:00 UTC = 09:00 EST -> 40m until 09:40 ET)
        dt_pre = datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc)
        ok3, _, info3 = sentinel.ny_session_gate(dt_pre, extras={})
        self.assertFalse(ok3)
        self.assertTrue(info3["is_trading_day"])
        self.assertEqual(info3["mins_until_window"], 40)

    def test_sentinel_stale_previous_day_bar_does_not_inflate_rvol_or_trigger_alert(self):
        stale_snap = {
            "latestTrade": {"p": 100.2, "t": "2026-12-29T20:59:00Z"},
            "dailyBar": {"c": 100.2, "v": 1_000_000, "t": "2026-12-29T05:00:00Z"},
            "prevDailyBar": {"c": 98.0, "v": 900_000, "t": "2026-12-28T05:00:00Z"},
        }
        ex_item = {"avg_vol_20d": 1_000_000, "last_vol": 1_000_000, "atr14": 6.0}
        lq = sentinel.parse_live_quote("TEST", stale_snap, [], ex_item, elapsed_rth_min=10, fallback_px=100.0, ny_today="2026-12-30")
        self.assertFalse(lq["has_today_trade"])
        self.assertFalse(lq["rvol_live"])
        self.assertEqual(lq["rvol"], 1.0)  # falls back to 1.0x close vol instead of 39.0x!
        self.assertEqual(lq["prev_close"], 100.2)

        # Live candidate evaluation skips ticker with zero trades today, and triggers when today's trade arrives
        dao, struct = _make_pair(ticker="MRVLX", px=100.0, sup=99.5, res=106.0, c_stop=98.0, c_tgt=105.0, c_tgt2=112.0, atr=6.0)
        extras = {"symbols": {"MRVLX": ex_item}}
        sess_info = {"ny_date": "2026-12-30", "elapsed_rth_min": 30, "ny_time": "2026-12-30 10:00 EST", "tw_time": "2026-12-30 23:00 CST"}
        buys_stale, _, _ = sentinel.evaluate_candidates(dao, struct, extras, {"MRVLX": stale_snap}, {}, sess_info, dry_mock=False)
        self.assertEqual(len(buys_stale), 0)

        live_snap = {
            "latestTrade": {"p": 100.0, "t": "2026-12-30T15:00:00Z"},
            "dailyBar": {"c": 100.0, "v": 120_000, "t": "2026-12-30T05:00:00Z"},
            "prevDailyBar": {"c": 100.2, "v": 1_000_000, "t": "2026-12-29T05:00:00Z"},
        }
        live_bars = [
            {"t": "2026-12-30T14:20:00Z", "o": 95.0, "c": 96.0},  # 09:20 ET pre-market (ignored)
            {"t": "2026-12-30T14:50:00Z", "o": 99.6, "c": 99.8},  # 09:50 ET RTH
            {"t": "2026-12-30T14:55:00Z", "o": 99.8, "c": 100.0},  # 09:55 ET RTH green bar
        ]
        buys_live, _, _ = sentinel.evaluate_candidates(
            dao, struct, extras, {"MRVLX": live_snap}, {"MRVLX": live_bars}, sess_info, dry_mock=False
        )
        self.assertEqual(len(buys_live), 1)
        self.assertEqual(buys_live[0]["ticker"], "MRVLX")
        self.assertGreaterEqual(buys_live[0]["live_rr"], 1.0)

    def test_thermometer_and_advisor_report_generation(self):
        hist = [
            {"date": "2026-12-23", "bull_pct": 45.0, "bull": 24, "bear": 29, "total": 53},
            {"date": "2026-12-24", "bull_pct": 47.2, "bull": 25, "bear": 28, "total": 53},
            {"date": "2026-12-28", "bull_pct": 50.9, "bull": 27, "bear": 26, "total": 53},
            {"date": "2026-12-29", "bull_pct": 54.7, "bull": 29, "bear": 24, "total": 53},
        ]
        th = b2.compute_thermometer_summary(hist, us10y_val=5.06, vix_val=15.5)
        self.assertAlmostEqual(th["slope_3d"], 9.7, places=1)
        self.assertLessEqual(th["recommended_max_leverage"], 0.8)  # US10Y >= 5% haircut applied
        md = advisor.build_report()
        self.assertIn("Portfolio V2.2", md)


if __name__ == "__main__":
    unittest.main()
