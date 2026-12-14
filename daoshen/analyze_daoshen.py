#!/usr/bin/env python3
"""
刀神三刀流（均線三刀流）技術分析引擎 v2
分析 60分K（主戰場）與 日K（大格局共振）的三兄弟均線：
- 5MA：極短線攻擊與第一次回測防守
- 20MA（小藍／小弟）：短中期成本
- 60MA（小綠／二哥）：中期趨勢
- 240MA（小橘／老大・大魔王）：長期大方向
產出：
1. 六大實戰戰情分類（偏多可買／噴高勿追／盤底待確認／空方死叉遇壓／負乖離超跌／糾結觀望）
2. 每檔具體進出價格計畫（站哪裡進、跌破哪裡出、目標看到哪裡、盈虧比 R:R）
3. 雙斜率操盤術、藍綠交叉、三顧茅廬、逆勢乖離、60分K KD/MACD 背離、近 2 年歷史同態勝率統計
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

TICKERS = [
    "AAOI", "AAPL", "AMD", "AMZN", "ANT", "ARM", "AVGO", "CRDO", "CRWD", "CRWV", "CSCO",
    "FIG", "GOOG", "GOOGL", "HPE", "INTC", "IONQ", "MSFT", "MU", "MXL", "NBIS",
    "NET", "NOK", "NOW", "NU", "NVDA", "NVTS", "OKLO", "ONDS", "ORCL", "PLTR",
    "QCOM", "QQQM", "RCAT", "RGTI", "SIMO", "SMH", "SMR", "SNOW", "SOFI", "SOXL",
    "SPCX", "TSLA", "TSM", "UUUU", "VIX", "VOO", "ANET", "DELL", "IBM", "MRVL",
    "QBTS", "VST", "ZS",
]

INDEX_SYMBOLS = {"VIX"}
TZ_TW = timezone(timedelta(hours=8))

BUCKET_META = [
    {
        "id": "bull_entry",
        "title": "① 偏多順勢・可找買點",
        "subtitle": "大魔王(240MA)偏多護航＋回測均線支撐或剛轉強，尚未過熱追高，風險報酬比最佳",
        "color": "bull",
        "default_open": True,
    },
    {
        "id": "bull_extended",
        "title": "② 偏多強勢・已噴高勿追（等拉回買／持股移停）",
        "subtitle": "趨勢很強但正乖離過大（90度急漲），空手切勿追高，等回測小藍20MA；持股沿5MA移動停利",
        "color": "bias-hi",
        "default_open": True,
    },
    {
        "id": "turnaround_watch",
        "title": "③ 盤底轉折・待確認觀察（三顧茅廬／逆勢翻雙正）",
        "subtitle": "大魔王尚未翻多，但短線出現盤底蓄勢或雙正斜率試圖反轉——等站穩觸發價再小倉切入",
        "color": "triple",
        "default_open": True,
    },
    {
        "id": "bear_pressure",
        "title": "④ 空方主導・藍綠死叉／反彈遇壓（慎追多；空方看彈空）",
        "subtitle": "大魔王向下且剛發生藍綠死叉或雙負斜率壓制，多方先觀望；做空者留意反彈至小藍/小綠不過",
        "color": "bear",
        "default_open": False,
    },
    {
        "id": "bear_oversold",
        "title": "⑤ 負乖離超跌・短線殺深（勿追空，等止跌訊號）",
        "subtitle": "跌勢急促遠離均線，短線容易均值回歸彈回小藍，不建議殺低追空，也不宜盲目接刀攤平",
        "color": "bias-lo",
        "default_open": False,
    },
    {
        "id": "chop_wait",
        "title": "⑥ 均線糾結整理／指數參考（方向未明先觀望）",
        "subtitle": "均線方向分歧或震盪整理，遵守『沒把握不動手』，等突破上緣或跌破下緣再順勢介入",
        "color": "neutral",
        "default_open": False,
    },
]


def load_yahoo_json(path: Path, is_intraday: bool) -> pd.DataFrame:
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    res = raw["chart"]["result"][0]
    ts = res.get("timestamp") or []
    quote = res["indicators"]["quote"][0]
    df = pd.DataFrame({
        "ts": ts,
        "open": quote["open"],
        "high": quote["high"],
        "low": quote["low"],
        "close": quote["close"],
        "volume": quote.get("volume", [0] * len(ts)),
    })
    df = df.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    df["volume"] = df["volume"].fillna(0).astype(float)
    if is_intraday and (df["volume"] > 0).sum() > 20:
        flat_zero = (
            (df["volume"] == 0)
            & (df["open"] == df["high"])
            & (df["high"] == df["low"])
            & (df["low"] == df["close"])
        )
        df = df.loc[~flat_zero].reset_index(drop=True)
    dt_utc = pd.to_datetime(df["ts"], unit="s", utc=True)
    dt_ny = dt_utc.dt.tz_convert("America/New_York")
    df["label"] = dt_ny.dt.strftime("%m-%d %H:%M" if is_intraday else "%Y-%m-%d")
    df["date"] = dt_ny.dt.strftime("%Y-%m-%d")
    return df


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    c, h, l = d["close"], d["high"], d["low"]
    for n in (5, 20, 60, 240):
        d[f"ma{n}"] = c.rolling(n, min_periods=n).mean()

    prev_c = c.shift(1)
    tr = pd.concat([(h - l), (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    d["atr14"] = tr.rolling(14, min_periods=5).mean()

    low9 = l.rolling(9, min_periods=9).min()
    high9 = h.rolling(9, min_periods=9).max()
    rsv = ((c - low9) / (high9 - low9).replace(0, np.nan)) * 100.0
    k_vals = np.full(len(d), np.nan)
    d_vals = np.full(len(d), np.nan)
    k_prev, d_prev = 50.0, 50.0
    for i in range(len(d)):
        if not np.isnan(rsv.iloc[i]):
            k_prev = (2.0 / 3.0) * k_prev + (1.0 / 3.0) * float(rsv.iloc[i])
            d_prev = (2.0 / 3.0) * d_prev + (1.0 / 3.0) * k_prev
            k_vals[i] = k_prev
            d_vals[i] = d_prev
    d["k"] = k_vals
    d["d"] = d_vals

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    d["dif"] = dif
    d["dea"] = dea
    d["macd_hist"] = dif - dea
    return d


def safe_float(val: Any, digits: int = 2) -> float | None:
    if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
        return None
    if pd.isna(val):
        return None
    return round(float(val), digits)


def classify_slope(series: pd.Series, atr_series: pd.Series, idx: int, lookback: int = 5, is_daily: bool = False) -> dict[str, Any]:
    if idx < lookback or pd.isna(series.iloc[idx]) or pd.isna(series.iloc[idx - lookback]):
        return {"dir": "unknown", "arrow": "—", "text": "資料不足", "pct": None, "atr_norm": None}
    cur = float(series.iloc[idx])
    prev = float(series.iloc[idx - lookback])
    atr = float(atr_series.iloc[idx]) if not pd.isna(atr_series.iloc[idx]) and float(atr_series.iloc[idx]) > 0 else cur * 0.015
    pct = (cur - prev) / prev * 100.0 if prev != 0 else 0.0
    atr_norm = (cur - prev) / atr

    pct_th = 0.25 if is_daily else 0.12
    atr_th = 0.09 if is_daily else 0.08
    if atr_norm > atr_th or pct > pct_th:
        return {"dir": "up", "arrow": "↑", "text": "正斜率上揚", "pct": round(pct, 2), "atr_norm": round(atr_norm, 2)}
    if atr_norm < -atr_th or pct < -pct_th:
        return {"dir": "down", "arrow": "↓", "text": "負斜率下彎", "pct": round(pct, 2), "atr_norm": round(atr_norm, 2)}
    return {"dir": "flat", "arrow": "→", "text": "走平", "pct": round(pct, 2), "atr_norm": round(atr_norm, 2)}


def detect_crossovers(df: pd.DataFrame, lookback: int = 10) -> dict[str, Any]:
    n = len(df)
    if n < 65:
        return {"type": "none", "bars_ago": None, "label": "無近期交叉", "idx": None}
    start = max(1, n - lookback)
    for i in range(n - 1, start - 1, -1):
        m20_c, m60_c = df["ma20"].iloc[i], df["ma60"].iloc[i]
        m20_p, m60_p = df["ma20"].iloc[i - 1], df["ma60"].iloc[i - 1]
        if any(pd.isna(x) for x in (m20_c, m60_c, m20_p, m60_p)):
            continue
        if m20_p <= m60_p and m20_c > m60_c:
            ago = (n - 1) - i
            return {"type": "golden", "bars_ago": ago, "label": f"藍綠金叉（{ago}根前）" if ago > 0 else "藍綠剛金叉", "idx": i}
        if m20_p >= m60_p and m20_c < m60_c:
            ago = (n - 1) - i
            return {"type": "death", "bars_ago": ago, "label": f"藍綠死叉（{ago}根前）" if ago > 0 else "藍綠剛死叉", "idx": i}
    return {"type": "none", "bars_ago": None, "label": "無近期交叉", "idx": None}


def detect_triple_visit(df: pd.DataFrame) -> dict[str, Any]:
    n = len(df)
    if n < 90:
        return {"active": False, "detail": "", "floor": None}
    sub = df.iloc[n - 20:n]
    if sub["ma20"].isna().any() or sub["atr14"].isna().any():
        return {"active": False, "detail": "", "floor": None}

    ma20_start = float(sub["ma20"].iloc[0])
    ma20_mid = float(sub["ma20"].iloc[10])
    ma20_end = float(sub["ma20"].iloc[-1])
    slope_early = (ma20_mid - ma20_start) / ma20_start * 100.0
    slope_late = (ma20_end - ma20_mid) / ma20_mid * 100.0

    dist_atr = ((sub["close"] - sub["ma20"]).abs() / sub["atr14"].replace(0, np.nan)).fillna(99)
    hugging_count = int((dist_atr <= 1.35).sum())

    touch_or_cross = 0
    above_prev = False
    for i in range(len(sub)):
        touched = float(sub["high"].iloc[i]) >= float(sub["ma20"].iloc[i]) * 0.997
        above = float(sub["close"].iloc[i]) >= float(sub["ma20"].iloc[i])
        if touched and not above_prev:
            touch_or_cross += 1
        above_prev = above

    low_first = float(sub["low"].iloc[:10].min())
    low_second = float(sub["low"].iloc[10:].min())
    holding_floor = low_second >= low_first * 0.99

    cur_close = float(sub["close"].iloc[-1])
    cur_atr = float(sub["atr14"].iloc[-1])
    near_ma20 = abs(cur_close - ma20_end) <= 1.6 * cur_atr

    is_triple = (
        slope_early <= 0.15
        and slope_late >= slope_early - 0.15
        and slope_late <= 1.2
        and hugging_count >= 11
        and touch_or_cross >= 2
        and holding_floor
        and near_ma20
    )
    if is_triple:
        return {
            "active": True,
            "detail": f"近20根有{hugging_count}根緊貼小藍20MA、測試{touch_or_cross}次且守底（低點 {low_second:.2f}）",
            "floor": round(min(low_first, low_second), 2),
        }
    return {"active": False, "detail": "", "floor": None}


def detect_divergence(df: pd.DataFrame, window: int = 36) -> dict[str, Any]:
    n = len(df)
    if n < window + 30:
        return {"type": "none", "text": "無明顯背離"}
    sub = df.iloc[n - window:n].reset_index(drop=True)
    if sub["k"].isna().any() or sub["macd_hist"].isna().any():
        return {"type": "none", "text": "無明顯背離"}

    half = window // 2
    first, second = sub.iloc[:half], sub.iloc[half:]

    p_low1, p_low2 = float(first["low"].min()), float(second["low"].min())
    m_low1, m_low2 = float(first["macd_hist"].min()), float(second["macd_hist"].min())
    k_low1, k_low2 = float(first["k"].min()), float(second["k"].min())
    cur_close = float(sub["close"].iloc[-1])
    cur_atr = float(sub["atr14"].iloc[-1]) if not pd.isna(sub["atr14"].iloc[-1]) else cur_close * 0.01

    if p_low2 < p_low1 * 0.995 and (m_low2 > m_low1 * 0.78 and m_low1 < 0) and (k_low2 > k_low1 + 4):
        if cur_close <= p_low2 + 3.0 * cur_atr:
            return {"type": "bull", "text": f"60分K 底背離（價低 {p_low2:.2f}<{p_low1:.2f}，KD/MACD墊高）"}

    p_hi1, p_hi2 = float(first["high"].max()), float(second["high"].max())
    m_hi1, m_hi2 = float(first["macd_hist"].max()), float(second["macd_hist"].max())
    k_hi1, k_hi2 = float(first["k"].max()), float(second["k"].max())

    if p_hi2 > p_hi1 * 1.005 and (m_hi2 < m_hi1 * 0.78 and m_hi1 > 0) and (k_hi2 < k_hi1 - 4):
        if cur_close >= p_hi2 - 3.0 * cur_atr:
            return {"type": "bear", "text": f"60分K 頂背離（價高 {p_hi2:.2f}>{p_hi1:.2f}，KD/MACD轉弱）"}

    return {"type": "none", "text": "無明顯背離"}


def analyze_timeframe(df: pd.DataFrame, is_daily: bool) -> dict[str, Any]:
    idx = len(df) - 1
    row = df.iloc[idx]
    close = float(row["close"])
    atr = float(row["atr14"]) if not pd.isna(row["atr14"]) else close * 0.015

    ma5 = safe_float(row["ma5"])
    ma20 = safe_float(row["ma20"])
    ma60 = safe_float(row["ma60"])
    ma240 = safe_float(row["ma240"])

    s20 = classify_slope(df["ma20"], df["atr14"], idx, lookback=5, is_daily=is_daily)
    s60 = classify_slope(df["ma60"], df["atr14"], idx, lookback=5, is_daily=is_daily)
    s240 = classify_slope(df["ma240"], df["atr14"], idx, lookback=5, is_daily=is_daily)

    prev_idx = max(0, idx - 5)
    s20_prev = classify_slope(df["ma20"], df["atr14"], prev_idx, lookback=5, is_daily=is_daily)
    s60_prev = classify_slope(df["ma60"], df["atr14"], prev_idx, lookback=5, is_daily=is_daily)

    if s20["dir"] == "up" and s60["dir"] == "up":
        just_flipped = not (s20_prev["dir"] == "up" and s60_prev["dir"] == "up")
        dual_slope = {"code": "both_up", "text": "雙正斜率（剛翻正）" if just_flipped else "雙正斜率（多頭動能）", "just_flipped": just_flipped}
    elif s20["dir"] == "down" and s60["dir"] == "down":
        just_flipped = not (s20_prev["dir"] == "down" and s60_prev["dir"] == "down")
        dual_slope = {"code": "both_down", "text": "雙負斜率（剛翻負）" if just_flipped else "雙負斜率（空頭壓制）", "just_flipped": just_flipped}
    elif s20["dir"] == "up" and s60["dir"] in ("flat", "down"):
        dual_slope = {"code": "short_up", "text": "小藍先揚／小綠走緩（試圖轉強）", "just_flipped": False}
    elif s20["dir"] in ("down", "flat") and s60["dir"] == "up":
        dual_slope = {"code": "pullback", "text": "小藍彎／小綠撐（多頭修正）", "just_flipped": False}
    else:
        dual_slope = {"code": "mixed", "text": "斜率走平／糾結", "just_flipped": False}

    if ma240 is None:
        boss = {"code": "na", "text": "資料不足240根", "above": None}
    else:
        above_240 = close >= ma240
        dist_240_atr = (close - ma240) / atr if atr > 0 else 0.0
        if s240["dir"] == "up" and above_240:
            boss = {"code": "bull", "text": "多方環境（大魔王正斜率且站上）", "above": True}
        elif s240["dir"] == "up" and not above_240 and abs(dist_240_atr) <= 2.0:
            boss = {"code": "bull_test", "text": "多方回測大魔王（240MA仍上揚）", "above": False}
        elif s240["dir"] == "down" and not above_240:
            boss = {"code": "bear", "text": "空方環境（大魔王負斜率且在下方）", "above": False}
        elif s240["dir"] == "down" and above_240:
            boss = {"code": "bear_rebound", "text": "逆勢站上大魔王（240MA仍下彎）", "above": True}
        elif above_240:
            boss = {"code": "neutral_up", "text": "大魔王走平・價在上方（偏多過渡）", "above": True}
        else:
            boss = {"code": "neutral_down", "text": "大魔王走平・價在下方（偏空過渡）", "above": False}

    if ma20 and ma60 and ma240:
        if close > ma20 > ma60 > ma240:
            align = "三刀多排"
        elif close < ma20 < ma60 < ma240:
            align = "三刀空排"
        elif ma20 > ma60 and close > ma240:
            align = "偏多排列"
        elif ma20 < ma60 and close > ma240:
            align = "多頭回檔"
        elif ma20 > ma60 and close < ma240:
            align = "空頭反彈"
        else:
            align = "偏空整理"
    elif ma20 and ma60:
        align = "藍綠多排" if close > ma20 > ma60 else ("藍綠空排" if close < ma20 < ma60 else "藍綠糾結")
    else:
        align = "資料不足"

    bias5 = round((close - ma5) / ma5 * 100.0, 2) if ma5 else None
    bias20 = round((close - ma20) / ma20 * 100.0, 2) if ma20 else None
    bias60 = round((close - ma60) / ma60 * 100.0, 2) if ma60 else None
    bias240 = round((close - ma240) / ma240 * 100.0, 2) if ma240 else None
    dist20_atr = round((close - ma20) / atr, 2) if ma20 and atr > 0 else None
    dist60_atr = round((close - ma60) / atr, 2) if ma60 and atr > 0 else None
    cross = detect_crossovers(df, lookback=8)

    return {
        "last_label": str(row["label"]),
        "last_date": str(row["date"]),
        "close": round(close, 2),
        "atr": round(atr, 2),
        "ma5": ma5, "ma20": ma20, "ma60": ma60, "ma240": ma240,
        "slope20": s20, "slope60": s60, "slope240": s240,
        "dual_slope": dual_slope,
        "boss": boss,
        "align": align,
        "bias5": bias5, "bias20": bias20, "bias60": bias60, "bias240": bias240,
        "dist20_atr": dist20_atr, "dist60_atr": dist60_atr,
        "cross": cross,
        "k": safe_float(row["k"], 1),
        "d": safe_float(row["d"], 1),
        "macd_hist": safe_float(row["macd_hist"], 3),
    }


def compute_historical_stats(df_daily: pd.DataFrame, state_code: str) -> str:
    n = len(df_daily)
    if n < 100:
        return ""
    c = df_daily["close"].values
    ma20 = df_daily["ma20"].values
    ma60 = df_daily["ma60"].values
    ma240 = df_daily["ma240"].values

    def cond(i: int) -> bool:
        if i < 65 or np.isnan(ma20[i]) or np.isnan(ma60[i]) or np.isnan(ma20[i - 5]) or np.isnan(ma60[i - 5]):
            return False
        s20_up = ma20[i] > ma20[i - 5]
        s60_up = ma60[i] > ma60[i - 5]
        above_boss = True if np.isnan(ma240[i]) else (c[i] >= ma240[i])
        bias20 = (c[i] - ma20[i]) / ma20[i] * 100.0
        bias60 = (c[i] - ma60[i]) / ma60[i] * 100.0

        if state_code == "bull_momentum":
            return above_boss and s20_up and s60_up and c[i] > ma20[i]
        if state_code == "bull_pullback":
            return above_boss and s60_up and (-2.5 <= bias20 <= 1.8)
        if state_code == "golden_cross":
            return (ma20[i - 1] <= ma60[i - 1]) and (ma20[i] > ma60[i])
        if state_code == "triple_visit":
            return (not s20_up) and (-2.0 <= bias20 <= 2.0) and (c[i] >= c[i - 5] * 0.98)
        if state_code == "bias_high":
            return bias60 >= 12.0 or bias20 >= 6.5
        if state_code == "bias_low":
            return bias60 <= -12.0 or bias20 <= -6.5
        if state_code == "bear_momentum":
            return (not above_boss) and (not s20_up) and (not s60_up) and c[i] < ma20[i]
        return False

    label_map = {
        "bull_momentum": "多方雙正斜率",
        "bull_pullback": "多方回測小藍",
        "golden_cross": "藍綠金叉",
        "triple_visit": "緊貼均線蓄勢",
        "bias_high": "正乖離過大",
        "bias_low": "負乖離超跌",
        "bear_momentum": "空方雙負斜率",
    }
    if state_code not in label_map:
        return ""

    hits = [i for i in range(65, n - 6) if cond(i)]
    filtered = []
    for i in hits:
        if not filtered or i - filtered[-1] >= 3:
            filtered.append(i)
    if len(filtered) < 4:
        return ""

    parts = []
    for h in (1, 3, 5):
        rets = [(c[i + h] - c[i]) / c[i] * 100.0 for i in filtered]
        win = sum(1 for r in rets if r > 0) / len(rets) * 100.0
        avg = float(np.mean(rets))
        parts.append(f"{h}d:{win:.0f}%/{avg:+.1f}%")
    return f"歷史同態「{label_map[state_code]}」(n={len(filtered)}) → " + " · ".join(parts)


def build_trade_plan(
    ticker: str,
    bucket: str,
    df60: pd.DataFrame,
    m60: dict[str, Any],
    m1d: dict[str, Any],
    triple: dict[str, Any],
    primary_tag: str,
) -> dict[str, Any]:
    """
    針對每一檔股票產出明確、數學自洽的進出價格計畫：
    - entry_text: 站到哪裡 / 回測哪裡可以進
    - stop_text: 跌破 / 站上哪裡要出場停損
    - target_text: 目標 / 分批停利看到哪裡
    - chart_entry / chart_stop / chart_target: 直接畫在 60分K 圖上的 3 條參考價線
    - rr_text: 預估風險報酬比（僅適用於有明確順勢/試單進場點者）
    """
    sub40 = df60.iloc[-40:]
    sub20 = df60.iloc[-20:]
    close = m60["close"]
    atr = max(m60["atr"], close * 0.004)
    m5 = m60["ma5"] or close
    m20 = m60["ma20"] or close
    m60_v = m60["ma60"] or close
    m240 = m60["ma240"]

    low5 = float(sub40["low"].iloc[-5:].min())
    high5 = float(sub40["high"].iloc[-5:].max())
    swing_low = float(sub40["low"].min())
    swing_high = float(sub40["high"].max())
    hi20 = float(sub20["high"].max())
    lo20 = float(sub20["low"].min())
    amp = max(swing_high - swing_low, atr * 4.0)

    def r2(x: float) -> float:
        return round(max(0.01, float(x)), 2)

    if ticker in INDEX_SYMBOLS:
        return {
            "bias": "指數參考",
            "entry_text": f"指數不可直接買賣（觀察小藍 {r2(m20)} 支撐）",
            "stop_text": f"若跌破小綠 {r2(m60_v)} 代表市場恐慌降溫",
            "target_text": f"若衝過前高 {r2(swing_high)} 代表大盤賣壓擴大",
            "rr_text": "—",
            "chart_entry": None,
            "chart_stop": r2(m60_v),
            "chart_target": r2(swing_high),
            "entry_lbl": "",
            "stop_lbl": f"警戒 {r2(m60_v)}",
            "target_lbl": f"前高 {r2(swing_high)}",
        }

    # ① 偏多順勢・可找買點
    if bucket == "bull_entry":
        # 選最貼近且合理的均線支撐作為回測區中心
        if "5MA" in primary_tag:
            sup_anchor = m5
        elif "60MA" in primary_tag:
            sup_anchor = m60_v
        else:
            sup_anchor = m20

        e_lo = r2(min(sup_anchor, close) - 0.35 * atr)
        e_hi = r2(max(sup_anchor, close) + 0.15 * atr)
        entry_ref = r2((e_lo + e_hi) / 2.0)

        # 停損：低於近 5 根低點與進場下緣（確保 stop < e_lo）
        raw_stop = min(low5, e_lo - 0.65 * atr) * 0.997
        # 限制停損不會太貼（至少 1.0 ATR）也不會太寬（不超過 6%）
        stop = r2(min(e_lo - 0.6 * atr, max(raw_stop, entry_ref * 0.94)))
        risk = max(entry_ref - stop, atr * 0.8)

        # 目標 1：前高或至少 1.8R；目標 2：1:1 等幅對稱或至少 3.0R
        t1 = r2(max(swing_high, entry_ref + 1.8 * risk))
        t2 = r2(max(low5 + amp, t1 + 1.2 * risk))
        rr1 = round((t1 - entry_ref) / risk, 1)
        rr2 = round((t2 - entry_ref) / risk, 1)

        if "轉強" in primary_tag:
            entry_txt = f"站穩 {e_lo:.2f}–{e_hi:.2f}（小藍之上）分批進"
        else:
            entry_txt = f"回測 {e_lo:.2f}–{e_hi:.2f} 守住不破進"

        return {
            "bias": "偏多順勢",
            "entry_text": entry_txt,
            "stop_text": f"跌破 {stop:.2f}（關鍵K低點）停損出",
            "target_text": f"目標1 {t1:.2f}（減碼）／目標2 {t2:.2f}",
            "rr_text": f"1 : {rr1:.1f} ~ {rr2:.1f}",
            "entry_low": e_lo,
            "entry_high": e_hi,
            "chart_entry": entry_ref,
            "chart_stop": stop,
            "chart_target": t1,
            "target2": t2,
            "entry_lbl": f"進 {entry_ref:.2f}",
            "stop_lbl": f"損 {stop:.2f}",
            "target_lbl": f"標 {t1:.2f}",
        }

    # ② 偏多強勢・已噴高勿追（等拉回買／持股移動停利）
    if bucket == "bull_extended":
        pull_hi = r2(min(close * 0.992, m20 + 0.6 * atr))
        pull_lo = r2(min(m20, pull_hi * 0.985))
        if pull_lo >= pull_hi:
            pull_lo = r2(pull_hi * 0.985)
        trail_5 = r2(min(m5, close * 0.992))
        hard_exit = r2(min(m20 * 0.992, low5 * 0.995))
        t_ext = r2(max(swing_high * 1.03, close + 2.2 * atr))

        return {
            "bias": "勿追・等拉回",
            "entry_text": f"空手不追！等拉回 {pull_lo:.2f}–{pull_hi:.2f}（小藍區）再進",
            "stop_text": f"持股破5MA {trail_5:.2f} 減碼；破 {hard_exit:.2f} 全出",
            "target_text": f"續攻先看 {r2(swing_high):.2f}／延伸 {t_ext:.2f}（逢高落袋）",
            "rr_text": "追高不利（等回測）",
            "entry_low": pull_lo,
            "entry_high": pull_hi,
            "chart_entry": pull_lo,
            "chart_stop": trail_5,
            "chart_target": t_ext,
            "hard_exit": hard_exit,
            "entry_lbl": f"等回測 {pull_lo:.2f}",
            "stop_lbl": f"移停 {trail_5:.2f}",
            "target_lbl": f"壓力 {t_ext:.2f}",
        }

    # ③ 盤底轉折・待確認觀察（三顧茅廬／逆勢翻雙正）
    if bucket == "turnaround_watch":
        if "雙正斜率" in primary_tag:
            # PLTR / SNOW：已翻雙正站上240MA，但240MA仍向下
            e_lo = r2(min(m20, close) - 0.2 * atr)
            e_hi = r2(min(m5, close))
            if e_hi < e_lo:
                e_hi = r2(e_lo + 0.4 * atr)
            entry_ref = r2((e_lo + e_hi) / 2.0)
            stop = r2(min(low5, m20 - 0.6 * atr) * 0.996)
            risk = max(entry_ref - stop, atr)
            t1 = r2(max(swing_high, entry_ref + 1.6 * risk))
            t2 = r2(max(t1 + 1.0 * risk, low5 + amp))
            rr1 = round((t1 - entry_ref) / risk, 1)
            return {
                "bias": "逆勢試多（小倉）",
                "entry_text": f"回踩 {e_lo:.2f}–{e_hi:.2f} 守住小倉試單",
                "stop_text": f"跌破 {stop:.2f}（失守小藍/關鍵K）即出",
                "target_text": f"短打目標 {t1:.2f}／延伸 {t2:.2f}",
                "rr_text": f"1 : {rr1:.1f}（逆勢控倉）",
                "entry_low": e_lo,
                "entry_high": e_hi,
                "chart_entry": entry_ref,
                "chart_stop": stop,
                "chart_target": t1,
                "target2": t2,
                "entry_lbl": f"試進 {entry_ref:.2f}",
                "stop_lbl": f"損 {stop:.2f}",
                "target_lbl": f"標 {t1:.2f}",
            }
        else:
            # 三顧茅廬（GOOG / GOOGL / NU）：等帶量站穩觸發價才進
            trigger = r2(max(m20, close * 1.004) + 0.25 * atr)
            floor_p = triple.get("floor") or lo20
            stop = r2(min(floor_p, low5) * 0.995)
            risk = max(trigger - stop, atr)
            t1 = r2(max(m60_v if m60_v > trigger else hi20, trigger + 1.6 * risk))
            t2 = r2(max(m240 if (m240 and m240 > t1 and m240 < trigger * 1.18) else swing_high, t1 + 1.0 * risk))
            rr1 = round((t1 - trigger) / risk, 1)
            return {
                "bias": "待突破確認",
                "entry_text": f"站穩 {trigger:.2f}（帶量過小藍）才進",
                "stop_text": f"跌破盤底 {stop:.2f} 停損出（未過前不進）",
                "target_text": f"目標1 {t1:.2f}／目標2 {t2:.2f}",
                "rr_text": f"1 : {rr1:.1f}（突破後）",
                "entry_low": trigger,
                "entry_high": r2(trigger + 0.6 * atr),
                "chart_entry": trigger,
                "chart_stop": stop,
                "chart_target": t1,
                "target2": t2,
                "entry_lbl": f"突破進 {trigger:.2f}",
                "stop_lbl": f"底損 {stop:.2f}",
                "target_lbl": f"標 {t1:.2f}",
            }

    # ④ 空方主導・藍綠死叉／反彈遇壓
    if bucket == "bear_pressure":
        res_lo = r2(min(m20, m60_v))
        res_hi = r2(max(m20, m60_v))
        reclaim = r2(res_hi + 0.35 * atr)
        short_stop = r2(max(res_hi, high5) + 0.45 * atr)
        down_t1 = r2(min(swing_low, close - 1.8 * atr))
        return {
            "bias": "空方壓制・慎追多",
            "entry_text": f"多方先觀望（須站回 {reclaim:.2f}）；空方看彈 {res_lo:.2f}–{res_hi:.2f} 不過",
            "stop_text": f"多單破 {r2(low5 * 0.995):.2f} 退場｜空單站上 {short_stop:.2f} 停損",
            "target_text": f"空方下檔看前低 {down_t1:.2f}",
            "rr_text": "偏空（多單觀望）",
            "chart_entry": res_lo,
            "chart_stop": short_stop,
            "chart_target": down_t1,
            "entry_lbl": f"彈壓 {res_lo:.2f}",
            "stop_lbl": f"翻多/空損 {short_stop:.2f}",
            "target_lbl": f"前低 {down_t1:.2f}",
        }

    # ⑤ 負乖離超跌・短線殺深
    if bucket == "bear_oversold":
        stabilize = r2(max(m5, close + 0.35 * atr))
        floor_stop = r2(min(low5, close - 0.9 * atr) * 0.995)
        bounce_t = r2(max(m20, stabilize + 1.5 * atr))
        return {
            "bias": "超跌勿追空・等止跌",
            "entry_text": f"勿殺低追空；短搶須等站回5MA {stabilize:.2f} 且守低",
            "stop_text": f"跌破前低 {floor_stop:.2f} 無條件停損（禁接刀攤平）",
            "target_text": f"反彈減碼／目標先看小藍 {bounce_t:.2f}",
            "rr_text": "逆勢短打（嚴守損）",
            "chart_entry": stabilize,
            "chart_stop": floor_stop,
            "chart_target": bounce_t,
            "entry_lbl": f"止跌看 {stabilize:.2f}",
            "stop_lbl": f"破底損 {floor_stop:.2f}",
            "target_lbl": f"彈壓 {bounce_t:.2f}",
        }

    # ⑥ 均線糾結整理
    upper_trig = r2(max(m20, m60_v, close) + 0.35 * atr)
    lower_trig = r2(min(lo20, low5, close - 0.9 * atr))
    t_up = r2(max(swing_high, upper_trig + 1.5 * atr))
    return {
        "bias": "整理觀望・等表態",
        "entry_text": f"先觀望！帶量站穩 {upper_trig:.2f}（均線上緣）才偏多進",
        "stop_text": f"跌破 {lower_trig:.2f} 轉空退場",
        "target_text": f"突破上看 {t_up:.2f}／跌破下看 {r2(swing_low):.2f}",
        "rr_text": "等方向表態",
        "chart_entry": upper_trig,
        "chart_stop": lower_trig,
        "chart_target": t_up,
        "entry_lbl": f"突破 {upper_trig:.2f}",
        "stop_lbl": f"破位 {lower_trig:.2f}",
        "target_lbl": f"前高 {t_up:.2f}",
    }


def evaluate_ticker(ticker: str, df60: pd.DataFrame, df1d: pd.DataFrame) -> dict[str, Any]:
    df60 = add_indicators(df60)
    df1d = add_indicators(df1d)

    m60 = analyze_timeframe(df60, is_daily=False)
    m1d = analyze_timeframe(df1d, is_daily=True)
    triple = detect_triple_visit(df60)
    div60 = detect_divergence(df60)

    bias_hi_60 = (
        m60["bias60"] is not None
        and (
            (m60["bias60"] >= 5.5 and (m60["dist60_atr"] or 0) >= 3.0)
            or (m60["bias60"] >= 3.5 and m1d["bias60"] is not None and m1d["bias60"] >= 20.0)
        )
    )
    bias_lo_60 = (
        m60["bias60"] is not None
        and (
            (m60["bias60"] <= -5.5 and (m60["dist60_atr"] or 0) <= -3.0)
            or (m60["bias20"] is not None and m60["bias20"] <= -4.5 and (m60["dist20_atr"] or 0) <= -2.6)
        )
    )

    close = m60["close"]
    atr60 = m60["atr"]
    # 新股未滿240根60mK時（boss=na），只要藍綠結構偏多亦可依藍綠戰法判讀
    boss_ok = m60["boss"]["code"] in ("bull", "bull_test", "neutral_up", "na")
    near_ma20_sup = m60["ma20"] is not None and (-0.6 * atr60 <= close - m60["ma20"] <= 1.1 * atr60)
    near_ma60_sup = m60["ma60"] is not None and (-0.6 * atr60 <= close - m60["ma60"] <= 1.2 * atr60)
    near_ma5_sup = m60["ma5"] is not None and (-0.3 * atr60 <= close - m60["ma5"] <= 0.6 * atr60)

    is_pullback_buy = (
        boss_ok
        and m60["slope60"]["dir"] in ("up", "flat")
        and (m60["ma20"] or 0) >= (m60["ma60"] or 0) * 0.995
        and (near_ma20_sup or near_ma60_sup or (m60["dual_slope"]["code"] == "both_up" and near_ma5_sup))
        and not bias_hi_60
    )

    active_golden = (
        m60["cross"]["type"] == "golden"
        and (m60["cross"]["bars_ago"] is not None and m60["cross"]["bars_ago"] <= 5)
        and (m60["ma60"] is not None and close >= m60["ma60"] * 0.995)
    )
    active_death = (
        m60["cross"]["type"] == "death"
        and (m60["cross"]["bars_ago"] is not None and m60["cross"]["bars_ago"] <= 5)
        and (m60["ma60"] is not None and close <= m60["ma60"] * 1.005)
    )

    bull_60 = m60["boss"]["code"] in ("bull", "neutral_up") and m60["dual_slope"]["code"] in ("both_up", "short_up")
    bear_60 = m60["boss"]["code"] in ("bear", "neutral_down") and m60["dual_slope"]["code"] in ("both_down",)
    bull_1d = m1d["boss"]["code"] in ("bull", "neutral_up", "na") and m1d["dual_slope"]["code"] in ("both_up", "short_up", "pullback")
    bear_1d = m1d["boss"]["code"] in ("bear", "neutral_down") and m1d["dual_slope"]["code"] in ("both_down",)

    if bull_60 and bull_1d:
        resonance = {"code": "bull_sync", "text": "雙週期多頭共振（60分K＋日K同步偏多）"}
    elif bear_60 and bear_1d:
        resonance = {"code": "bear_sync", "text": "雙週期空頭共振（60分K＋日K同步偏空）"}
    elif bull_60 and not bull_1d:
        resonance = {"code": "rebound", "text": "短多長空（60分K轉強，但日K大格局仍受壓）"}
    elif bear_60 and bull_1d:
        resonance = {"code": "correction", "text": "長多短修（日K偏多，60分K拉回修正中）"}
    else:
        resonance = {"code": "mixed", "text": "多空分歧／整理過渡"}

    tags: list[str] = []
    attention = False
    primary_tag = "均線糾結整理"
    tag_cls = "neutral"
    bucket = "chop_wait"
    stat_key = "bull_momentum"
    priority = 50

    if ticker in INDEX_SYMBOLS:
        primary_tag = "恐慌指數參考"
        tag_cls = "neutral"
        bucket = "chop_wait"
        attention = False
        priority = 90
    elif active_golden:
        primary_tag = "藍綠金叉"
        tag_cls = "bull"
        bucket = "bull_entry"
        attention = True
        stat_key = "golden_cross"
        priority = 10
        tags.append("golden_cross")
    elif is_pullback_buy:
        which = "回測小藍20MA" if near_ma20_sup else ("回測小綠60MA" if near_ma60_sup else "回測5MA")
        primary_tag = f"順勢{which}"
        tag_cls = "pullback"
        bucket = "bull_entry"
        attention = True
        stat_key = "bull_pullback"
        priority = 12
        tags.append("pullback")
    elif bias_hi_60:
        primary_tag = "正乖離過大"
        tag_cls = "bias-hi"
        bucket = "bull_extended"
        attention = True
        stat_key = "bias_high"
        priority = 16
        tags.append("bias_hi")
    elif m60["dual_slope"]["code"] == "both_up" and m60["boss"]["code"] in ("bull", "neutral_up", "na"):
        primary_tag = "三刀多排・雙正" if m60["align"] == "三刀多排" else ("藍綠雙正（新股）" if m60["boss"]["code"] == "na" else "多方雙正斜率")
        tag_cls = "bull"
        bucket = "bull_entry"
        attention = True
        stat_key = "bull_momentum"
        priority = 14
        tags.append("dual_up")
    elif m60["dual_slope"]["code"] == "short_up" and boss_ok:
        primary_tag = "多方小藍轉強"
        tag_cls = "pullback"
        bucket = "bull_entry"
        attention = True
        stat_key = "bull_pullback"
        priority = 15
    elif m60["dual_slope"]["code"] == "both_up" and m60["boss"]["code"] == "bear_rebound":
        primary_tag = "雙正斜率・站上大魔王"
        tag_cls = "triple"
        bucket = "turnaround_watch"
        attention = True
        stat_key = "bull_momentum"
        priority = 18
        tags.append("dual_up")
    elif triple["active"]:
        primary_tag = "三顧茅廬蓄勢"
        tag_cls = "triple"
        bucket = "turnaround_watch"
        attention = True
        stat_key = "triple_visit"
        priority = 19
        tags.append("triple")
    elif active_death:
        primary_tag = "藍綠死叉"
        tag_cls = "bear"
        bucket = "bear_pressure"
        attention = True
        stat_key = "bear_momentum"
        priority = 22
        tags.append("death_cross")
    elif bias_lo_60:
        primary_tag = "負乖離超跌"
        tag_cls = "bias-lo"
        bucket = "bear_oversold"
        attention = True
        stat_key = "bias_low"
        priority = 24
        tags.append("bias_lo")
    elif m60["dual_slope"]["code"] == "both_down" and m60["boss"]["code"] in ("bear", "neutral_down", "na"):
        primary_tag = "三刀空排・雙負" if m60["align"] == "三刀空排" else ("藍綠雙負（新股）" if m60["boss"]["code"] == "na" else "空方雙負斜率")
        tag_cls = "bear"
        bucket = "bear_pressure"
        attention = bool(m60["dual_slope"]["just_flipped"] or div60["type"] == "bull")
        stat_key = "bear_momentum"
        priority = 28 if attention else 42
        tags.append("dual_down")
    elif m60["dual_slope"]["code"] == "short_up":
        primary_tag = "小藍翻揚試強"
        tag_cls = "neutral"
        bucket = "chop_wait"
        attention = bool(div60["type"] == "bull")
        stat_key = "triple_visit"
        priority = 44
    else:
        primary_tag = "均線糾結整理"
        tag_cls = "neutral"
        bucket = "chop_wait"
        attention = bool(div60["type"] != "none")
        stat_key = "bull_pullback" if boss_ok else "bear_momentum"
        priority = 35 if attention else 50

    tags.append(f"bucket_{bucket}")
    if m60["dual_slope"]["code"] == "both_up" and "dual_up" not in tags:
        tags.append("dual_up")
    if m60["dual_slope"]["code"] == "both_down" and "dual_down" not in tags:
        tags.append("dual_down")
    if triple["active"] and "triple" not in tags:
        tags.append("triple")
    if bias_hi_60 and "bias_hi" not in tags:
        tags.append("bias_hi")
    if bias_lo_60 and "bias_lo" not in tags:
        tags.append("bias_lo")
    if div60["type"] == "bull":
        tags.append("div_bull")
    if div60["type"] == "bear":
        tags.append("div_bear")
    if m60["boss"]["code"] in ("bull", "bull_test"):
        tags.append("boss_bull")
    elif m60["boss"]["code"] in ("bear", "bear_rebound"):
        tags.append("boss_bear")
    if resonance["code"] == "bull_sync":
        tags.append("sync_bull")

    plan = build_trade_plan(ticker, bucket, df60, m60, m1d, triple, primary_tag)

    # 組合成一句濃縮策略建議（與進出價格完全一致）
    sug_parts = [f"【{plan['bias']}】進：{plan['entry_text']}", f"出：{plan['stop_text']}", f"標：{plan['target_text']}"]
    if div60["type"] != "none":
        sug_parts.append(f"指標：{div60['text']}")
    if triple["active"]:
        sug_parts.append(f"型態：{triple['detail']}")

    hist_stat = compute_historical_stats(df1d, stat_key) if ticker not in INDEX_SYMBOLS else ""

    def pack_series(df_src: pd.DataFrame, limit: int) -> dict[str, Any]:
        sub = df_src.iloc[-limit:].reset_index(drop=True)
        return {
            "t": sub["label"].tolist(),
            "o": [round(float(x), 2) for x in sub["open"]],
            "h": [round(float(x), 2) for x in sub["high"]],
            "l": [round(float(x), 2) for x in sub["low"]],
            "c": [round(float(x), 2) for x in sub["close"]],
            "v": [int(x) for x in sub["volume"]],
            "m5": [safe_float(x, 2) for x in sub["ma5"]],
            "m20": [safe_float(x, 2) for x in sub["ma20"]],
            "m60": [safe_float(x, 2) for x in sub["ma60"]],
            "m240": [safe_float(x, 2) for x in sub["ma240"]],
        }

    chg_pct = None
    if len(df1d) >= 2:
        prev_close = float(df1d["close"].iloc[-2])
        cur_close_1d = float(df1d["close"].iloc[-1])
        if prev_close != 0:
            chg_pct = round((cur_close_1d - prev_close) / prev_close * 100.0, 2)

    vol_ratio = None
    if len(df1d) >= 21 and float(df1d["volume"].iloc[-20:].mean()) > 0:
        vol_ratio = round(float(df1d["volume"].iloc[-1]) / float(df1d["volume"].iloc[-20:].mean()), 1)

    return {
        "ticker": ticker,
        "price": m1d["close"],
        "chg_pct": chg_pct,
        "vol_ratio": vol_ratio,
        "last_date": m1d["last_date"],
        "last_60m": m60["last_label"],
        "attention": attention,
        "priority": priority,
        "bucket": bucket,
        "primary_tag": primary_tag,
        "tag_cls": tag_cls,
        "tags": tags,
        "m60": m60,
        "m1d": m1d,
        "triple": triple,
        "div60": div60,
        "resonance": resonance,
        "plan": plan,
        "suggestion": "｜".join(sug_parts),
        "hist_stat": hist_stat,
        "chart60": pack_series(df60, 105),
        "chart1d": pack_series(df1d, 85),
    }


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    data_dir = base_dir / "data"
    results = []
    failed = []

    for t in TICKERS:
        p60 = data_dir / f"{t}_60m.json"
        p1d = data_dir / f"{t}_1d.json"
        if not p60.exists() or not p1d.exists():
            failed.append(t)
            continue
        try:
            df60 = load_yahoo_json(p60, is_intraday=True)
            df1d = load_yahoo_json(p1d, is_intraday=False)
            results.append(evaluate_ticker(t, df60, df1d))
        except Exception as exc:
            failed.append(f"{t}: {exc}")

    bucket_order = {b["id"]: i for i, b in enumerate(BUCKET_META)}
    results.sort(key=lambda r: (bucket_order.get(r["bucket"], 99), r["priority"], r["ticker"]))

    date_counts: dict[str, int] = {}
    for r in results:
        d_str = r["last_date"]
        date_counts[d_str] = date_counts.get(d_str, 0) + 1
    latest_trade_date = max(date_counts.items(), key=lambda kv: kv[1])[0] if date_counts else "N/A"
    now_tw = datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M")

    payload = {
        "generated_tw": now_tw,
        "trade_date": latest_trade_date,
        "total": len(TICKERS),
        "success": len(results),
        "failed": failed,
        "buckets": BUCKET_META,
        "items": results,
    }

    out_path = base_dir / "analysis_daoshen.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    # Also export compact daoshen_data.json at repo root for Live Dashboard consumption
    compact_symbols = {}
    for r in results:
        compact_symbols[r["ticker"]] = {
            "ticker": r["ticker"],
            "price": r["price"],
            "chg_pct": r["chg_pct"],
            "vol_ratio": r["vol_ratio"],
            "last_date": r["last_date"],
            "last_60m": r["last_60m"],
            "attention": r["attention"],
            "priority": r["priority"],
            "bucket": r["bucket"],
            "primary_tag": r["primary_tag"],
            "tag_cls": r["tag_cls"],
            "resonance": r["resonance"],
            "m60": r["m60"],
            "m1d": r["m1d"],
            "triple": r["triple"],
            "div60": r["div60"],
            "plan": r["plan"],
            "suggestion": r["suggestion"],
            "hist_stat": r["hist_stat"],
        }
    compact_payload = {
        "schema_version": "daoshen-v2",
        "generated_tw": now_tw,
        "trade_date": latest_trade_date,
        "total": len(TICKERS),
        "success": len(results),
        "buckets": BUCKET_META,
        "symbols": compact_symbols,
    }
    compact_path = base_dir.parent / "daoshen_data.json"
    with open(compact_path, "w", encoding="utf-8") as f:
        json.dump(compact_payload, f, ensure_ascii=False, separators=(",", ":"))

    print(f"Analyzed {len(results)}/{len(TICKERS)} tickers -> {out_path} & {compact_path}")
    for b in BUCKET_META:
        b_items = [r["ticker"] for r in results if r["bucket"] == b["id"]]
        print(f"  {b['title']} ({len(b_items)}): {', '.join(b_items)}")


if __name__ == "__main__":
    main()
