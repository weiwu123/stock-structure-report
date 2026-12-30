#!/usr/bin/env python3
"""
v1 vs v2 歷史回測與規則消融實驗引擎（完全獨立，不改動任何舊版檔案）
預設資金規格：帳戶 $12,000 / 單筆最大風險 $200 / 單檔上限 45%

功能：
1. 下載全觀察清單 53 檔美股＋QQQ＋^TNX＋^VIX 近 2 年日線（含 240MA 暖機，回測最近 ~250 個交易日）。
2. 無未來函數（strictly causal）：收盤訊號 → 隔日開盤成交（含 0.05%/邊滑價；跳空破停損以開盤價結算；同日同時觸停損與目標保守判先停損）。
3. 比較 v1 基準、v2 完整版、以及逐條規則消融（移除日線空頭／歷史勝率／R:R／動態槓桿，以及實測 <0.7×ATR 易洗停損「擋掉 vs 放寬至 1.0×ATR」）。
4. 輸出 backtest_v2_report.json 供 live_daoshen_v2.html 與每週檢討使用。
"""

from __future__ import annotations

import json
import math
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent
DAOSHEN_JSON = ROOT / "daoshen_data.json"
STRUCTURE_JSON = ROOT / "structure_data.json"
OUT_JSON = ROOT / "backtest_v2_report.json"
TMP_CACHE = Path("/tmp/ssr_backtest_2y_ohlcv.pkl")

TZ_TW = ZoneInfo("Asia/Taipei")

DEFAULT_EQUITY = 12000.0
DEFAULT_RISK = 200.0
DEFAULT_MAX_POS_PCT = 45.0
SLIPPAGE_PCT = 0.0005  # 0.05% per side
MAX_HOLD_DAYS = 15


def load_watchlist() -> list[str]:
    syms: set[str] = set()
    for p in (DAOSHEN_JSON, STRUCTURE_JSON):
        if p.exists():
            obj = json.loads(p.read_text(encoding="utf-8"))
            syms.update((obj.get("symbols") or {}).keys())
    syms.discard("VIX")
    return sorted(syms)


