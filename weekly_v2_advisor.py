#!/usr/bin/env python3
"""
每週 V1 vs V2 vs V2.1 模擬對戰與規則消融調參建議產生器（完全獨立，不動舊版任何檔案）
讀取：paper_trades.json、backtest_v2_report.json、v2_extras.json
產出：WEEKLY_V2_REVIEW.md（供 GitHub Actions Job Summary、Repo 紀錄與每週追蹤 Issue 使用）
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
PAPER_JSON = ROOT / "paper_trades.json"
BT_JSON = ROOT / "backtest_v2_report.json"
EXTRAS_JSON = ROOT / "v2_extras.json"
OUT_MD = ROOT / "WEEKLY_V2_REVIEW.md"

TZ_TW = ZoneInfo("Asia/Taipei")


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def bucket_reason(reason: str) -> str:
    if "歷史" in reason:
        return "歷史勝率<45%"
    if "大魔王空" in reason and "三刀空排" in reason:
        return "日K大魔王空／三刀空排"
    if "大魔王空" in reason:
        return "日K大魔王空"
    if "三刀空排" in reason:
        return "日K三刀空排"
    if "結構跌破" in reason:
        return "結構跌破"
    if "R:R" in reason:
        return "R:R<1"
    return reason


def fmt_money(val: float | None, signed: bool = False) -> str:
    if val is None:
        return "—"
    if signed:
        return f"{'+' if val >= 0 else '-'}${abs(val):,.0f}"
    return f"${val:,.0f}"


def fmt_pct(val: float | None, digits: int = 2, signed: bool = False) -> str:
    if val is None:
        return "—"
    sign = "+" if (signed and val >= 0) else ""
    return f"{sign}{val:.{digits}f}%"


def build_report() -> str:
    now_tw = datetime.now(timezone.utc).astimezone(TZ_TW).strftime("%Y-%m-%d %H:%M")
    paper = load_json(PAPER_JSON)
    bt = load_json(BT_JSON)
    extras = load_json(EXTRAS_JSON)

    lines: list[str] = [
        f"# 週報：V1 vs V2 vs V2.1 vs V2.2 模擬對戰與調參建議（{now_tw} 台北）",
        "",
        "> 本報告由 [`weekly_v2_advisor.py`](weekly_v2_advisor.py) 自動產生，**僅供檢討與調參參考，不會自動改動任何交易規則**。",
        "> 資金規格：**帳戶 `$12,000` ／ 單筆最大風險 `$200` ／ 單檔上限 `45%`**。所有既有 v1 檔案保持原封不動。",
        "",
    ]

    # 1. Paper Trading Scoreboard
    p_win = paper.get("window") or {}
    if paper:
        lines += [
            f"## 1. 每日盤後模擬倉實績（{p_win.get('start', '—')} ~ {p_win.get('end', '—')}，共 {p_win.get('snapshot_days', 0)} 個訊號日）",
            "",
            "| 模擬帳戶 | 淨值 | 總報酬 | 已實現 / 未實現 | 已平倉（勝率 / PF） | MDD% | 持倉 | 次日待買 |",
            "|---|---:|---:|---:|---|---:|---|---|",
        ]
        leader = (paper.get("comparison") or {}).get("leader")
        for key in ("v1", "v2", "v2_1", "v2_2"):
            a = paper.get(key)
            if not a:
                continue
            crown = " 🏆" if a.get("name") == leader else ""
            wr = f"{a['win_rate_pct']:.1f}%" if a.get("win_rate_pct") is not None else "—"
            pf = f"{a['profit_factor']:.2f}" if a.get("profit_factor") is not None else "—"
            open_txt = "、".join(
                f"{p['ticker']}({p.get('unrealized_pct', 0):+.1f}%)" for p in (a.get("open_positions") or [])
            ) or "空手"
            pend_txt = "、".join(p["ticker"] for p in (a.get("pending_next_open") or [])) or "無"
            lines.append(
                f"| **{a.get('label', key)}**{crown} "
                f"| {fmt_money(a.get('equity'))} "
                f"| {fmt_pct(a.get('total_return_pct'), 2, signed=True)} "
                f"| {fmt_money(a.get('realized_pnl'), True)} / {fmt_money(a.get('unrealized_pnl'), True)} "
                f"| {a.get('closed_trades', 0)} 筆（{wr} / {pf}） "
                f"| {fmt_pct(a.get('max_drawdown_pct'), 2)} "
                f"| {open_txt} "
                f"| {pend_txt} |"
            )
        lines.append("")

        # Counterfactual intercept breakdown by rule
        cf = paper.get("counterfactual_intercepts") or {}
        if cf:
            lines += [
                "### 反事實追蹤（若 v2 沒攔截、當初照買會怎樣）",
                "",
                f"- 總攔截筆數：**{cf.get('total_intercepted', 0)}** 筆（已評估 {cf.get('evaluated_count', 0)} 筆："
                f"避開虧損 **{cf.get('dodged_losers', 0)}** 筆 vs 錯失反彈 **{cf.get('missed_winners', 0)}** 筆）",
                f"- 綜合結果：**{cf.get('verdict', '—')}**",
                "",
            ]
            by_rule: dict[str, dict[str, Any]] = defaultdict(lambda: {"n": 0, "dodged": 0, "missed": 0, "would_pnl": 0.0})
            for rec in cf.get("records") or []:
                pnl = rec.get("would_pnl")
                if pnl is None:
                    continue
                for r_raw in set(bucket_reason(x) for x in (rec.get("reasons") or [])):
                    st = by_rule[r_raw]
                    st["n"] += 1
                    st["would_pnl"] += float(pnl)
                    if pnl < 0:
                        st["dodged"] += 1
                    elif pnl > 0:
                        st["missed"] += 1
            if by_rule:
                lines += [
                    "| 攔截原因（單一規則歸因，多原因重疊不具可加性） | 筆數 | 避開虧損 | 錯失獲利 | 淨避損（正=有省錢） |",
                    "|---|---:|---:|---:|---:|",
                ]
                for r_name, st in sorted(by_rule.items(), key=lambda kv: kv[1]["would_pnl"]):
                    saved = -st["would_pnl"]
                    lines.append(
                        f"| {r_name} | {st['n']} | {st['dodged']} | {st['missed']} | {fmt_money(saved, True)} |"
                    )
                lines.append("")

    # 2. 1-Year Rolling Backtest & Ablation
    bt_win = bt.get("window") or {}
    variants = bt.get("variants") or []
    by_name = {v["name"]: v for v in variants}
    if variants:
        lines += [
            f"## 2. 1 年滾動回測與規則消融（{bt_win.get('start', '—')} ~ {bt_win.get('end', '—')}，{bt_win.get('trading_days', 0)} 交易日，QQQ 買抱 {fmt_pct(bt_win.get('qqq_buy_hold_pct'), 2, True)}）",
            "",
            "| 版本 / 消融實驗 | 總報酬% | 淨損益 | MDD% | Sharpe | 交易數 | 勝率% | PF | 停損率% |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        best = max(variants, key=lambda x: (x.get("sharpe", -99), x.get("profit_factor", 0)))
        for v in variants:
            mark = " ⭐" if v["name"] == best["name"] else ""
            lines.append(
                f"| {v['label']}{mark} "
                f"| {fmt_pct(v.get('total_return_pct'), 2, True)} "
                f"| {fmt_money(v.get('net_pnl'), True)} "
                f"| {fmt_pct(v.get('max_drawdown_pct'), 1)} "
                f"| {v.get('sharpe', 0):+.2f} "
                f"| {v.get('trades', 0)} "
                f"| {fmt_pct(v.get('win_rate_pct'), 1)} "
                f"| {v.get('profit_factor', 0):.2f} "
                f"| {fmt_pct(v.get('stop_rate_pct'), 1)} |"
            )
        lines.append("")

    # 3. Sample Size & Overfitting Guard + Actionable Tuning Recommendations
    lines += ["## 3. 自動診斷與調參建議", ""]

    max_closed = max([(paper.get(k) or {}).get("closed_trades", 0) for k in ("v1", "v2", "v2_1", "v2_2")], default=0)
    tdays = p_win.get("trading_days", 0)
    if max_closed < 20 or tdays < 20:
        lines.append(
            f"- **樣本數防過擬合提醒**：目前盤後模擬倉僅累積 **{tdays} 個交易日 / 最高 {max_closed} 筆平倉**，"
            "統計上容易被單週行情（如超跌反彈）主導。**建議至少累積 ≥ 20 個交易日且 ≥ 20 筆平倉後，再決定是否調整硬性過濾規則**；現階段以 1 年滾動回測為主要依據。"
        )
    else:
        lines.append(
            f"- **樣本量充足**：盤後模擬倉已累積 **{tdays} 個交易日 / {max_closed} 筆平倉**，可正式檢視盤後實戰與回測是否一致。"
        )

    recs: list[str] = []
    if by_name:
        v1 = by_name.get("v1_baseline")
        v2 = by_name.get("v2_current")
        v21 = by_name.get("v2_1_tuned")
        v22 = by_name.get("v2_2_strong")
        no_lev = by_name.get("v2_no_dyn_lev")
        no_db = by_name.get("v2_no_daily_bear")
        no_hist = by_name.get("v2_no_hist_filter")
        no_rr = by_name.get("v2_no_rr_filter")
        widen = by_name.get("v2_widen_atr_1_2x")

        if v2 and no_lev:
            diff = v2["total_return_pct"] - no_lev["total_return_pct"]
            verdict = "保留 ✅" if diff >= 0 else "觀察 ⚠️"
            recs.append(f"**動態最高槓桿**（{verdict}）：開啟比關閉高出 **{diff:+.2f}pp**（{v2['total_return_pct']:+.2f}% vs {no_lev['total_return_pct']:+.2f}%）。")
        if v2 and no_db:
            diff = v2["total_return_pct"] - no_db["total_return_pct"]
            verdict = "保留 ✅" if diff >= 0 else "考慮放寬 ⚠️"
            recs.append(f"**日線空頭過濾**（{verdict}）：保留比移除高出 **{diff:+.2f}pp**（MDD {v2['max_drawdown_pct']:.1f}% vs {no_db['max_drawdown_pct']:.1f}%）。")
        if v2 and no_rr:
            diff = v2["total_return_pct"] - no_rr["total_return_pct"]
            verdict = "保留 ✅" if diff >= 0 or v2["sharpe"] > no_rr["sharpe"] else "觀察 ⚠️"
            recs.append(f"**R:R < 1 過濾**（{verdict}）：Sharpe {v2['sharpe']:+.2f} vs 移除後 {no_rr['sharpe']:+.2f}（報酬差 {diff:+.2f}pp）。")
        if v2 and no_hist:
            diff = no_hist["total_return_pct"] - v2["total_return_pct"]
            if diff > 1.5:
                recs.append(f"**歷史勝率 <45% 硬擋**（維持降為黃標警示 ✅）：移除硬擋反而提升 **{diff:+.2f}pp**（現行 v2.1 前端已改為黃標不硬擋）。")
            else:
                recs.append(f"**歷史勝率 <45% 條件**（觀察）：移除硬擋報酬差 {diff:+.2f}pp，可持續比對。")
        if v2 and widen:
            diff = widen["total_return_pct"] - v2["total_return_pct"]
            recs.append(
                f"**1.2×ATR 防洗停損下限**（{'維持預設開啟 ✅' if diff > 0 else '觀察 ⚠️'}）："
                f"套用 1.2×ATR＋去歷史硬擋後總報酬 **{widen['total_return_pct']:+.2f}%**（停損率 {widen['stop_rate_pct']:.1f}% vs {v2['stop_rate_pct']:.1f}%）。"
            )
        if v21 and v1:
            recs.append(
                f"**v2.1 防洗移停版對比 v1 舊版**：**{v21['total_return_pct']:+.2f}%** vs **{v1['total_return_pct']:+.2f}%**"
                f"（MDD {v21['max_drawdown_pct']:.1f}% vs {v1['max_drawdown_pct']:.1f}%，PF {v21['profit_factor']:.2f} vs {v1['profit_factor']:.2f}）。"
            )
        if v22 and v1:
            recs.append(
                f"**v2.2 強勢趨勢版對比 v1 舊版**：**{v22['total_return_pct']:+.2f}%** vs **{v1['total_return_pct']:+.2f}%**"
                f"（MDD {v22['max_drawdown_pct']:.1f}% vs {v1['max_drawdown_pct']:.1f}%，PF {v22['profit_factor']:.2f} vs {v1['profit_factor']:.2f}）。"
            )

    for r in recs:
        lines.append(f"- {r}")

    # Macro context snapshot
    macro = extras.get("macro") or {}
    thermo = extras.get("thermometer") or {}
    if macro or thermo:
        u10 = (macro.get("us10y") or {}).get("value")
        vix = (macro.get("vix") or {}).get("value")
        bp = thermo.get("latest_bull_pct")
        lev = thermo.get("recommended_max_leverage")
        lines += [
            "",
            "## 4. 本週總經與溫度計環境快照",
            "",
            f"- 60m 溫度計多方：**{bp}%**（3日斜率 {thermo.get('slope_3d', '—')}pp，{thermo.get('trend_label', '—')}）→ 建議最高槓桿 **{lev}x**",
            f"- 總經指標：US10Y **{u10}%** ｜ Brent **${(macro.get('brent') or {}).get('value', '—')}** ｜ VIX **{vix}**",
        ]

    lines += [
        "",
        "---",
        "如需依據本週數據調整下一版規則，回到對話告訴我「幫我讀最新 `WEEKLY_V2_REVIEW.md` 評估要不要開 PR 調參」即可。",
        "",
    ]

    return "\n".join(lines)


def main() -> None:
    report = build_report()
    OUT_MD.write_text(report, encoding="utf-8")
    print(f"[advisor] Wrote {OUT_MD.name} ({len(report):,} chars)")


if __name__ == "__main__":
    main()
