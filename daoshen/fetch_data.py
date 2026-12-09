#!/usr/bin/env python3
"""
跨平台 Yahoo Finance v8 圖表資料下載器（支援 GitHub Actions Linux 與 Windows）
下載 53 檔美股/ETF 的 2年日K (1d) 與 6個月 60分K (60m) 存至 daoshen/data/
"""

from __future__ import annotations

import json
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TICKERS = [
    "AAOI", "AAPL", "AMD", "AMZN", "ARM", "AVGO", "CRDO", "CRWD", "CRWV", "CSCO",
    "FIG", "GOOG", "GOOGL", "HPE", "INTC", "IONQ", "MSFT", "MU", "MXL", "NBIS",
    "NET", "NOK", "NOW", "NU", "NVDA", "NVTS", "OKLO", "ONDS", "ORCL", "PLTR",
    "QCOM", "QQQM", "RCAT", "RGTI", "SIMO", "SMH", "SMR", "SNOW", "SOFI", "SOXL",
    "SPCX", "TSLA", "TSM", "UUUU", "VIX", "VOO", "ANET", "DELL", "IBM", "MRVL",
    "QBTS", "VST", "ZS",
]

SYMBOL_MAP = {"VIX": "^VIX"}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


def fetch_url_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except (ssl.SSLError, urllib.error.URLError) as exc:
        # On Windows Python 3.14, OpenSSL 3.5 can reject legacy local CA Basic Constraints;
        # fall back to system curl (which validates via Windows Schannel).
        if sys.platform.startswith("win") and "CERTIFICATE_VERIFY_FAILED" in str(exc):
            proc = subprocess.run(
                ["curl.exe", "-fsSL", "-A", USER_AGENT, "--max-time", str(timeout), url],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            return proc.stdout
        raise


def fetch_yahoo_chart(yahoo_sym: str, rng: str, interval: str) -> str:
    encoded = urllib.parse.quote(yahoo_sym, safe="")
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}"
        f"?range={rng}&interval={interval}&includePrePost=false"
    )
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            text = fetch_url_text(url)
            parsed = json.loads(text)
            res = (parsed.get("chart") or {}).get("result")
            if not res or not res[0].get("timestamp"):
                raise ValueError(f"Empty Yahoo result for {yahoo_sym} ({rng}/{interval})")
            return text
        except Exception as exc:
            last_err = exc
            if attempt < 3:
                time.sleep(0.6 * attempt)
    assert last_err is not None
    raise last_err


def fetch_one(ticker: str, out_dir: Path, force: bool) -> tuple[str, bool, str]:
    ys = SYMBOL_MAP.get(ticker, ticker)
    p1d = out_dir / f"{ticker}_1d.json"
    p60 = out_dir / f"{ticker}_60m.json"
    try:
        if force or not p1d.exists():
            d_txt = fetch_yahoo_chart(ys, "2y", "1d")
            p1d.write_text(d_txt, encoding="utf-8")
        if force or not p60.exists():
            h_txt = fetch_yahoo_chart(ys, "6mo", "60m")
            p60.write_text(h_txt, encoding="utf-8")
        return ticker, True, "OK"
    except Exception as exc:
        return ticker, False, str(exc)


def main() -> None:
    force = "--no-force" not in sys.argv
    base_dir = Path(__file__).resolve().parent
    out_dir = base_dir / "data"
    out_dir.mkdir(parents=True, exist_ok=True)

    ok_count = 0
    failed: list[str] = []

    with ThreadPoolExecutor(max_workers=6) as pool:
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