def fetch_2y_ohlcv(tickers: list[str], use_cache: bool = True) -> dict[str, pd.DataFrame]:
    all_syms = sorted(set(tickers) | {"QQQ", "^TNX", "^VIX"})
    out: dict[str, pd.DataFrame] = {}

    if use_cache and TMP_CACHE.exists():
        age_sec = time.time() - TMP_CACHE.stat().st_mtime
        if age_sec < 6 * 3600:
            try:
                import pickle
                data = pickle.loads(TMP_CACHE.read_bytes())
                if isinstance(data, dict):
                    out.update(data)
            except Exception:
                pass

    to_fetch = [s for s in all_syms if s not in out]
    if not to_fetch:
        print(f"[bt] Loaded all {len(out)} symbols from tmp cache.")
        return out

    chunk_size = 20
    for i in range(0, len(to_fetch), chunk_size):
        chunk = to_fetch[i : i + chunk_size]
        for attempt in range(2):
            try:
                df = yf.download(
                    tickers=chunk,
                    period="2y",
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
                        if len(sub) >= 60:
                            sub.index = pd.to_datetime(sub.index).tz_localize(None)
                            out[s] = sub
                break
            except Exception as exc:
                print(f"[bt] chunk {i} attempt {attempt+1} err: {exc}", file=sys.stderr)
                time.sleep(1.0)

    missing = [s for s in all_syms if s not in out]
    if missing:
        time.sleep(1.2)
        for s in missing:
            for attempt in range(3):
                try:
                    h = yf.Ticker(s).history(period="2y", interval="1d", auto_adjust=True)
                    if h is not None and not h.empty:
                        h = h.dropna(subset=["Open", "High", "Low", "Close"])
                        if len(h) >= 60:
                            h.index = pd.to_datetime(h.index).tz_localize(None)
                            out[s] = h
                        break
                except Exception:
                    pass
                time.sleep(0.8 * (attempt + 1))

    print(f"[bt] Fetched 2y OHLCV for {len(out)}/{len(all_syms)} symbols.")
    try:
        import pickle
        TMP_CACHE.write_bytes(pickle.dumps(out))
    except Exception:
        pass
    return out


def precompute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    d = df[["Open", "High", "Low", "Close", "Volume"]].copy()
    c = d["Close"]
    h = d["High"]
    l = d["Low"]
    prev_c = c.shift(1)

    d["ma5"] = c.rolling(5).mean()
    d["ma20"] = c.rolling(20).mean()
    d["ma60"] = c.rolling(60).mean()
    d["ma200"] = c.rolling(200, min_periods=120).mean()
    d["ma240"] = c.rolling(240, min_periods=120).mean()

    tr = pd.concat([(h - l).abs(), (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    d["atr14"] = tr.rolling(14, min_periods=7).mean()

    d["sup20"] = l.rolling(20).min()
    d["res20"] = h.rolling(20).max()
    d["sup60"] = l.rolling(60).min()
    d["res60"] = h.rolling(60).max()
    d["low5"] = l.rolling(5).min()

    d["s5_up"] = d["ma5"] > d["ma5"].shift(2)
    d["s20_up"] = d["ma20"] > d["ma20"].shift(5)
    d["s60_up"] = d["ma60"] > d["ma60"].shift(5)
    d["s240_up"] = d["ma240"] >= d["ma240"].shift(5)

    # Forward returns strictly used ONLY for expanding historical stat on past bars (t - 6 or earlier)
    d["fwd3"] = c.shift(-3) / c - 1.0
    d["fwd5"] = c.shift(-5) / c - 1.0

    # State flag for causal hist_stat: bull pullback / golden cross / turnaround
    bias20 = (c - d["ma20"]) / d["ma20"] * 100.0
    d["bias20"] = bias20
    d["state_golden"] = (d["ma5"].shift(1) <= d["ma20"].shift(1)) & (d["ma5"] > d["ma20"])
    d["state_pullback"] = (c >= d["ma60"]) & d["s60_up"] & (bias20 >= -2.5) & (bias20 <= 2.5)
    d["state_turnaround"] = (~d["s20_up"]) & (bias20 >= -2.5) & (bias20 <= 2.5) & (c >= c.shift(5) * 0.98)

    return d


def compute_signal_on_bar(d: pd.DataFrame, idx: int) -> dict[str, Any] | None:
    if idx < 65 or idx >= len(d) - 1:
        return None
    row = d.iloc[idx]
    px = float(row["Close"])
    sup = float(row["sup20"]) if pd.notna(row["sup20"]) else None
    res = float(row["res20"]) if pd.notna(row["res20"]) else None
    atr = float(row["atr14"]) if pd.notna(row["atr14"]) else None
    ma20 = float(row["ma20"]) if pd.notna(row["ma20"]) else None
    ma60 = float(row["ma60"]) if pd.notna(row["ma60"]) else None
    ma200 = float(row["ma200"]) if pd.notna(row["ma200"]) else None
    ma240 = float(row["ma240"]) if pd.notna(row["ma240"]) else None
    if not px or sup is None or res is None or atr is None or atr <= 0 or ma20 is None or ma60 is None:
        return None

    # --- Engine 1: Structure Entry (exact formula from live_daoshen.html) ---
    buy_hi = sup * 1.015
    inv = sup * 0.99
    ds = (px / sup - 1.0) * 100.0
    dr = (res / px - 1.0) * 100.0 if res > 0 else None
    st_broken = px < sup
    in_zone = (not st_broken) and (px <= buy_hi or ds <= 4.0)

    # Fib20 / Fib60 golden zone (0.50–0.618 retracement from high)
    in_fib = False
    for lo_k, hi_k in (("sup20", "res20"), ("sup60", "res60")):
        slo, shi = row[lo_k], row[hi_k]
        if pd.notna(slo) and pd.notna(shi) and shi > slo:
            z_hi = shi - 0.50 * (shi - slo)
            z_lo = shi - 0.618 * (shi - slo)
            if z_lo <= px <= z_hi:
                in_fib = True

    narrow = ((res - sup) / px) < 0.08
    score = 4.0
    if px < inv:
        score -= 3.0
    elif px < sup:
        score -= 1.8
    elif px <= buy_hi:
        score += 2.6
    elif ds <= 3.5:
        score += 1.6
    elif ds <= 6.0:
        score += 0.6
    if dr is not None and 0 <= dr <= 1.5:
        score -= 1.2
    if ma200 is not None:
        score += 1.2 if px >= ma200 else -1.0
    score += 0.6 if px >= ma20 else -0.4
    if in_fib:
        score += 0.8
    if narrow:
        score -= 0.8
    score = max(0.0, min(10.0, round(score, 1)))
    st_ok = (not st_broken) and (in_zone or score >= 6.5)

    # --- Engine 2: Daoshen Bull / Turnaround signal ---
    is_golden = bool(row["state_golden"])
    is_pullback = bool(row["state_pullback"])
    is_turn = bool(row["state_turnaround"])

    # Short-term positive momentum (proxy for 60m bull_entry / turnaround_watch)
    s5_up = bool(row["s5_up"])
    s20_up = bool(row["s20_up"])
    s60_up = bool(row["s60_up"])
    bias20 = float(row["bias20"])

    bucket = "chop_wait"
    stat_col = None
    if is_golden and bias20 <= 6.0:
        bucket = "bull_entry"
        stat_col = "state_golden"
    elif is_pullback and s5_up:
        bucket = "bull_entry"
        stat_col = "state_pullback"
    elif is_turn and s5_up:
        bucket = "turnaround_watch"
        stat_col = "state_turnaround"

    dao_bull = bucket in ("bull_entry", "turnaround_watch")
    v1_sync = dao_bull and st_ok
    if not v1_sync:
        return None

    # --- Trade Plan (Daoshen key candle low stop & swing/ATR target) ---
    key_low = float(row["low5"])
    c_stop = min(key_low * 0.995, px - 0.45 * atr)
    if c_stop >= px * 0.995:
        c_stop = px - 0.6 * atr
    # Target: nearest meaningful resistance (res20 or 2.2x ATR above entry if near res20)
    raw_tgt = max(res, px + 1.2 * atr) if res > px * 1.015 else (px + 1.8 * atr)
    # Use actual structure resistance when above price by >1% to reflect real R:R pressure!
    c_tgt = res if (res > px * 1.01) else (px + 2.0 * atr)
    if bucket == "bull_entry" and res > px * 1.01 and (res - px) < 0.9 * atr:
        # Near resistance cap -> naturally produces R:R < 1!
        c_tgt = res

    risk_ps = px - c_stop
    rr = (c_tgt - px) / risk_ps if (risk_ps > 0 and c_tgt > px) else 0.0
    atr_mult = risk_ps / atr if atr > 0 else 1.0

    # --- Daily Trend Trap Checks (m1d) ---
    is_boss1d_bear = (ma240 is not None) and (px < ma240) and (not bool(row["s240_up"]))
    is_align1d_bear = (float(row["ma5"]) < ma20 < ma60) and (px < ma20) and (not s20_up) and (not s60_up)
    is_daily_bear = is_boss1d_bear or is_align1d_bear

    # --- Causal Expanding Historical Win-Rate (strictly up to idx - 6) ---
    hist_low = False
    hist_n = 0
    d3_win = None
    d5_win = None
    if stat_col and idx > 72:
        past = d.iloc[65 : idx - 5]
        matched = past[past[stat_col]]
        hist_n = len(matched)
        if hist_n >= 8:
            d3_win = float((matched["fwd3"] > 0).mean() * 100.0)
            d5_win = float((matched["fwd5"] > 0).mean() * 100.0)
            if d3_win < 45.0 or d5_win < 45.0:
                hist_low = True

    return {
        "bucket": bucket,
        "close": px,
        "stop": round(c_stop, 4),
        "target": round(c_tgt, 4),
        "atr": round(atr, 4),
        "atr_pct": round(atr / px * 100.0, 2) if px > 0 else 0.0,
        "atr_mult": round(atr_mult, 3),
        "rr": round(rr, 3),
        "buy_score": score,
        "is_daily_bear": is_daily_bear,
        "is_boss1d_bear": is_boss1d_bear,
        "is_align1d_bear": is_align1d_bear,
        "is_struct_broken": st_broken,
        "is_hist_low": hist_low,
        "hist_n": hist_n,
        "d3_win": round(d3_win, 1) if d3_win is not None else None,
        "d5_win": round(d5_win, 1) if d5_win is not None else None,
        "is_rr_low": rr < 1.0,
        "is_atr_wash": atr_mult < 0.7,
    }


def dynamic_leverage_for_day(bull_pct: float, slope_3d: float | None, us10y: float | None, vix: float | None) -> float:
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


@dataclass
class Position:
    ticker: str
    entry_date: str
    entry_px: float
    stop_px: float
    target_px: float
    shares: int
    risk_dollars: float
    days_held: int = 0
    atr_mult: float = 1.0
    rr_init: float = 1.0


@dataclass
class VariantConfig:
    name: str
    label: str
    filter_daily_bear: bool = False
    filter_struct_broken: bool = False
    filter_hist_low: bool = False
    filter_rr_low: bool = False
    use_dyn_leverage: bool = False
    block_atr_wash: bool = False
    widen_atr_stop_mult: float | None = None  # e.g. 1.0 or 1.2 -> widen stop to entry - N*ATR when <0.7*ATR
    filter_rs_pos: bool = False
    filter_qqq_ma20: bool = False
    filter_atr_max_pct: float | None = None
    trail_ma5: bool = False


def run_variant_simulation(
    cfg: VariantConfig,
    dates: list[pd.Timestamp],
    precomp: dict[str, pd.DataFrame],
    signals_by_date: dict[pd.Timestamp, list[tuple[str, dict[str, Any]]]],
    lev_by_date: dict[pd.Timestamp, float],
    equity_init: float = DEFAULT_EQUITY,
    risk_per_trade: float = DEFAULT_RISK,
    max_pos_pct: float = DEFAULT_MAX_POS_PCT,
) -> dict[str, Any]:
    cash = equity_init
    positions: dict[str, Position] = {}
    closed_trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []
    peak_eq = equity_init
    max_dd_pct = 0.0

    # Pending entries from previous day's signal -> execute at today's Open
    pending: list[tuple[str, dict[str, Any]]] = []
    blocked_count = 0
    prev_lev = 1.0

    for dt in dates:
        dt_str = dt.strftime("%Y-%m-%d")
        # Strictly causal: Open sizing uses prior day's close leverage, never today's close!
        max_lev = prev_lev if cfg.use_dyn_leverage else 1.0

        # 1. Execute pending entries at today's Open
        if pending:
            # Prioritize higher Buy Score & R:R
            pending.sort(key=lambda x: (-(x[1]["buy_score"]), -(x[1]["rr"]), x[0]))
            for ticker, sig in pending:
                if ticker in positions:
                    continue
                df = precomp.get(ticker)
                if df is None or dt not in df.index:
                    continue
                bar = df.loc[dt]
                open_px = float(bar["Open"]) * (1.0 + SLIPPAGE_PCT)
                stop_px = sig["stop"]
                tgt_px = sig["target"]
                atr = sig["atr"]

                # Optional: enforce minimum N * ATR stop distance floor (anti-washout)
                if cfg.widen_atr_stop_mult is not None:
                    stop_px = min(stop_px, open_px - cfg.widen_atr_stop_mult * atr)

                # Skip if already gapped below stop or (when target-capped) above target
                if open_px <= stop_px or (not cfg.trail_ma5 and open_px >= tgt_px):
                    continue

                risk_ps = open_px - stop_px
                rr_init = (tgt_px - open_px) / risk_ps if risk_ps > 0 else 0.0
                if cfg.filter_rr_low and (not cfg.trail_ma5) and rr_init < 1.0:
                    continue

                # Recompute current equity for sizing
                open_val = sum(
                    p.shares * (float(precomp[p.ticker].loc[dt, "Open"]) if dt in precomp[p.ticker].index else p.entry_px)
                    for p in positions.values()
                )
                cur_eq = cash + open_val
                max_total_exposure = cur_eq * max_lev
                avail_exposure = max(0.0, max_total_exposure - open_val)
                max_single_amt = cur_eq * (max_pos_pct / 100.0)

                raw_shares = int(math.floor(risk_per_trade / risk_ps))
                cap_shares = int(math.floor(min(max_single_amt, avail_exposure) / open_px))
                shares = min(raw_shares, cap_shares)
                if shares <= 0:
                    continue

                cost = shares * open_px
                cash -= cost
                positions[ticker] = Position(
                    ticker=ticker,
                    entry_date=dt_str,
                    entry_px=open_px,
                    stop_px=stop_px,
                    target_px=tgt_px,
                    shares=shares,
                    risk_dollars=shares * risk_ps,
                    days_held=0,
                    atr_mult=(open_px - stop_px) / atr if atr > 0 else 1.0,
                    rr_init=rr_init,
                )
            pending = []

        # 2. Check exits on today's OHLC for all open positions
        to_close: list[tuple[str, float, str]] = []
        for ticker, pos in positions.items():
            df = precomp.get(ticker)
            if df is None or dt not in df.index:
                continue
            bar = df.loc[dt]
            o, h, l, c = float(bar["Open"]), float(bar["High"]), float(bar["Low"]), float(bar["Close"])
            pos.days_held += 1

            # Conservative fill order: check stop first
            if l <= pos.stop_px:
                exit_px = min(o, pos.stop_px) * (1.0 - SLIPPAGE_PCT)
                to_close.append((ticker, exit_px, "STOP"))
            elif (not cfg.trail_ma5) and h >= pos.target_px:
                exit_px = max(o, pos.target_px) * (1.0 - SLIPPAGE_PCT)
                to_close.append((ticker, exit_px, "TARGET"))
            elif cfg.trail_ma5 and pos.days_held >= 3 and pd.notna(bar["ma5"]) and c < float(bar["ma5"]) and c > pos.entry_px * 1.03:
                exit_px = c * (1.0 - SLIPPAGE_PCT)
                to_close.append((ticker, exit_px, "TRAIL_5MA"))
            elif pos.days_held >= (20 if cfg.trail_ma5 else MAX_HOLD_DAYS):
                exit_px = c * (1.0 - SLIPPAGE_PCT)
                to_close.append((ticker, exit_px, "TIME"))

        for ticker, exit_px, reason in to_close:
            pos = positions.pop(ticker)
            proceeds = pos.shares * exit_px
            cash += proceeds
            pnl = (exit_px - pos.entry_px) * pos.shares
            r_mult = pnl / pos.risk_dollars if pos.risk_dollars > 0 else 0.0
            closed_trades.append(
                {
                    "ticker": ticker,
                    "entry_date": pos.entry_date,
                    "exit_date": dt_str,
                    "entry_px": round(pos.entry_px, 2),
                    "exit_px": round(exit_px, 2),
                    "shares": pos.shares,
                    "pnl": round(pnl, 2),
                    "r_mult": round(r_mult, 2),
                    "reason": reason,
                    "days_held": pos.days_held,
                }
            )

        # 3. Mark-to-market equity at day close
        mtm = 0.0
        for ticker, pos in positions.items():
            df = precomp.get(ticker)
            if df is not None and dt in df.index:
                mtm += pos.shares * float(df.loc[dt, "Close"])
            else:
                mtm += pos.shares * pos.entry_px
        eq = cash + mtm
        if eq > peak_eq:
            peak_eq = eq
        dd_pct = ((peak_eq - eq) / peak_eq * 100.0) if peak_eq > 0 else 0.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
        equity_curve.append({"date": dt_str, "equity": round(eq, 2), "open_pos": len(positions)})

        # 4. Evaluate today's close signals for tomorrow's entry
        day_sigs = signals_by_date.get(dt) or []
        next_pending: list[tuple[str, dict[str, Any]]] = []
        for ticker, sig in day_sigs:
            blocked = False
            if cfg.filter_daily_bear and sig["is_daily_bear"]:
                blocked = True
            if cfg.filter_struct_broken and sig["is_struct_broken"]:
                blocked = True
            if cfg.filter_hist_low and sig["is_hist_low"]:
                blocked = True
            if cfg.filter_rr_low and sig["is_rr_low"]:
                blocked = True
            if cfg.block_atr_wash and sig["is_atr_wash"]:
                blocked = True
            if cfg.filter_rs_pos and sig.get("rs5d", 0.0) <= 0.0:
                blocked = True
            if cfg.filter_qqq_ma20 and not sig.get("qqq_above_ma20", True):
                blocked = True
            if cfg.filter_atr_max_pct is not None and sig.get("atr_pct", 0.0) > cfg.filter_atr_max_pct:
                blocked = True
            if blocked:
                blocked_count += 1
            else:
                next_pending.append((ticker, sig))
        pending = next_pending
        prev_lev = lev_by_date.get(dt, prev_lev)

    # Summary statistics
    final_eq = equity_curve[-1]["equity"] if equity_curve else equity_init
    tot_ret_pct = (final_eq / equity_init - 1.0) * 100.0
    n_trades = len(closed_trades)
    wins = [t for t in closed_trades if t["pnl"] > 0]
    losses = [t for t in closed_trades if t["pnl"] <= 0]
    win_rate = (len(wins) / n_trades * 100.0) if n_trades else 0.0
    gross_win = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (9.99 if gross_win > 0 else 0.0)
    avg_r = float(np.mean([t["r_mult"] for t in closed_trades])) if n_trades else 0.0
    stop_rate = (sum(1 for t in closed_trades if t["reason"] == "STOP") / n_trades * 100.0) if n_trades else 0.0
    tgt_rate = (sum(1 for t in closed_trades if t["reason"] in ("TARGET", "TRAIL_5MA")) / n_trades * 100.0) if n_trades else 0.0

    # Daily Sharpe ratio
    eq_series = pd.Series([p["equity"] for p in equity_curve])
    daily_rets = eq_series.pct_change().dropna()
    sharpe = float((daily_rets.mean() / daily_rets.std()) * math.sqrt(252)) if (len(daily_rets) > 10 and daily_rets.std() > 0) else 0.0

    # Downsample equity curve to ~50 points for compact JSON
    step = max(1, len(equity_curve) // 55)
    eq_compact = equity_curve[::step]
    if equity_curve and eq_compact[-1]["date"] != equity_curve[-1]["date"]:
        eq_compact.append(equity_curve[-1])

    return {
        "name": cfg.name,
        "label": cfg.label,
        "final_equity": round(final_eq, 2),
        "total_return_pct": round(tot_ret_pct, 2),
        "net_pnl": round(final_eq - equity_init, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "sharpe": round(sharpe, 2),
        "trades": n_trades,
        "blocked_signals": blocked_count,
        "win_rate_pct": round(win_rate, 1),
        "profit_factor": round(profit_factor, 2),
        "avg_r": round(avg_r, 3),
        "stop_rate_pct": round(stop_rate, 1),
        "target_rate_pct": round(tgt_rate, 1),
        "equity_curve": eq_compact,
    }


def main() -> None:
    tickers = load_watchlist()
    ohlcv = fetch_2y_ohlcv(tickers)

    precomp: dict[str, pd.DataFrame] = {}
    for t in tickers:
        if t in ohlcv:
            precomp[t] = precompute_indicators(ohlcv[t])

    qqq_df = ohlcv.get("QQQ")
    if qqq_df is None or len(qqq_df) < 100:
        raise RuntimeError("QQQ 2y history unavailable for backtest calendar.")

    qqq_ret5 = qqq_df["Close"] / qqq_df["Close"].shift(5) - 1.0
    qqq_ma20 = qqq_df["Close"].rolling(20).mean()

    all_dates = list(qqq_df.index)
    # Test over the most recent ~252 trading days (1 full year)
    test_dates = all_dates[-252:]
    date_set = set(test_dates)

    # Precompute daily market breadth thermometer & dynamic leverage
    tnx_close = ohlcv["^TNX"]["Close"] if "^TNX" in ohlcv else pd.Series(dtype=float)
    vix_close = ohlcv["^VIX"]["Close"] if "^VIX" in ohlcv else pd.Series(dtype=float)

    bull_pct_hist: list[float] = []
    lev_by_date: dict[pd.Timestamp, float] = {}
    for dt in all_dates[-260:]:
        bull, tot = 0, 0
        for df in precomp.values():
            if dt in df.index:
                r = df.loc[dt]
                if pd.notna(r["ma60"]):
                    tot += 1
                    if float(r["Close"]) >= float(r["ma60"]):
                        bull += 1
        bp = (bull / tot * 100.0) if tot else 50.0
        bull_pct_hist.append(bp)
        slope_3d = (bp - bull_pct_hist[-4]) if len(bull_pct_hist) >= 4 else None
        tnx_v = float(tnx_close.loc[dt]) if dt in tnx_close.index else None
        if tnx_v is not None and tnx_v > 20:
            tnx_v /= 10.0
        vix_v = float(vix_close.loc[dt]) if dt in vix_close.index else None
        if dt in date_set:
            lev_by_date[dt] = dynamic_leverage_for_day(bp, slope_3d, tnx_v, vix_v)

    # Precompute all v1 candidate signals per day across the 1-year window
    signals_by_date: dict[pd.Timestamp, list[tuple[str, dict[str, Any]]]] = {dt: [] for dt in test_dates}
    for t, df in precomp.items():
        r5 = df["Close"] / df["Close"].shift(5) - 1.0
        idx_map = {dt: i for i, dt in enumerate(df.index)}
        for dt in test_dates:
            idx = idx_map.get(dt)
            if idx is None:
                continue
            sig = compute_signal_on_bar(df, idx)
            if sig is not None:
                sig["rs5d"] = (
                    float((r5.loc[dt] - qqq_ret5.loc[dt]) * 100.0)
                    if (pd.notna(r5.loc[dt]) and pd.notna(qqq_ret5.loc[dt]))
                    else 0.0
                )
                sig["qqq_above_ma20"] = (
                    bool(float(qqq_df.loc[dt, "Close"]) >= float(qqq_ma20.loc[dt]))
                    if pd.notna(qqq_ma20.loc[dt])
                    else True
                )
                signals_by_date[dt].append((t, sig))

    total_v1_signals = sum(len(v) for v in signals_by_date.values())
    print(f"[bt] Window: {test_dates[0].strftime('%Y-%m-%d')} -> {test_dates[-1].strftime('%Y-%m-%d')} ({len(test_dates)} trading days, {total_v1_signals} raw v1 signals)")

    variants = [
        VariantConfig("v1_baseline", "v1 舊版基準（無過濾・1.0x）"),
        VariantConfig(
            "v2_current",
            "v2 現行版（全陷阱過濾＋動態槓桿）",
            filter_daily_bear=True,
            filter_struct_broken=True,
            filter_hist_low=True,
            filter_rr_low=True,
            use_dyn_leverage=True,
        ),
        VariantConfig(
            "v2_1_tuned",
            "v2.1 防洗移停版（1.2×ATR防洗＋5MA移停＋去歷史硬擋）",
            filter_daily_bear=True,
            filter_struct_broken=True,
            filter_hist_low=False,
            filter_rr_low=True,
            use_dyn_leverage=True,
            widen_atr_stop_mult=1.2,
            trail_ma5=True,
        ),
        VariantConfig(
            "v2_2_strong",
            "★ v2.2 強勢趨勢版（RS>0＋QQQ>20MA＋ATR≤8%＋1.2×ATR＋5MA移停）",
            filter_daily_bear=True,
            filter_struct_broken=True,
            filter_hist_low=False,
            filter_rr_low=True,
            use_dyn_leverage=True,
            widen_atr_stop_mult=1.2,
            filter_rs_pos=True,
            filter_qqq_ma20=True,
            filter_atr_max_pct=8.0,
            trail_ma5=True,
        ),
        VariantConfig(
            "v2_no_dyn_lev",
            "消融：v2 關閉動態槓桿 (1.0x)",
            filter_daily_bear=True,
            filter_struct_broken=True,
            filter_hist_low=True,
            filter_rr_low=True,
            use_dyn_leverage=False,
        ),
        VariantConfig(
            "v2_no_daily_bear",
            "消融：v2 移除「日線空頭」過濾",
            filter_daily_bear=False,
            filter_struct_broken=True,
            filter_hist_low=True,
            filter_rr_low=True,
            use_dyn_leverage=True,
        ),
        VariantConfig(
            "v2_no_hist_filter",
            "消融：v2 移除「歷史勝率<45%」硬擋",
            filter_daily_bear=True,
            filter_struct_broken=True,
            filter_hist_low=False,
            filter_rr_low=True,
            use_dyn_leverage=True,
        ),
        VariantConfig(
            "v2_no_rr_filter",
            "消融：v2 移除「R:R<1」過濾",
            filter_daily_bear=True,
            filter_struct_broken=True,
            filter_hist_low=True,
            filter_rr_low=False,
            use_dyn_leverage=True,
        ),
        VariantConfig(
            "v2_widen_atr_1_2x",
            "實驗：v2 ＋ 易洗單改 1.2×ATR 停損（去歷史硬擋）",
            filter_daily_bear=True,
            filter_struct_broken=True,
            filter_hist_low=False,
            filter_rr_low=True,
            use_dyn_leverage=True,
            widen_atr_stop_mult=1.2,
        ),
    ]

    results = [
        run_variant_simulation(v, test_dates, precomp, signals_by_date, lev_by_date)
        for v in variants
    ]

    # QQQ buy-and-hold benchmark over exact same window
    qqq_start = float(qqq_df.loc[test_dates[0], "Open"])
    qqq_end = float(qqq_df.loc[test_dates[-1], "Close"])
    qqq_ret = round((qqq_end / qqq_start - 1.0) * 100.0, 2)

    print("\n=== 1-YEAR BACKTEST SCOREBOARD ($12,000 / $200 risk / 45% cap) ===")
    print(f"{'Variant':22s} {'Ret%':>7s} {'Net$':>8s} {'MDD%':>6s} {'Sharpe':>6s} {'Trd':>4s} {'Win%':>6s} {'PF':>5s} {'AvgR':>6s} {'Stop%':>6s}")
    for r in results:
        print(
            f"{r['name']:22s} {r['total_return_pct']:+7.2f} {r['net_pnl']:+8.1f} "
            f"{r['max_drawdown_pct']:6.2f} {r['sharpe']:6.2f} {r['trades']:4d} "
            f"{r['win_rate_pct']:6.1f} {r['profit_factor']:5.2f} {r['avg_r']:+6.3f} {r['stop_rate_pct']:6.1f}"
        )
    print(f"Benchmark QQQ Buy&Hold: {qqq_ret:+.2f}%")

    # Generate automated diagnostic insights comparing v1 vs v2 vs ablations
    by_name = {r["name"]: r for r in results}
    v1 = by_name["v1_baseline"]
    v2 = by_name["v2_current"]
    best = max(results, key=lambda x: (x["sharpe"], x["profit_factor"], x["total_return_pct"]))
    insights: list[str] = []
    if v2["sharpe"] > v1["sharpe"] or v2["max_drawdown_pct"] < v1["max_drawdown_pct"]:
        insights.append(
            f"v2 現行版較 v1：報酬 {v2['total_return_pct']:+.1f}% vs {v1['total_return_pct']:+.1f}%，"
            f"MDD {v2['max_drawdown_pct']:.1f}% vs {v1['max_drawdown_pct']:.1f}%，"
            f"PF {v2['profit_factor']:.2f} vs {v1['profit_factor']:.2f}，Sharpe {v2['sharpe']:.2f} vs {v1['sharpe']:.2f}"
        )
    else:
        insights.append(
            f"v2 現行版 (Sharpe {v2['sharpe']:.2f}, Ret {v2['total_return_pct']:+.1f}%) 與 v1 (Sharpe {v1['sharpe']:.2f}, Ret {v1['total_return_pct']:+.1f}%) 需依消融結果調整門檻"
        )
    insights.append(f"本次綜合風險調整最佳組合：{best['label']}（Sharpe {best['sharpe']:.2f} / PF {best['profit_factor']:.2f} / MDD {best['max_drawdown_pct']:.1f}%）")

    payload = {
        "schema_version": "backtest-v2-1",
        "generated_tw": datetime.now(timezone.utc).astimezone(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "params": {
            "equity": DEFAULT_EQUITY,
            "risk_per_trade": DEFAULT_RISK,
            "max_pos_pct": DEFAULT_MAX_POS_PCT,
            "slippage_pct": SLIPPAGE_PCT * 100.0,
            "max_hold_days": MAX_HOLD_DAYS,
        },
        "window": {
            "start": test_dates[0].strftime("%Y-%m-%d"),
            "end": test_dates[-1].strftime("%Y-%m-%d"),
            "trading_days": len(test_dates),
            "symbols_tested": len(precomp),
            "raw_v1_signals": total_v1_signals,
            "qqq_buy_hold_pct": qqq_ret,
        },
        "insights": insights,
        "variants": results,
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"[bt] Wrote {OUT_JSON.name} ({OUT_JSON.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
