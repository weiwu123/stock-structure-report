#!/usr/bin/env python3
"""
v1 vs v2 每日盤後雙帳本模擬買賣系統（完全獨立，不動舊版任何檔案）
資金規格：帳戶 $12,000 / 單筆最大風險 $200 / 單檔上限 45%
產出：paper_trades.json

運作邏輯：
1. 從 git log 回溯 daoshen_data.json ＋ structure_data.json 每日真實盤後快照（自 2026-12-11 起至最新交易日），
   並搭配 yfinance 真實日 K（Open / High / Low / Close）執行無未來函數的隔日開盤成交與盤中停損／停利撮合。
2. 平行維護兩個虛擬帳戶（同資金 $12,000、單筆風險 $200、單檔上限 45%、滑價 0.05%/邊）：
   - Portfolio V1：凡符合舊版雙重共振（v1Sync）即於隔日開盤進場，最大總曝險 1.0x。
   - Portfolio V2：僅進場通過 v2 假共振與陷阱過濾器的「✨真共振（v2TrueSync）」，
     並嚴格遵守 60m 溫度計動態建議最高槓桿（與 US10Y/VIX 風險折減）。
3. 反事實追蹤（Counterfactual Audit）：
   針對每一筆被 v2 攔截的假共振（v2FakeSync），以相同資金規則模擬「若當初沒攔截而進場」的真實損益，
   直接量化 v2 過濾器究竟幫帳戶省了多少錢（或錯失了多少獲利），供每週檢討修正規則。
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent
DAOSHEN_JSON = ROOT / "daoshen_data.json"
STRUCTURE_JSON = ROOT / "structure_data.json"
EXTRAS_JSON = ROOT / "v2_extras.json"
OUT_JSON = ROOT / "paper_trades.json"

TZ_TW = ZoneInfo("Asia/Taipei")

INITIAL_EQUITY = 12000.0
RISK_PER_TRADE = 200.0
MAX_POS_PCT = 45.0
SLIPPAGE_PCT = 0.0005
MAX_HOLD_DAYS = 15

BULL_BOSS_CODES = {"bull", "bull_test", "neutral_up"}
HIST_HEAD_RE = re.compile(r"歷史同態「([^」]+)」\(n=(\d+)\)")
HIST_HORIZON_RE = re.compile(r"(1d|3d|5d):(\d+)%/([+-]?\d+(?:\.\d+)?)%")


def parse_hist_stat(raw: str | None) -> dict[str, Any] | None:
    if not raw or not isinstance(raw, str):
        return None
    mh = HIST_HEAD_RE.search(raw)
    hz = {h: (int(w), float(r)) for h, w, r in HIST_HORIZON_RE.findall(raw)}
    if not mh and not hz:
        return None
    return {
        "n": int(mh.group(2)) if mh else None,
        "d3_win": hz["3d"][0] if "3d" in hz else None,
        "d5_win": hz["5d"][0] if "5d" in hz else None,
    }


def load_daily_snapshots_from_git() -> list[dict[str, Any]]:
    """Collect unique daily (daoshen_data, structure_data) pairs from git history + working tree."""
    by_date: dict[str, dict[str, Any]] = {}

    try:
        out = subprocess.check_output(
            ["git", "log", "-n", "500", "--format=%H", "--", "daoshen_data.json"],
            cwd=str(ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        )
        commits = [c.strip() for c in out.splitlines() if c.strip()]
    except Exception:
        commits = []

    for h in commits:
        try:
            d_raw = subprocess.check_output(
                ["git", "show", f"{h}:daoshen_data.json"],
                cwd=str(ROOT),
                text=True,
                stderr=subprocess.DEVNULL,
            )
            s_raw = subprocess.check_output(
                ["git", "show", f"{h}:structure_data.json"],
                cwd=str(ROOT),
                text=True,
                stderr=subprocess.DEVNULL,
            )
            d_obj = json.loads(d_raw)
            s_obj = json.loads(s_raw)
            td = str(d_obj.get("trade_date") or "")
            sd = str(s_obj.get("as_of_date") or "")
            if td and td == sd and td not in by_date:
                by_date[td] = {"date": td, "daoshen": d_obj, "structure": s_obj}
        except Exception:
            continue

    # Working tree overrides latest trade_date ONLY when both files are from the same date
    if DAOSHEN_JSON.exists() and STRUCTURE_JSON.exists():
        try:
            d_obj = json.loads(DAOSHEN_JSON.read_text(encoding="utf-8"))
            s_obj = json.loads(STRUCTURE_JSON.read_text(encoding="utf-8"))
            td = str(d_obj.get("trade_date") or "")
            sd = str(s_obj.get("as_of_date") or "")
            if td and td == sd:
                by_date[td] = {"date": td, "daoshen": d_obj, "structure": s_obj}
            elif td and sd:
                print(f"[paper] Warning: date mismatch daoshen={td} vs structure={sd}; skipping working-tree override.", file=sys.stderr)
        except Exception:
            pass

    return sorted(by_date.values(), key=lambda x: x["date"])


def compute_dynamic_leverage(bull_pct: float, slope_3d: float | None, us10y: float | None, vix: float | None) -> float:
    if bull_pct >= 70:
        lev = 1.5 if (slope_3d is None or slope_3d >= -3) else 1.1
    elif bull_pct >= 55:
        lev = 1.2 if (slope_3d is None or slope_3d >= 0) else 0.9
    elif bull_pct >= 40:
        lev = 1.0 if (slope_3d is not None and slope_3d >= 3) else 0.75
    elif bull_pct >= 25:
        lev = 0.7 if (slope_3d is not None and slope_3d >= 6) else 0.5
    else:
        lev = 0.4 if (slope_3d is not None and slope_3d >= 8) else 0.3

    if slope_3d is not None and slope_3d <= -6:
        lev = max(0.25, lev - 0.2)
    if us10y is not None:
        if us10y >= 5.0:
            lev = max(0.2, lev - 0.25)
        elif us10y >= 4.75:
            lev = max(0.25, lev - 0.1)
    if vix is not None:
        if vix >= 25.0:
            lev = max(0.2, lev - 0.25)
        elif vix >= 20.0:
            lev = max(0.25, lev - 0.1)
    return round(max(0.2, min(1.5, lev)), 2)


def evaluate_snapshot_signals(d_obj: dict[str, Any], s_obj: dict[str, Any]) -> tuple[float, list[dict[str, Any]]]:
    """Evaluate exact v1Sync & v2TrueSync signals matching live_daoshen.html and live_daoshen_v2.html."""
    d_syms = d_obj.get("symbols") or {}
    s_syms = s_obj.get("symbols") or {}

    eq_dao = [v for k, v in d_syms.items() if k != "VIX" and isinstance(v, dict) and v.get("m60")]
    bull_cnt = sum(
        1 for v in eq_dao
        if ((v.get("m60") or {}).get("boss") or {}).get("code") in BULL_BOSS_CODES
    )
    bull_pct = round(bull_cnt / len(eq_dao) * 100.0, 1) if eq_dao else 50.0

    signals: list[dict[str, Any]] = []
    for t in sorted(set(d_syms.keys()) | set(s_syms.keys())):
        if t == "VIX":
            continue
        di = d_syms.get(t)
        si = s_syms.get(t)
        if not di or not si or si.get("support") is None:
            continue

        # Exact Structure evaluation (as in live_daoshen.html)
        px_s = float(si["price"])
        sup = float(si["support"])
        res = float(si["resistance"]) if si.get("resistance") is not None else None
        buy_hi = sup * 1.015
        inv = sup * 0.99
        ds = (px_s / sup - 1.0) * 100.0
        dr = (res / px_s - 1.0) * 100.0 if res else None
        st_broken = px_s < sup
        in_zone = (not st_broken) and (px_s <= buy_hi or ds <= 4.0)

        in_fib = False
        for fk in ("fib20", "fib60"):
            fb = si.get(fk) or {}
            if fb.get("zone_lo") is not None and fb.get("zone_hi") is not None:
                if float(fb["zone_lo"]) <= px_s <= float(fb["zone_hi"]):
                    in_fib = True

        score = 4.0
        if px_s < inv:
            score -= 3.0
        elif px_s < sup:
            score -= 1.8
        elif px_s <= buy_hi:
            score += 2.6
        elif ds <= 3.5:
            score += 1.6
        elif ds <= 6.0:
            score += 0.6
        if dr is not None and 0 <= dr <= 1.5:
            score -= 1.2
        if si.get("ma200") is not None:
            score += 1.2 if px_s >= float(si["ma200"]) else -1.0
        if si.get("ma20") is not None:
            score += 0.6 if px_s >= float(si["ma20"]) else -0.4
        if in_fib:
            score += 0.8
        if si.get("narrow"):
            score -= 0.8
        score = max(0.0, min(10.0, round(score, 1)))
        st_ok = (not st_broken) and (in_zone or score >= 6.5)

        # Exact Daoshen evaluation
        bucket = di.get("bucket")
        plan = di.get("plan") or {}
        d_px = float(di.get("price") or px_s)
        c_stop = float(plan["chart_stop"]) if plan.get("chart_stop") is not None else None
        c_tgt = float(plan["chart_target"]) if plan.get("chart_target") is not None else None
        c_tgt2 = float(plan["target2"]) if plan.get("target2") is not None else None
        is_long_plan = (c_stop is not None and c_tgt is not None and c_tgt > c_stop)
        dao_bad = (bucket in ("bull_entry", "turnaround_watch")) and (c_stop is not None and d_px < c_stop)
        dao_bull = bucket in ("bull_entry", "turnaround_watch") and (not dao_bad)

        v1_sync = dao_bull and st_ok
        if not v1_sync:
            continue

        # v2 Trap Filter (exact parity with live_daoshen_v2.html)
        m1d = di.get("m1d") or {}
        boss1d = (m1d.get("boss") or {}).get("code")
        align1d = m1d.get("align") or ""
        atr1d = float(m1d["atr"]) if m1d.get("atr") is not None else None

        stop_px = c_stop if (is_long_plan and c_stop and c_stop < d_px) else inv
        tgt_px = c_tgt if (is_long_plan and c_tgt and c_tgt > d_px) else (res if (res and res > d_px) else d_px * 1.08)

        live_rr = (c_tgt - d_px) / (d_px - c_stop) if (is_long_plan and d_px > c_stop) else None
        st_rr = (res - px_s) / (px_s - inv) if (res and px_s > inv and res > px_s) else None
        eff_rr = live_rr if live_rr is not None else st_rr

        trap_reasons: list[str] = []
        if boss1d == "bear" and align1d == "三刀空排":
            trap_reasons.append("日K大魔王空／三刀空排")
        elif boss1d == "bear":
            trap_reasons.append("日K大魔王空")
        elif align1d == "三刀空排":
            trap_reasons.append("日K三刀空排")

        if st_broken or si.get("breakdown"):
            trap_reasons.append("結構跌破")

        hist = parse_hist_stat(di.get("hist_stat"))
        if hist and hist.get("n") is not None and hist["n"] >= 8:
            lows = []
            if hist.get("d3_win") is not None and hist["d3_win"] < 45:
                lows.append(f"3d勝率{hist['d3_win']}%")
            if hist.get("d5_win") is not None and hist["d5_win"] < 45:
                lows.append(f"5d勝率{hist['d5_win']}%")
            if lows:
                trap_reasons.append(f"歷史{'·'.join(lows)}(n={hist['n']})")

        if eff_rr is not None and eff_rr < 1.0:
            trap_reasons.append("已觸目標 R:R<1" if eff_rr <= 0 else f"R:R {eff_rr:.2f}<1")

        # v2.1 parity: soft-warn (do not block) on "歷史...", block any hard trap, and require swing R:R >= 1.0 under 1.2x ATR stop
        hard_traps = [r for r in trap_reasons if not r.startswith("歷史")]
        swing_cands = [
            float(x) for x in (c_tgt, c_tgt2, res, tgt_px)
            if x is not None and (not is_long_plan or c_stop is None or float(x) > c_stop)
        ]
        swing_tgt = max(swing_cands) if swing_cands else tgt_px
        eff_stop_12 = stop_px
        widened_12 = False
        if atr1d and atr1d > 0 and (d_px - stop_px) < 1.2 * atr1d:
            eff_stop_12 = max(0.01, d_px - 1.2 * atr1d)
            widened_12 = True
        swing_rr_12 = ((swing_tgt - d_px) / (d_px - eff_stop_12)) if (d_px > eff_stop_12 and swing_tgt > d_px) else 0.0
        v21_ok = (len(hard_traps) == 0) and ((not widened_12) or (swing_rr_12 >= 1.0))

        atr_mult = ((d_px - stop_px) / atr1d) if (atr1d and atr1d > 0 and d_px > stop_px) else None

        signals.append(
            {
                "ticker": t,
                "bucket": bucket,
                "signal_px": round(d_px, 2),
                "stop_px": round(stop_px, 2),
                "target_px": round(tgt_px, 2),
                "swing_target_px": round(swing_tgt, 2),
                "atr1d": round(atr1d, 3) if atr1d is not None else None,
                "buy_score": score,
                "rr": round(eff_rr, 2) if eff_rr is not None else None,
                "swing_rr": round(swing_rr_12, 2),
                "atr_mult": round(atr_mult, 2) if atr_mult is not None else None,
                "v1_sync": True,
                "v2_true_sync": len(trap_reasons) == 0,
                "v21_sync": v21_ok,
                "trap_reasons": trap_reasons,
            }
        )

    return bull_pct, signals


def fetch_recent_ohlcv(
    tickers: list[str],
    start_iso: str | None = None,
    min_end_iso: str | None = None,
) -> dict[str, pd.DataFrame]:
    req_start = pd.Timestamp(start_iso) if start_iso else (pd.Timestamp.utcnow().tz_localize(None) - pd.Timedelta(days=90))
    req_end = pd.Timestamp(min_end_iso) if min_end_iso else None
    dl_start = req_start.strftime("%Y-%m-%d")
    syms = sorted(set(tickers) | {"QQQ", "^TNX", "^VIX"})
    out: dict[str, pd.DataFrame] = {}

    for cache_path in (Path("/tmp/ssr_backtest_2y_ohlcv.pkl"), Path("/tmp/ssr_daily_3mo_ohlcv.pkl")):
        if cache_path.exists() and (time.time() - cache_path.stat().st_mtime) < 6 * 3600:
            try:
                import pickle
                cached = pickle.loads(cache_path.read_bytes())
                if isinstance(cached, dict) and "QQQ" in cached:
                    q_idx = cached["QQQ"].index
                    covers_start = len(q_idx) > 0 and q_idx[0] <= (req_start + pd.Timedelta(days=7))
                    covers_end = (req_end is None) or (len(q_idx) > 0 and q_idx[-1] >= req_end)
                    if covers_start and covers_end:
                        for s in syms:
                            if s not in out and s in cached and cached[s] is not None and not cached[s].empty:
                                df_s = cached[s]
                                if all(col in df_s.columns for col in ("Open", "High", "Low", "Close")):
                                    out[s] = df_s
            except Exception:
                pass

    to_download = [s for s in syms if s not in out]
    if not to_download:
        return out

    chunk_size = 25
    for i in range(0, len(to_download), chunk_size):
        chunk = to_download[i : i + chunk_size]
        for attempt in range(2):
            try:
                df = yf.download(
                    tickers=chunk,
                    start=dl_start,
                    interval="1d",
                    group_by="ticker",
                    auto_adjust=True,
                    threads=2,
                    progress=False,
                )
                multi = isinstance(df.columns, pd.MultiIndex)
                for s in chunk:
                    sub = df[s].copy() if (multi and s in df.columns.get_level_values(0)) else (df.copy() if not multi else None)
                    if sub is not None:
                        sub = sub.dropna(subset=["Open", "High", "Low", "Close"])
                        if not sub.empty:
                            sub.index = pd.to_datetime(sub.index).tz_localize(None)
                            out[s] = sub
                break
            except Exception:
                time.sleep(1.0)

    missing = [s for s in syms if s not in out]
    if missing:
        time.sleep(1.2)
    for s in missing:
        for attempt in range(3):
            try:
                h = yf.Ticker(s).history(start=dl_start, interval="1d", auto_adjust=True)
                if h is not None and not h.empty:
                    h = h.dropna(subset=["Open", "High", "Low", "Close"])
                    if not h.empty:
                        h.index = pd.to_datetime(h.index).tz_localize(None)
                        out[s] = h
                        break
            except Exception:
                pass
            time.sleep(0.8 * (attempt + 1))
    return out


class PaperAccount:
    def __init__(
        self,
        name: str,
        label: str,
        use_dyn_lev: bool,
        atr_stop_floor: float | None = None,
        trail_ma5: bool = False,
    ) -> None:
        self.name = name
        self.label = label
        self.use_dyn_lev = use_dyn_lev
        self.atr_stop_floor = atr_stop_floor
        self.trail_ma5 = trail_ma5
        self.cash = INITIAL_EQUITY
        self.positions: dict[str, dict[str, Any]] = {}
        self.closed: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []
        self.curve: list[dict[str, Any]] = []
        self.peak_eq = INITIAL_EQUITY
        self.max_dd_pct = 0.0

    def step_day(
        self,
        dt: pd.Timestamp,
        ohlcv: dict[str, pd.DataFrame],
        new_signals: list[dict[str, Any]],
        max_lev: float,
    ) -> None:
        dt_str = dt.strftime("%Y-%m-%d")
        eff_lev = max_lev if self.use_dyn_lev else 1.0

        # 1. Fill pending orders at today's Open
        if self.pending:
            self.pending.sort(key=lambda s: (-(s["buy_score"]), -(s["rr"] or 0), s["ticker"]))
            for sig in self.pending:
                t = sig["ticker"]
                if t in self.positions:
                    continue
                df = ohlcv.get(t)
                if df is None or dt not in df.index:
                    continue
                open_px = round(float(df.loc[dt, "Open"]) * (1.0 + SLIPPAGE_PCT), 2)
                stop_px = float(sig["stop_px"])
                tgt_px = float(sig["target_px"])
                atr1d = sig.get("atr1d")
                if self.atr_stop_floor is not None and atr1d and atr1d > 0:
                    stop_px = min(stop_px, open_px - self.atr_stop_floor * float(atr1d))
                stop_px = round(stop_px, 2)
                if open_px <= stop_px or (not self.trail_ma5 and open_px >= tgt_px):
                    continue

                risk_ps = open_px - stop_px
                actual_rr = round((tgt_px - open_px) / risk_ps, 2) if (risk_ps > 0 and tgt_px > open_px) else 0.0
                if (not self.trail_ma5) and actual_rr < 1.0:
                    continue

                open_val = sum(
                    p["shares"] * (float(ohlcv[tk].loc[dt, "Open"]) if (tk in ohlcv and dt in ohlcv[tk].index) else p["entry_px"])
                    for tk, p in self.positions.items()
                )
                cur_eq = self.cash + open_val
                avail_exp = max(0.0, cur_eq * eff_lev - open_val)
                max_single = cur_eq * (MAX_POS_PCT / 100.0)
                raw_shares = int(math.floor(RISK_PER_TRADE / risk_ps))
                cap_shares = int(math.floor(min(max_single, avail_exp) / open_px))
                shares = min(raw_shares, cap_shares)
                if shares <= 0:
                    continue

                self.cash -= shares * open_px
                self.positions[t] = {
                    "ticker": t,
                    "signal_date": sig["signal_date"],
                    "entry_date": dt_str,
                    "entry_px": open_px,
                    "stop_px": stop_px,
                    "target_px": round(tgt_px, 2),
                    "shares": shares,
                    "cost": round(shares * open_px, 2),
                    "risk_dollars": round(shares * risk_ps, 2),
                    "days_held": 0,
                    "buy_score": sig["buy_score"],
                    "rr": actual_rr,
                }
            self.pending = []

        # 2. Check stop / target / trail / time exits on today's OHLC
        to_close: list[tuple[str, float, str]] = []
        for t, pos in self.positions.items():
            df = ohlcv.get(t)
            if df is None or dt not in df.index:
                continue
            bar = df.loc[dt]
            o, h, l, c = float(bar["Open"]), float(bar["High"]), float(bar["Low"]), float(bar["Close"])
            pos["days_held"] += 1
            pos["last_px"] = round(c, 2)
            pos["unrealized_pnl"] = round((c - pos["entry_px"]) * pos["shares"], 2)
            pos["unrealized_pct"] = round((c / pos["entry_px"] - 1.0) * 100.0, 2)

            ma5_val = None
            if self.trail_ma5:
                sub_c = df.loc[:dt, "Close"].tail(5)
                if len(sub_c) >= 5:
                    ma5_val = float(sub_c.mean())

            if l <= pos["stop_px"]:
                exit_px = min(o, pos["stop_px"]) * (1.0 - SLIPPAGE_PCT)
                to_close.append((t, exit_px, "STOP"))
            elif (not self.trail_ma5) and h >= pos["target_px"]:
                exit_px = max(o, pos["target_px"]) * (1.0 - SLIPPAGE_PCT)
                to_close.append((t, exit_px, "TARGET"))
            elif self.trail_ma5 and pos["days_held"] >= 3 and ma5_val is not None and c < ma5_val and c > pos["entry_px"] * 1.03:
                exit_px = c * (1.0 - SLIPPAGE_PCT)
                to_close.append((t, exit_px, "TRAIL_5MA"))
            elif pos["days_held"] >= (20 if self.trail_ma5 else MAX_HOLD_DAYS):
                exit_px = c * (1.0 - SLIPPAGE_PCT)
                to_close.append((t, exit_px, "TIME"))

        for t, exit_px, reason in to_close:
            pos = self.positions.pop(t)
            self.cash += pos["shares"] * exit_px
            pnl = (exit_px - pos["entry_px"]) * pos["shares"]
            r_mult = pnl / pos["risk_dollars"] if pos["risk_dollars"] > 0 else 0.0
            self.closed.append(
                {
                    "ticker": t,
                    "entry_date": pos["entry_date"],
                    "exit_date": dt_str,
                    "entry_px": pos["entry_px"],
                    "exit_px": round(exit_px, 2),
                    "shares": pos["shares"],
                    "pnl": round(pnl, 2),
                    "pnl_pct": round((exit_px / pos["entry_px"] - 1.0) * 100.0, 2),
                    "r_mult": round(r_mult, 2),
                    "reason": reason,
                    "days_held": pos["days_held"],
                }
            )

        # 3. Record MTM equity
        mtm = sum(
            p["shares"] * (float(ohlcv[tk].loc[dt, "Close"]) if (tk in ohlcv and dt in ohlcv[tk].index) else p["entry_px"])
            for tk, p in self.positions.items()
        )
        eq = self.cash + mtm
        if eq > self.peak_eq:
            self.peak_eq = eq
        dd = ((self.peak_eq - eq) / self.peak_eq * 100.0) if self.peak_eq > 0 else 0.0
        if dd > self.max_dd_pct:
            self.max_dd_pct = dd
        self.curve.append(
            {
                "date": dt_str,
                "equity": round(eq, 2),
                "cash": round(self.cash, 2),
                "open_pos": len(self.positions),
                "lev_cap": eff_lev,
            }
        )

        # 4. Queue today's close signals for next trading day Open
        self.pending = [{**s, "signal_date": dt_str} for s in new_signals]

    def summary(self) -> dict[str, Any]:
        eq = self.curve[-1]["equity"] if self.curve else INITIAL_EQUITY
        realized = sum(t["pnl"] for t in self.closed)
        unrealized = sum(p.get("unrealized_pnl", 0.0) for p in self.positions.values())
        wins = [t for t in self.closed if t["pnl"] > 0]
        losses = [t for t in self.closed if t["pnl"] <= 0]
        wr = (len(wins) / len(self.closed) * 100.0) if self.closed else None
        gw = sum(t["pnl"] for t in wins)
        gl = abs(sum(t["pnl"] for t in losses))
        pf = (gw / gl) if gl > 0 else (9.99 if gw > 0 else None)
        return {
            "name": self.name,
            "label": self.label,
            "initial_equity": INITIAL_EQUITY,
            "equity": round(eq, 2),
            "total_return_pct": round((eq / INITIAL_EQUITY - 1.0) * 100.0, 2),
            "net_pnl": round(eq - INITIAL_EQUITY, 2),
            "realized_pnl": round(realized, 2),
            "unrealized_pnl": round(unrealized, 2),
            "cash": round(self.cash, 2),
            "max_drawdown_pct": round(self.max_dd_pct, 2),
            "closed_trades": len(self.closed),
            "open_count": len(self.positions),
            "win_rate_pct": round(wr, 1) if wr is not None else None,
            "profit_factor": round(pf, 2) if pf is not None else None,
            "open_positions": sorted(self.positions.values(), key=lambda x: x["entry_date"]),
            "recent_closed": self.closed[-30:],
            "pending_next_open": [
                {
                    "ticker": s["ticker"],
                    "signal_date": s["signal_date"],
                    "signal_px": s["signal_px"],
                    "stop_px": s["stop_px"],
                    "target_px": s["target_px"],
                    "rr": s["rr"],
                    "buy_score": s["buy_score"],
                }
                for s in self.pending
            ],
            "equity_curve": self.curve,
        }


def simulate_counterfactual_intercepts(
    intercept_events: list[dict[str, Any]],
    trading_dates: list[pd.Timestamp],
    ohlcv: dict[str, pd.DataFrame],
) -> dict[str, Any]:
    """Simulate every fake resonance blocked by v2 to measure dollars saved vs missed."""
    records: list[dict[str, Any]] = []
    date_idx_map = {dt.strftime("%Y-%m-%d"): i for i, dt in enumerate(trading_dates)}

    for ev in intercept_events:
        t = ev["ticker"]
        sig_date = ev["signal_date"]
        idx = date_idx_map.get(sig_date)
        df = ohlcv.get(t)
        rec = {
            "ticker": t,
            "signal_date": sig_date,
            "reasons": ev["trap_reasons"],
            "signal_px": ev["signal_px"],
            "stop_px": ev["stop_px"],
            "target_px": ev["target_px"],
            "status": "PENDING_NEXT_OPEN",
            "entry_px": None,
            "exit_px": None,
            "shares": 0,
            "would_pnl": None,
            "would_pct": None,
            "days_tracked": 0,
        }

        if idx is None or df is None or idx + 1 >= len(trading_dates):
            records.append(rec)
            continue

        entry_dt = trading_dates[idx + 1]
        if entry_dt not in df.index:
            records.append(rec)
            continue

        open_px = float(df.loc[entry_dt, "Open"]) * (1.0 + SLIPPAGE_PCT)
        stop_px = float(ev["stop_px"])
        tgt_px = float(ev["target_px"])
        if open_px <= stop_px or open_px >= tgt_px:
            rec["status"] = "SKIPPED_GAP"
            records.append(rec)
            continue

        risk_ps = open_px - stop_px
        raw_sh = int(math.floor(RISK_PER_TRADE / risk_ps))
        cap_sh = int(math.floor((INITIAL_EQUITY * (MAX_POS_PCT / 100.0)) / open_px))
        shares = min(raw_sh, cap_sh)
        if shares <= 0:
            rec["status"] = "SKIPPED_SIZE"
            records.append(rec)
            continue

        rec["entry_px"] = round(open_px, 2)
        rec["shares"] = shares
        status = "OPEN_MTM"
        exit_px = open_px
        days = 0

        for j in range(idx + 1, min(len(trading_dates), idx + 1 + MAX_HOLD_DAYS)):
            d_bar = trading_dates[j]
            if d_bar not in df.index:
                continue
            bar = df.loc[d_bar]
            o, h, l, c = float(bar["Open"]), float(bar["High"]), float(bar["Low"]), float(bar["Close"])
            days += 1
            if l <= stop_px:
                exit_px = min(o, stop_px) * (1.0 - SLIPPAGE_PCT)
                status = "HIT_STOP"
                break
            elif h >= tgt_px:
                exit_px = max(o, tgt_px) * (1.0 - SLIPPAGE_PCT)
                status = "HIT_TARGET"
                break
            else:
                exit_px = c
        else:
            if days >= MAX_HOLD_DAYS:
                status = "TIME_15D"

        pnl = (exit_px - open_px) * shares
        rec["status"] = status
        rec["exit_px"] = round(exit_px, 2)
        rec["would_pnl"] = round(pnl, 2)
        rec["would_pct"] = round((exit_px / open_px - 1.0) * 100.0, 2)
        rec["days_tracked"] = days
        records.append(rec)

    evaluated = [r for r in records if r["would_pnl"] is not None]
    dodged_losers = [r for r in evaluated if r["would_pnl"] < 0]
    missed_winners = [r for r in evaluated if r["would_pnl"] > 0]
    net_would_pnl = sum(r["would_pnl"] for r in evaluated)
    saved_dollars = round(-net_would_pnl, 2)

    return {
        "total_intercepted": len(records),
        "evaluated_count": len(evaluated),
        "dodged_losers": len(dodged_losers),
        "missed_winners": len(missed_winners),
        "saved_dollars": saved_dollars,
        "verdict": (
            f"v2 攔截假共振淨避損 +${saved_dollars:,.0f}" if saved_dollars > 0
            else (f"v2 攔截假共振淨少賺 ${abs(saved_dollars):,.0f}" if saved_dollars < 0 else "目前打平")
        ),
        "records": records[-40:],
    }


def main() -> None:
    snapshots = load_daily_snapshots_from_git()
    if not snapshots:
        print("[paper] No snapshots found; aborting.", file=sys.stderr)
        sys.exit(1)

    all_tickers: set[str] = set()
    for snap in snapshots:
        all_tickers.update((snap["daoshen"].get("symbols") or {}).keys())
        all_tickers.update((snap["structure"].get("symbols") or {}).keys())
    all_tickers.discard("VIX")

    start_date = pd.Timestamp(snapshots[0]["date"])
    warmup_start_iso = (start_date - pd.Timedelta(days=50)).strftime("%Y-%m-%d")
    ohlcv = fetch_recent_ohlcv(
        sorted(all_tickers),
        start_iso=warmup_start_iso,
        min_end_iso=snapshots[-1]["date"],
    )
    qqq_df = ohlcv.get("QQQ")
    if qqq_df is None or qqq_df.empty:
        raise RuntimeError("QQQ OHLCV unavailable for paper trade calendar.")

    end_date = max(pd.Timestamp(snapshots[-1]["date"]), qqq_df.index[-1])
    trading_dates = [d for d in qqq_df.index if start_date <= d <= end_date]
    snap_by_date = {s["date"]: s for s in snapshots}

    tnx_close = ohlcv["^TNX"]["Close"] if "^TNX" in ohlcv else pd.Series(dtype=float)
    vix_close = ohlcv["^VIX"]["Close"] if "^VIX" in ohlcv else pd.Series(dtype=float)
    qqq_close = qqq_df["Close"]
    qqq_ret5 = qqq_close / qqq_close.shift(5) - 1.0
    qqq_ma20 = qqq_close.rolling(20).mean()
    ret5_map: dict[str, pd.Series] = {}
    for sym, df in ohlcv.items():
        if df is not None and not df.empty and "Close" in df.columns:
            ret5_map[sym] = df["Close"] / df["Close"].shift(5) - 1.0

    acc_v1 = PaperAccount("v1", "Portfolio V1（舊版共振・1.0x）", use_dyn_lev=False)
    acc_v2 = PaperAccount("v2", "Portfolio V2（真共振＋動態槓桿）", use_dyn_lev=True)
    acc_v21 = PaperAccount(
        "v2_1",
        "Portfolio V2.1（1.2×ATR防洗＋5MA移停＋去歷史硬擋）",
        use_dyn_lev=True,
        atr_stop_floor=1.2,
        trail_ma5=True,
    )
    acc_v22 = PaperAccount(
        "v2_2",
        "Portfolio V2.2（強勢趨勢：RS>0＋QQQ>20MA＋ATR≤8%＋1.2×ATR＋5MA移停）",
        use_dyn_lev=True,
        atr_stop_floor=1.2,
        trail_ma5=True,
    )

    bull_hist: list[float] = []
    intercept_events: list[dict[str, Any]] = []
    prev_dyn_lev = 0.5  # conservative initial cap before first snapshot close

    for dt in trading_dates:
        dt_str = dt.strftime("%Y-%m-%d")
        snap = snap_by_date.get(dt_str)
        v1_sigs: list[dict[str, Any]] = []
        v2_sigs: list[dict[str, Any]] = []
        v21_sigs: list[dict[str, Any]] = []
        v22_sigs: list[dict[str, Any]] = []

        qqq_above_ma20 = True
        if dt in qqq_close.index and dt in qqq_ma20.index:
            q_c = qqq_close.loc[dt]
            q_m20 = qqq_ma20.loc[dt]
            if pd.notna(q_c) and pd.notna(q_m20):
                qqq_above_ma20 = bool(float(q_c) >= float(q_m20))
        q_r5 = float(qqq_ret5.loc[dt]) if (dt in qqq_ret5.index and pd.notna(qqq_ret5.loc[dt])) else None

        if snap:
            bp, sigs = evaluate_snapshot_signals(snap["daoshen"], snap["structure"])
            bull_hist.append(bp)
            slope_3d = round(bp - bull_hist[-4], 1) if len(bull_hist) >= 4 else (round(bp - bull_hist[0], 1) if len(bull_hist) >= 2 else None)
            v1_sigs = [s for s in sigs if s["v1_sync"]]
            v2_sigs = [s for s in sigs if s["v2_true_sync"]]
            v21_sigs = [s for s in sigs if s["v21_sync"]]
            if qqq_above_ma20:
                for s in v21_sigs:
                    sym = s["ticker"]
                    r5_s = ret5_map.get(sym)
                    t_r5 = float(r5_s.loc[dt]) if (r5_s is not None and dt in r5_s.index and pd.notna(r5_s.loc[dt])) else None
                    rs5d_ok = (t_r5 is not None and q_r5 is not None and (t_r5 - q_r5) > 0.0)
                    atr1d = s.get("atr1d")
                    sig_px = s.get("signal_px") or 0.0
                    atr_pct_ok = True if (atr1d is None or sig_px <= 0) else ((atr1d / sig_px * 100.0) <= 8.0)
                    if rs5d_ok and atr_pct_ok:
                        v22_sigs.append(s)
            for s in sigs:
                if s["v1_sync"] and not s["v2_true_sync"]:
                    intercept_events.append({**s, "signal_date": dt_str})
        else:
            bp = bull_hist[-1] if bull_hist else 50.0
            slope_3d = None

        tnx_v = float(tnx_close.loc[dt]) if dt in tnx_close.index else None
        if tnx_v is not None and tnx_v > 20:
            tnx_v /= 10.0
        vix_v = float(vix_close.loc[dt]) if dt in vix_close.index else None
        today_dyn_lev = compute_dynamic_leverage(bp, slope_3d, tnx_v, vix_v)

        # Strictly causal: today's Open fills use prior day's close leverage cap
        acc_v1.step_day(dt, ohlcv, v1_sigs, max_lev=1.0)
        acc_v2.step_day(dt, ohlcv, v2_sigs, max_lev=prev_dyn_lev)
        acc_v21.step_day(dt, ohlcv, v21_sigs, max_lev=prev_dyn_lev)
        acc_v22.step_day(dt, ohlcv, v22_sigs, max_lev=prev_dyn_lev)
        prev_dyn_lev = today_dyn_lev

    cf_audit = simulate_counterfactual_intercepts(intercept_events, trading_dates, ohlcv)

    s1 = acc_v1.summary()
    s2 = acc_v2.summary()
    s21 = acc_v21.summary()
    s22 = acc_v22.summary()
    leader_acc = max([s1, s2, s21, s22], key=lambda x: x["equity"])

    payload = {
        "schema_version": "paper-trades-2",
        "generated_tw": datetime.now(timezone.utc).astimezone(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "params": {
            "initial_equity": INITIAL_EQUITY,
            "risk_per_trade": RISK_PER_TRADE,
            "max_pos_pct": MAX_POS_PCT,
            "slippage_pct": SLIPPAGE_PCT * 100.0,
            "max_hold_days": MAX_HOLD_DAYS,
        },
        "window": {
            "start": trading_dates[0].strftime("%Y-%m-%d"),
            "end": trading_dates[-1].strftime("%Y-%m-%d"),
            "trading_days": len(trading_dates),
            "snapshot_days": len(snapshots),
        },
        "comparison": {
            "v2_minus_v1_return_pct": round(s2["total_return_pct"] - s1["total_return_pct"], 2),
            "v21_minus_v1_return_pct": round(s21["total_return_pct"] - s1["total_return_pct"], 2),
            "v22_minus_v1_return_pct": round(s22["total_return_pct"] - s1["total_return_pct"], 2),
            "leader": leader_acc["name"],
        },
        "v1": s1,
        "v2": s2,
        "v2_1": s21,
        "v2_2": s22,
        "counterfactual_intercepts": cf_audit,
    }

    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(
        f"[paper] Wrote {OUT_JSON.name} ({trading_dates[0].strftime('%Y-%m-%d')} -> {trading_dates[-1].strftime('%Y-%m-%d')}, {len(snapshots)} snapshots)\n"
        f"  V1  : eq=${s1['equity']:,.2f} ({s1['total_return_pct']:+.2f}%) | closed={s1['closed_trades']} open={s1['open_count']} MDD={s1['max_drawdown_pct']:.2f}%\n"
        f"  V2  : eq=${s2['equity']:,.2f} ({s2['total_return_pct']:+.2f}%) | closed={s2['closed_trades']} open={s2['open_count']} MDD={s2['max_drawdown_pct']:.2f}%\n"
        f"  V2.1: eq=${s21['equity']:,.2f} ({s21['total_return_pct']:+.2f}%) | closed={s21['closed_trades']} open={s21['open_count']} MDD={s21['max_drawdown_pct']:.2f}%\n"
        f"  V2.2: eq=${s22['equity']:,.2f} ({s22['total_return_pct']:+.2f}%) | closed={s22['closed_trades']} open={s22['open_count']} MDD={s22['max_drawdown_pct']:.2f}%\n"
        f"  Intercepts: total={cf_audit['total_intercepted']} eval={cf_audit['evaluated_count']} "
        f"dodged={cf_audit['dodged_losers']} missed={cf_audit['missed_winners']} | {cf_audit['verdict']}"
    )


if __name__ == "__main__":
    main()
