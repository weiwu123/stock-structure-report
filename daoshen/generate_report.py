#!/usr/bin/env python3
"""
刀神三刀流（均線三刀流）獨立 HTML 報表產生器 v2.1（手機與 GitHub Pages 最佳化）
輸出至 repo 根目錄的 report_daoshen.html：
https://weiwu123.github.io/stock-structure-report/report_daoshen.html
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


def fmt_num(v: float | None, digits: int = 2) -> str:
    if v is None:
        return "—"
    return f"{v:.{digits}f}"


def fmt_pct(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:+.1f}%"


def slope_badge_html(slope: dict[str, Any]) -> str:
    d = slope.get("dir", "unknown")
    arrow = slope.get("arrow", "—")
    pct = slope.get("pct")
    pct_s = f"{pct:+.2f}%" if pct is not None else ""
    cls = "sl-up" if d == "up" else ("sl-dn" if d == "down" else "sl-fl")
    return f'<span class="{cls}">{arrow} {pct_s}</span>'


def render_bucket_overview(bucket: dict[str, Any], b_items: list[dict[str, Any]]) -> str:
    bid = bucket["id"]
    color = bucket["color"]
    open_attr = " open" if bucket.get("default_open") else ""
    if not b_items:
        body = '<div class="b-empty">目前無符合此分類的標的</div>'
    else:
        rows = []
        for r in b_items:
            t = r["ticker"]
            p = r["plan"]
            chg = r.get("chg_pct")
            chg_cls = "chg-up" if (chg or 0) > 0 else ("chg-dn" if (chg or 0) < 0 else "chg-fl")
            chg_s = f'<span class="{chg_cls}">({chg:+.1f}%)</span>' if chg is not None else ""
            rows.append(
                f'<tr>'
                f'<td class="b-sym" data-label="代號"><a class="tlink" href="#ticker-{html.escape(t)}"><b>{html.escape(t)}</b></a></td>'
                f'<td class="num b-px" data-label="現價">{fmt_num(r["price"])} {chg_s}</td>'
                f'<td data-label="訊號"><span class="tag {html.escape(r["tag_cls"])}">{html.escape(r["primary_tag"])}</span></td>'
                f'<td class="p-in" data-label="🟢 進場／觸發">{html.escape(p["entry_text"])}</td>'
                f'<td class="p-out" data-label="🔴 停損／出場">{html.escape(p["stop_text"])}</td>'
                f'<td class="p-tgt" data-label="🟡 目標／停利">{html.escape(p["target_text"])}</td>'
                f'<td class="num b-rr" data-label="盈虧比">{html.escape(p["rr_text"])}</td>'
                f'</tr>'
            )
        body = f"""
        <div class="b-table-wrap">
          <table class="b-table">
            <thead>
              <tr>
                <th>代號</th>
                <th class="num">現價 (日漲跌)</th>
                <th>訊號</th>
                <th>🟢 站哪裡／回測哪裡進</th>
                <th>🔴 哪裡停損／出場</th>
                <th>🟡 目標／停利看到哪</th>
                <th class="num">盈虧比 / 策略</th>
              </tr>
            </thead>
            <tbody>{''.join(rows)}</tbody>
          </table>
        </div>
        """

    return f"""
<details class="bucket-box b-{html.escape(color)}" id="bucket-{html.escape(bid)}"{open_attr}>
  <summary>
    <div class="b-head">
      <span class="b-title">{html.escape(bucket['title'])}</span>
      <span class="b-count">{len(b_items)} 檔</span>
      <span class="b-sub">{html.escape(bucket['subtitle'])}</span>
    </div>
  </summary>
  {body}
</details>
"""


def render_card(item: dict[str, Any]) -> str:
    t = item["ticker"]
    m60 = item["m60"]
    m1d = item["m1d"]
    p = item["plan"]
    tag_cls = item["tag_cls"]
    primary_tag = item["primary_tag"]
    att_badge = '<span class="badge-mini att">需關注</span>' if item["attention"] else '<span class="badge-mini">觀察</span>'

    res_code = item["resonance"]["code"]
    res_short_map = {
        "bull_sync": ("雙週期多頭共振", "res-bull"),
        "bear_sync": ("雙週期空頭共振", "res-bear"),
        "rebound": ("短多長空反彈", "res-warn"),
        "correction": ("長多短線修正", "res-info"),
        "mixed": ("週期分歧整理", "res-flat"),
    }
    res_label, res_cls = res_short_map.get(res_code, ("整理", "res-flat"))

    chg = item.get("chg_pct")
    if chg is not None:
        chg_cls = "chg-up" if chg > 0 else ("chg-dn" if chg < 0 else "chg-fl")
        chg_html = f'<span class="chg {chg_cls}">{chg:+.2f}%</span>'
    else:
        chg_html = ""

    vol_txt = f"量比 {item['vol_ratio']:.1f}x" if item.get("vol_ratio") is not None else "—"
    data_tags = " ".join(item["tags"] + [f"cls_{tag_cls}", "attention" if item["attention"] else "other"])

    plan_strip = f"""
  <div class="plan-strip">
    <div class="plan-col plan-in">
      <div class="plan-lbl">🟢 進場／觸發價（{html.escape(p['bias'])}）</div>
      <div class="plan-val">{html.escape(p['entry_text'])}</div>
    </div>
    <div class="plan-col plan-out">
      <div class="plan-lbl">🔴 停損／出場價</div>
      <div class="plan-val">{html.escape(p['stop_text'])}</div>
    </div>
    <div class="plan-col plan-tgt">
      <div class="plan-lbl">🟡 停利／目標參考 <span class="rr-chip">R:R {html.escape(p['rr_text'])}</span></div>
      <div class="plan-val">{html.escape(p['target_text'])}</div>
    </div>
  </div>
"""

    m60_cards = f"""
      <div class="ma-grid">
        <div class="ma-box ma-5">
          <span>5MA 極短線</span>
          <b>{fmt_num(m60['ma5'])}</b>
          <small>乖離 {fmt_pct(m60['bias5'])}</small>
        </div>
        <div class="ma-box ma-20">
          <span>小藍 20MA</span>
          <b>{fmt_num(m60['ma20'])}</b>
          <small>{slope_badge_html(m60['slope20'])} · {fmt_pct(m60['bias20'])}</small>
        </div>
        <div class="ma-box ma-60">
          <span>小綠 60MA</span>
          <b>{fmt_num(m60['ma60'])}</b>
          <small>{slope_badge_html(m60['slope60'])} · {fmt_pct(m60['bias60'])}</small>
        </div>
        <div class="ma-box ma-240">
          <span>小橘 240MA 大魔王</span>
          <b>{fmt_num(m60['ma240'])}</b>
          <small>{slope_badge_html(m60['slope240'])} · {fmt_pct(m60['bias240'])}</small>
        </div>
      </div>
    """

    cross_txt = m60["cross"]["label"]
    kd_txt = f"KD({fmt_num(m60['k'],1)}/{fmt_num(m60['d'],1)})"
    macd_txt = f"MACD柱 {m60['macd_hist']:+.3f}" if m60["macd_hist"] is not None else "MACD —"

    ma_line_60 = (
        f"小橘240MA {fmt_num(m60['ma240'])}（{m60['slope240']['text']}）｜"
        f"小綠60MA {fmt_num(m60['ma60'])}（{m60['slope60']['text']}）｜"
        f"小藍20MA {fmt_num(m60['ma20'])}（{m60['slope20']['text']}）｜"
        f"雙斜率：{m60['dual_slope']['text']}｜{cross_txt}"
    )

    daily_line = (
        f"日K大魔王240MA {fmt_num(m1d['ma240'])}（{m1d['boss']['text']}）｜"
        f"日K藍綠：{m1d['dual_slope']['text']}（20MA {fmt_num(m1d['ma20'])}／60MA {fmt_num(m1d['ma60'])}）｜"
        f"日K離60MA {fmt_pct(m1d['bias60'])}｜{item['div60']['text']}"
    )

    stat_html = f'<div class="stat">↳ {html.escape(item["hist_stat"])}</div>' if item.get("hist_stat") else ""

    return f"""
