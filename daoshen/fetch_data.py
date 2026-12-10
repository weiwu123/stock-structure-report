#!/usr/bin/env python3
"""
跨平台市場資料下載器 v2（支援 Alpaca API + yfinance + Yahoo v8 自動備援）
- 當環境變數有 ALPACA_API_KEY / ALPACA_SECRET_KEY（GitHub Actions 已有設定）：
  對 52 檔美股優先走 Alpaca Market Data API（1Day + 1Hour，穩定不受 Yahoo 限流），
  失敗時自動退回 yfinance / Yahoo v8；VIX 走 yfinance / Yahoo v8。
- 本機無 Alpaca 金鑰時：自動走 Yahoo v8 / yfinance。
輸出統一格式 JSON 至 daoshen/data/{TICKER}_1d.json 與 {TICKER}_60m.json。
"""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

TICKERS = [
    "AAOI", "AAPL", "AMD", "AMZN", "ANT", "ARM", "AVGO", "CRDO", "CRWD", "CRWV", "CSCO",
    "FIG", "GOOG", "GOOGL", "HPE", "INTC", "IONQ", "MSFT", "MU", "MXL", "NBIS",
    "NET", "NOK", "NOW", "NU", "NVDA", "NVTS", "OKLO", "ONDS", "ORCL", "PLTR",
    "QCOM", "QQQM", "RCAT", "RGTI", "SIMO", "SMH", "SMR", "SNOW", "SOFI", "SOXL",
    "SPCX", "TSLA", "TSM", "UUUU", "VIX", "VOO", "ANET", "DELL", "IBM", "MRVL",
    "QBTS", "VST", "ZS",
]

SYMBOL_MAP = {"VIX": "^VIX"}
ALPACA_API_KEY = os.environ.get("ALPACA_API_KEY", "").strip()
ALPACA_SECRET_KEY = os.environ.get("ALPACA_SECRET_KEY", "").strip()
ALPACA_BARS_URL = "https://data.alpaca.markets/v2/stocks/{symbol}/bars"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


def _http_get_text(url: str, headers: dict[str, str], timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except (ssl.SSLError, urllib.error.URLError) as exc:
        if sys.platform.startswith("win") and "CERTIFICATE_VERIFY_FAILED" in str(exc):
            cmd = ["curl.exe", "-fsSL", "--max-time", str(timeout)]
            for k, v in headers.items():
                cmd += ["-H", f"{k}: {v}"]
            cmd.append(url)
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=True)
            return proc.stdout
        raise


def _bars_to_yahoo_schema(ts_list: list[int], o: list, h: list, l: list, c: list, v: list) -> str:
    payload = {
        "chart": {
            "result": [
                {
                    "timestamp": ts_list,
                    "indicators": {
                        "quote": [
                            {
                                "open": o,
                                "high": h,
                                "low": l,
                                "close": c,
                                "volume": v,
                            }
                        ]
                    },
                }
            ]
        }
    }
    return json.dumps(payload, separators=(",", ":"))


def fetch_alpaca_chart(ticker: str, timeframe: str, days_back: int) -> str:
    if not ALPACA_API_KEY or not ALPACA_SECRET_KEY:
        raise RuntimeError("Alpaca credentials not set")
    headers = {
        "APCA-API-KEY-ID": ALPACA_API_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET_KEY,
        "User-Agent": USER_AGENT,
    }
    start_iso = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime("%Y-%m-%dT00:00:00Z")
    end_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT23:59:59Z")

    all_bars: list[dict] = []
    page_token: str | None = None
    for _ in range(12):  # pagination safety cap
        q = {
            "timeframe": timeframe,
            "start": start_iso,
            "end": end_iso,
            "adjustment": "all",
            "feed": "iex",
            "limit": 10000,
            "sort": "asc",
        }
        if page_token:
            q["page_token"] = page_token
        url = ALPACA_BARS_URL.format(symbol=urllib.parse.quote(ticker)) + "?" + urllib.parse.urlencode(q)
        raw = json.loads(_http_get_text(url, headers=headers, timeout=30))
        bars = raw.get("bars") or []
        all_bars.extend(bars)
        page_token = raw.get("next_page_token")
        if not page_token:
            break

    if not all_bars:
        raise ValueError(f"Alpaca returned 0 bars for {ticker} ({timeframe})")

    import pandas as pd  # local import so stdlib helpers stay lightweight

    df = pd.DataFrame(all_bars)
    dt_utc = pd.to_datetime(df["t"], utc=True)
    if timeframe == "1Hour":
        # Keep regular trading session bars (09:00–15:59 America/New_York)
        dt_ny = dt_utc.dt.tz_convert("America/New_York")
        mask = (dt_ny.dt.hour >= 9) & (dt_ny.dt.hour <= 15)
        df = df.loc[mask].reset_index(drop=True)
        dt_utc = dt_utc.loc[mask].reset_index(drop=True)

    if len(df) < 5:
        raise ValueError(f"Alpaca too few bars ({len(df)}) for {ticker} ({timeframe})")

    ts_list = [int(t.timestamp()) for t in dt_utc]
    return _bars_to_yahoo_schema(
        ts_list,
        [float(x) for x in df["o"]],
        [float(x) for x in df["h"]],
        [float(x) for x in df["l"]],
        [float(x) for x in df["c"]],
        [float(x) for x in df["v"]],
    )


