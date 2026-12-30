#!/usr/bin/env python3
"""
盤中即時到價確認哨兵（純標準庫零依賴，獨立運作不修改任何舊版檔案）
流程：
1. 檢查美東時間（僅正常盤開盤 10 分鐘後 09:40–15:55 ET 執行，避開開盤雜訊與美股休市日）。
2. 讀取 repo 內 daoshen_data.json / structure_data.json / v2_extras.json。
3. 透過既有 GitHub Secret 的 ALPACA_API_KEY / ALPACA_SECRET_KEY 批次抓即時快照與 5m K 線。
4. 嚴格套用 v2.1 預設規則（帳戶 $12,000 / 單筆風險 $200 / 上限 45% / 1.2×ATR防洗停損）：
   - 硬擋：日線空頭（日K大魔王空／三刀空排）、結構跌破、R:R < 1.0。
   - 到價確認：進入買區或突破觸發價，且 5m/15m 止跌翻正、預估 RVOL >= 0.8x、非大盤急殺。
   - 軟警示：歷史勝率 <45%（黃標）、財報倒數 <=3d、總經 US10Y/事件警戒。
5. （選用）若設定 GEMINI_API_KEY，呼叫 Gemini API 做二次把關複核：
   - PASS / CAUTION → 附上 AI 短評推送通知。
   - SKIP → 預設攔截不推播（可用 GEMINI_VETO_ENABLED=false 改成只標註不擋）。
6. 支援多通道同步推播（有填哪組就推哪組）：
   - Telegram：TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID（最穩推薦）
   - Discord ：DISCORD_WEBHOOK_URL
   - ntfy    ：NTFY_TOPIC（選填 NTFY_SERVER / NTFY_TOKEN）
7. 同檔同日冷卻狀態存於 .cache/intraday_alert_state.json（由 Actions cache 跨次保存，不污染 git log）。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DAOSHEN_JSON = ROOT / "daoshen_data.json"
STRUCTURE_JSON = ROOT / "structure_data.json"
EXTRAS_JSON = ROOT / "v2_extras.json"
DEFAULT_STATE_FILE = ROOT / ".cache" / "intraday_alert_state.json"

TZ_NY = ZoneInfo("America/New_York")
TZ_TW = ZoneInfo("Asia/Taipei")

# Portfolio defaults aligned with live_daoshen_v2.html (v2.1)
ACCOUNT_EQUITY = float(os.environ.get("ALERT_EQUITY", "12000"))
MAX_RISK_USD = float(os.environ.get("ALERT_RISK_USD", "200"))
MAX_POS_PCT = float(os.environ.get("ALERT_MAX_POS_PCT", "45"))
ATR_STOP_FLOOR = float(os.environ.get("ALERT_ATR_FLOOR", "1.2"))
MIN_RVOL = float(os.environ.get("ALERT_MIN_RVOL", "0.8"))

ALPACA_API_KEY = os.environ.get("ALPACA_API_KEY", "").strip()
ALPACA_SECRET_KEY = os.environ.get("ALPACA_SECRET_KEY", "").strip()
ALPACA_FEED = os.environ.get("ALPACA_FEED", "iex").strip().lower() or "iex"

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
GEMINI_VETO_ENABLED = os.environ.get("GEMINI_VETO_ENABLED", "true").strip().lower() not in ("0", "false", "no")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_SERVER = (os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip() or "https://ntfy.sh").rstrip("/")
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "").strip()

BENCHMARKS = ("QQQ", "SPY", "SMH")
USER_AGENT = "stock-structure-report-sentinel/1.0"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else {}


NYSE_HALF_DAYS = {
    "2026-11-27", "2026-12-24",
    "2027-11-26", "2027-12-23",
}

NYSE_HOLIDAYS_2026_2027 = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}


def days_between_iso(from_iso: str, to_iso: str | None) -> int | None:
    if not from_iso or not to_iso:
        return None
    try:
        return (date.fromisoformat(str(to_iso)[:10]) - date.fromisoformat(str(from_iso)[:10])).days
    except Exception:
        return None


def ny_session_gate(now_utc: datetime, extras: dict[str, Any], force: bool = False) -> tuple[bool, str, dict[str, Any]]:
    now_ny = now_utc.astimezone(TZ_NY)
    today_iso = now_ny.date().isoformat()
    mins = now_ny.hour * 60 + now_ny.minute
    close_cutoff = 775 if today_iso in NYSE_HALF_DAYS else 955  # 12:55 ET on half-days, else 15:55 ET
    holidays = set(NYSE_HOLIDAYS_2026_2027) | {
        ev.get("date")
        for ev in ((extras.get("macro") or {}).get("events") or [])
        if ev.get("type") == "HOLIDAY" and ev.get("date")
    }
    is_weekend = now_ny.weekday() >= 5
    is_holiday = today_iso in holidays
    info = {
        "ny_time": now_ny.strftime("%Y-%m-%d %H:%M %Z"),
        "tw_time": now_utc.astimezone(TZ_TW).strftime("%Y-%m-%d %H:%M %Z"),
        "ny_date": today_iso,
        "mins": mins,
        "close_cutoff": close_cutoff,
        "is_trading_day": (not is_weekend) and (not is_holiday),
        "mins_until_window": max(0, 580 - mins),
        "elapsed_rth_min": max(5, min(390, mins - 570)),
    }
    if force:
        return True, "forced", info
    if is_weekend:
        return False, f"weekend ({now_ny.strftime('%a')})", info
    if is_holiday:
        return False, f"US market holiday ({today_iso})", info
    # Check 09:40 ET (580) to 15:55 ET (or 12:55 ET on NYSE half-days)
    if mins < 580:
        return False, f"before RTH+10m window ({now_ny.strftime('%H:%M')} ET)", info
    if mins > close_cutoff:
        return False, f"after RTH alert window ({now_ny.strftime('%H:%M')} ET)", info
    return True, "open_rth", info


# ---------------------------------------------------------------------------
# State (per NY trading date cooldown)
# ---------------------------------------------------------------------------
def load_state(path: Path, ny_date: str) -> dict[str, Any]:
    if path.exists():
        try:
            st = json.loads(path.read_text(encoding="utf-8"))
            if st.get("ny_date") == ny_date and isinstance(st.get("sent"), dict):
                return st
        except Exception:
            pass
    return {"ny_date": ny_date, "sent": {}, "vetoed": {}, "runs": 0}


def save_state(path: Path, state: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        print(f"[warn] unable to save state: {exc}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Market Data (Alpaca Batch Snapshots + 5m Bars)
# ---------------------------------------------------------------------------
def fetch_alpaca_live(symbols: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    if not ALPACA_API_KEY or not ALPACA_SECRET_KEY:
        raise RuntimeError("Missing ALPACA_API_KEY / ALPACA_SECRET_KEY")

    hdrs = {
        "APCA-API-KEY-ID": ALPACA_API_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET_KEY,
    }
    eq_syms = sorted(set(s for s in symbols if s != "VIX") | set(BENCHMARKS))

    # 1. Snapshots
    snap_url = (
        "https://data.alpaca.markets/v2/stocks/snapshots"
        f"?symbols={urllib.parse.quote(','.join(eq_syms))}&feed={urllib.parse.quote(ALPACA_FEED)}"
    )
    snaps = http_json(snap_url, headers=hdrs, timeout=25)

    # 2. Recent 5Min bars (last 45 min) for intraday turn/confirmation
    start_iso = (datetime.now(timezone.utc) - timedelta(minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ")
    bars_url = (
        "https://data.alpaca.markets/v2/stocks/bars"
        f"?symbols={urllib.parse.quote(','.join(eq_syms))}&timeframe=5Min"
        f"&start={urllib.parse.quote(start_iso)}&limit=1000&feed={urllib.parse.quote(ALPACA_FEED)}"
    )
    bars_map: dict[str, list[dict[str, Any]]] = {}
    try:
        bars_resp = http_json(bars_url, headers=hdrs, timeout=25)
        raw_bars = bars_resp.get("bars") or {}
        if isinstance(raw_bars, dict):
            bars_map = raw_bars
    except Exception as exc:
        print(f"[warn] 5Min bars fetch failed (continuing with snapshots): {exc}", file=sys.stderr)

    return snaps if isinstance(snaps, dict) else {}, bars_map


def _ts_ny_date(iso_ts: Any) -> str | None:
    if not iso_ts or not isinstance(iso_ts, str):
        return None
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return dt.astimezone(TZ_NY).date().isoformat()
    except Exception:
        return str(iso_ts)[:10] if len(str(iso_ts)) >= 10 else None


def _is_rth_bar_today(iso_ts: Any, ny_today: str) -> bool:
    if not iso_ts or not isinstance(iso_ts, str):
        return False
    try:
        dt_ny = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone(TZ_NY)
        if dt_ny.date().isoformat() != ny_today:
            return False
        mins = dt_ny.hour * 60 + dt_ny.minute
        return 570 <= mins < 960
    except Exception:
        return True


def parse_live_quote(
    sym: str,
    snap: dict[str, Any] | None,
    bars: list[dict[str, Any]] | None,
    ex_item: dict[str, Any],
    elapsed_rth_min: int,
    fallback_px: float | None,
    ny_today: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "price": fallback_px,
        "prev_close": None,
        "day_pct": None,
        "m5_pct": None,
        "m15_pct": None,
        "last_bar_green": None,
        "last_bar_drop_pct": None,
        "rvol": None,
        "rvol_live": False,
        "daily_vol": None,
        "has_today_trade": False,
    }
    if not snap:
        return out

    lt = snap.get("latestTrade") or {}
    db = snap.get("dailyBar") or {}
    pdb = snap.get("prevDailyBar") or {}

    lt_date = _ts_ny_date(lt.get("t"))
    db_date = _ts_ny_date(db.get("t"))
    is_today_db = (ny_today is None) or (db_date == ny_today)
    has_today_trade = (ny_today is None) or (lt_date == ny_today) or (db_date == ny_today)
    out["has_today_trade"] = has_today_trade

    px = lt.get("p") or (db.get("c") if is_today_db else None) or fallback_px
    # If dailyBar hasn't rolled to today yet, dailyBar.c IS the prior session's close!
    prev_c = pdb.get("c") if is_today_db else (db.get("c") or pdb.get("c"))
    if px:
        px = float(px)
        out["price"] = px
    if prev_c:
        prev_c = float(prev_c)
        out["prev_close"] = prev_c
        if px and prev_c > 0:
            out["day_pct"] = round((px / prev_c - 1.0) * 100.0, 2)

    daily_vol = float(db.get("v") or 0) if is_today_db else 0.0
    prev_daily_vol = float(pdb.get("v") or 0) if is_today_db else float(db.get("v") or 0)
    out["daily_vol"] = daily_vol if daily_vol > 0 else None

    avg20 = ex_item.get("avg_vol_20d")
    last_vol = ex_item.get("last_vol")
    if daily_vol > 0 and avg20 and float(avg20) > 0:
        proj = daily_vol * (390.0 / max(5.0, float(elapsed_rth_min)))
        if ALPACA_FEED == "iex" and prev_daily_vol > 0 and last_vol and (float(last_vol) / prev_daily_vol) > 2.5:
            scale = min(60.0, float(last_vol) / prev_daily_vol)
            proj *= scale
        out["rvol"] = round(proj / float(avg20), 2)
        out["rvol_live"] = True
    elif last_vol and avg20 and float(avg20) > 0:
        out["rvol"] = round(float(last_vol) / float(avg20), 2)

    # 5m & 15m momentum from today's RTH 5Min bars (exclude thin pre-market bars when ny_today is known)
    eff_bars = [b for b in (bars or []) if _is_rth_bar_today(b.get("t"), ny_today)] if ny_today else (bars or [])
    if eff_bars and px and px > 0:
        last_b = eff_bars[-1]
        lo, lc = float(last_b.get("o") or px), float(last_b.get("c") or px)
        out["last_bar_green"] = lc >= lo
        out["last_bar_drop_pct"] = round((lc / lo - 1.0) * 100.0, 2) if lo > 0 else 0.0
        ref5 = float(eff_bars[-2].get("c") or 0) if len(eff_bars) >= 2 else lo
        if ref5 > 0:
            out["m5_pct"] = round((px / ref5 - 1.0) * 100.0, 2)
        ref15_idx = max(0, len(eff_bars) - 4)
        ref15 = float(eff_bars[ref15_idx].get("c") or eff_bars[ref15_idx].get("o") or 0)
        if ref15 > 0:
            out["m15_pct"] = round((px / ref15 - 1.0) * 100.0, 2)

    return out


# ---------------------------------------------------------------------------
# Position Sizing (v2.1 default: 12000 / 200 / 45 + 1.2x ATR floor)
# ---------------------------------------------------------------------------
def compute_size(px: float, raw_stop: float | None, atr14: float | None) -> dict[str, Any]:
    if px <= 0 or raw_stop is None or raw_stop <= 0:
        return {"valid": False}
    stop_px = raw_stop
    widened = False
    if atr14 and atr14 > 0 and (px - raw_stop) < ATR_STOP_FLOOR * atr14:
        stop_px = max(0.01, px - ATR_STOP_FLOOR * atr14)
        widened = True
    if px <= stop_px:
        return {"valid": False}

    risk_ps = px - stop_px
    raw_sh = int(math.floor(MAX_RISK_USD / risk_ps))
    cap_amt = ACCOUNT_EQUITY * (MAX_POS_PCT / 100.0)
    cap_sh = int(math.floor(cap_amt / px))
    shares = max(0, min(raw_sh, cap_sh))
    amt = shares * px
    pct = (amt / ACCOUNT_EQUITY) * 100.0
    return {
        "valid": shares > 0,
        "shares": shares,
        "amt": round(amt, 0),
        "pct": round(pct, 1),
        "capped": raw_sh > cap_sh and cap_sh > 0,
        "stop_px": round(stop_px, 2),
        "raw_stop_px": round(raw_stop, 2),
        "widened": widened,
        "actual_risk": round(shares * risk_ps, 0),
    }


# ---------------------------------------------------------------------------
# Candidate Evaluation & Intraday Confirmation
# ---------------------------------------------------------------------------
def evaluate_candidates(
    daoshen: dict[str, Any],
    struct_data: dict[str, Any],
    extras: dict[str, Any],
    snaps: dict[str, dict[str, Any]],
    bars_map: dict[str, list[dict[str, Any]]],
    sess_info: dict[str, Any],
    dry_mock: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    d_syms = daoshen.get("symbols") or {}
    s_syms = struct_data.get("symbols") or {}
    e_syms = extras.get("symbols") or {}

    elapsed = int(sess_info["elapsed_rth_min"])
    ny_today = sess_info["ny_date"]
    ny_check_date = None if dry_mock else ny_today
    qqq_live = parse_live_quote("QQQ", snaps.get("QQQ"), bars_map.get("QQQ"), {}, elapsed, None, ny_check_date)
    spy_live = parse_live_quote("SPY", snaps.get("SPY"), bars_map.get("SPY"), {}, elapsed, None, ny_check_date)
    upcoming_events: list[str] = []
    for ev in ((extras.get("macro") or {}).get("events") or []):
        d_left = days_between_iso(ny_today, ev.get("date"))
        if d_left is None:
            d_left = ev.get("days_away")
        if d_left is not None and 0 <= int(d_left) <= 3:
            upcoming_events.append(f"{ev['type']}({str(ev.get('date') or '')[5:]},D-{int(d_left)})")

    market_ctx = {
        "qqq_px": qqq_live["price"],
        "qqq_day_pct": qqq_live["day_pct"],
        "qqq_m15": qqq_live["m15_pct"],
        "spy_day_pct": spy_live["day_pct"],
        "macro_us10y": ((extras.get("macro") or {}).get("us10y") or {}).get("value"),
        "macro_vix": ((extras.get("macro") or {}).get("vix") or {}).get("value"),
        "macro_brent": ((extras.get("macro") or {}).get("brent") or {}).get("value"),
        "thermo_bull_pct": (extras.get("thermometer") or {}).get("latest_bull_pct"),
        "recommended_max_lev": (extras.get("thermometer") or {}).get("recommended_max_leverage"),
        "upcoming_events": upcoming_events,
    }

    buy_alerts: list[dict[str, Any]] = []
    stop_alerts: list[dict[str, Any]] = []

    for t in sorted(set(d_syms.keys()) | set(s_syms.keys())):
        if t == "VIX":
            continue
        di = d_syms.get(t) or {}
        si = s_syms.get(t) or {}
        ex = e_syms.get(t) or {}
        if not di:
            continue

        bucket = di.get("bucket") or "chop_wait"
        if bucket not in ("bull_entry", "turnaround_watch", "bull_extended"):
            continue

        plan = di.get("plan") or {}
        e_lo = plan.get("entry_low")
        e_hi = plan.get("entry_high")
        c_in = plan.get("chart_entry")
        c_stop = plan.get("chart_stop")
        c_tgt = plan.get("chart_target")
        c_tgt2 = plan.get("target2")

        sup = si.get("support")
        res = si.get("resistance")
        invalid = (float(sup) * 0.99) if sup is not None else None
        buy_hi_s = (float(sup) * 1.015) if sup is not None else None

        m1d = di.get("m1d") or {}
        boss1d = (m1d.get("boss") or {}).get("code") or "na"
        align1d = m1d.get("align") or ""
        atr14 = ex.get("atr14") or m1d.get("atr")

        fallback_px = di.get("price") or si.get("price")
        lq = parse_live_quote(
            t, snaps.get(t), bars_map.get(t), ex, elapsed,
            float(fallback_px) if fallback_px else None, ny_check_date
        )
        px = lq["price"]
        if not px or px <= 0:
            continue
        if (not dry_mock) and (not lq["has_today_trade"]):
            # Do not fire intraday alerts on tickers with zero trades today
            continue

        # Hard blocks (v2.1 parity)
        is_daily_bear = (boss1d == "bear") or (align1d == "三刀空排")
        is_struct_broken = bool(si.get("breakdown")) or (sup is not None and px < float(sup))
        is_long_plan = c_stop is not None and c_tgt is not None and float(c_tgt) > float(c_stop)
        # Original plan stop for intraday breakdown detection (independent of px > c_stop)
        plan_stop = float(c_stop) if is_long_plan else invalid
        raw_stop = float(c_stop) if (is_long_plan and float(c_stop) < px) else invalid
        tgt_px = float(c_tgt) if (is_long_plan and float(c_tgt) > float(c_stop)) else (float(res) if res else None)
        swing_cands = [
            float(x) for x in (c_tgt, c_tgt2, res)
            if x is not None and (not is_long_plan or float(x) > float(c_stop))
        ]
        swing_tgt = max(swing_cands) if swing_cands else tgt_px

        # Detect intraday stop break on previously clean bull_entry/turnaround_watch
        prev_ref_px = float(di.get("price")) if di.get("price") is not None else px
        if (
            bucket in ("bull_entry", "turnaround_watch")
            and not is_daily_bear
            and plan_stop is not None
            and px < plan_stop
            and prev_ref_px >= plan_stop
        ):
            stop_alerts.append(
                {
                    "ticker": t,
                    "tier": "STOP_ALERT",
                    "price": round(px, 2),
                    "day_pct": lq["day_pct"],
                    "stop_px": round(plan_stop, 2),
                    "bucket": bucket,
                    "sector": ex.get("sector") or "其他",
                    "reason": f"盤中跌破關鍵防守 {plan_stop:.2f}（昨收 {di.get('price')}），避免盲接",
                }
            )
            continue

        orig_rr = None
        if tgt_px and raw_stop and px > raw_stop and tgt_px > px:
            orig_rr = round((tgt_px - px) / (px - raw_stop), 2)

        size = compute_size(px, raw_stop, float(atr14) if atr14 else None)
        eff_stop = size.get("stop_px") if size.get("valid") else raw_stop
        eff_tgt_for_rr = swing_tgt if size.get("widened") else tgt_px
        live_rr = None
        if eff_tgt_for_rr and eff_stop and px > eff_stop and eff_tgt_for_rr > px:
            live_rr = round((eff_tgt_for_rr - px) / (px - eff_stop), 2)

        # Hard skip for buy confirmation (both original 60m R:R >= 1.0 and post-widening swing R:R >= 1.0)
        if is_daily_bear or is_struct_broken:
            continue
        if orig_rr is not None and orig_rr < 1.0:
            continue
        if live_rr is None or live_rr < 1.0:
            continue
        if not size.get("valid"):
            continue

        # Price zone trigger check
        in_dao_zone = (e_lo is not None and e_hi is not None) and (float(e_lo) * 0.996 <= px <= float(e_hi) * 1.004)
        in_struct_zone = (sup is not None and buy_hi_s is not None) and (float(sup) <= px <= buy_hi_s)
        breakout_hit = (
            bucket == "turnaround_watch"
            and c_in is not None
            and px >= float(c_in)
            and "三顧茅廬" in (di.get("primary_tag") or "")
        )
        pullback_hit = (
            bucket == "bull_extended"
            and e_hi is not None
            and e_lo is not None
            and (float(e_lo) * 0.995 <= px <= float(e_hi))
        )

        triggered_by = ""
        if in_dao_zone and in_struct_zone:
            triggered_by = "雙重買區共振"
        elif in_dao_zone:
            triggered_by = "進入刀神買區"
        elif in_struct_zone:
            triggered_by = "進入結構接區"
        elif breakout_hit:
            triggered_by = "三顧茅廬突破觸發"
        elif pullback_hit:
            triggered_by = "噴高股拉回小藍區"

        if not triggered_by:
            continue

        # Intraday confirmation checklist (falling-knife & volume guard)
        if dry_mock:
            mom_ok = True
            rvol_ok = True
            rel_ok = True
            qqq_ok = True
        else:
            m5 = lq["m5_pct"]
            m15 = lq["m15_pct"]
            drop_ok = lq["last_bar_drop_pct"] is None or lq["last_bar_drop_pct"] > -0.5
            mom_ok = drop_ok and (
                (m5 is not None and m5 >= 0.05)
                or (m15 is not None and m15 >= 0.10)
                or bool(lq["last_bar_green"])
            )
            rvol_ok = (lq["rvol"] is None) or (lq["rvol"] >= MIN_RVOL)
            qqq_m15 = qqq_live["m15_pct"]
            qqq_ok = (qqq_m15 is None) or (qqq_m15 > -0.6)
            rel_ok = (qqq_m15 is None) or (m15 is None) or (m15 >= qqq_m15 - 0.15)

        if not (mom_ok and rvol_ok and (qqq_ok or rel_ok)):
            continue

        # Soft warnings (do NOT block)
        warnings: list[str] = []
        hist = ex.get("hist") or {}
        if hist.get("n") and int(hist["n"]) >= 8:
            lows = []
            if hist.get("d3_win") is not None and float(hist["d3_win"]) < 45:
                lows.append(f"3d:{hist['d3_win']}%")
            if hist.get("d5_win") is not None and float(hist["d5_win"]) < 45:
                lows.append(f"5d:{hist['d5_win']}%")
            if lows:
                warnings.append(f"歷史勝率偏低({'·'.join(lows)}, n={hist['n']})")

        earn = ex.get("earnings") or {}
        earn_days = days_between_iso(ny_today, earn.get("date"))
        if earn_days is None:
            earn_days = earn.get("days_away")
        if earn_days is not None and 0 <= int(earn_days) <= 7:
            warnings.append(f"財報倒數 {int(earn_days)} 天 ({earn.get('date')})")

        u10 = market_ctx["macro_us10y"]
        if u10 is not None and float(u10) >= 5.0:
            warnings.append(f"US10Y {u10}%≥5%紅警")
        elif u10 is not None and float(u10) >= 4.75:
            warnings.append(f"US10Y {u10}%逼近警戒")

        if market_ctx["upcoming_events"]:
            warnings.append("近期大事：" + "、".join(market_ctx["upcoming_events"]))

        if size.get("widened"):
            warnings.append(f"已套用1.2×ATR防洗(原損{size['raw_stop_px']}→{size['stop_px']})")

        buy_alerts.append(
            {
                "ticker": t,
                "tier": "BUY_CONFIRMED",
                "bucket": bucket,
                "sector": ex.get("sector") or "其他",
                "triggered_by": triggered_by,
                "price": round(px, 2),
                "day_pct": lq["day_pct"],
                "m5_pct": lq["m5_pct"],
                "m15_pct": lq["m15_pct"],
                "rvol": lq["rvol"],
                "rvol_live": lq["rvol_live"],
                "rs5d_vs_qqq": ex.get("rs5d_vs_qqq"),
                "entry_low": e_lo,
                "entry_high": e_hi,
                "support": sup,
                "stop_px": size["stop_px"],
                "target_px": round(tgt_px, 2) if tgt_px else None,
                "swing_target_px": round(swing_tgt, 2) if swing_tgt else None,
                "orig_rr": orig_rr,
                "live_rr": live_rr,
                "shares": size["shares"],
                "amt": size["amt"],
                "pct": size["pct"],
                "actual_risk": size["actual_risk"],
                "capped": size["capped"],
                "primary_tag": di.get("primary_tag") or "",
                "boss60": ((di.get("m60") or {}).get("boss") or {}).get("code"),
                "boss1d": boss1d,
                "align1d": align1d,
                "warnings": warnings,
                "ai_review": None,
            }
        )

    buy_alerts.sort(key=lambda x: (-(x["triggered_by"] == "雙重買區共振"), -(x["live_rr"] or 0), x["ticker"]))
    return buy_alerts, stop_alerts, market_ctx


# ---------------------------------------------------------------------------
# Optional Gemini AI Secondary Review
# ---------------------------------------------------------------------------
def run_gemini_review(candidate: dict[str, Any], market_ctx: dict[str, Any]) -> dict[str, Any] | None:
    if not GEMINI_API_KEY:
        return None
    prompt = (
        "你是嚴謹的美股波段交易風控助理。以下是已通過量化條件的盤中到價候選標的與當下大盤環境。\n"
        "請用繁體中文評估是否值得通知使用者進場試單，並嚴格只回傳 JSON（不要 Markdown 圍欄）：\n"
        '{"verdict":"PASS 或 CAUTION 或 SKIP","reason":"不超過60字的白話風險與進場重點"}\n\n'
        "原則：\n"
        "- 若明顯逆大盤、財報 <=2 天、或總經紅警疊加弱勢板塊，優先給 CAUTION 或 SKIP。\n"
        "- 若結構完整、R:R>=1.5、有量止跌，給 PASS。\n\n"
        f"候選標的：{json.dumps(candidate, ensure_ascii=False)}\n"
        f"大盤與總經：{json.dumps(market_ctx, ensure_ascii=False)}"
    )
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(GEMINI_MODEL)}"
        ":generateContent"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 256,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    try:
        resp = http_json(
            url,
            method="POST",
            headers={"x-goog-api-key": GEMINI_API_KEY},
            payload=payload,
            timeout=20,
        )
        parts = (((resp.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
        text = ""
        for p in parts:
            if isinstance(p, dict) and not p.get("thought") and p.get("text"):
                text = str(p["text"]).strip()
                break
        if not text and parts and isinstance(parts[0], dict):
            text = str(parts[0].get("text") or "").strip()
        if text.startswith("```"):
            text = text.strip("`").replace("json\n", "", 1).strip()
        obj = json.loads(text)
        verdict = str(obj.get("verdict") or "CAUTION").upper().strip()
        if verdict not in ("PASS", "CAUTION", "SKIP"):
            verdict = "CAUTION"
        return {
            "verdict": verdict,
            "reason": str(obj.get("reason") or "").strip()[:120],
            "model": GEMINI_MODEL,
        }
    except Exception as exc:
        print(f"[warn] Gemini review failed for {candidate['ticker']}: {type(exc).__name__}", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Formatting & Multi-Channel Delivery (Telegram / Discord / ntfy)
# ---------------------------------------------------------------------------
def format_buy_message(c: dict[str, Any], market_ctx: dict[str, Any], sess_info: dict[str, Any]) -> tuple[str, str]:
    ai = c.get("ai_review")
    v_icon = "🟢"
    v_tag = "純量化確認"
    if ai:
        if ai["verdict"] == "PASS":
            v_icon, v_tag = "🟢", "Gemini: PASS"
        elif ai["verdict"] == "CAUTION":
            v_icon, v_tag = "🟡", "Gemini: CAUTION"
        else:
            v_icon, v_tag = "⚪", "Gemini: SKIP"

    title = f"{v_icon} [{c['triggered_by']}] {c['ticker']} ${c['price']:.2f}"
    m5_txt = f"{c['m5_pct']:+.2f}%" if c.get("m5_pct") is not None else "—"
    m15_txt = f"{c['m15_pct']:+.2f}%" if c.get("m15_pct") is not None else "—"
    rv_txt = f"{c['rvol']:.1f}x" if c.get("rvol") is not None else "—"
    day_txt = f"{c['day_pct']:+.2f}%" if c.get("day_pct") is not None else "—"
    zone_txt = f"{c['entry_low']}–{c['entry_high']}" if (c.get("entry_low") and c.get("entry_high")) else str(c.get("support") or "—")
    sw_tgt = c.get("swing_target_px")
    tgt_txt = (
        f"{c['target_px']} (波段{sw_tgt})"
        if (sw_tgt and c.get("target_px") and float(sw_tgt) > float(c["target_px"]) * 1.005)
        else str(c.get("target_px") or "—")
    )

    lines = [
        f"{title} ({day_txt}) · {c['sector']} · {v_tag}",
        f"確認：5m {m5_txt} / 15m {m15_txt} · RVOL {rv_txt} · R:R 1:{c['live_rr']}",
        f"買區：{zone_txt} ｜ 防守：{c['stop_px']} ｜ 目標：{tgt_txt}",
        f"試算({int(ACCOUNT_EQUITY)}/{int(MAX_RISK_USD)}/{int(MAX_POS_PCT)}%)：{c['shares']}股 · ${int(c['amt']):,} ({c['pct']}%) · 風險${int(c['actual_risk'])}{' [上限]' if c.get('capped') else ''}",
    ]
    if market_ctx.get("qqq_day_pct") is not None:
        lines.append(
            f"大盤：QQQ {market_ctx['qqq_day_pct']:+.2f}% · 60m溫度計 {market_ctx.get('thermo_bull_pct')}% (建議≤{market_ctx.get('recommended_max_lev')}x)"
        )
    if c.get("warnings"):
        lines.append("提醒：" + " ｜ ".join(c["warnings"]))
    if ai and ai.get("reason"):
        lines.append(f"AI複核：{ai['reason']}")
    lines.append(f"時間：{sess_info['tw_time']} ｜ https://weiwu123.github.io/stock-structure-report/live_daoshen_v2.html")
    return title, "\n".join(lines)


def format_stop_message(s: dict[str, Any], sess_info: dict[str, Any]) -> tuple[str, str]:
    title = f"🔴 [破位警戒] {s['ticker']} ${s['price']:.2f}"
    body = "\n".join(
        [
            title,
            s["reason"],
            f"板塊：{s['sector']} ｜ 時間：{sess_info['tw_time']}",
            "雷達：https://weiwu123.github.io/stock-structure-report/live_daoshen_v2.html",
        ]
    )
    return title, body


def send_notifications(title: str, body: str, priority: str = "high") -> list[str]:
    delivered: list[str] = []

    # 1. Telegram (recommended primary — rock-solid iOS/Android background push)
    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
            http_json(
                url,
                method="POST",
                payload={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "text": body,
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
            delivered.append("telegram")
        except Exception as exc:
            print(f"[warn] Telegram send failed: {exc}", file=sys.stderr)

    # 2. Discord Webhook
    if DISCORD_WEBHOOK_URL:
        try:
            http_json(
                DISCORD_WEBHOOK_URL,
                method="POST",
                payload={"content": body},
                timeout=15,
            )
            delivered.append("discord")
        except Exception as exc:
            print(f"[warn] Discord send failed: {exc}", file=sys.stderr)

    # 3. ntfy (JSON POST supports native UTF-8 Chinese titles & emojis cleanly)
    if NTFY_TOPIC:
        try:
            ntfy_hdrs: dict[str, str] = {}
            if NTFY_TOKEN:
                ntfy_hdrs["Authorization"] = f"Bearer {NTFY_TOKEN}"
            ntfy_payload = {
                "topic": NTFY_TOPIC,
                "title": title,
                "message": body,
                "priority": 4 if priority == "high" else 3,
                "tags": ["chart_with_upwards_trend" if "破位" not in title else "warning"],
            }
            http_json(NTFY_SERVER, method="POST", headers=ntfy_hdrs, payload=ntfy_payload, timeout=15)
            delivered.append("ntfy")
        except Exception as exc:
            print(f"[warn] ntfy send failed: {exc}", file=sys.stderr)

    return delivered


def write_job_summary(md: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(md + "\n")
    except Exception:
        pass


def run_single_cycle(
    daoshen: dict[str, Any],
    struct_data: dict[str, Any],
    extras: dict[str, Any],
    sess_info: dict[str, Any],
    state: dict[str, Any],
    state_path: Path,
    dry_run: bool,
    mock_from_close: bool,
    summary_lines: list[str],
) -> int:
    state["runs"] = int(state.get("runs", 0)) + 1
    symbols = sorted(set((daoshen.get("symbols") or {}).keys()) | set((struct_data.get("symbols") or {}).keys()))
    if mock_from_close:
        snaps, bars_map = {}, {}
        print("[sentinel] Using --mock-from-close mode (no live Alpaca calls).", flush=True)
    else:
        snaps, bars_map = fetch_alpaca_live(symbols)

    buy_alerts, stop_alerts, market_ctx = evaluate_candidates(
        daoshen, struct_data, extras, snaps, bars_map, sess_info, dry_mock=mock_from_close
    )

    channels_cfg = [
        name
        for name, enabled in (
            ("telegram", bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)),
            ("discord", bool(DISCORD_WEBHOOK_URL)),
            ("ntfy", bool(NTFY_TOPIC)),
        )
        if enabled
    ]
    print(
        f"[sentinel] {sess_info['ny_time']} | candidates: buy={len(buy_alerts)}, stop={len(stop_alerts)} "
        f"| gemini={'ON (' + GEMINI_MODEL + ')' if GEMINI_API_KEY else 'OFF'} | channels={channels_cfg or ['NONE']}",
        flush=True,
    )
    summary_lines.append(
        f"- `{sess_info['ny_time']}` (`{sess_info['tw_time']}`): buy=**{len(buy_alerts)}**, stop=**{len(stop_alerts)}**, QQQ=`{market_ctx.get('qqq_day_pct')}%`"
    )

    sent_now = 0
    for c in buy_alerts:
        key = f"BUY:{c['ticker']}"
        if key in state["sent"]:
            print(f"  [cooldown] {c['ticker']} already alerted today.", flush=True)
            continue
        if key in state["vetoed"]:
            print(f"  [vetoed] {c['ticker']} already vetoed by Gemini today.", flush=True)
            continue

        if GEMINI_API_KEY and not dry_run:
            c["ai_review"] = run_gemini_review(c, market_ctx)
            if c["ai_review"] and c["ai_review"]["verdict"] == "SKIP" and GEMINI_VETO_ENABLED:
                state["vetoed"][key] = {"time": sess_info["ny_time"], "reason": c["ai_review"]["reason"]}
                summary_lines.append(f"  - ⏭️ **{c['ticker']}** vetoed by Gemini: {c['ai_review']['reason']}")
                print(f"  [gemini-skip] {c['ticker']}: {c['ai_review']['reason']}", flush=True)
                continue

        title, body = format_buy_message(c, market_ctx, sess_info)
        print("---- ALERT ----\n" + body + "\n---------------", flush=True)
        summary_lines.append(f"\n### {title}\n```\n{body}\n```")

        if not dry_run:
            delivered = send_notifications(title, body, priority="high")
            if delivered:
                state["sent"][key] = {"time": sess_info["ny_time"], "via": delivered, "price": c["price"]}
                sent_now += 1
            else:
                print(f"  [warn] No channel delivered for {c['ticker']} (check secrets).", flush=True)

    for s in stop_alerts:
        key = f"STOP:{s['ticker']}"
        if key in state["sent"]:
            continue
        title, body = format_stop_message(s, sess_info)
        print("---- STOP ALERT ----\n" + body + "\n--------------------", flush=True)
        summary_lines.append(f"\n### {title}\n```\n{body}\n```")
        if not dry_run:
            delivered = send_notifications(title, body, priority="high")
            if delivered:
                state["sent"][key] = {"time": sess_info["ny_time"], "via": delivered, "price": s["price"]}
                sent_now += 1

    if not dry_run:
        save_state(state_path, state)
    return sent_now


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="Intraday v2.1 price-arrival confirmation sentinel")
    ap.add_argument("--force", action="store_true", help="Run outside RTH+10m window")
    ap.add_argument("--dry-run", action="store_true", help="Evaluate and print alerts without sending notifications")
    ap.add_argument("--mock-from-close", action="store_true", help="Use close prices from JSONs instead of Alpaca API")
    ap.add_argument("--state-file", default=str(DEFAULT_STATE_FILE))
    ap.add_argument("--test-notify", action="store_true", help="Send a single connectivity test message to configured channels")
    ap.add_argument("--watch-minutes", type=int, default=0, help="Keep polling during open RTH up to N minutes (absorbs CI cron queue lag)")
    ap.add_argument("--interval-sec", type=int, default=600, help="Polling interval in seconds when --watch-minutes > 0")
    ap.add_argument("--preopen-wait-minutes", type=int, default=95, help="If started within N minutes before 09:40 ET on a trading day, wait for open")
    args = ap.parse_args()

    now_utc = datetime.now(timezone.utc)
    if args.test_notify:
        t = "✅ 雷達 v2.1 哨兵連線測試"
        b = f"{t}\n台北時間：{now_utc.astimezone(TZ_TW).strftime('%Y-%m-%d %H:%M')}\n若你收到此訊息，代表盤中自動通知通道設定成功！"
        sent = send_notifications(t, b, priority="default")
        print(f"[sentinel] test-notify delivered to: {sent or 'NONE (no secrets configured)'}")
        return

    daoshen = load_json(DAOSHEN_JSON)
    struct_data = load_json(STRUCTURE_JSON)
    extras = load_json(EXTRAS_JSON)

    if not args.mock_from_close and not (ALPACA_API_KEY and ALPACA_SECRET_KEY):
        print("[sentinel] ALPACA keys missing; exiting cleanly without sending alerts.")
        write_job_summary("Missing `ALPACA_API_KEY` / `ALPACA_SECRET_KEY`.")
        return

    watch_min = max(0, int(args.watch_minutes))
    interval_sec = max(60, int(args.interval_sec))
    deadline = time.monotonic() + watch_min * 60

    ok, reason, sess_info = ny_session_gate(now_utc, extras, force=args.force or args.mock_from_close)
    if not ok:
        wait_m = int(sess_info.get("mins_until_window", 0))
        can_standby = (
            watch_min > 0
            and bool(sess_info.get("is_trading_day"))
            and 0 < wait_m <= max(0, int(args.preopen_wait_minutes))
            and (time.monotonic() + wait_m * 60 + 60) < deadline
        )
        if can_standby:
            print(
                f"[sentinel] Pre-open standby ({sess_info['ny_time']}): waiting ~{wait_m}m for 09:40 ET RTH window...",
                flush=True,
            )
            while time.monotonic() < deadline:
                time.sleep(30)
                now_utc = datetime.now(timezone.utc)
                ok, reason, sess_info = ny_session_gate(now_utc, extras, force=False)
                if ok or int(sess_info.get("mins", 0)) > int(sess_info.get("close_cutoff", 955)):
                    break
        if not ok:
            msg = f"[sentinel] Skip ({reason}) | NY={sess_info['ny_time']} | TW={sess_info['tw_time']}"
            print(msg)
            write_job_summary(f"Skipped: `{reason}` (`{sess_info['ny_time']}` / `{sess_info['tw_time']}`)")
            return

    channels_cfg = [
        name
        for name, enabled in (
            ("telegram", bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)),
            ("discord", bool(DISCORD_WEBHOOK_URL)),
            ("ntfy", bool(NTFY_TOPIC)),
        )
        if enabled
    ]
    summary_lines = [
        f"## Intraday Sentinel (`{sess_info['ny_date']}`)",
        f"- Mode: `{'DRY-RUN' if args.dry_run else 'LIVE'}` · Watch: `{watch_min}m` · Gemini: `{'ON (' + GEMINI_MODEL + ')' if GEMINI_API_KEY else 'OFF'}` · Channels: `{', '.join(channels_cfg) if channels_cfg else 'NONE'}`",
        "",
    ]

    state_path = Path(args.state_file)
    state = load_state(state_path, sess_info["ny_date"])
    total_sent = 0
    cycles = 0

    while True:
        cycles += 1
        try:
            sent_now = run_single_cycle(
                daoshen=daoshen,
                struct_data=struct_data,
                extras=extras,
                sess_info=sess_info,
                state=state,
                state_path=state_path,
                dry_run=args.dry_run,
                mock_from_close=args.mock_from_close,
                summary_lines=summary_lines,
            )
            total_sent += sent_now
        except Exception as exc:
            if watch_min <= 0:
                raise
            print(f"[warn] cycle {cycles} transient error ({type(exc).__name__}): {exc}", file=sys.stderr, flush=True)

        if watch_min <= 0 or args.force or args.mock_from_close:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 60:
            break
        sleep_s = min(interval_sec, max(30, int(remaining)))
        time.sleep(sleep_s)
        now_utc = datetime.now(timezone.utc)
        ok, reason, sess_info = ny_session_gate(now_utc, extras, force=False)
        if not ok:
            print(f"[sentinel] RTH window closed ({reason}); ending watch loop cleanly.", flush=True)
            break
        if state.get("ny_date") != sess_info["ny_date"]:
            state = load_state(state_path, sess_info["ny_date"])

    write_job_summary("\n".join(summary_lines))
    print(f"[sentinel] Done. cycles={cycles} total_sent={total_sent}", flush=True)


if __name__ == "__main__":
    main()