<div class="card" id="ticker-{html.escape(t)}" data-ticker="{html.escape(t)}" data-tags="{html.escape(data_tags)}">
  <div class="card-h">
    <b class="sym">{html.escape(t)}</b>
    <span class="tag {html.escape(tag_cls)}">{html.escape(primary_tag)}</span>
    {att_badge}
    <span class="res-pill {res_cls}">{html.escape(res_label)}</span>
    <span class="px">{fmt_num(item['price'])} {chg_html}</span>
  </div>
  <div class="card-m">
    60分K大魔王：{html.escape(m60['boss']['text'])} ·
    排列：<b>{html.escape(m60['align'])}</b> ·
    60m離20/60MA：{fmt_pct(m60['bias20'])} / {fmt_pct(m60['bias60'])} ·
    {vol_txt} ·
    最新60m {html.escape(item['last_60m'])} (ET)
  </div>
  {plan_strip}
  <div class="chart-pair">
    <section class="chart-pane">
      <h3>60分K 均線三刀流 <small>主戰場 · 近105根（點按／滑動查價）</small></h3>
      <div class="canvas-wrap"><canvas class="kchart" data-ticker="{html.escape(t)}" data-tf="60m"></canvas></div>
      <div class="chart-legend">
        <span class="lg-m5">┅ 5MA</span>
        <span class="lg-m20">━ 小藍20MA</span>
        <span class="lg-m60">━ 小綠60MA</span>
        <span class="lg-m240">━ 小橘240MA</span>
        <span class="lg-in">┅ {html.escape(p['entry_lbl'] or '進場線')}</span>
        <span class="lg-def">┅ {html.escape(p['stop_lbl'] or '停損線')}</span>
        <span class="lg-tgt">┅ {html.escape(p['target_lbl'] or '目標線')}</span>
      </div>
    </section>
    <section class="chart-pane diag-pane">
      <h3>日K 大格局共振 <small>近85日 · 三刀流診斷</small></h3>
      <div class="canvas-wrap"><canvas class="kchart" data-ticker="{html.escape(t)}" data-tf="1d"></canvas></div>
      {m60_cards}
      <div class="diag-meta">
        <div>60分K動能：{kd_txt} · {macd_txt} · {html.escape(item['div60']['text'])}</div>
      </div>
    </section>
  </div>
  <div class="ma">↳ 60分K三兄弟：{html.escape(ma_line_60)}</div>
  <div class="fib">↳ 日K共振與指標：{html.escape(daily_line)}</div>
  {stat_html}
</div>
"""


def render_table_row(item: dict[str, Any]) -> str:
    t = item["ticker"]
    m60 = item["m60"]
    m1d = item["m1d"]
    p = item["plan"]
    tag_cls = item["tag_cls"]
    data_tags = " ".join(item["tags"] + [f"cls_{tag_cls}", "attention" if item["attention"] else "other"])

    row_cls_map = {
        "bull": "up",
        "pullback": "support",
        "triple": "triple-row",
        "bias-hi": "resist",
        "bias-lo": "biaslo-row",
        "bear": "down",
        "neutral": "narrow",
    }
    tr_cls = row_cls_map.get(tag_cls, "")
    chg_s = f"{item['chg_pct']:+.2f}%" if item.get("chg_pct") is not None else "—"

    boss_short = {
        "bull": "多方↑", "bull_test": "多方回測↑", "bear": "空方↓",
        "bear_rebound": "逆勢站上↓", "neutral_up": "走平偏多→",
        "neutral_down": "走平偏空→", "na": "不足",
    }.get(m60["boss"]["code"], "—")

    ds_short = {
        "both_up": "雙正↑↑", "both_down": "雙負↓↓",
        "short_up": "藍揚綠緩↑", "pullback": "藍彎綠撐", "mixed": "糾結→",
    }.get(m60["dual_slope"]["code"], "—")

    boss1d_short = {
        "bull": "日多↑", "bull_test": "日回測↑", "bear": "日空↓",
        "bear_rebound": "日站上↓", "neutral_up": "日偏多",
        "neutral_down": "日偏空", "na": "日不足",
    }.get(m1d["boss"]["code"], "—")

    return f"""
<tr class="{tr_cls} tbl-main" data-ticker="{html.escape(t)}" data-tags="{html.escape(data_tags)}">
  <td><a class="tlink" href="#ticker-{html.escape(t)}"><b>{html.escape(t)}</b></a></td>
  <td class="num">{fmt_num(item['price'])}</td>
  <td class="num">{chg_s}</td>
  <td><b>{html.escape(item['primary_tag'])}</b></td>
  <td>{boss_short}</td>
  <td>{ds_short}</td>
  <td class="num">{fmt_num(m60['ma20'])} {m60['slope20']['arrow']}</td>
  <td class="num">{fmt_num(m60['ma60'])} {m60['slope60']['arrow']}</td>
  <td class="num">{fmt_num(m60['ma240'])} {m60['slope240']['arrow']}</td>
  <td class="num">{fmt_pct(m60['bias60'])}</td>
  <td>{boss1d_short}</td>
</tr>
<tr class="suggest tbl-sub" data-ticker="{html.escape(t)}" data-tags="{html.escape(data_tags)}">
  <td colspan="11">🟢 進：{html.escape(p['entry_text'])} ｜ 🔴 出：{html.escape(p['stop_text'])} ｜ 🟡 標：{html.escape(p['target_text'])}</td>