def fetch_yfinance_chart(yahoo_sym: str, rng: str, interval: str) -> str:
    import yfinance as yf  # type: ignore

    period_map = {"2y": "2y", "6mo": "6mo"}
    t = yf.Ticker(yahoo_sym)
    hist = t.history(period=period_map.get(rng, rng), interval=interval, auto_adjust=True, prepost=False)
    if hist is None or hist.empty or len(hist) < 5:
        raise ValueError(f"yfinance returned empty for {yahoo_sym} ({rng}/{interval})")
    hist = hist.dropna(subset=["Open", "High", "Low", "Close"])
    idx_utc = hist.index.tz_convert("UTC") if hist.index.tzinfo is not None else hist.index.tz_localize("UTC")
    ts_list = [int(ts.timestamp()) for ts in idx_utc]
    return _bars_to_yahoo_schema(
        ts_list,
        [float(x) for x in hist["Open"]],
        [float(x) for x in hist["High"]],
        [float(x) for x in hist["Low"]],
        [float(x) for x in hist["Close"]],
        [float(x) for x in hist["Volume"].fillna(0)],
    )


def fetch_yahoo_v8_chart(yahoo_sym: str, rng: str, interval: str) -> str:
    encoded = urllib.parse.quote(yahoo_sym, safe="")
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}"
        f"?range={rng}&interval={interval}&includePrePost=false"
    )
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            text = _http_get_text(url, headers={"User-Agent": USER_AGENT}, timeout=20)
            parsed = json.loads(text)
            res = (parsed.get("chart") or {}).get("result")
            if not res or not res[0].get("timestamp"):
                raise ValueError(f"Empty Yahoo v8 result for {yahoo_sym} ({rng}/{interval})")
            return text
        except Exception as exc:
            last_err = exc
            if attempt < 3:
                time.sleep(0.8 * attempt)
    assert last_err is not None
    raise last_err


def fetch_series(ticker: str, is_intraday: bool) -> str:
    ys = SYMBOL_MAP.get(ticker, ticker)
    rng, iv = ("6mo", "60m") if is_intraday else ("2y", "1d")
    errors: list[str] = []

    # 1. Prefer Alpaca for US stocks when credentials exist (reliable on GitHub Actions)
    if ticker != "VIX" and ALPACA_API_KEY and ALPACA_SECRET_KEY:
        try:
            tf = "1Hour" if is_intraday else "1Day"
            days_back = 185 if is_intraday else 760
            return fetch_alpaca_chart(ticker, tf, days_back)
        except Exception as exc:
            errors.append(f"alpaca:{exc}")

    # 2. Try Yahoo v8 chart JSON
    try:
        return fetch_yahoo_v8_chart(ys, rng, iv)
    except Exception as exc:
        errors.append(f"yahoo_v8:{exc}")

    # 3. Fallback to yfinance
    try:
        return fetch_yfinance_chart(ys, rng, iv)
    except Exception as exc:
        errors.append(f"yfinance:{exc}")

    raise RuntimeError("; ".join(errors))


def fetch_one(ticker: str, out_dir: Path, force: bool) -> tuple[str, bool, str]:
    p1d = out_dir / f"{ticker}_1d.json"
    p60 = out_dir / f"{ticker}_60m.json"
    try:
        if force or not p1d.exists():
            p1d.write_text(fetch_series(ticker, is_intraday=False), encoding="utf-8")
        if force or not p60.exists():
            p60.write_text(fetch_series(ticker, is_intraday=True), encoding="utf-8")
        return ticker, True, "OK"
    except Exception as exc:
        return ticker, False, str(exc)


def main() -> None:
    force = "--no-force" not in sys.argv
    base_dir = Path(__file__).resolve().parent
    out_dir = base_dir / "data"
    out_dir.mkdir(parents=True, exist_ok=True)

    provider = "Alpaca+Yahoo fallback" if (ALPACA_API_KEY and ALPACA_SECRET_KEY) else "Yahoo v8+yfinance"
    print(f"Fetching {len(TICKERS)} tickers via {provider} ...")

    ok_count = 0
    failed: list[str] = []
    # Gentle concurrency to avoid Yahoo/Alpaca rate limits on CI
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = {pool.submit(fetch_one, t, out_dir, force): t for t in TICKERS}
        for fut in as_completed(futs):
            t, ok, msg = fut.result()
            if ok:
                ok_count += 1
            else:
                failed.append(f"{t}: {msg}")
                print(f"FAIL {t}: {msg}", file=sys.stderr)

    print(f"Fetched {ok_count}/{len(TICKERS)} tickers into {out_dir}")
    if failed:
        print("Failed list:", failed, file=sys.stderr)
    if ok_count < int(len(TICKERS) * 0.85):
        sys.exit(1)


if __name__ == "__main__":
    main()
