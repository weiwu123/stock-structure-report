#!/usr/bin/env python3
"""
升級版雷達 v2 擴充資料建構腳本（完全獨立，不修改任何舊版檔案）
產出：v2_extras.json

包含：
1. 總經監控：US10Y (^TNX，≥5% 亮紅警)、Brent 原油 (BZ=F)、VIX (^VIX)，
   搭配 2026–2027 美股總經大事倒數（PCE / CPI / FOMC / 四巫日 / 休市）。
2. 60m 溫度計連日軌跡：從 git log 回溯 daoshen_data.json 近 15 個交易日多方% 軌跡，
   計算 3 日斜率與動態建議最高槓桿。
3. 板塊聚類熱度 ＋ 5 日 RS vs QQQ ＋ 日 ATR% ＋ 20 日均量（供盤中推算即時 RVOL）。
4. 解析 daoshen_data.json 內的 hist_stat（1d / 3d / 5d 歷史勝率與報酬）。
5. 使用 yfinance 抓取財報日倒數（內建 7 日快取於既有的 v2_extras.json 防限流）。
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

try:
    import yfinance as yf
except Exception:  # pragma: no cover
    yf = None  # type: ignore

ROOT = Path(__file__).resolve().parent
DAOSHEN_JSON = ROOT / "daoshen_data.json"
STRUCTURE_JSON = ROOT / "structure_data.json"
OUT_JSON = ROOT / "v2_extras.json"

TZ_NY = ZoneInfo("America/New_York")
TZ_TW = ZoneInfo("Asia/Taipei")

# ---------------------------------------------------------------------------
# Sector / Theme Classification (covers all 54 watchlist tickers + extensible)
# ---------------------------------------------------------------------------
SECTORS_DEF: list[tuple[str, str, list[str]]] = [
    (
        "semi",
        "半導體",
        [
            "NVDA", "AMD", "AVGO", "TSM", "ARM", "INTC", "MU",
            "MRVL", "QCOM", "MXL", "NVTS", "SIMO", "SMH", "SOXL",
        ],
    ),
    (
        "ai_cloud",
        "AI算力/雲端",
        ["MSFT", "AMZN", "GOOG", "GOOGL", "ORCL", "ANT", "CRWV", "NBIS", "DELL", "HPE", "IBM"],
    ),
    (
        "net_opt",
        "網通/光通訊",
        ["ANET", "AAOI", "CRDO", "CSCO", "NOK"],
    ),
    (
        "cyber_sw",
        "資安/軟體",
        ["PLTR", "CRWD", "NET", "ZS", "SNOW", "NOW", "FIG"],
    ),
    (
        "quantum",
        "量子計算",
        ["IONQ", "QBTS", "RGTI"],
    ),
    (
        "nuclear",
        "核能/電力",
        ["OKLO", "SMR", "VST", "UUUU"],
    ),
    (
        "aero_drone",
        "無人機/太空",
        ["ONDS", "RCAT", "SPCX"],
    ),
    (
        "mega_ev",
        "科技/EV",
        ["AAPL", "TSLA"],
    ),
    (
        "fintech",
        "金融科技",
        ["SOFI", "NU"],
    ),
    (
        "index_etf",
        "大盤ETF",
        ["QQQM", "VOO"],
    ),
]

TICKER_SECTOR: dict[str, tuple[str, str]] = {}
for _sid, _sname, _tlist in SECTORS_DEF:
    for _t in _tlist:
        TICKER_SECTOR[_t] = (_sid, _sname)

NO_EARNINGS_SYMBOLS = {"QQQM", "VOO", "SMH", "SOXL", "VIX", "QQQ", "SPY"}
BULL_BOSS_CODES = {"bull", "bull_test", "neutral_up"}

# ---------------------------------------------------------------------------
# 2026–2027 US Macro Events Calendar (FOMC / CPI / PCE / 四巫日 / 美股休市)
# ---------------------------------------------------------------------------
MACRO_CALENDAR_2026_2027: list[tuple[str, str, str, str]] = [
    # (YYYY-MM-DD, type, label, importance)
    # --- 2026 FOMC ---
    ("2026-01-28", "FOMC", "FOMC 利率決議", "high"),
    ("2026-03-18", "FOMC", "FOMC 利率決議 (點陣圖)", "high"),
    ("2026-04-29", "FOMC", "FOMC 利率決議", "high"),
    ("2026-06-17", "FOMC", "FOMC 利率決議 (點陣圖)", "high"),
    ("2026-07-29", "FOMC", "FOMC 利率決議", "high"),
    ("2026-09-16", "FOMC", "FOMC 利率決議 (點陣圖)", "high"),
    ("2026-10-28", "FOMC", "FOMC 利率決議", "high"),
    ("2026-12-09", "FOMC", "FOMC 利率決議 (點陣圖)", "high"),
    # --- 2027 FOMC ---
    ("2027-01-27", "FOMC", "FOMC 利率決議", "high"),
    ("2027-03-17", "FOMC", "FOMC 利率決議 (點陣圖)", "high"),
    ("2027-04-28", "FOMC", "FOMC 利率決議", "high"),
    ("2027-06-16", "FOMC", "FOMC 利率決議 (點陣圖)", "high"),
    ("2027-07-28", "FOMC", "FOMC 利率決議", "high"),
    ("2027-09-15", "FOMC", "FOMC 利率決議 (點陣圖)", "high"),
    ("2027-10-27", "FOMC", "FOMC 利率決議", "high"),
    ("2027-12-15", "FOMC", "FOMC 利率決議 (點陣圖)", "high"),
    # --- 2026 CPI ---
    ("2026-01-13", "CPI", "美國 CPI 公布", "high"),
    ("2026-02-11", "CPI", "美國 CPI 公布", "high"),
    ("2026-03-11", "CPI", "美國 CPI 公布", "high"),
    ("2026-04-10", "CPI", "美國 CPI 公布", "high"),
    ("2026-05-12", "CPI", "美國 CPI 公布", "high"),
    ("2026-06-10", "CPI", "美國 CPI 公布", "high"),
    ("2026-07-14", "CPI", "美國 CPI 公布", "high"),
    ("2026-08-12", "CPI", "美國 CPI 公布", "high"),
    ("2026-09-11", "CPI", "美國 CPI 公布", "high"),
    ("2026-10-14", "CPI", "美國 CPI 公布", "high"),
    ("2026-11-10", "CPI", "美國 CPI 公布", "high"),
    ("2026-12-10", "CPI", "美國 CPI 公布", "high"),
    # --- 2027 CPI ---
    ("2027-01-13", "CPI", "美國 CPI 公布", "high"),
    ("2027-02-10", "CPI", "美國 CPI 公布", "high"),
    ("2027-03-10", "CPI", "美國 CPI 公布", "high"),
    ("2027-04-13", "CPI", "美國 CPI 公布", "high"),
    ("2027-05-12", "CPI", "美國 CPI 公布", "high"),
    ("2027-06-10", "CPI", "美國 CPI 公布", "high"),
    ("2027-07-13", "CPI", "美國 CPI 公布", "high"),
    ("2027-08-11", "CPI", "美國 CPI 公布", "high"),
    ("2027-09-14", "CPI", "美國 CPI 公布", "high"),
    ("2027-10-13", "CPI", "美國 CPI 公布", "high"),
    ("2027-11-10", "CPI", "美國 CPI 公布", "high"),
    ("2027-12-10", "CPI", "美國 CPI 公布", "high"),
    # --- 2026 PCE ---
    ("2026-01-30", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-02-27", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-03-27", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-04-30", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-05-29", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-06-26", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-07-31", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-08-28", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-09-25", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-10-30", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-11-25", "PCE", "美國 PCE 物價指數", "high"),
    ("2026-12-23", "PCE", "美國 PCE 物價指數", "high"),
    # --- 2027 PCE ---
    ("2027-01-29", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-02-26", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-03-25", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-04-30", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-05-28", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-06-25", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-07-30", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-08-27", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-09-24", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-10-29", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-11-24", "PCE", "美國 PCE 物價指數", "high"),
    ("2027-12-23", "PCE", "美國 PCE 物價指數", "high"),
    # --- 2026–2027 Quadruple Witching (四巫日) ---
    ("2026-03-20", "QUAD", "四巫日結算", "med"),
    ("2026-06-18", "QUAD", "四巫日結算 (六月節提前)", "med"),
    ("2026-09-18", "QUAD", "四巫日結算", "med"),
    ("2026-12-18", "QUAD", "四巫日結算", "med"),
    ("2027-03-19", "QUAD", "四巫日結算", "med"),
    ("2027-06-17", "QUAD", "四巫日結算 (六月節提前)", "med"),
    ("2027-09-17", "QUAD", "四巫日結算", "med"),
    ("2027-12-17", "QUAD", "四巫日結算", "med"),
    # --- 2026 NYSE Holidays (休市) ---
    ("2026-01-01", "HOLIDAY", "元旦休市", "med"),
    ("2026-01-19", "HOLIDAY", "馬丁路德金日休市", "med"),
    ("2026-02-16", "HOLIDAY", "總統日休市", "med"),
    ("2026-04-03", "HOLIDAY", "耶穌受難日休市", "med"),
    ("2026-05-25", "HOLIDAY", "陣亡將士日休市", "med"),
    ("2026-06-19", "HOLIDAY", "六月節休市", "med"),
    ("2026-07-03", "HOLIDAY", "獨立日補休", "med"),
    ("2026-09-07", "HOLIDAY", "勞動節休市", "med"),
    ("2026-11-26", "HOLIDAY", "感恩節休市", "med"),
    ("2026-12-25", "HOLIDAY", "聖誕節休市", "med"),
    # --- 2027 NYSE Holidays (休市) ---
    ("2027-01-01", "HOLIDAY", "元旦休市", "med"),
    ("2027-01-18", "HOLIDAY", "馬丁路德金日休市", "med"),
    ("2027-02-15", "HOLIDAY", "總統日休市", "med"),
    ("2027-03-26", "HOLIDAY", "耶穌受難日休市", "med"),
    ("2027-05-31", "HOLIDAY", "陣亡將士日休市", "med"),
    ("2027-06-18", "HOLIDAY", "六月節補休", "med"),
    ("2027-07-05", "HOLIDAY", "獨立日補休", "med"),
    ("2027-09-06", "HOLIDAY", "勞動節休市", "med"),
    ("2027-11-25", "HOLIDAY", "感恩節休市", "med"),
    ("2027-12-24", "HOLIDAY", "聖誕節補休", "med"),
]


def safe_round(val: Any, ndigits: int = 2) -> float | None:
    try:
        f = float(val)
        if not math.isfinite(f):
            return None
        return round(f, ndigits)
    except Exception:
        return None


def safe_int(val: Any) -> int | None:
    try:
        f = float(val)
        if not math.isfinite(f):
            return None
        return int(round(f))
    except Exception:
        return None


def load_json_if_exists(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# 1. Parse hist_stat from daoshen_data.json
# ---------------------------------------------------------------------------
HIST_HEAD_RE = re.compile(r"歷史同態「([^」]+)」\(n=(\d+)\)")
HIST_HORIZON_RE = re.compile(r"(1d|3d|5d):(\d+)%/([+-]?\d+(?:\.\d+)?)%")


def parse_hist_stat(raw: str | None) -> dict[str, Any] | None:
    if not raw or not isinstance(raw, str):
        return None
    m_head = HIST_HEAD_RE.search(raw)
    horizons = {h: (int(w), float(r)) for h, w, r in HIST_HORIZON_RE.findall(raw)}
    if not m_head and not horizons:
        return None
    out: dict[str, Any] = {
        "raw": raw,
        "state": m_head.group(1) if m_head else "",
        "n": int(m_head.group(2)) if m_head else None,
        "d1_win": horizons["1d"][0] if "1d" in horizons else None,
        "d1_ret": horizons["1d"][1] if "1d" in horizons else None,
        "d3_win": horizons["3d"][0] if "3d" in horizons else None,
        "d3_ret": horizons["3d"][1] if "3d" in horizons else None,
        "d5_win": horizons["5d"][0] if "5d" in horizons else None,
        "d5_ret": horizons["5d"][1] if "5d" in horizons else None,
    }
    return out


# ---------------------------------------------------------------------------
# 2. 60m Thermometer Multi-Day Trajectory from git log
# ---------------------------------------------------------------------------
def _extract_thermo_point(obj: dict[str, Any]) -> dict[str, Any] | None:
    tdate = obj.get("trade_date")
    syms = obj.get("symbols") or {}
    if not tdate or not syms:
        return None
    eq = [v for k, v in syms.items() if k != "VIX" and isinstance(v, dict) and v.get("m60")]
    if not eq:
        return None
    bull = sum(
        1 for v in eq
        if ((v.get("m60") or {}).get("boss") or {}).get("code") in BULL_BOSS_CODES
    )
    total = len(eq)
    bear = total - bull
    bull_pct = round(bull / total * 100.0, 1)
    buckets = {}
    for b in ("bull_entry", "bull_extended", "turnaround_watch", "bear_pressure", "bear_oversold", "chop_wait"):
        buckets[b] = sum(1 for v in eq if v.get("bucket") == b)
    return {
        "date": str(tdate),
        "bull": bull,
        "bear": bear,
        "total": total,
        "bull_pct": bull_pct,
        **buckets,
    }


def build_thermometer_history(current_daoshen: dict[str, Any], max_days: int = 15) -> list[dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}

    # Walk git log newest -> oldest, keeping the latest snapshot per trade_date
    try:
        out = subprocess.check_output(
            ["git", "log", "-n", "60", "--format=%H", "--", "daoshen_data.json"],
            cwd=str(ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        )
        commits = [c.strip() for c in out.splitlines() if c.strip()]
    except Exception:
        commits = []

    for h in commits:
        if len(by_date) >= max_days + 2:
            break
        try:
            raw = subprocess.check_output(
                ["git", "show", f"{h}:daoshen_data.json"],
                cwd=str(ROOT),
                text=True,
                stderr=subprocess.DEVNULL,
            )
            obj = json.loads(raw)
            pt = _extract_thermo_point(obj)
            if pt and pt["date"] not in by_date:
                by_date[pt["date"]] = pt
        except Exception:
            continue

    # Always let current working-tree daoshen_data.json override/append latest trade_date
    cur_pt = _extract_thermo_point(current_daoshen)
    if cur_pt:
        by_date[cur_pt["date"]] = cur_pt

    hist = sorted(by_date.values(), key=lambda x: x["date"])
    return hist[-max_days:]


def compute_thermometer_summary(
    history: list[dict[str, Any]],
    us10y_val: float | None,
    vix_val: float | None,
) -> dict[str, Any]:
    if not history:
        return {
            "history": [],
            "latest_bull_pct": None,
            "slope_3d": None,
            "slope_span_days": 0,
            "slope_per_day": None,
            "trend_label": "資料不足",
            "trend_code": "flat",
            "recommended_max_leverage": 0.5,
            "leverage_label": "最高 0.5x（保守觀察）",
            "leverage_reason": "尚無足夠溫度計歷史資料",
        }

    latest = history[-1]
    bp = float(latest["bull_pct"])

    # 3-day slope: compare latest vs 3 trading days ago (index -4 if len>=4, else earliest available)
    n = len(history)
    if n >= 4:
        base_idx = n - 4
        span = 3
    elif n >= 2:
        base_idx = 0
        span = n - 1
    else:
        base_idx = 0
        span = 0

    slope_3d: float | None = None
    slope_per_day: float | None = None
    if span > 0:
        slope_3d = round(bp - float(history[base_idx]["bull_pct"]), 1)
        slope_per_day = round(slope_3d / span, 2)

    if slope_3d is None:
        trend_code, trend_label = "flat", "單日樣本"
    elif slope_3d >= 10.0:
        trend_code, trend_label = "rising_fast", "快速回溫"
    elif slope_3d >= 3.0:
        trend_code, trend_label = "rising", "溫和回升"
    elif slope_3d <= -10.0:
        trend_code, trend_label = "falling_fast", "快速退潮"
    elif slope_3d <= -3.0:
        trend_code, trend_label = "cooling", "轉弱降溫"
    else:
        trend_code, trend_label = "flat", "橫盤整理"

    # Base recommended max leverage from 60m bull% + 3d slope
    reasons: list[str] = []
    if bp >= 70:
        lev = 1.5 if (slope_3d is None or slope_3d >= -3) else 1.1
        reasons.append(f"60m多方{bp:.1f}%強勢主升")
    elif bp >= 55:
        lev = 1.2 if (slope_3d is None or slope_3d >= 0) else 0.9
        reasons.append(f"60m多方{bp:.1f}%偏多主導")
    elif bp >= 40:
        lev = 1.0 if (slope_3d is not None and slope_3d >= 3) else 0.75
        reasons.append(f"60m多方{bp:.1f}%多空拉鋸")
    elif bp >= 25:
        lev = 0.7 if (slope_3d is not None and slope_3d >= 6) else 0.5
        reasons.append(f"60m多方{bp:.1f}%空方仍佔優")
    else:
        lev = 0.4 if (slope_3d is not None and slope_3d >= 8) else 0.3
        reasons.append(f"60m多方僅{bp:.1f}%防守為主")

    if slope_3d is not None:
        if slope_3d >= 6:
            reasons.append(f"{span}日斜率{slope_3d:+.1f}pp({trend_label})可小幅試單")
        elif slope_3d <= -6:
            lev = max(0.25, lev - 0.2)
            reasons.append(f"{span}日斜率{slope_3d:+.1f}pp({trend_label})減碼降槓桿")
        else:
            reasons.append(f"{span}日斜率{slope_3d:+.1f}pp({trend_label})")

    # Macro haircuts
    if us10y_val is not None:
        if us10y_val >= 5.0:
            lev = max(0.2, lev - 0.25)
            reasons.append(f"US10Y {us10y_val:.2f}%≥5%紅警降槓桿")
        elif us10y_val >= 4.75:
            lev = max(0.25, lev - 0.1)
            reasons.append(f"US10Y {us10y_val:.2f}%逼近5%警戒")

    if vix_val is not None:
        if vix_val >= 25.0:
            lev = max(0.2, lev - 0.25)
            reasons.append(f"VIX {vix_val:.1f}≥25高波降槓桿")
        elif vix_val >= 20.0:
            lev = max(0.25, lev - 0.1)
            reasons.append(f"VIX {vix_val:.1f}偏高")

    lev = round(max(0.2, min(1.5, lev)), 2)
    if lev >= 1.2:
        tier_txt = "順勢積極"
    elif lev >= 0.9:
        tier_txt = "標準控倉"
    elif lev >= 0.6:
        tier_txt = "謹慎試倉"
    else:
        tier_txt = "低檔防守"

    return {
        "history": history,
        "latest_bull_pct": bp,
        "slope_3d": slope_3d,
        "slope_span_days": span,
        "slope_per_day": slope_per_day,
        "trend_label": trend_label,
        "trend_code": trend_code,
        "recommended_max_leverage": lev,
        "leverage_label": f"建議最高 {lev:.2g}x（{tier_txt}）",
        "leverage_reason": "；".join(reasons),
    }


# ---------------------------------------------------------------------------
# 3. Batch OHLCV Download (Macro + Equity Metrics: RS5d vs QQQ, ATR%, AvgVol20)
# ---------------------------------------------------------------------------
def _extract_df_from_batch(raw_df: pd.DataFrame, sym: str, multi: bool) -> pd.DataFrame | None:
    if raw_df is None or raw_df.empty:
        return None
    try:
        if multi:
            if sym not in raw_df.columns.get_level_values(0):
                return None
            sub = raw_df[sym].copy()
        else:
            sub = raw_df.copy()
        sub = sub.dropna(subset=["Close"])
        return sub if len(sub) >= 2 else None
    except Exception:
        return None


def _load_local_1d_fallback(ticker: str) -> pd.DataFrame | None:
    p = ROOT / "daoshen" / "data" / f"{ticker}_1d.json"
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        res = raw["chart"]["result"][0]
        ts = res["timestamp"]
        q = res["indicators"]["quote"][0]
        df = pd.DataFrame(
            {
                "Open": q["open"],
                "High": q["high"],
                "Low": q["low"],
                "Close": q["close"],
                "Volume": q["volume"],
            },
            index=pd.to_datetime(ts, unit="s", utc=True),
        ).dropna(subset=["Close"])
        return df if len(df) >= 2 else None
    except Exception:
        return None


def fetch_daily_ohlcv_map(symbols: list[str]) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    if yf is None:
        return out

    unique_syms = sorted(set(symbols))
    chunk_size = 25
    for i in range(0, len(unique_syms), chunk_size):
        chunk = unique_syms[i : i + chunk_size]
        for attempt in range(2):
            try:
                df = yf.download(
                    tickers=chunk,
                    period="3mo",
                    interval="1d",
                    group_by="ticker",
                    auto_adjust=True,
                    threads=2,
                    progress=False,
                )
                multi = isinstance(df.columns, pd.MultiIndex)
                for sym in chunk:
                    sub = _extract_df_from_batch(df, sym, multi)
                    if sub is not None:
                        sub.index = pd.to_datetime(sub.index).tz_localize(None)
                        out[sym] = sub
                break
            except Exception as exc:
                print(f"[warn] yf.download chunk {i} attempt {attempt+1} failed: {exc}", file=sys.stderr)
                time.sleep(1.2)

    # Second pass: retry any missing symbols gently
    missing = [s for s in unique_syms if s not in out]
    if missing:
        try:
            df = yf.download(
                tickers=missing,
                period="3mo",
                interval="1d",
                group_by="ticker",
                auto_adjust=True,
                threads=2,
                progress=False,
            )
            multi = isinstance(df.columns, pd.MultiIndex)
            for sym in missing:
                sub = _extract_df_from_batch(df, sym, multi)
                if sub is not None:
                    sub.index = pd.to_datetime(sub.index).tz_localize(None)
                    out[sym] = sub
        except Exception:
            pass

    # Final individual fallback for all still-missing symbols (with gentle backoff so burst limits reset)
    still_missing = [s for s in unique_syms if s not in out]
    if still_missing:
        time.sleep(1.2)
    for sym in still_missing:
        for attempt in range(3):
            try:
                h = yf.Ticker(sym).history(period="3mo", interval="1d", auto_adjust=True)
                if h is not None and not h.empty:
                    sub = h.dropna(subset=["Close"])
                    if len(sub) >= 2:
                        sub.index = pd.to_datetime(sub.index).tz_localize(None)
                        out[sym] = sub
                        break
            except Exception:
                pass
            time.sleep(0.8 * (attempt + 1))

    try:
        import pickle
        Path("/tmp/ssr_daily_3mo_ohlcv.pkl").write_bytes(pickle.dumps(out))
    except Exception:
        pass

    return out


def compute_atr14(df: pd.DataFrame) -> float | None:
    if df is None or len(df) < 3:
        return None
    try:
        high = pd.to_numeric(df["High"], errors="coerce")
        low = pd.to_numeric(df["Low"], errors="coerce")
        close = pd.to_numeric(df["Close"], errors="coerce")
        prev_close = close.shift(1)
        tr = pd.concat(
            [
                (high - low).abs(),
                (high - prev_close).abs(),
                (low - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        period = min(14, len(tr))
        atr_val = tr.rolling(period, min_periods=max(2, period // 2)).mean().iloc[-1]
        return safe_round(atr_val, 3)
    except Exception:
        return None


def compute_ret_nd_pct(df: pd.DataFrame, n_days: int = 5) -> float | None:
    if df is None or len(df) < n_days + 1:
        return None
    try:
        c = pd.to_numeric(df["Close"], errors="coerce").dropna()
        if len(c) < n_days + 1:
            return None
        prev = float(c.iloc[-(n_days + 1)])
        last = float(c.iloc[-1])
        if prev <= 0:
            return None
        return round((last / prev - 1.0) * 100.0, 2)
    except Exception:
        return None


def build_macro_block(
    ohlcv: dict[str, pd.DataFrame],
    daoshen_data: dict[str, Any],
    prev_macro: dict[str, Any],
    today_ny: date,
) -> dict[str, Any]:
    def _quote_summary(sym: str, is_yield: bool = False) -> dict[str, Any]:
        df = ohlcv.get(sym)
        if df is None or df.empty:
            return {}
        c = pd.to_numeric(df["Close"], errors="coerce").dropna()
        if c.empty:
            return {}
        val = float(c.iloc[-1])
        if is_yield and val > 20.0:
            val /= 10.0
        dt_str = str(c.index[-1])[:10]
        prev1 = float(c.iloc[-2]) if len(c) >= 2 else None
        prev5 = float(c.iloc[-6]) if len(c) >= 6 else None
        if is_yield and prev1 and prev1 > 20.0:
            prev1 /= 10.0
        if is_yield and prev5 and prev5 > 20.0:
            prev5 /= 10.0
        chg1 = round(val - prev1, 3) if (is_yield and prev1 is not None) else None
        chg5 = round(val - prev5, 3) if (is_yield and prev5 is not None) else None
        chg1_pct = round((val / prev1 - 1.0) * 100.0, 2) if (prev1 and prev1 > 0) else None
        chg5_pct = round((val / prev5 - 1.0) * 100.0, 2) if (prev5 and prev5 > 0) else None
        return {
            "value": round(val, 2),
            "date": dt_str,
            "chg_1d": chg1,
            "chg_5d": chg5,
            "chg_1d_pct": chg1_pct,
            "chg_5d_pct": chg5_pct,
        }

    # US10Y
    q_tnx = _quote_summary("^TNX", is_yield=True) or prev_macro.get("us10y") or {}
    tnx_v = q_tnx.get("value")
    if tnx_v is not None and tnx_v >= 5.0:
        tnx_lvl, tnx_red, tnx_note = "red", True, "🚨 ≥5.0% 紅警！估值承壓降槓桿"
    elif tnx_v is not None and tnx_v >= 4.75:
        tnx_lvl, tnx_red, tnx_note = "warn", False, "逼近 5.0% 警戒線"
    elif tnx_v is not None and tnx_v >= 4.5:
        tnx_lvl, tnx_red, tnx_note = "warn", False, "殖利率偏高留意壓力"
    else:
        tnx_lvl, tnx_red, tnx_note = "ok", False, "殖利率正常區間"
    us10y = {
        "symbol": "^TNX",
        "label": "US10Y",
        "value": tnx_v,
        "unit": "%",
        "chg_1d": q_tnx.get("chg_1d"),
        "chg_5d": q_tnx.get("chg_5d"),
        "date": q_tnx.get("date"),
        "level": tnx_lvl,
        "alert_red": tnx_red,
        "note": tnx_note,
    }

    # Brent Crude
    q_bz = _quote_summary("BZ=F") or prev_macro.get("brent") or {}
    bz_v = q_bz.get("value")
    if bz_v is not None and bz_v >= 95.0:
        bz_lvl, bz_note = "red", "高油價通膨紅警"
    elif bz_v is not None and bz_v >= 85.0:
        bz_lvl, bz_note = "warn", "油價偏高留意通膨"
    else:
        bz_lvl, bz_note = "ok", "油價區間可控"
    brent = {
        "symbol": "BZ=F",
        "label": "Brent原油",
        "value": bz_v,
        "unit": "$",
        "chg_1d_pct": q_bz.get("chg_1d_pct"),
        "chg_5d_pct": q_bz.get("chg_5d_pct"),
        "date": q_bz.get("date"),
        "level": bz_lvl,
        "note": bz_note,
    }

    # VIX (fallback to daoshen_data.json['symbols']['VIX'] if needed)
    q_vix = _quote_summary("^VIX")
    if not q_vix:
        dv = (daoshen_data.get("symbols") or {}).get("VIX") or {}
        if dv.get("price") is not None:
            q_vix = {
                "value": safe_round(dv.get("price"), 2),
                "chg_1d_pct": safe_round(dv.get("chg_pct"), 2),
                "date": dv.get("last_date"),
            }
        else:
            q_vix = prev_macro.get("vix") or {}
    vix_v = q_vix.get("value")
    if vix_v is not None and vix_v >= 25.0:
        vix_lvl, vix_note = "red", "恐慌高波・嚴控倉位"
    elif vix_v is not None and vix_v >= 20.0:
        vix_lvl, vix_note = "warn", "波動放大・謹慎追價"
    elif vix_v is not None and vix_v < 15.0:
        vix_lvl, vix_note = "ok", "低波順風環境"
    else:
        vix_lvl, vix_note = "ok", "波動正常區間"
    vix = {
        "symbol": "^VIX",
        "label": "VIX",
        "value": vix_v,
        "unit": "",
        "chg_1d_pct": q_vix.get("chg_1d_pct"),
        "chg_5d_pct": q_vix.get("chg_5d_pct"),
        "date": q_vix.get("date"),
        "level": vix_lvl,
        "note": vix_note,
    }

    # Upcoming 2026–2027 macro events (include all events >= today_ny, sorted by date)
    events: list[dict[str, Any]] = []
    for ds, etype, elabel, imp in sorted(MACRO_CALENDAR_2026_2027, key=lambda x: x[0]):
        ed = date.fromisoformat(ds)
        delta = (ed - today_ny).days
        if delta >= 0:
            events.append(
                {
                    "date": ds,
                    "type": etype,
                    "label": elabel,
                    "importance": imp,
                    "days_away": delta,
                }
            )

    return {
        "us10y": us10y,
        "brent": brent,
        "vix": vix,
        "events": events,
    }


# ---------------------------------------------------------------------------
# 4. Earnings Dates with 7-Day Cache
# ---------------------------------------------------------------------------
def _parse_earnings_date_from_calendar(cal: Any, today_ny: date) -> tuple[str | None, bool | None]:
    if not isinstance(cal, dict) or not cal:
        return None, None
    ed_list = cal.get("Earnings Date")
    is_est = cal.get("Is Earnings Date Estimate")
    if is_est is not None:
        is_est = bool(is_est)
    candidates: list[date] = []
    if isinstance(ed_list, (list, tuple)):
        for item in ed_list:
            if isinstance(item, datetime):
                candidates.append(item.date())
            elif isinstance(item, date):
                candidates.append(item)
            elif isinstance(item, str):
                try:
                    candidates.append(date.fromisoformat(item[:10]))
                except Exception:
                    pass
    elif isinstance(ed_list, datetime):
        candidates.append(ed_list.date())
    elif isinstance(ed_list, date):
        candidates.append(ed_list)

    if not candidates:
        return None, is_est
    # Prefer earliest upcoming (>= today_ny), else latest available
    upcoming = sorted(d for d in candidates if d >= today_ny)
    chosen = upcoming[0] if upcoming else sorted(candidates)[-1]
    return chosen.isoformat(), is_est


def _fetch_single_earnings(ticker: str, today_ny: date) -> dict[str, Any]:
    if yf is None:
        return {"date": None, "days_away": None, "is_estimate": None, "fetched_at": today_ny.isoformat(), "fetch_ok": False}
    for attempt in range(2):
        try:
            cal = yf.Ticker(ticker).calendar
            ed_str, is_est = _parse_earnings_date_from_calendar(cal, today_ny)
            days_away = (date.fromisoformat(ed_str) - today_ny).days if ed_str else None
            return {
                "date": ed_str,
                "days_away": days_away,
                "is_estimate": is_est,
                "fetched_at": today_ny.isoformat(),
                "fetch_ok": True,
            }
        except Exception:
            if attempt == 0:
                time.sleep(0.5)
    return {"date": None, "days_away": None, "is_estimate": None, "fetched_at": today_ny.isoformat(), "fetch_ok": False}


def fetch_earnings_with_cache(
    tickers: list[str],
    prev_symbols: dict[str, Any],
    today_ny: date,
    cache_days: int = 7,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    to_fetch: list[str] = []

    for t in tickers:
        if t in NO_EARNINGS_SYMBOLS:
            results[t] = {"date": None, "days_away": None, "is_estimate": None, "fetched_at": today_ny.isoformat(), "skip": True}
            continue

        cached = (prev_symbols.get(t) or {}).get("earnings")
        use_cache = False
        if isinstance(cached, dict) and cached.get("fetched_at"):
            try:
                fdate = date.fromisoformat(str(cached["fetched_at"])[:10])
                age = (today_ny - fdate).days
                ed_str = cached.get("date")
                fetch_ok = cached.get("fetch_ok", bool(ed_str))
                ed_passed = False
                if ed_str:
                    ed_passed = date.fromisoformat(str(ed_str)[:10]) < today_ny
                if 0 <= age < cache_days and not ed_passed and fetch_ok:
                    use_cache = True
                    days_away = (date.fromisoformat(str(ed_str)[:10]) - today_ny).days if ed_str else None
                    results[t] = {
                        "date": ed_str,
                        "days_away": days_away,
                        "is_estimate": cached.get("is_estimate"),
                        "fetched_at": cached["fetched_at"],
                        "fetch_ok": True,
                    }
            except Exception:
                use_cache = False

        if not use_cache:
            to_fetch.append(t)

    if to_fetch:
        print(f"[v2] Fetching earnings for {len(to_fetch)} tickers (cached: {len(results)})...")
        with ThreadPoolExecutor(max_workers=3) as ex:
            futs = {ex.submit(_fetch_single_earnings, t, today_ny): t for t in to_fetch}
            for fut in as_completed(futs):
                t = futs[fut]
                try:
                    results[t] = fut.result()
                except Exception:
                    results[t] = {"date": None, "days_away": None, "is_estimate": None, "fetched_at": today_ny.isoformat(), "fetch_ok": False}
    else:
        print(f"[v2] All {len(results)} tickers earnings loaded from 7-day cache.")

    return results


# ---------------------------------------------------------------------------
# 5. Main Pipeline
# ---------------------------------------------------------------------------
def main() -> None:
    now_utc = datetime.now(timezone.utc)
    now_tw = now_utc.astimezone(TZ_TW)
    today_ny = now_utc.astimezone(TZ_NY).date()

    daoshen_data = load_json_if_exists(DAOSHEN_JSON)
    struct_data = load_json_if_exists(STRUCTURE_JSON)
    prev_extras = load_json_if_exists(OUT_JSON)

    d_syms = daoshen_data.get("symbols") or {}
    s_syms = struct_data.get("symbols") or {}
    all_tickers = sorted(set(d_syms.keys()) | set(s_syms.keys()))
    equity_tickers = [t for t in all_tickers if t != "VIX"]

    print(f"[v2] Building v2_extras.json for {len(all_tickers)} tickers (as_of={daoshen_data.get('trade_date')})...")

    # 1. Batch OHLCV for equities + QQQ + macro
    batch_list = equity_tickers + ["QQQ", "^TNX", "BZ=F", "^VIX"]
    ohlcv = fetch_daily_ohlcv_map(batch_list)
    print(f"[v2] Fetched daily OHLCV for {len(ohlcv)}/{len(set(batch_list))} symbols.")

    # 2. Macro monitoring + 2026-2027 events
    macro = build_macro_block(ohlcv, daoshen_data, prev_extras.get("macro") or {}, today_ny)

    # 3. 60m Thermometer 15-day trajectory + 3d slope + dynamic leverage
    thermo_hist = build_thermometer_history(daoshen_data, max_days=15)
    thermometer = compute_thermometer_summary(
        thermo_hist,
        us10y_val=macro["us10y"].get("value"),
        vix_val=macro["vix"].get("value"),
    )

    # 4. Earnings dates with 7-day cache
    earnings_map = fetch_earnings_with_cache(
        all_tickers,
        prev_symbols=prev_extras.get("symbols") or {},
        today_ny=today_ny,
        cache_days=7,
    )

    # 5. Per-symbol extras: sector, 5d RS vs QQQ, daily ATR%, 20d avg volume, parsed hist_stat, earnings
    qqq_ret5d = compute_ret_nd_pct(ohlcv.get("QQQ"), 5)
    prev_sym_map = prev_extras.get("symbols") or {}
    symbols_out: dict[str, Any] = {}

    for t in all_tickers:
        d_item = d_syms.get(t) or {}
        s_item = s_syms.get(t) or {}
        prev_item = prev_sym_map.get(t) or {}

        sec_id, sec_name = TICKER_SECTOR.get(t, ("other", "其他"))
        df = ohlcv.get(t)
        if df is None and t != "VIX":
            df = _load_local_1d_fallback(t)

        # 5d return & RS vs QQQ
        ret5d = compute_ret_nd_pct(df, 5)
        rs5d = round(ret5d - qqq_ret5d, 2) if (ret5d is not None and qqq_ret5d is not None) else prev_item.get("rs5d_vs_qqq")

        # Daily ATR14 & ATR%
        last_px = None
        if df is not None and not df.empty:
            last_px = safe_round(df["Close"].iloc[-1], 4)
        if last_px is None:
            last_px = safe_round(d_item.get("price") or s_item.get("price"), 4)

        atr14 = compute_atr14(df)
        if atr14 is None:
            atr14 = safe_round(((d_item.get("m1d") or {}).get("atr")), 3)
        atr_pct = round((atr14 / last_px) * 100.0, 2) if (atr14 is not None and last_px and last_px > 0) else prev_item.get("atr_pct")

        # 20-day average volume & last daily volume (consolidated from Yahoo for RVOL)
        avg_vol_20d: int | None = None
        last_vol: int | None = None
        if df is not None and "Volume" in df.columns:
            vols = pd.to_numeric(df["Volume"], errors="coerce").dropna()
            vols_pos = vols[vols > 0]
            if len(vols_pos) >= 5:
                avg_vol_20d = safe_int(vols_pos.tail(20).mean())
                last_vol = safe_int(vols_pos.iloc[-1])
        if avg_vol_20d is None:
            avg_vol_20d = prev_item.get("avg_vol_20d")
        if last_vol is None:
            last_vol = prev_item.get("last_vol")

        # Parsed hist_stat
        hist_parsed = parse_hist_stat(d_item.get("hist_stat"))

        symbols_out[t] = {
            "sector_id": sec_id,
            "sector": sec_name,
            "ret5d_pct": ret5d,
            "rs5d_vs_qqq": rs5d,
            "atr14": safe_round(atr14, 2),
            "atr_pct": atr_pct,
            "avg_vol_20d": avg_vol_20d,
            "last_vol": last_vol,
            "hist": hist_parsed,
            "earnings": earnings_map.get(t),
        }

    # 6. Sector Cluster Heat aggregation
    sector_buckets: dict[str, dict[str, Any]] = {}
    for sid, sname, _ in SECTORS_DEF:
        sector_buckets[sid] = {"id": sid, "name": sname, "tickers": []}

    for t in equity_tickers:
        sid = symbols_out[t]["sector_id"]
        sname = symbols_out[t]["sector"]
        if sid not in sector_buckets:
            sector_buckets[sid] = {"id": sid, "name": sname, "tickers": []}
        sector_buckets[sid]["tickers"].append(t)

    sectors_out: list[dict[str, Any]] = []
    for sid, sb in sector_buckets.items():
        tlist = sb["tickers"]
        if not tlist:
            continue
        bull_cnt = 0
        entry_cnt = 0
        ext_cnt = 0
        turn_cnt = 0
        rs_vals: list[float] = []
        for t in tlist:
            di = d_syms.get(t) or {}
            boss60 = ((di.get("m60") or {}).get("boss") or {}).get("code")
            bkt = di.get("bucket")
            if boss60 in BULL_BOSS_CODES:
                bull_cnt += 1
            if bkt == "bull_entry":
                entry_cnt += 1
            elif bkt == "bull_extended":
                ext_cnt += 1
            elif bkt == "turnaround_watch":
                turn_cnt += 1
            rs_v = symbols_out[t].get("rs5d_vs_qqq")
            if rs_v is not None:
                rs_vals.append(float(rs_v))

        cnt = len(tlist)
        bull_pct = round(bull_cnt / cnt * 100.0, 1)
        active_pct = round((entry_cnt + ext_cnt + 0.5 * turn_cnt) / cnt * 100.0, 1)
        avg_rs5d = round(sum(rs_vals) / len(rs_vals), 2) if rs_vals else None

        # Composite Heat Score (0–100): 50% 60m bull%, 25% active bull/turnaround%, 25% RS5d score
        rs_score = 50.0 if avg_rs5d is None else max(0.0, min(100.0, 50.0 + avg_rs5d * 5.0))
        heat_score = round(0.50 * bull_pct + 0.25 * active_pct + 0.25 * rs_score, 1)
        if heat_score >= 65:
            heat_tier = "hot"
        elif heat_score >= 45:
            heat_tier = "warm"
        elif heat_score >= 30:
            heat_tier = "neutral"
        else:
            heat_tier = "cold"

        sectors_out.append(
            {
                "id": sid,
                "name": sb["name"],
                "tickers": tlist,
                "count": cnt,
                "bull_count": bull_cnt,
                "bull_pct": bull_pct,
                "entry_count": entry_cnt,
                "extended_count": ext_cnt,
                "turnaround_count": turn_cnt,
                "avg_rs5d": avg_rs5d,
                "heat_score": heat_score,
                "heat_tier": heat_tier,
            }
        )

    sectors_out.sort(
        key=lambda x: (-x["heat_score"], -(x["avg_rs5d"] if x["avg_rs5d"] is not None else -999.0), x["name"])
    )

    payload = {
        "schema_version": "v2-extras-1",
        "generated_tw": now_tw.strftime("%Y-%m-%d %H:%M"),
        "generated_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of_date": daoshen_data.get("trade_date") or struct_data.get("as_of_date") or today_ny.isoformat(),
        "qqq_ret5d_pct": qqq_ret5d,
        "macro": macro,
        "thermometer": thermometer,
        "sectors": sectors_out,
        "symbols": symbols_out,
    }

    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(
        f"[v2] Wrote {OUT_JSON.name} ({OUT_JSON.stat().st_size:,} bytes) | "
        f"US10Y={macro['us10y']['value']} Brent={macro['brent']['value']} VIX={macro['vix']['value']} | "
        f"Thermo={thermometer['latest_bull_pct']}% ({len(thermo_hist)}d, slope3d={thermometer['slope_3d']}) | "
        f"Sectors={len(sectors_out)}"
    )


if __name__ == "__main__":
    main()