</tr>
"""


def build_html(data: dict[str, Any]) -> str:
    items = data["items"]
    buckets = data["buckets"]

    eq_items = [r for r in items if r["ticker"] != "VIX"]
    n_eq = len(eq_items)
    n_boss_bull = sum(1 for r in eq_items if r["m60"]["boss"]["code"] in ("bull", "bull_test", "neutral_up"))
    n_boss_bear = n_eq - n_boss_bull
    bull_pct = round(n_boss_bull / n_eq * 100) if n_eq else 0
    bear_pct = 100 - bull_pct

    bucket_counts = {b["id"]: sum(1 for r in items if r["bucket"] == b["id"]) for b in buckets}
    overview_html = "\n".join(
        render_bucket_overview(b, [r for r in items if r["bucket"] == b["id"]])
        for b in buckets
    )

    card_sections_html = []
    for b in buckets:
        b_items = [r for r in items if r["bucket"] == b["id"]]
        if not b_items:
            continue
        cards_str = "\n".join(render_card(r) for r in b_items)
        card_sections_html.append(
            f'<section class="card-group" data-bucket="{html.escape(b["id"])}">'
            f'<h2 id="sec-{html.escape(b["id"])}">{html.escape(b["title"])} '
            f'<small>（{len(b_items)} 檔 · {html.escape(b["subtitle"])}）</small></h2>'
            f'{cards_str}'
            f'</section>'
        )

    alpha_items = sorted(items, key=lambda r: r["ticker"])
    table_rows_html = "\n".join(render_table_row(r) for r in alpha_items)

    chart_payload = {}
    for r in items:
        p = r["plan"]
        chart_payload[r["ticker"]] = {
            "60m": r["chart60"],
            "1d": r["chart1d"],
            "p_in": p["chart_entry"],
            "p_stop": p["chart_stop"],
            "p_tgt": p["chart_target"],
            "l_in": p["entry_lbl"],
            "l_stop": p["stop_lbl"],
            "l_tgt": p["target_lbl"],
            "cross": r["m60"]["cross"],
        }
    chart_json = json.dumps(chart_payload, separators=(",", ":"), ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1"/>
<title>刀神三刀流 · 分類戰情與進出價報表</title>
<style>
:root {{
  --bg: #0f1115;
  --card: #161b22;
  --pane: #11151c;
  --border: #2a2f3a;
  --text: #e8eaed;
  --muted: #9aa0a6;
  --m5: #e2e8f0;
  --m20: #38bdf8;
  --m60: #4ade80;
  --m240: #fb923c;
  --up: #3dd68c;
  --dn: #ff6b6b;
}}
html, body {{ -webkit-text-size-adjust: 100%; text-size-adjust: 100%; scroll-behavior: smooth; }}
body {{
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft JhengHei", sans-serif;
  margin: 12px; background: var(--bg); color: var(--text); line-height: 1.45;
}}
a {{ color: inherit; text-decoration: none; }}
.tlink {{ color: #9ecbff; text-decoration: none; }}
.tlink:hover {{ text-decoration: underline; color: #cce5ff; }}

/* Top nav switcher between Fib20/60 and Daoshen */
.nav-switch {{
  display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px;
}}
.nav-tab {{
  font-size: 0.8rem; padding: 5px 11px; border-radius: 8px;
  border: 1px solid #30363d; background: #161b22; color: #c9d1d9;
}}
.nav-tab:hover {{ background: #222936; color: #fff; }}
.nav-tab.current {{ background: #2b2114; border-color: #fb923c; color: #fb923c; font-weight: 700; }}

.status-bar {{
  color: #9aa0a6; font-size: 0.84rem; margin: 0 0 6px;
  display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
}}
h1 {{ font-size: 1.32rem; margin: 0 0 4px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }}
.badge {{
  display: inline-block; background: #293040; color: #fb923c;
  font-size: 0.75rem; padding: 2px 9px; border-radius: 6px; font-weight: 600;
}}
.badge.blue {{ color: #38bdf8; background: #14283d; }}
.badge-mini {{
  font-size: 0.7rem; padding: 1px 6px; border-radius: 4px;
  background: #30363d; color: #c9d1d9;
}}
.badge-mini.att {{ background: #3b2a14; color: #fbbf24; }}
.meta {{ color: var(--muted); font-size: 0.84rem; margin-bottom: 12px; }}
h2 {{ font-size: 1.04rem; margin: 22px 0 10px; border-bottom: 1px solid #30363d; padding-bottom: 5px; display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; }}
h2 small {{ color: var(--muted); font-weight: normal; font-size: 0.8rem; }}

/* Market Thermometer */
.thermo {{
  background: #141a24; border: 1px solid #2b3545; border-radius: 10px;
  padding: 11px 14px; margin-bottom: 14px;
}}
.thermo-top {{ display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; justify-content: space-between; margin-bottom: 7px; font-size: 0.85rem; }}
.thermo-bar {{ height: 9px; border-radius: 99px; overflow: hidden; display: flex; background: #222; }}
.thermo-bull {{ background: linear-gradient(90deg, #16a34a, #3dd68c); }}
.thermo-bear {{ background: linear-gradient(90deg, #dc2626, #ff6b6b); }}
.thermo-note {{ margin-top: 7px; font-size: 0.8rem; color: #b0b8c4; }}

/* 30-second Guide */
details.guide {{
  background: #131922; border: 1px solid #2b3545; border-radius: 10px;
  padding: 9px 14px; margin-bottom: 14px;
}}
details.guide summary {{
  cursor: pointer; font-weight: 700; color: #fb923c; font-size: 0.9rem;
  list-style: none; display: flex; align-items: center; justify-content: space-between;
}}
details.guide summary::after {{ content: "展開 / 收合"; font-size: 0.74rem; color: #8b949e; font-weight: normal; }}
.guide-grid {{
  display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px; margin-top: 10px; font-size: 0.82rem; color: #c9d1d9;
}}
.guide-box {{ background: #19202b; border: 1px solid #2a3240; border-radius: 8px; padding: 9px 11px; }}
.guide-box h4 {{ margin: 0 0 5px; font-size: 0.84rem; color: #fff; }}
.guide-box ul {{ margin: 0; padding-left: 16px; }}
.guide-box li {{ margin: 3px 0; }}

/* 6-Tier Battle-Plan Overview */
.bucket-box {{
  background: #141921; border: 1px solid #2a313e; border-radius: 10px;
  margin-bottom: 10px; overflow: hidden; border-left: 4px solid #64748b;
}}
.bucket-box.b-bull {{ border-left-color: #3dd68c; }}
.bucket-box.b-bias-hi {{ border-left-color: #f0c14b; }}
.bucket-box.b-triple {{ border-left-color: #d2a8ff; }}
.bucket-box.b-bear {{ border-left-color: #ff6b6b; }}
.bucket-box.b-bias-lo {{ border-left-color: #818cf8; }}
.bucket-box.b-neutral {{ border-left-color: #8b949e; }}
.bucket-box summary {{
  cursor: pointer; padding: 10px 13px; list-style: none;
  background: #181f2a; display: flex; align-items: center; justify-content: space-between;
}}
.bucket-box summary:hover {{ background: #1e2633; }}
.bucket-box summary::after {{ content: "▾"; color: #9aa0a6; font-size: 0.9rem; margin-left: 10px; }}
.bucket-box[open] summary::after {{ content: "▴"; }}
.b-head {{ display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; }}
.b-title {{ font-weight: 700; font-size: 0.94rem; color: #f8fafc; }}
.b-count {{ background: #263042; color: #9ecbff; font-size: 0.74rem; padding: 1px 8px; border-radius: 99px; font-weight: 600; }}
.b-sub {{ font-size: 0.79rem; color: #9aa0a6; width: 100%; margin-top: 2px; }}
.b-empty {{ padding: 12px 14px; color: #6b7280; font-size: 0.82rem; }}
.b-table-wrap {{ overflow-x: auto; }}
table.b-table {{ width: 100%; border-collapse: collapse; min-width: 860px; font-size: 0.82rem; }}
table.b-table th {{
  background: #11161e; color: #9aa0a6; font-weight: 600; padding: 7px 8px;
  border-bottom: 1px solid #2a313e; text-align: left; position: static; white-space: nowrap;
}}
table.b-table td {{ padding: 7px 8px; border-bottom: 1px solid #222833; vertical-align: middle; }}
table.b-table tr:hover td {{ background: #1b2230; }}
.b-sym {{ white-space: nowrap; font-size: 0.88rem; }}
.b-px {{ white-space: nowrap; font-variant-numeric: tabular-nums; font-weight: 600; }}
.b-rr {{ white-space: nowrap; color: #cbd5e1; font-size: 0.78rem; }}
.p-in {{ color: #6ee7b7; font-weight: 500; }}
.p-out {{ color: #fda4af; }}
.p-tgt {{ color: #fde68a; }}

/* Toolbar */
.toolbar {{
  background: #141922; border: 1px solid #2a2f3a; border-radius: 10px;
  padding: 9px 11px; margin: 14px 0 12px;
  display: flex; flex-wrap: wrap; gap: 6px; align-items: center;
}}
.fbtn {{
  background: #1d232d; color: #c9d1d9; border: 1px solid #30363d;
  border-radius: 7px; padding: 5px 10px; font-size: 0.8rem; cursor: pointer;
  transition: all 0.12s;
}}
.fbtn:hover {{ background: #273040; color: #fff; }}
.fbtn.active {{ background: #1f4d7a; border-color: #38bdf8; color: #fff; font-weight: 600; }}
.search-box {{
  margin-left: auto; background: #0f1115; color: #e8eaed;
  border: 1px solid #30363d; border-radius: 7px; padding: 6px 10px;
  font-size: 0.84rem; width: 155px; box-sizing: border-box;
}}
.search-box:focus {{ outline: none; border-color: #38bdf8; }}
.filter-count {{ font-size: 0.78rem; color: #9aa0a6; }}
.back-top {{
  position: fixed; right: 14px; bottom: 14px; z-index: 30;
  background: rgba(29, 35, 45, 0.94); color: #9ecbff;
  border: 1px solid #38bdf8; border-radius: 99px;
  padding: 7px 13px; font-size: 0.8rem; font-weight: 600;
  box-shadow: 0 4px 12px rgba(0,0,0,0.5);
}}
.back-top:hover {{ background: #1f4d7a; color: #fff; }}

.legend {{ font-size: 0.8rem; color: var(--muted); margin: 6px 0 12px; display: flex; flex-wrap: wrap; gap: 10px 12px; }}
.legend span {{ display: inline-flex; align-items: center; gap: 5px; }}
.legend i {{ display: inline-block; width: 14px; height: 3px; border-radius: 2px; }}

/* Cards */
.card {{
  background: var(--card); border: 1px solid var(--border); border-radius: 10px;
  padding: 11px 12px; margin: 0 0 14px;
}}
.card-h {{ display: flex; flex-wrap: wrap; align-items: center; gap: 7px; margin-bottom: 5px; }}
.card-h .sym {{ font-size: 1.08rem; letter-spacing: 0.3px; }}
.card-h .px {{ margin-left: auto; font-variant-numeric: tabular-nums; font-weight: 700; font-size: 1rem; }}
.chg {{ font-size: 0.8rem; font-weight: 600; margin-left: 4px; }}
.chg-up {{ color: var(--up); }}
.chg-dn {{ color: var(--dn); }}
.chg-fl {{ color: var(--muted); }}

.tag {{ font-size: 0.74rem; padding: 2px 8px; border-radius: 6px; font-weight: 600; background: #2a2f3a; white-space: nowrap; }}
.tag.bull {{ background: #0d3d1a; color: #3dd68c; }}
.tag.pullback {{ background: #0d2a4a; color: #58a6ff; }}
.tag.triple {{ background: #2e1a4a; color: #d2a8ff; }}
.tag.bias-hi {{ background: #3d3010; color: #f0c14b; }}
.tag.bias-lo {{ background: #2a1d3d; color: #a5b4fc; }}
.tag.bear {{ background: #4a1515; color: #ff6b6b; }}
.tag.neutral {{ background: #272b33; color: #c9d1d9; }}

.res-pill {{ font-size: 0.7rem; padding: 1px 7px; border-radius: 99px; border: 1px solid #30363d; }}
.res-bull {{ color: #4ade80; border-color: #1f5c35; background: #0f291a; }}
.res-bear {{ color: #fb7185; border-color: #6b1d2a; background: #2c1016; }}
.res-warn {{ color: #fbbf24; border-color: #5c4614; background: #28200d; }}
.res-info {{ color: #7dd3fc; border-color: #1d4c6b; background: #0e2233; }}
.res-flat {{ color: #9aa0a6; background: #1c2026; }}

.card-m {{ color: var(--muted); font-size: 0.8rem; margin-bottom: 8px; }}
.card-m b {{ color: #d8dee9; }}

.plan-strip {{
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px; margin-bottom: 10px;
}}
.plan-col {{
  border-radius: 8px; padding: 7px 10px; font-size: 0.8rem;
  border: 1px solid #2b3240; background: #121720;
}}
.plan-col.plan-in {{ border-color: rgba(61,214,140,0.35); background: rgba(13,61,26,0.22); }}
.plan-col.plan-out {{ border-color: rgba(255,107,107,0.35); background: rgba(74,21,21,0.22); }}
.plan-col.plan-tgt {{ border-color: rgba(240,193,75,0.35); background: rgba(61,48,16,0.22); }}
.plan-lbl {{ font-size: 0.72rem; color: #9aa0a6; margin-bottom: 3px; display: flex; justify-content: space-between; align-items: center; gap: 4px; }}
.plan-val {{ font-weight: 600; color: #f1f5f9; font-variant-numeric: tabular-nums; line-height: 1.38; }}
.plan-in .plan-val {{ color: #86efac; }}
.plan-out .plan-val {{ color: #fca5a5; }}
.plan-tgt .plan-val {{ color: #fde68a; }}
.rr-chip {{ background: #262e3d; color: #e2e8f0; padding: 1px 6px; border-radius: 4px; font-size: 0.68rem; }}

.chart-pair {{ display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr); gap: 14px; align-items: start; }}
.chart-pane {{ min-width: 0; }}
.chart-pane h3 {{ margin: 0 0 6px; font-size: 0.84rem; color: #c9d1d9; display: flex; justify-content: space-between; align-items: baseline; }}
.chart-pane h3 small {{ color: #8b949e; font-weight: normal; font-size: 0.74rem; }}
.canvas-wrap {{
  position: relative; width: 100%; background: #0d1016;
  border: 1px solid #242a35; border-radius: 8px; overflow: hidden;
}}
canvas.kchart {{ display: block; width: 100%; height: 270px; cursor: crosshair; touch-action: pan-y; }}
.diag-pane canvas.kchart {{ height: 165px; }}
.diag-pane {{ background: var(--pane); border: 1px solid #2a313e; border-radius: 8px; padding: 9px 10px; box-sizing: border-box; }}

.ma-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; margin: 8px 0 6px; }}
.ma-box {{
  background: #171e2a; border-radius: 6px; padding: 5px 8px;
  border-left: 3px solid #64748b; display: flex; flex-direction: column; gap: 1px;
}}
.ma-box.ma-5 {{ border-left-color: var(--m5); }}
.ma-box.ma-20 {{ border-left-color: var(--m20); }}
.ma-box.ma-60 {{ border-left-color: var(--m60); }}
.ma-box.ma-240 {{ border-left-color: var(--m240); }}
.ma-box span {{ font-size: 0.7rem; color: #9aa0a6; }}
.ma-box b {{ font-size: 0.86rem; font-variant-numeric: tabular-nums; color: #f1f5f9; }}
.ma-box small {{ font-size: 0.7rem; color: #9aa0a6; font-variant-numeric: tabular-nums; }}
.sl-up {{ color: #4ade80; font-weight: 600; }}
.sl-dn {{ color: #ff6b6b; font-weight: 600; }}
.sl-fl {{ color: #9aa0a6; }}

.diag-meta {{ font-size: 0.74rem; color: #9aa0a6; border-top: 1px solid #262e3d; padding-top: 6px; line-height: 1.5; }}

.chart-legend {{ display: flex; flex-wrap: wrap; gap: 7px 11px; margin: 6px 0 2px; font-size: 11px; color: #9aa0a6; }}
.lg-m5 {{ color: var(--m5); }}
.lg-m20 {{ color: var(--m20); font-weight: 600; }}
.lg-m60 {{ color: var(--m60); font-weight: 600; }}
.lg-m240 {{ color: var(--m240); font-weight: 700; }}
.lg-in {{ color: #3dd68c; font-weight: 600; }}
.lg-def {{ color: #f43f5e; font-weight: 600; }}
.lg-tgt {{ color: #f0c14b; font-weight: 600; }}

.ma {{ color: #7ee787; font-size: 11.5px; line-height: 1.4; margin-top: 6px; }}
.fib {{ color: #d2a8ff; font-size: 11.5px; line-height: 1.4; margin-top: 4px; }}
.stat {{ color: #8b949e; font-size: 11.5px; margin-top: 4px; font-variant-numeric: tabular-nums; }}

/* Bottom Full Table */
.wrap {{ overflow-x: auto; -webkit-overflow-scrolling: touch; }}
table.full-tbl {{ border-collapse: collapse; width: 100%; min-width: 960px; font-size: 13px; }}
table.full-tbl th, table.full-tbl td {{ border-bottom: 1px solid #2a2f3a; padding: 8px 6px; text-align: left; }}
table.full-tbl th {{ color: #9aa0a6; font-weight: 600; background: #11151c; white-space: nowrap; }}
td.num {{ font-variant-numeric: tabular-nums; text-align: right; white-space: nowrap; }}
tr.up td {{ background: #0d3d1a !important; box-shadow: inset 4px 0 0 #3dd68c; }}
tr.down td {{ background: #4a1515 !important; box-shadow: inset 4px 0 0 #ff6b6b; }}
tr.resist td {{ background: #3d3010 !important; box-shadow: inset 4px 0 0 #f0c14b; }}
tr.support td {{ background: #0d2a4a !important; box-shadow: inset 4px 0 0 #58a6ff; }}
tr.triple-row td {{ background: #26163d !important; box-shadow: inset 4px 0 0 #d2a8ff; }}
tr.biaslo-row td {{ background: #231936 !important; box-shadow: inset 4px 0 0 #818cf8; }}
tr.narrow td {{ background: #1e2128 !important; box-shadow: inset 4px 0 0 #8b949e; }}
tr.suggest td {{
  background: #161b22 !important; color: #9ecbff;
  font-size: 11.5px !important; padding-top: 3px; padding-bottom: 7px;
  border-bottom: 1px solid #3a3f4a; white-space: normal; line-height: 1.4;
}}
.hidden {{ display: none !important; }}
.footer {{ margin-top: 22px; color: #6b7280; font-size: 12px; padding-bottom: 44px; }}

@media (max-width: 860px) {{
  .plan-strip {{ grid-template-columns: minmax(0, 1fr); }}
  .chart-pair {{ grid-template-columns: minmax(0, 1fr); }}
  canvas.kchart {{ height: 235px; }}
  .search-box {{ margin-left: 0; width: 100%; }}
}}

/* Mobile card-stacked layout for 6-tier battle-plan overview (no awkward horizontal scroll!) */
@media (max-width: 720px) {{
  body {{ margin: 9px; }}
  table.b-table {{ min-width: 0; display: block; }}
  table.b-table thead {{ display: none; }}
  table.b-table tbody {{ display: block; }}
  table.b-table tr {{
    display: flex; flex-wrap: wrap; gap: 4px 10px;
    padding: 9px 11px; border-bottom: 1px solid #262e3d; background: #131820;
  }}
  table.b-table td {{
    border: none; padding: 2px 0; text-align: left !important; white-space: normal;
  }}
  table.b-table td.b-sym {{ font-size: 1rem; }}
  table.b-table td.b-px {{ margin-left: auto; }}
  table.b-table td.p-in,
  table.b-table td.p-out,
  table.b-table td.p-tgt,
  table.b-table td.b-rr {{
    width: 100%; font-size: 0.81rem; line-height: 1.4;
  }}
  table.b-table td.p-in::before,
  table.b-table td.p-out::before,
  table.b-table td.p-tgt::before,
  table.b-table td.b-rr::before {{
    content: attr(data-label) "："; color: #9aa0a6; font-weight: normal;
  }}
}}
</style>
</head>
<body>
<nav class="nav-switch" aria-label="報表切換">
  <a class="nav-tab" href="report_charts.html">📊 結構分析 · Fib20/60</a>
  <span class="nav-tab current">⚔️ 刀神 K 線圖表</span>
  <a class="nav-tab" href="live_daoshen.html">📡 刀神即時雷達（免VPN）</a>
</nav>
<div class="status-bar">
  <span>資料交易日：{html.escape(data['trade_date'])}｜成功 {data['success']}/{data['total']}</span>
  <span>產生時間：{html.escape(data['generated_tw'])}（台灣時間）</span>
</div>
<h1>
  刀神三刀流 · 戰情分類與進出價報表
  <span class="badge">60分K 主戰場</span>
  <span class="badge blue">日K 大格局共振</span>
</h1>
<div class="meta">先看下方「盤面溫度計」與「六大分類戰情表」掌握哪些標的能進、站哪裡進、破哪裡出，再點擊代號直接看 60分K × 日K 圖表細節。</div>

<div class="thermo">
  <div class="thermo-top">
    <b>🌡️ 盤面溫度計（不含VIX，共 {n_eq} 檔個股/ETF）</b>
    <span>
      <b style="color:#3dd68c">多方大魔王 {n_boss_bull} 檔 ({bull_pct}%)</b>
      &nbsp;vs&nbsp;
      <b style="color:#ff6b6b">空方大魔王 {n_boss_bear} 檔 ({bear_pct}%)</b>
      ｜ 可找買點 <b>{bucket_counts.get('bull_entry', 0)}</b> 檔 · 已噴高勿追 <b>{bucket_counts.get('bull_extended', 0)}</b> 檔 · 盤底觀察 <b>{bucket_counts.get('turnaround_watch', 0)}</b> 檔
    </span>
  </div>
  <div class="thermo-bar">
    <div class="thermo-bull" style="width:{bull_pct}%"></div>
    <div class="thermo-bear" style="width:{bear_pct}%"></div>
  </div>
  <div class="thermo-note">
    💡 <b>判讀重點</b>：目前 <b>{bear_pct}%</b> 標的位於 60分K 大魔王(240MA)下方——刀神三刀流原則為「<b>大魔王向下不積極做多、沒把握不動手</b>」；偏多聚焦類別 ①，已噴高者看類別 ② 等拉回，其餘多為盤底觀察或空方防守。
  </div>
</div>

<details class="guide">
  <summary>⚔️ 30 秒看懂「刀神三刀流」均線配色與進出場規則</summary>
  <div class="guide-grid">
    <div class="guide-box">
      <h4>1. 三兄弟均線（圖上配色）</h4>
      <ul>
        <li><b style="color:#fb923c">小橘 240MA（大魔王）</b>：正斜率往上＝多方環境；負斜率往下＝空方環境。</li>
        <li><b style="color:#4ade80">小綠 60MA（二哥）</b>：中期成本與波段支撐／壓力。</li>
        <li><b style="color:#38bdf8">小藍 20MA（小弟）</b>：短線成本，回測小藍不破常為順勢買點。</li>
        <li><b style="color:#e2e8f0">5MA（虛線）</b>：極短線攻擊線，噴高時作為移動停利線。</li>
      </ul>
    </div>
    <div class="guide-box">
      <h4>2. 圖上三條進出參考虛線</h4>
      <ul>
        <li><b style="color:#3dd68c">🟢 綠色虛線（進場／觸發價）</b>：回測支撐買點或突破確認價。</li>
        <li><b style="color:#f43f5e">🔴 紅色虛線（停損／出場價）</b>：關鍵K防守位，跌破即嚴守紀律出場。</li>
        <li><b style="color:#f0c14b">🟡 金色虛線（目標／停利價）</b>：前高壓力或 1:1 順勢對稱目標價。</li>
      </ul>
    </div>
    <div class="guide-box">
      <h4>3. 雙斜率與四大訊號</h4>
      <ul>
        <li><b>雙正斜率（↑↑）</b>：小藍與小綠同步上揚，動能最強。</li>
        <li><b>順勢回測</b>：大魔王偏多時拉回均線不破，風險報酬比最好。</li>
        <li><b>三顧茅廬</b>：均線走緩、K棒緊貼小藍守底，等站穩觸發價再進。</li>
        <li><b>正／負乖離過大</b>：90度急漲勿追高、急跌勿追空，等回歸均線。</li>
      </ul>
    </div>
  </div>
</details>

<h2 id="battle-plan">📋 六大戰情分類與進出價總覽 <small>點代號跳圖表 · 點標題展開／收合</small></h2>
{overview_html}

<div class="toolbar" id="toolbar">
  <button class="fbtn active" data-filter="all">全部 ({len(items)})</button>
  <button class="fbtn" data-filter="bucket_bull_entry">① 可找買點 ({bucket_counts.get('bull_entry', 0)})</button>
  <button class="fbtn" data-filter="bucket_bull_extended">② 噴高勿追 ({bucket_counts.get('bull_extended', 0)})</button>
  <button class="fbtn" data-filter="bucket_turnaround_watch">③ 盤底轉折 ({bucket_counts.get('turnaround_watch', 0)})</button>
  <button class="fbtn" data-filter="bucket_bear_pressure">④ 空方死叉 ({bucket_counts.get('bear_pressure', 0)})</button>
  <button class="fbtn" data-filter="bucket_bear_oversold">⑤ 負乖離超跌 ({bucket_counts.get('bear_oversold', 0)})</button>
  <button class="fbtn" data-filter="bucket_chop_wait">⑥ 糾結整理 ({bucket_counts.get('chop_wait', 0)})</button>
  <span class="filter-count" id="filterCount">顯示 {len(items)} / {len(items)} 檔</span>
  <input type="text" class="search-box" id="searchInput" placeholder="搜尋代號 (如 ANET)..."/>
</div>

<div class="legend">
  <span><i style="background:#e2e8f0"></i>5MA</span>
  <span><i style="background:#38bdf8"></i>小藍 20MA</span>
  <span><i style="background:#4ade80"></i>小綠 60MA</span>
  <span><i style="background:#fb923c;height:4px"></i>小橘 240MA</span>
  <span><i style="background:#3dd68c"></i>進場/觸發價</span>
  <span><i style="background:#f43f5e"></i>停損/出場價</span>
  <span><i style="background:#f0c14b"></i>目標/停利價</span>
</div>

<div id="cards-container">
{''.join(card_sections_html)}
</div>

<h2>全部清單（依代號排序） <small>點擊代號跳回上方圖表</small></h2>
<div class="wrap">
<table class="full-tbl">
<thead>
<tr>
  <th>代號</th>
  <th class="num">收盤</th>
  <th class="num">日漲跌</th>
  <th>三刀流訊號</th>
  <th>60m大魔王</th>
  <th>60m雙斜率</th>
  <th class="num">小藍20MA</th>
  <th class="num">小綠60MA</th>
  <th class="num">小橘240MA</th>
  <th class="num">離60MA乖離</th>
  <th>日K格局</th>
</tr>
</thead>
<tbody>
{table_rows_html}
</tbody>
</table>
</div>

<div class="footer">
  刀神三刀流（均線三刀流＋雙斜率）戰情分類與進出價報表 · 60分K 主戰場 × 日K 大格局共振 · 數值與歷史統計僅為技術教學與參考，非投資建議 · report_daoshen.html
</div>
<a class="back-top" href="#battle-plan">↑ 回分類總覽</a>

<script>
const CHART_DATA = {chart_json};

function drawHLine(ctx, y, padL, W, padR, color, label) {{
  ctx.save();
  ctx.strokeStyle = color;
  ctx.setLineDash([4, 4]);
  ctx.lineWidth = 1.1;
  ctx.beginPath();
  ctx.moveTo(padL, y);
  ctx.lineTo(W - padR, y);
  ctx.stroke();
  ctx.setLineDash([]);
  if (label) {{
    ctx.font = 'bold 9.5px -apple-system, Consolas, sans-serif';
    const tw = ctx.measureText(label).width;
    const bx = padL + 4;
    const by = y - 12;
    ctx.fillStyle = 'rgba(13,16,22,0.82)';
    ctx.fillRect(bx - 2, by - 1, tw + 6, 13);
    ctx.fillStyle = color;
    ctx.fillText(label, bx + 1, by + 9);
  }}
  ctx.restore();
}}

function drawCandleChart(canvas, hoverIdx = -1) {{
  const ticker = canvas.dataset.ticker;
  const tf = canvas.dataset.tf;
  const entry = CHART_DATA[ticker];
  if (!entry || !entry[tf]) return;
  const d = entry[tf];
  const n = d.c.length;
  if (n < 2) return;

  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const rect = canvas.getBoundingClientRect();
  const W = Math.max(280, Math.round(rect.width));
  const H = Math.max(150, Math.round(rect.height));
  if (canvas.width !== W * dpr || canvas.height !== H * dpr) {{
    canvas.width = W * dpr;
    canvas.height = H * dpr;
  }}
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const padL = 8, padR = 54, padT = 22, padB = 22;
  const volH = tf === '60m' ? 32 : 18;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB - volH - 6;

  ctx.fillStyle = '#0d1016';
  ctx.fillRect(0, 0, W, H);

  let pMin = Infinity, pMax = -Infinity;
  for (let i = 0; i < n; i++) {{
    if (d.l[i] < pMin) pMin = d.l[i];
    if (d.h[i] > pMax) pMax = d.h[i];
  }}
  const priceSpan = Math.max(pMax - pMin, pMax * 0.02);
  let yMin = pMin, yMax = pMax;
  for (const key of ['m5', 'm20', 'm60', 'm240']) {{
    const arr = d[key];
    for (let i = 0; i < n; i++) {{
      const v = arr[i];
      if (v != null && v >= pMin - priceSpan * 0.65 && v <= pMax + priceSpan * 0.65) {{
        if (v < yMin) yMin = v;
        if (v > yMax) yMax = v;
      }}
    }}
  }}
  if (tf === '60m') {{
    for (const v of [entry.p_in, entry.p_stop, entry.p_tgt]) {{
      if (v != null && v >= pMin - priceSpan * 0.45 && v <= pMax + priceSpan * 0.45) {{
        if (v < yMin) yMin = v;
        if (v > yMax) yMax = v;
      }}
    }}
  }}
  const margin = (yMax - yMin) * 0.09 || 1;
  yMin -= margin;
  yMax += margin;

  const xOf = i => padL + ((i + 0.5) / n) * plotW;
  const yOf = p => padT + (1 - (p - yMin) / (yMax - yMin)) * plotH;

  ctx.strokeStyle = '#1c222d';
  ctx.lineWidth = 1;
  ctx.font = '10px -apple-system, Consolas, monospace';
  ctx.fillStyle = '#7d8590';
  const gridN = tf === '60m' ? 5 : 4;
  for (let g = 0; g <= gridN; g++) {{
    const py = padT + (g / gridN) * plotH;
    const pVal = yMax - (g / gridN) * (yMax - yMin);
    ctx.beginPath();
    ctx.moveTo(padL, py);
    ctx.lineTo(W - padR, py);
    ctx.stroke();
    ctx.fillText(pVal.toFixed(pVal >= 100 ? 1 : 2), W - padR + 4, py + 3);
  }}

  const xTicks = W < 420 ? 3 : (tf === '60m' ? 5 : 4);
  for (let k = 0; k < xTicks; k++) {{
    const idx = Math.min(n - 1, Math.round((k / (xTicks - 1)) * (n - 1)));
    const x = xOf(idx);
    ctx.strokeStyle = '#171c26';
    ctx.beginPath();
    ctx.moveTo(x, padT);
    ctx.lineTo(x, H - padB);
    ctx.stroke();
    const lbl = d.t[idx];
    ctx.fillStyle = '#7d8590';
    const tw = ctx.measureText(lbl).width;
    const lx = Math.max(padL, Math.min(W - padR - tw, x - tw / 2));
    ctx.fillText(lbl, lx, H - 6);
  }}

  const volTop = padT + plotH + 6;
  let vMax = 0;
  for (let i = 0; i < n; i++) if (d.v[i] > vMax) vMax = d.v[i];
  const barW = Math.max(1.2, (plotW / n) * 0.68);
  if (vMax > 0) {{
    for (let i = 0; i < n; i++) {{
      const vh = (d.v[i] / vMax) * volH;
      const x = xOf(i) - barW / 2;
      ctx.fillStyle = d.c[i] >= d.o[i] ? 'rgba(61,214,140,0.28)' : 'rgba(255,107,107,0.28)';
      ctx.fillRect(x, volTop + volH - vh, barW, vh);
    }}
  }}

  if (tf === '60m') {{
    const planLines = [
      [entry.p_tgt,  'rgba(240,193,75,0.85)', entry.l_tgt],
      [entry.p_in,   'rgba(61,214,140,0.85)', entry.l_in],
      [entry.p_stop, 'rgba(244,63,94,0.85)',  entry.l_stop],
    ];
    for (const [val, col, lbl] of planLines) {{
      if (val != null && val >= yMin && val <= yMax) {{
        drawHLine(ctx, yOf(val), padL, W, padR, col, lbl);
      }}
    }}
  }}

  for (let i = 0; i < n; i++) {{
    const x = xOf(i);
    const o = d.o[i], h = d.h[i], l = d.l[i], c = d.c[i];
    const color = c >= o ? '#3dd68c' : '#ff6b6b';
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, yOf(h));
    ctx.lineTo(x, yOf(l));
    ctx.stroke();

    const y1 = yOf(Math.max(o, c));
    const y2 = yOf(Math.min(o, c));
    ctx.fillRect(x - barW / 2, y1, barW, Math.max(1.2, y2 - y1));
  }}

  ctx.save();
  ctx.beginPath();
  ctx.rect(padL, padT, plotW, plotH);
  ctx.clip();

  const maDefs = [
    {{ key: 'm5',   color: 'rgba(226,232,240,0.65)', width: 1,   dash: [3, 3] }},
    {{ key: 'm20',  color: '#38bdf8',                width: 1.7, dash: [] }},
    {{ key: 'm60',  color: '#4ade80',                width: 1.8, dash: [] }},
    {{ key: 'm240', color: '#fb923c',                width: 2.2, dash: [] }},
  ];
  for (const def of maDefs) {{
    const arr = d[def.key];
    ctx.strokeStyle = def.color;
    ctx.lineWidth = def.width;
    ctx.setLineDash(def.dash);
    ctx.beginPath();
    let started = false;
    for (let i = 0; i < n; i++) {{
      const v = arr[i];
      if (v == null) {{ started = false; continue; }}
      const x = xOf(i), y = yOf(v);
      if (!started) {{ ctx.moveTo(x, y); started = true; }}
      else ctx.lineTo(x, y);
    }}
    ctx.stroke();
  }}
  ctx.setLineDash([]);

  if (tf === '60m' && entry.cross && entry.cross.type !== 'none' && entry.cross.bars_ago != null) {{
    const ci = n - 1 - entry.cross.bars_ago;
    if (ci >= 0 && ci < n && d.m20[ci] != null) {{
      const cx = xOf(ci), cy = yOf(d.m20[ci]);
      ctx.beginPath();
      ctx.arc(cx, cy, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = entry.cross.type === 'golden' ? '#3dd68c' : '#ff6b6b';
      ctx.fill();
      ctx.strokeStyle = '#ffffff';
      ctx.lineWidth = 1.2;
      ctx.stroke();
    }}
  }}
  ctx.restore();

  const last240 = d.m240[n - 1];
  if (last240 != null && (last240 > yMax || last240 < yMin)) {{
    const dirTxt = last240 > yMax ? `▲ 大魔王240MA ${{last240.toFixed(1)}}` : `▼ 大魔王240MA ${{last240.toFixed(1)}}`;
    ctx.fillStyle = 'rgba(251,146,60,0.92)';
    ctx.font = '10px -apple-system, sans-serif';
    const tw = ctx.measureText(dirTxt).width;
    ctx.fillText(dirTxt, Math.max(padL + 4, W - padR - tw - 4), last240 > yMax ? padT + 12 : padT + plotH - 5);
  }}

  const lastC = d.c[n - 1];
  const ly = Math.max(padT + 8, Math.min(padT + plotH - 8, yOf(lastC)));
  ctx.fillStyle = d.c[n - 1] >= d.o[n - 1] ? '#14532d' : '#7f1d1d';
  ctx.fillRect(W - padR + 1, ly - 8, padR - 2, 16);
  ctx.fillStyle = '#ffffff';
  ctx.font = 'bold 10px -apple-system, Consolas, monospace';
  ctx.fillText(lastC.toFixed(lastC >= 100 ? 1 : 2), W - padR + 4, ly + 3);

  const hi = (hoverIdx >= 0 && hoverIdx < n) ? hoverIdx : n - 1;
  const f = v => v == null ? '—' : v.toFixed(v >= 100 ? 1 : 2);
  ctx.font = '10px -apple-system, Consolas, monospace';
  const hud = W < 420
    ? `${{d.t[hi]}} 收:${{f(d.c[hi])}} 藍:${{f(d.m20[hi])}} 綠:${{f(d.m60[hi])}}`
    : `${{d.t[hi]}}  收:${{f(d.c[hi])}}  5M:${{f(d.m5[hi])}}  藍:${{f(d.m20[hi])}}  綠:${{f(d.m60[hi])}}  橘:${{f(d.m240[hi])}}`;
  ctx.fillStyle = '#c9d1d9';
  ctx.fillText(hud, padL + 2, 14);

  if (hoverIdx >= 0 && hoverIdx < n) {{
    const hx = xOf(hoverIdx);
    const hy = yOf(d.c[hoverIdx]);
    ctx.save();
    ctx.strokeStyle = 'rgba(148,163,184,0.5)';
    ctx.setLineDash([3, 3]);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(hx, padT);
    ctx.lineTo(hx, H - padB);
    ctx.moveTo(padL, hy);
    ctx.lineTo(W - padR, hy);
    ctx.stroke();
    ctx.restore();
  }}
}}

const rendered = new WeakSet();
function handlePointer(canvas, clientX) {{
  const rect = canvas.getBoundingClientRect();
  const x = clientX - rect.left;
  const entry = CHART_DATA[canvas.dataset.ticker];
  if (!entry) return;
  const d = entry[canvas.dataset.tf];
  const padL = 8, padR = 54;
  const plotW = Math.max(1, rect.width - padL - padR);
  const idx = Math.floor(((x - padL) / plotW) * d.c.length);
  if (idx >= 0 && idx < d.c.length) drawCandleChart(canvas, idx);
}}

function initCanvas(canvas) {{
  if (rendered.has(canvas)) return;
  rendered.add(canvas);
  drawCandleChart(canvas, -1);

  canvas.addEventListener('mousemove', e => handlePointer(canvas, e.clientX));
  canvas.addEventListener('mouseleave', () => drawCandleChart(canvas, -1));
  canvas.addEventListener('touchstart', e => {{
    if (e.touches && e.touches.length) handlePointer(canvas, e.touches[0].clientX);
  }}, {{ passive: true }});
  canvas.addEventListener('touchmove', e => {{
    if (e.touches && e.touches.length) handlePointer(canvas, e.touches[0].clientX);
  }}, {{ passive: true }});
}}

const io = new IntersectionObserver((entries) => {{
  for (const e of entries) {{
    if (e.isIntersecting) {{
      initCanvas(e.target);
      io.unobserve(e.target);
    }}
  }}
}}, {{ rootMargin: '350px 0px' }});
document.querySelectorAll('canvas.kchart').forEach(c => io.observe(c));

let resizeTimer;
window.addEventListener('resize', () => {{
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {{
    document.querySelectorAll('canvas.kchart').forEach(c => {{
      if (rendered.has(c)) drawCandleChart(c, -1);
    }});
  }}, 150);
}});

// Filter & Search
let activeFilter = 'all';
const cards = Array.from(document.querySelectorAll('.card'));
const groups = Array.from(document.querySelectorAll('.card-group'));
const tblMains = Array.from(document.querySelectorAll('tr.tbl-main'));
const tblSubs = Array.from(document.querySelectorAll('tr.tbl-sub'));
const searchInput = document.getElementById('searchInput');
const countEl = document.getElementById('filterCount');

function applyFilters() {{
  const q = searchInput.value.trim().toUpperCase();
  let shown = 0;

  for (const el of cards) {{
    const sym = el.dataset.ticker.toUpperCase();
    const tags = el.dataset.tags.split(' ');
    const ok = (activeFilter === 'all' || tags.includes(activeFilter)) && (!q || sym.includes(q));
    el.classList.toggle('hidden', !ok);
    if (ok) {{
      shown++;
      el.querySelectorAll('canvas.kchart').forEach(c => {{
        if (rendered.has(c)) drawCandleChart(c, -1);
      }});
    }}
  }}

  for (const g of groups) {{
    const hasVis = g.querySelector('.card:not(.hidden)') !== null;
    g.classList.toggle('hidden', !hasVis);
  }}

  for (let i = 0; i < tblMains.length; i++) {{
    const sym = tblMains[i].dataset.ticker.toUpperCase();
    const tags = tblMains[i].dataset.tags.split(' ');
    const ok = (activeFilter === 'all' || tags.includes(activeFilter)) && (!q || sym.includes(q));
    tblMains[i].classList.toggle('hidden', !ok);
    tblSubs[i].classList.toggle('hidden', !ok);
  }}
  countEl.textContent = `顯示 ${{shown}} / ${{cards.length}} 檔`;
}}

document.querySelectorAll('.fbtn').forEach(btn => {{
  btn.addEventListener('click', () => {{
    document.querySelectorAll('.fbtn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    activeFilter = btn.dataset.filter;
    applyFilters();
  }});
}});
searchInput.addEventListener('input', applyFilters);
</script>
</body>
</html>
"""


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    repo_root = base_dir.parent
    in_path = base_dir / "analysis_daoshen.json"
    out_path = repo_root / "report_daoshen.html"

    with open(in_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    html_out = build_html(data)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_out)

    size_kb = out_path.stat().st_size / 1024.0
    print(f"Generated {out_path} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
