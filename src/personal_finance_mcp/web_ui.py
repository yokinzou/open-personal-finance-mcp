from __future__ import annotations

import html
import json
from typing import Any

from personal_finance_mcp.charts import (
    render_category_trend_svg,
    render_hero_net_worth_sparkline_svg,
    render_net_worth_trend_svg,
    render_spending_trend_svg,
)

PWA_MANIFEST_JSON = """{
  "name": "Personal Finance",
  "short_name": "Finance",
  "start_url": "/web",
  "display": "standalone",
  "background_color": "#f2f2f7",
  "theme_color": "#111827",
  "icons": [
    {
      "src": "/web/icon.svg",
      "sizes": "any",
      "type": "image/svg+xml"
    }
  ]
}"""

APP_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#111827"/>
      <stop offset="100%" stop-color="#0f766e"/>
    </linearGradient>
  </defs>
  <rect width="180" height="180" rx="40" fill="url(#g)"/>
  <path d="M38 122 L72 86 L100 104 L142 54" fill="none" stroke="#34d399" stroke-width="12" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="142" cy="54" r="9" fill="#ffffff"/>
</svg>"""


def render_dashboard_html(
    nw: dict[str, Any],
    spending: dict[str, Any],
    cash_accounts: list[dict[str, Any]],
    active_month: str,
    msg: str | None,
    dca_data: dict[str, Any] | None = None,
    nw_trend: list[dict[str, Any]] | None = None,
    spend_trend: list[dict[str, Any]] | None = None,
    bank_conns: list[dict[str, Any]] | None = None,
    eb_configured: bool = False,
    recent_txs: list[dict[str, Any]] | None = None,
    override_dca_amount: float | None = None,
    available_months: list[str] | None = None,
    selected_category: str | None = None,
    selected_subcategory: str | None = None,
    include_one_off: bool = True,
    auto_sync_times: tuple[str, ...] = ("12:40", "20:00"),
    auto_sync_tz: str = "Europe/Amsterdam",
    cat_trend: list[dict[str, Any]] | None = None,
) -> str:
    cny_rate = float(nw["eur_to_cny_rate"])
    cny_date = str(nw["eur_to_cny_date"])
    rec_spend_cny = spending["recurring_spending_eur"] * cny_rate
    total_spend_cny = spending["total_spending_eur"] * cny_rate
    one_off_cny = spending["one_off_spending_eur"] * cny_rate

    hero_nw_svg = render_hero_net_worth_sparkline_svg(nw, nw_trend or [], dca_data)
    nw_svg = render_net_worth_trend_svg(nw_trend or [])
    spend_svg = render_spending_trend_svg(spend_trend or [])
    cat_trend_svg = render_category_trend_svg(cat_trend or [], active_month=active_month, cny_rate=cny_rate)

    banner_html = (
        f"<div class='toast' id='toast'><span>{html.escape(msg)}</span>"
        f"<button type='button' class='toast-close' onclick=\"this.parentElement.remove()\">✕</button></div>"
        if msg
        else ""
    )

    accounts_list_html = _render_accounts_list(nw["accounts"])
    spending_cats_html = _render_spending_categories(
        spending["by_category_eur"],
        spending.get("by_subcategory_eur") or {},
        spending["total_spending_eur"],
        cny_rate,
        active_month=active_month,
        selected_category=selected_category,
        selected_subcategory=selected_subcategory,
        by_cat_count=spending.get("by_category_count") or {},
        by_subcat_count=spending.get("by_subcategory_count") or {},
        by_cat_one_off=spending.get("by_category_one_off_eur") or {},
        by_subcat_one_off=spending.get("by_subcategory_one_off_eur") or {},
    )
    recent_txs_html = _render_recent_transactions(recent_txs or [], cny_rate)
    month_pills_html = _render_month_filter(available_months or [active_month], active_month)

    cat_legend_html = (
        "<div class='cat-legend'>"
        "<span><span class='dot' style='background:#2563eb'></span>Recurring</span>"
        "<span><span class='dot' style='background:#f97316'></span>One-off</span>"
        "</div>"
    )

    if selected_category and selected_subcategory:
        sub_label = "general" if selected_subcategory == "__none__" else selected_subcategory
        tx_detail_heading = (
            f"Transactions · {html.escape(active_month)} · "
            f"<strong>{html.escape(selected_category)} / {html.escape(sub_label)}</strong> ({len(recent_txs or [])})"
        )
        clear_cat_html = (
            f"<a class='clear-chip' href='/web?month={html.escape(active_month)}&category={html.escape(selected_category)}#tx-detail'>All {html.escape(selected_category)}</a> "
            f"<a class='clear-chip' href='/web?month={html.escape(active_month)}#spend'>Clear ✕</a>"
        )
    elif selected_category:
        tx_detail_heading = (
            f"Transactions · {html.escape(active_month)} · <strong>{html.escape(selected_category)}</strong> ({len(recent_txs or [])})"
        )
        clear_cat_html = (
            f"<a class='clear-chip' href='/web?month={html.escape(active_month)}#spend'>All categories ✕</a>"
        )
    else:
        tx_detail_heading = f"Transactions · {html.escape(active_month)} ({len(recent_txs or [])})"
        clear_cat_html = ""
    initial_dca_amt = (
        float(override_dca_amount)
        if override_dca_amount is not None and override_dca_amount > 0
        else (float(dca_data["plan"]["monthly_target_eur"]) if dca_data else 1000.0)
    )
    home_dca_html = _render_dca_schedule_card(
        dca_data,
        return_tab="overview",
        include_custom_drawer=False,
        initial_dca_amount=initial_dca_amt,
    )
    sync_tab_html = _render_sync_tab(
        cash_accounts,
        bank_conns or [],
        eb_configured,
        auto_sync_times=auto_sync_times,
        auto_sync_tz=auto_sync_tz,
    )
    dca_calc_payload = _build_dca_client_payload(dca_data, float(nw["cash_eur"]), initial_dca_amt)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
<meta name="apple-mobile-web-app-title" content="Finance" />
<meta name="theme-color" content="#f2f2f7" />
<link rel="manifest" href="/web/manifest.webmanifest" />
<link rel="apple-touch-icon" href="/web/icon.svg" />
<title>Personal Finance MCP</title>
<style>
  :root {{
    --bg: #f2f2f7;
    --card: #ffffff;
    --ink: #111827;
    --muted: #6b7280;
    --line: #e5e5ea;
    --accent: #007aff;
    --green: #10b981;
    --green-dark: #047857;
    --amber: #f59e0b;
    --red: #ef4444;
    --radius: 16px;
  }}
  * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
  html, body {{
    margin: 0; padding: 0; background: var(--bg); color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "Helvetica Neue", sans-serif;
    font-size: 15px; line-height: 1.4;
    -webkit-font-smoothing: antialiased;
  }}
  .app-shell {{
    max-width: 720px;
    margin: 0 auto;
    padding: calc(12px + env(safe-area-inset-top)) 16px calc(92px + env(safe-area-inset-bottom));
    min-height: 100dvh;
  }}
  .top-bar {{
    display: flex; align-items: center; justify-content: space-between;
    margin-bottom: 12px; padding: 2px 2px 0;
  }}
  .app-title {{ font-size: 24px; font-weight: 700; letter-spacing: -0.02em; margin: 0; }}
  .fx-pill {{
    font-size: 11px; font-weight: 600; color: #374151;
    background: #e5e7eb; padding: 4px 9px; border-radius: 999px;
    font-variant-numeric: tabular-nums;
  }}
  .toast {{
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    background: #ecfdf5; border: 1px solid #a7f3d0; color: #065f46;
    padding: 10px 12px; border-radius: 12px; margin-bottom: 12px; font-size: 13px; font-weight: 500;
  }}
  .toast-close {{
    background: none; border: none; color: #065f46; font-size: 14px; padding: 2px 6px; cursor: pointer;
  }}
  .hero {{
    background: linear-gradient(145deg, #0f172a 0%, #1e293b 55%, #0f4c5c 100%);
    color: #ffffff; border-radius: 22px; padding: 20px 18px 18px;
    box-shadow: 0 10px 26px rgba(15, 23, 42, 0.16);
    margin-bottom: 16px;
  }}
  .hero-top {{
    display: flex; align-items: stretch; justify-content: space-between;
    gap: 14px; flex-wrap: wrap;
  }}
  .hero-left {{ flex: 0 0 auto; min-width: 190px; }}
  .hero-chart-box {{
    flex: 1 1 260px; min-width: 240px;
    background: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.11);
    border-radius: 14px;
    padding: 6px 8px 2px;
    display: flex; align-items: center;
  }}
  .hero-spark-svg {{ width: 100%; height: auto; display: block; }}
  .hero-kicker {{ font-size: 12px; color: rgba(255,255,255,0.72); font-weight: 500; letter-spacing: 0.02em; text-transform: uppercase; }}
  .hero-eur {{ font-size: 34px; font-weight: 700; letter-spacing: -0.03em; margin-top: 4px; font-variant-numeric: tabular-nums; }}
  .hero-cny {{ font-size: 16px; color: #6ee7b7; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums; }}
  .hero-chips {{
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-top: 16px;
  }}
  .chip {{
    background: rgba(255,255,255,0.10); border: 1px solid rgba(255,255,255,0.12);
    border-radius: 12px; padding: 9px 10px;
  }}
  .chip-label {{ font-size: 11px; color: rgba(255,255,255,0.7); }}
  .chip-val {{ font-size: 14px; font-weight: 700; margin-top: 2px; font-variant-numeric: tabular-nums; }}
  .chip-sub {{ font-size: 11px; color: rgba(255,255,255,0.68); font-variant-numeric: tabular-nums; }}

  .section-title {{
    font-size: 13px; font-weight: 600; color: var(--muted);
    text-transform: uppercase; letter-spacing: 0.04em;
    margin: 18px 4px 8px;
  }}
  .card {{
    background: var(--card); border-radius: var(--radius);
    padding: 14px 16px; margin-bottom: 12px;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
  }}
  .card-flush {{ padding: 0; overflow: hidden; }}
  .card h3 {{ margin: 0 0 6px; font-size: 15px; font-weight: 650; }}

  .legend {{ display: flex; flex-wrap: wrap; gap: 10px; font-size: 11px; color: var(--muted); margin-bottom: 8px; }}
  .dot {{ display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 4px; vertical-align: middle; }}
  .chart-svg {{ width: 100%; height: auto; display: block; border-radius: 10px; }}

  .list-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 13px 16px; border-bottom: 1px solid var(--line);
  }}
  .list-row:last-child {{ border-bottom: none; }}
  .row-left {{ display: flex; align-items: center; gap: 11px; min-width: 0; flex: 1; }}
  .avatar {{
    width: 36px; height: 36px; border-radius: 10px; flex-shrink: 0;
    display: flex; align-items: center; justify-content: center;
    font-size: 16px; font-weight: 700; background: #eef2ff; color: #3730a3;
  }}
  .avatar-investment {{ background: #ecfdf5; color: #047857; }}
  .avatar-property {{ background: #fef3c7; color: #b45309; }}
  .avatar-mortgage, .avatar-liability {{ background: #fee2e2; color: #b91c1c; }}
  .avatar-cash {{ background: #eff6ff; color: #1d4ed8; }}
  .row-title {{ font-size: 15px; font-weight: 600; color: var(--ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .row-sub {{ font-size: 12px; color: var(--muted); margin-top: 1px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .row-right {{ text-align: right; flex-shrink: 0; font-variant-numeric: tabular-nums; }}
  .amt-main {{ font-size: 15px; font-weight: 650; color: var(--ink); }}
  .amt-sub {{ font-size: 12px; color: var(--muted); margin-top: 1px; }}

  .badge {{
    display: inline-block; font-size: 11px; font-weight: 600;
    padding: 2px 7px; border-radius: 999px; background: #f3f4f6; color: #4b5563;
  }}
  .badge-green {{ background: #ecfdf5; color: #047857; }}
  .badge-amber {{ background: #fffbeb; color: #b45309; }}

  .progress-track {{ display: flex; height: 7px; background: #e5e7eb; border-radius: 999px; overflow: hidden; margin-top: 7px; }}
  .progress-fill {{ height: 100%; background: #2563eb; }}
  .progress-fill-oneoff {{ height: 100%; background: #f97316; }}

  /* Clickable iOS check-in pill */
  .inline-form {{ display: inline; margin: 0; }}
  .status-btn {{
    display: inline-flex; align-items: center; justify-content: center; gap: 5px;
    min-height: 36px; min-width: 92px; padding: 6px 12px;
    border-radius: 999px; font-size: 13px; font-weight: 650;
    cursor: pointer; border: 1.5px solid #d1d5db; background: #ffffff; color: #374151;
    transition: transform 0.1s ease, background 0.15s ease, border-color 0.15s ease;
  }}
  .status-btn:active {{ transform: scale(0.95); }}
  .status-done {{ background: #10b981; border-color: #10b981; color: #ffffff; }}
  .status-partial {{ background: #fffbeb; border-color: #f59e0b; color: #b45309; }}
  .status-missed {{ background: #fef2f2; border-color: #ef4444; color: #b91c1c; }}

  /* Forms (16px font prevents iOS Safari auto-zoom) */
  .ios-form {{ display: flex; flex-direction: column; gap: 10px; margin-top: 10px; }}
  .form-row-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
  .ios-input, .ios-select {{
    width: 100%; padding: 11px 12px; font-size: 16px;
    border: 1px solid #d1d5db; border-radius: 12px; background: #f9fafb; color: var(--ink);
    appearance: none; -webkit-appearance: none;
  }}
  .ios-btn {{
    width: 100%; padding: 12px 16px; font-size: 15px; font-weight: 650;
    border: none; border-radius: 12px; background: var(--accent); color: #ffffff; cursor: pointer;
  }}
  .ios-btn-dark {{ background: #111827; }}
  .ios-btn:active {{ opacity: 0.85; }}

  details.drawer summary {{
    list-style: none; cursor: pointer; font-size: 14px; font-weight: 600;
    color: var(--accent); padding: 4px 0; display: flex; align-items: center; justify-content: space-between;
  }}
  details.drawer summary::-webkit-details-marker {{ display: none; }}

  /* Tabs */
  .tab-panel {{ display: none; }}
  .tab-panel.active {{ display: block; }}

  /* iOS Frosted Glass Bottom Tab Bar */
  .tab-bar {{
    position: fixed; left: 0; right: 0; bottom: 0; z-index: 50;
    background: rgba(255, 255, 255, 0.84);
    backdrop-filter: saturate(180%) blur(20px);
    -webkit-backdrop-filter: saturate(180%) blur(20px);
    border-top: 1px solid rgba(0, 0, 0, 0.08);
    padding: 6px 8px calc(8px + env(safe-area-inset-bottom));
  }}
  .tab-bar-inner {{
    max-width: 720px; margin: 0 auto;
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px;
  }}
  .tab-btn {{
    background: none; border: none; padding: 4px 2px; cursor: pointer;
    display: flex; flex-direction: column; align-items: center; gap: 2px;
    color: #8e8e93; font-size: 10px; font-weight: 600;
  }}
  .tab-btn svg {{ width: 23px; height: 23px; stroke: currentColor; fill: none; stroke-width: 1.9; stroke-linecap: round; stroke-linejoin: round; }}
  .tab-btn.active {{ color: var(--accent); }}

  .empty-state {{ padding: 18px 16px; text-align: center; color: var(--muted); font-size: 13px; }}
  .dca-metrics {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; margin-top: 10px; }}
  .spend-top {{
    display: flex; align-items: stretch; justify-content: space-between;
    gap: 14px; flex-wrap: wrap;
  }}
  .spend-left {{
    flex: 0 1 230px; min-width: 195px;
    display: flex; flex-direction: column; justify-content: space-between;
  }}
  .spend-chart-box {{
    flex: 1 1 310px; min-width: 260px;
    background: #f8fafc; border: 1px solid #e5e7eb; border-radius: 14px;
    padding: 6px 8px 2px;
    display: flex; align-items: center;
  }}
  .cat-trend-svg {{ width: 100%; height: auto; display: block; }}
  .mini-stat {{ background: #f8fafc; border-radius: 12px; padding: 10px 12px; }}
  .mini-stat .k {{ font-size: 11px; color: var(--muted); }}
  .mini-stat .v {{ font-size: 16px; font-weight: 700; margin-top: 2px; font-variant-numeric: tabular-nums; }}
  .mini-stat .s {{ font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }}

  /* Excel-like spreadsheet table optimized for iOS mobile */
  .sheet-wrap {{
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
    border-radius: var(--radius);
  }}
  table.sheet {{
    width: 100%;
    border-collapse: separate;
    border-spacing: 0;
    font-size: 12.5px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }}
  table.sheet th, table.sheet td {{
    padding: 8px 9px;
    border-bottom: 1px solid #e5e7eb;
    border-right: 1px solid #f1f5f9;
    text-align: left;
    background: #ffffff;
  }}
  table.sheet th:last-child, table.sheet td:last-child {{ border-right: none; }}
  table.sheet tr:last-child td {{ border-bottom: none; }}
  table.sheet th {{
    background: #f8fafc;
    color: #475569;
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.02em;
    border-bottom: 1.5px solid #cbd5e1;
  }}
  table.sheet th.sticky-col, table.sheet td.sticky-col {{
    position: sticky;
    left: 0;
    z-index: 2;
    font-weight: 650;
    box-shadow: 2px 0 4px rgba(15, 23, 42, 0.04);
  }}
  table.sheet th.sticky-col {{ z-index: 3; background: #f8fafc; }}
  table.sheet tbody tr:nth-child(even) td {{ background: #fafbfc; }}
  table.sheet tbody tr.row-done td {{ background: #f0fdf4; }}
  table.sheet .num {{ text-align: right; }}
  table.sheet .col-center {{ text-align: center; }}
  table.sheet td.cell-edit {{ padding: 4px 6px; }}
  .amt-cell-wrap {{
    display: inline-flex;
    align-items: center;
    justify-content: flex-end;
    gap: 2px;
    padding: 3px 6px;
    border-radius: 7px;
    border: 1px solid #e5e7eb;
    background: #f8fafc;
    transition: border-color 0.15s ease, background 0.15s ease;
  }}
  .amt-cell-wrap:focus-within {{
    border-color: var(--accent);
    background: #ffffff;
    box-shadow: 0 0 0 2px rgba(0, 122, 255, 0.15);
  }}
  .amt-cell-wrap.amt-unlogged {{ color: #9ca3af; background: #f8fafc; border-color: #e5e7eb; }}
  .amt-cell-wrap.amt-zero {{ color: #b45309; background: #fffbeb; border-color: #fde68a; }}
  .amt-cell-wrap.amt-positive {{ color: #047857; background: #ecfdf5; border-color: #a7f3d0; font-weight: 700; }}
  .amt-cell-wrap.amt-saving {{ opacity: 0.6; }}
  .amt-cur {{ font-size: 11.5px; opacity: 0.75; user-select: none; }}
  .amt-cell {{
    width: 60px;
    border: none;
    background: transparent;
    color: inherit;
    font: inherit;
    font-weight: inherit;
    text-align: right;
    padding: 0;
    outline: none;
    font-variant-numeric: tabular-nums;
    -moz-appearance: textfield;
  }}
  .amt-cell-wide {{ width: 72px; }}
  .amt-cell::placeholder {{ color: #9ca3af; opacity: 0.7; }}
  .diff-pos {{ color: #047857; font-weight: 700; }}
  .diff-neg {{ color: #dc2626; font-weight: 700; }}
  .diff-none {{ color: #9ca3af; }}
  .snap-btn {{
    padding: 4px 9px; font-size: 11px; font-weight: 650; border-radius: 7px;
    border: 1px solid #cbd5e1; background: #ffffff; color: #111827; cursor: pointer;
  }}
  .snap-btn:active {{ opacity: 0.75; }}
  .amt-cell::-webkit-outer-spin-button,
  .amt-cell::-webkit-inner-spin-button {{ -webkit-appearance: none; margin: 0; }}
  .seg-links {{ display: inline-flex; background: #f1f5f9; border-radius: 8px; padding: 2px; gap: 2px; }}
  .seg-links a {{
    text-decoration: none; font-size: 11px; font-weight: 650; color: #475569;
    padding: 3px 8px; border-radius: 6px;
  }}
  .seg-links a.active {{ background: #ffffff; color: #111827; box-shadow: 0 1px 2px rgba(0,0,0,0.08); }}
  .dca-picker {{
    display: flex; flex-wrap: wrap; align-items: center; gap: 6px;
    margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--line);
  }}
  .dca-preset {{
    padding: 5px 10px; border-radius: 999px; font-size: 12px; font-weight: 650;
    border: 1px solid #d1d5db; background: #f8fafc; color: #374151; cursor: pointer;
    font-variant-numeric: tabular-nums;
  }}
  .dca-preset.active {{
    background: var(--accent); border-color: var(--accent); color: #ffffff;
  }}
  .dca-custom-wrap {{
    display: inline-flex; align-items: center; gap: 6px; margin-left: auto;
  }}
  .dca-custom-input {{
    width: 88px; padding: 5px 8px; font-size: 16px; font-weight: 650;
    border: 1px solid #cbd5e1; border-radius: 8px; background: #ffffff; color: var(--ink);
    text-align: right; font-variant-numeric: tabular-nums;
  }}
  .dca-save-btn {{
    padding: 6px 10px; font-size: 12px; font-weight: 650; border: none;
    border-radius: 8px; background: #111827; color: #ffffff; cursor: pointer;
  }}
  .month-bar {{
    display: flex; align-items: center; gap: 6px; overflow-x: auto;
    -webkit-overflow-scrolling: touch; padding: 2px 0 10px;
  }}
  .month-pill {{
    text-decoration: none; flex-shrink: 0;
    padding: 6px 12px; border-radius: 999px; font-size: 13px; font-weight: 650;
    background: #ffffff; color: #374151; border: 1px solid #d1d5db;
    font-variant-numeric: tabular-nums;
  }}
  .month-pill.active {{
    background: var(--accent); border-color: var(--accent); color: #ffffff;
  }}
  .cat-details {{ border-bottom: 1px solid var(--line); }}
  .cat-details:last-child {{ border-bottom: none; }}
  .cat-details > summary {{ list-style: none; cursor: pointer; }}
  .cat-details > summary::-webkit-details-marker {{ display: none; }}
  .cat-link {{
    display: block; text-decoration: none; color: inherit;
    padding: 13px 16px; border-bottom: 1px solid var(--line);
    transition: background 0.12s ease;
  }}
  .cat-details > summary.cat-link {{ border-bottom: none; }}
  .cat-link:last-child {{ border-bottom: none; }}
  .cat-link:active, .cat-link:hover {{ background: #f8fafc; }}
  .cat-link.selected {{ background: #eff6ff; }}
  .cat-details[open] > summary.cat-link {{ background: #f8fafc; border-bottom: 1px solid var(--line); }}
  .cat-details[open] .chevron {{ transform: rotate(90deg); }}
  .cat-legend {{
    display: inline-flex; align-items: center; gap: 10px;
    font-size: 11.5px; font-weight: 600; color: var(--muted); flex-shrink: 0;
  }}
  .cat-right {{
    display: flex; align-items: center; gap: 6px; flex-shrink: 0; text-align: right;
  }}
  .cat-right-stack {{
    display: flex; flex-direction: column; align-items: flex-end; line-height: 1.25;
  }}
  .split-pair {{
    font-size: 11.5px; font-weight: 650; font-variant-numeric: tabular-nums; margin-top: 2px;
  }}
  .split-rec {{ color: #2563eb; }}
  .split-rec-zero {{ color: #93c5fd; font-weight: 500; }}
  .split-sep {{ color: #9ca3af; margin: 0 3px; font-weight: 400; }}
  .split-oo {{ color: #ea580c; }}
  .split-oo-zero {{ color: #fdba74; font-weight: 500; }}
  .subcat-box {{
    background: #f8fafc;
    padding: 8px 14px 10px 24px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }}
  .subcat-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    text-decoration: none; color: var(--ink);
    background: #ffffff; border: 1px solid #e5e7eb; border-radius: 10px;
    padding: 8px 11px; font-size: 13px;
  }}
  .subcat-row.selected {{
    border-color: var(--accent); background: #eff6ff; color: #1d4ed8; font-weight: 650;
  }}
  .subcat-all-link {{
    text-decoration: none; font-size: 12px; font-weight: 600; color: var(--accent);
    padding: 3px 4px; align-self: flex-end;
  }}
  .subcat-name {{ font-weight: 600; }}
  .subcat-amt {{ font-variant-numeric: tabular-nums; font-weight: 650; white-space: nowrap; }}
  .chevron {{
    display: inline-block; color: #9ca3af; font-size: 16px; margin-left: 6px; font-weight: 600;
    transition: transform 0.15s ease;
  }}
  .section-bar {{
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin: 18px 4px 8px;
  }}
  .section-bar .section-title {{ margin: 0; }}
  .clear-chip {{
    text-decoration: none; font-size: 12px; font-weight: 600;
    color: var(--accent); background: #eff6ff; padding: 4px 10px; border-radius: 999px;
  }}
  .oneoff-toggle {{
    text-decoration: none; flex-shrink: 0;
    font-size: 12px; font-weight: 650;
    padding: 5px 11px; border-radius: 999px;
    border: 1px solid #d1d5db; background: #ffffff; color: #4b5563;
  }}
  .oneoff-toggle.active {{
    background: #fff7ed; border-color: #f97316; color: #c2410c;
  }}
</style>
</head>
<body>
<div class="app-shell">
  <header class="top-bar">
    <h1 class="app-title">Personal Finance MCP</h1>
    <span class="fx-pill">€1 = ¥{cny_rate:.2f} · {html.escape(cny_date)}</span>
  </header>

  {banner_html}

  <!-- TAB 1: OVERVIEW -->
  <section id="tab-overview" class="tab-panel active" data-tab="overview">
    <div class="hero">
      <div class="hero-top">
        <div class="hero-left">
          <div class="hero-kicker">Total Net Worth · {html.escape(nw['as_of_date'])}</div>
          <div class="hero-eur">€{nw['net_worth_eur']:,.2f}</div>
          <div class="hero-cny">¥{nw['net_worth_cny']:,.2f} CNY</div>
        </div>
        <div class="hero-chart-box">
          {hero_nw_svg}
        </div>
      </div>
      <div class="hero-chips">
        <div class="chip">
          <div class="chip-label">Liquid</div>
          <div class="chip-val">€{nw['liquid_net_worth_eur']:,.0f}</div>
          <div class="chip-sub">¥{nw['liquid_net_worth_cny']:,.0f}</div>
        </div>
        <div class="chip">
          <div class="chip-label">Home Equity</div>
          <div class="chip-val">€{nw['home_equity_eur']:,.0f}</div>
          <div class="chip-sub">¥{nw['home_equity_cny']:,.0f}</div>
        </div>
        <div class="chip">
          <div class="chip-label">{html.escape(active_month)} Spend</div>
          <div class="chip-val">€{spending['recurring_spending_eur']:,.0f}</div>
          <div class="chip-sub">¥{rec_spend_cny:,.0f}</div>
        </div>
      </div>
    </div>

    {home_dca_html}

    <div class="section-title">Accounts ({len(nw['accounts'])})</div>
    <div class="card card-flush">
      {accounts_list_html}
    </div>

    <div class="section-title">Trends</div>
    <div class="card">
      <h3>Monthly Net Worth Trend (12M)</h3>
      <div class="legend">
        <span><span class="dot" style="background:#111827"></span>Total</span>
        <span><span class="dot" style="background:#0d9488"></span>Liquid</span>
        <span><span class="dot" style="background:#d97706"></span>Home Equity</span>
      </div>
      {nw_svg}
    </div>
    <div class="card">
      <h3>Monthly Spending Trend (12M)</h3>
      <div class="legend">
        <span><span class="dot" style="background:#2563eb"></span>Recurring</span>
        <span><span class="dot" style="background:#f97316"></span>One-off</span>
      </div>
      {spend_svg}
    </div>
  </section>

  <!-- TAB 2: MONTHLY SPENDING -->
  <section id="tab-spend" class="tab-panel" data-tab="spend">
    {month_pills_html}
    <div class="card">
      <div class="spend-top">
        <div class="spend-left">
          <div>
            <div class="row-sub">Monthly Spending (expense month) · {html.escape(active_month)}</div>
            <div style="font-size:28px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums;">€{spending['total_spending_eur']:,.2f}</div>
            <div class="row-sub" style="font-size:14px;color:#047857;font-weight:600;">¥{total_spend_cny:,.2f} CNY</div>
            <div class="row-sub">Cash paid this month: €{spending.get('cash_spending_eur', spending['total_spending_eur']):,.2f}</div>
          </div>
          <div class="dca-metrics" style="margin-top:12px;">
            <div class="mini-stat" style="padding:8px 10px;">
              <div class="k">Recurring</div>
              <div class="v" style="font-size:14px;">€{spending['recurring_spending_eur']:,.0f}</div>
              <div class="s">¥{rec_spend_cny:,.0f}</div>
            </div>
            <div class="mini-stat" style="padding:8px 10px;">
              <div class="k">One-off</div>
              <div class="v" style="font-size:14px;">€{spending['one_off_spending_eur']:,.0f}</div>
              <div class="s">Uncat: {spending['uncategorized_expense_count']}</div>
            </div>
          </div>
        </div>
        <div class="spend-chart-box">
          {cat_trend_svg}
        </div>
      </div>
    </div>

    <div class="section-bar" id="cat-list">
      <div class="section-title">By Category (Tap to expand)</div>
      {cat_legend_html}
    </div>
    <div class="card card-flush">
      {spending_cats_html}
    </div>

    <div class="section-bar" id="tx-detail">
      <div class="section-title">{tx_detail_heading}</div>
      {clear_cat_html}
    </div>
    <div class="card card-flush">
      {recent_txs_html}
    </div>
  </section>

  <!-- TAB 4: IMPORT & CONNECTED BANKS -->
  <section id="tab-sync" class="tab-panel" data-tab="sync">
    {sync_tab_html}
  </section>
</div>

<nav class="tab-bar" aria-label="Primary navigation">
  <div class="tab-bar-inner">
    <button type="button" class="tab-btn active" data-target="overview" onclick="switchTab('overview')">
      <svg viewBox="0 0 24 24"><path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5.5v-6.5h-5V21H4a1 1 0 0 1-1-1z"/></svg>
      <span>Overview</span>
    </button>
    <button type="button" class="tab-btn" data-target="spend" onclick="switchTab('spend')">
      <svg viewBox="0 0 24 24"><rect x="2" y="5" width="20" height="14" rx="3"/><path d="M2 10h20"/></svg>
      <span>Spending</span>
    </button>
    <button type="button" class="tab-btn" data-target="sync" onclick="switchTab('sync')">
      <svg viewBox="0 0 24 24"><path d="M21 12a9 9 0 0 1-15.4 6.4L3 16"/><path d="M3 12a9 9 0 0 1 15.4-6.4L21 8"/><path d="M21 3v5h-5"/><path d="M3 21v-5h5"/></svg>
      <span>Banks</span>
    </button>
  </div>
</nav>

<script>
  const HASH_TO_TAB = {{
    '#overview': 'overview',
    '#dca': 'overview',
    '#dca-plan': 'overview',
    '#spend': 'spend',
    '#cat-list': 'spend',
    '#tx-detail': 'spend',
    '#sync': 'sync',
    '#banks': 'sync',
  }};
  function switchTab(name, updateHash = true, scrollTop = true) {{
    document.querySelectorAll('.tab-panel').forEach(el => {{
      el.classList.toggle('active', el.dataset.tab === name);
    }});
    document.querySelectorAll('.tab-btn').forEach(btn => {{
      btn.classList.toggle('active', btn.dataset.target === name);
    }});
    if (updateHash && history.replaceState) {{
      history.replaceState(null, '', '#' + name);
    }}
    if (scrollTop) {{
      window.scrollTo({{ top: 0, behavior: 'instant' }});
    }}
  }}
  (function initTab() {{
    const h = window.location.hash;
    const initial = HASH_TO_TAB[h] || 'overview';
    const keepPos = h === '#tx-detail' || h === '#cat-list';
    switchTab(initial, false, !keepPos);
    if (keepPos) {{
      const el = document.getElementById(h.slice(1));
      if (el) el.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
    }}
  }})();

  const DCA_DATA = {dca_calc_payload};
  let currentDcaTarget = DCA_DATA ? DCA_DATA.initial_dca_amount : 1000;
  function fmtNum(val) {{
    return Math.round(val).toLocaleString('en-US');
  }}
  function addMonthsYM(startYm, offset) {{
    const parts = startYm.split('-');
    const total = Number(parts[0]) * 12 + (Number(parts[1]) - 1) + offset;
    const ny = Math.floor(total / 12);
    const nm = (total % 12) + 1;
    return String(ny).padStart(4, '0') + '-' + String(nm).padStart(2, '0');
  }}
  function formatAmtInput(val) {{
    const n = Number(val);
    if (!Number.isFinite(n) || n <= 0) return '0';
    return Number.isInteger(n) ? String(n) : n.toFixed(2);
  }}
  function recalcDca(monthlyDca) {{
    if (!DCA_DATA || !Number.isFinite(monthlyDca) || monthlyDca <= 0) return;
    currentDcaTarget = monthlyDca;
    const rMonthly = Math.pow(1 + DCA_DATA.annual_return_rate, 1 / 12) - 1;
    const cnyRate = DCA_DATA.eur_to_cny_rate;
    const cashEur = DCA_DATA.other_cash_eur;
    const horizon = DCA_DATA.horizon_months;
    const overrides = DCA_DATA.recorded_overrides || {{}};
    let inv = DCA_DATA.starting_balance_eur;

    const rowsData = DCA_DATA.rows;
    let finalNw = 0;
    let totalActualDca = 0;

    for (let i = 0; i < horizon; i++) {{
      const month = addMonthsYM(DCA_DATA.start_month, i);
      const ov = overrides[month] || null;
      const actualDca = (ov && ov.actual_amount_eur !== null && ov.actual_amount_eur !== undefined)
        ? Number(ov.actual_amount_eur)
        : null;
      const actualNw = (ov && ov.actual_net_worth_eur !== null && ov.actual_net_worth_eur !== undefined)
        ? Number(ov.actual_net_worth_eur)
        : null;

      if (actualDca !== null) totalActualDca += actualDca;

      const monthDca = actualDca !== null ? actualDca : monthlyDca;
      inv = inv * (1 + rMonthly) + monthDca;
      const rowMeta = i < rowsData.length ? rowsData[i] : null;
      const homeEq = rowMeta ? rowMeta.home_equity_eur : DCA_DATA.end_home_equity_eur;
      const totalNw = inv + cashEur + homeEq;

      if (rowMeta) {{
        document.querySelectorAll('tr[data-dca-month="' + month + '"]').forEach(tr => {{
          const cInv = tr.querySelector('.c-inv');
          const cNw = tr.querySelector('.c-nw');
          const cNwCny = tr.querySelector('.c-nw-cny');
          const cDiff = tr.querySelector('.c-nw-diff');
          if (cInv) cInv.textContent = '€' + fmtNum(inv);
          if (cNw) cNw.innerHTML = '<strong>€' + fmtNum(totalNw) + '</strong>';
          if (cNwCny) cNwCny.innerHTML = '<strong>¥' + fmtNum(totalNw * cnyRate) + '</strong>';
          if (cDiff) {{
            if (actualNw === null) {{
              cDiff.textContent = '—';
              cDiff.className = 'num c-nw-diff diff-none';
            }} else {{
              const d = actualNw - totalNw;
              const sign = d >= 0 ? '+' : '−';
              cDiff.textContent = sign + '€' + fmtNum(Math.abs(d));
              cDiff.className = 'num c-nw-diff ' + (d >= 0 ? 'diff-pos' : 'diff-neg');
            }}
          }}
        }});
      }}
      if (i === horizon - 1) {{
        finalNw = totalNw;
      }}
    }}

    document.querySelectorAll('.js-goal-nw-eur').forEach(el => el.textContent = '€' + fmtNum(finalNw));
    document.querySelectorAll('.js-goal-nw-cny').forEach(el => el.textContent = '¥' + fmtNum(finalNw * cnyRate));
    document.querySelectorAll('.js-actual-dca-total').forEach(el => el.textContent = '€' + fmtNum(totalActualDca));
    document.querySelectorAll('.js-goal-dca-label').forEach(el => el.textContent = '€' + fmtNum(monthlyDca) + '/mo');
    document.querySelectorAll('.dca-custom-input').forEach(inp => {{
      if (document.activeElement !== inp) inp.value = String(Math.round(monthlyDca));
    }});
    document.querySelectorAll('.dca-preset').forEach(btn => {{
      btn.classList.toggle('active', Number(btn.dataset.amount) === Math.round(monthlyDca));
    }});
  }}
  async function saveMonthlyAmt(inp) {{
    const field = inp.dataset.field;
    const raw = inp.value.trim();
    if (field === 'actual_nw' && raw === '') {{
      inp.value = inp.dataset.prev || '';
      return;
    }}
    const num = raw === '' ? 0 : Number(raw);
    if (!Number.isFinite(num) || (field !== 'actual_nw' && num < 0)) {{
      inp.value = inp.dataset.prev || (field === 'actual_nw' ? '' : '0');
      return;
    }}
    const planId = inp.dataset.plan;
    const month = inp.dataset.month;
    const wrap = inp.closest('.amt-cell-wrap');
    if (wrap) wrap.classList.add('amt-saving');
    const payload = {{ plan_id: planId, month: month }};
    if (field === 'dca') payload.actual_amount_eur = num;
    else if (field === 'actual_nw') payload.actual_net_worth_eur = num;
    try {{
      const resp = await fetch('/web/dca-month-update', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json', 'Accept': 'application/json' }},
        body: JSON.stringify(payload),
      }});
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error(data.error || 'Save failed');
      const formatted = field === 'actual_nw'
        ? (Number.isInteger(num) ? String(num) : num.toFixed(0))
        : formatAmtInput(num);
      document.querySelectorAll(
        'input.amt-cell[data-month="' + month + '"][data-field="' + field + '"]'
      ).forEach(el => {{
        el.value = formatted;
        el.dataset.prev = formatted;
        const w = el.closest('.amt-cell-wrap');
        if (w) {{
          w.classList.remove('amt-unlogged', 'amt-zero', 'amt-positive', 'amt-saving');
          w.classList.add(num > 0 ? 'amt-positive' : 'amt-zero');
        }}
      }});
      if (DCA_DATA) {{
        if (!DCA_DATA.recorded_overrides) DCA_DATA.recorded_overrides = {{}};
        if (!DCA_DATA.recorded_overrides[month]) {{
          DCA_DATA.recorded_overrides[month] = {{ actual_amount_eur: null, actual_net_worth_eur: null }};
        }}
        if (field === 'dca') DCA_DATA.recorded_overrides[month].actual_amount_eur = num;
        else if (field === 'actual_nw') DCA_DATA.recorded_overrides[month].actual_net_worth_eur = num;
        recalcDca(currentDcaTarget);
      }}
    }} catch (err) {{
      inp.value = inp.dataset.prev || (field === 'actual_nw' ? '' : '0');
      if (wrap) wrap.classList.remove('amt-saving');
      alert('Save failed: ' + err.message);
    }}
  }}
  if (DCA_DATA && DCA_DATA.initial_dca_amount !== DCA_DATA.saved_dca_amount) {{
    recalcDca(DCA_DATA.initial_dca_amount);
  }}
</script>
</body>
</html>"""


def _render_accounts_list(accounts: list[dict[str, Any]]) -> str:
    if not accounts:
        return "<div class='empty-state'>No accounts yet. Add accounts via MCP (<code>upsert_account</code>).</div>"
    icon_map = {
        "cash": "€",
        "investment": "↗",
        "property": "⌂",
        "mortgage": "−",
        "credit_card": "▭",
        "loan": "−",
        "other_asset": "◆",
    }
    rows = []
    for a in accounts:
        cat = a["category"]
        cls = f"avatar-{cat}" if cat in {"cash", "investment", "property", "mortgage"} else (
            "avatar-liability" if a["side"] == "liability" else ""
        )
        sign = "−" if a["side"] == "liability" else ""
        liq = "Liquid" if a["is_liquid"] else "Illiquid"
        rows.append(
            f"<div class='list-row'>"
            f"  <div class='row-left'>"
            f"    <div class='avatar {cls}'>{icon_map.get(cat, '•')}</div>"
            f"    <div style='min-width:0'>"
            f"      <div class='row-title'>{html.escape(a['name'])}</div>"
            f"      <div class='row-sub'>{html.escape(a['account_id'])} · {html.escape(cat)} · {liq}</div>"
            f"    </div>"
            f"  </div>"
            f"  <div class='row-right'>"
            f"    <div class='amt-main'>{sign}€{a['balance_eur']:,.2f}</div>"
            f"    <div class='amt-sub'>¥{a['balance_cny']:,.0f}</div>"
            f"  </div>"
            f"</div>"
        )
    return "\n".join(rows)


def _render_month_filter(months: list[str], active_month: str) -> str:
    pills = "".join(
        f"<a class='month-pill {'active' if m == active_month else ''}' "
        f"href='/web?month={html.escape(m)}#spend'>{html.escape(m)}</a>"
        for m in months[:18]
    )
    return f"<div class='month-bar' aria-label='Filter by month'>{pills}</div>"


def _render_spending_categories(
    by_cat: dict[str, float],
    by_subcat: dict[str, float],
    total_eur: float,
    cny_rate: float,
    *,
    active_month: str,
    selected_category: str | None = None,
    selected_subcategory: str | None = None,
    by_cat_count: dict[str, int] | None = None,
    by_subcat_count: dict[str, int] | None = None,
    by_cat_one_off: dict[str, float] | None = None,
    by_subcat_one_off: dict[str, float] | None = None,
) -> str:
    if not by_cat:
        return "<div class='empty-state'>No expenses recorded for this month yet.</div>"

    cat_counts = by_cat_count or {}
    sub_counts = by_subcat_count or {}
    cat_one_offs = by_cat_one_off or {}
    sub_one_offs = by_subcat_one_off or {}

    # Group by_subcategory_eur ("cat/sub": amt) by parent category
    subs_by_cat: dict[str, list[tuple[str, float]]] = {}
    for key, val in by_subcat.items():
        if "/" not in key:
            continue
        parent, sub = key.split("/", 1)
        subs_by_cat.setdefault(parent, []).append((sub, float(val)))

    def _fmt_eur_compact(v: float) -> str:
        if abs(v) < 0.005:
            return "€0"
        return f"€{v:,.0f}" if abs(v - round(v)) < 0.005 else f"€{v:,.2f}"

    def _split_html(rec_amt: float, oo_amt: float) -> str:
        rec_cls = "split-rec" if rec_amt >= 0.01 else "split-rec-zero"
        oo_cls = "split-oo" if oo_amt >= 0.01 else "split-oo-zero"
        return (
            f"<div class='split-pair' title='Recurring / One-off'>"
            f"<span class='{rec_cls}'>{_fmt_eur_compact(rec_amt)}</span>"
            f"<span class='split-sep'>/</span>"
            f"<span class='{oo_cls}'>{_fmt_eur_compact(oo_amt)}</span>"
            f"</div>"
        )

    rows = []
    for cat, val in by_cat.items():
        cat_oo = min(val, float(cat_one_offs.get(cat, 0.0)))
        cat_rec = max(0.0, round(val - cat_oo, 2))
        rec_pct = min(100.0, (cat_rec / total_eur * 100.0)) if total_eur > 0 else 0.0
        oo_pct = min(100.0 - rec_pct, (cat_oo / total_eur * 100.0)) if total_eur > 0 else 0.0

        cat_pct = (val / total_eur * 100.0) if total_eur > 0 else 0.0
        is_sel = selected_category == cat
        cat_subs = sorted(subs_by_cat.get(cat, []), key=lambda kv: kv[1], reverse=True)
        c_cnt = cat_counts.get(cat, 0)
        meta_parts = [f"{cat_pct:.1f}%"]
        if c_cnt:
            meta_parts.append(f"{c_cnt}x")
        if cat_subs:
            meta_parts.append(f"{len(cat_subs)} sub")
        meta_hint = f" <span class='amt-sub'>({' · '.join(meta_parts)})</span>"

        bar_html = (
            f"<div class='progress-track'>"
            f"{f'<div class=\"progress-fill\" style=\"width:{rec_pct:.1f}%\"></div>' if rec_pct > 0 else ''}"
            f"{f'<div class=\"progress-fill-oneoff\" style=\"width:{oo_pct:.1f}%\"></div>' if oo_pct > 0 else ''}"
            f"</div>"
        )
        right_html = (
            f"<div class='cat-right'>"
            f"  <div class='cat-right-stack'>"
            f"    <span class='amt-main'>€{val:,.2f} <span class='amt-sub'>(¥{val * cny_rate:,.0f})</span></span>"
            f"    {_split_html(cat_rec, cat_oo)}"
            f"  </div>"
            f"  <span class='chevron'>›</span>"
            f"</div>"
        )

        if cat_subs:
            sub_sum = round(sum(sv for _, sv in cat_subs), 2)
            rem = round(val - sub_sum, 2)
            display_subs = list(cat_subs)
            if rem >= 0.01:
                display_subs.append(("__none__", rem))
            sub_items = []
            for sub_key, sub_val in display_subs:
                sub_label = "general (no subtag)" if sub_key == "__none__" else sub_key
                sub_pct = (sub_val / val * 100.0) if val > 0 else 0.0
                s_cnt = sub_counts.get(f"{cat}/{sub_key}", 0)
                s_oo = min(sub_val, float(sub_one_offs.get(f"{cat}/{sub_key}", 0.0)))
                s_rec = max(0.0, round(sub_val - s_oo, 2))
                cnt_str = f" · {s_cnt}x" if s_cnt else ""
                sub_sel = is_sel and selected_subcategory == sub_key
                sub_href = (
                    f"/web?month={html.escape(active_month)}&category={html.escape(cat)}"
                    f"&subcategory={html.escape(sub_key)}#tx-detail"
                )
                sub_items.append(
                    f"<a class='subcat-row {'selected' if sub_sel else ''}' href='{sub_href}'>"
                    f"  <span class='subcat-name'>↳ {html.escape(sub_label)} <span class='amt-sub'>({sub_pct:.0f}%{cnt_str})</span></span>"
                    f"  <div class='cat-right'>"
                    f"    <div class='cat-right-stack'>"
                    f"      <span class='subcat-amt'>€{sub_val:,.2f} <span class='amt-sub'>(¥{sub_val * cny_rate:,.0f})</span></span>"
                    f"      {_split_html(s_rec, s_oo)}"
                    f"    </div>"
                    f"    <span style='color:#9ca3af;'>›</span>"
                    f"  </div>"
                    f"</a>"
                )
            all_cat_href = f"/web?month={html.escape(active_month)}&category={html.escape(cat)}#tx-detail"
            sub_items.append(
                f"<a class='subcat-all-link' href='{all_cat_href}'>View all {c_cnt} {html.escape(cat)} transactions ›</a>"
            )
            # Collapsed by default; only keep open if user drilled into a subcategory of this category
            open_attr = " open" if (is_sel and selected_subcategory) else ""
            rows.append(
                f"<details class='cat-details'{open_attr}>"
                f"  <summary class='cat-link {'selected' if is_sel else ''}'>"
                f"    <div style='display:flex;justify-content:space-between;align-items:center;gap:8px;'>"
                f"      <span class='row-title'>{html.escape(cat)}{meta_hint}</span>"
                f"      {right_html}"
                f"    </div>"
                f"    {bar_html}"
                f"  </summary>"
                f"  <div class='subcat-box'>{''.join(sub_items)}</div>"
                f"</details>"
            )
        else:
            href = f"/web?month={html.escape(active_month)}&category={html.escape(cat)}#tx-detail"
            rows.append(
                f"<a class='cat-link {'selected' if is_sel else ''}' href='{href}'>"
                f"  <div style='display:flex;justify-content:space-between;align-items:center;gap:8px;'>"
                f"    <span class='row-title'>{html.escape(cat)}{meta_hint}</span>"
                f"    {right_html}"
                f"  </div>"
                f"  {bar_html}"
                f"</a>"
            )

    return "\n".join(rows)


def _render_recent_transactions(txs: list[dict[str, Any]], cny_rate: float) -> str:
    if not txs:
        return "<div class='empty-state'>No matching transactions for this filter.</div>"
    rows = []
    for t in txs[:200]:
        sign = "+" if t["direction"] == "in" else "−"
        amt_color = "color:#047857;" if t["direction"] == "in" else ""
        note_str = f" · 📝 {t['user_note']}" if t["user_note"] else ""
        expense_month = t.get("effective_expense_month", t["tx_date"][:7])
        if expense_month != t["tx_date"][:7]:
            note_str = f" · Expense month: {expense_month}" + note_str
        sub_cat = f"{t['category']}/{t['subcategory']}" if t["subcategory"] else t["category"]
        one_off_badge = " <span class='badge badge-amber'>one-off</span>" if t.get("is_one_off") else ""
        rows.append(
            f"<div class='list-row'>"
            f"  <div style='min-width:0;flex:1'>"
            f"    <div class='row-title'>{html.escape(t['counterparty'] or t['bank_description'] or 'Transaction')}</div>"
            f"    <div class='row-sub'>{html.escape(t['tx_date'])} · <span class='badge'>{html.escape(sub_cat)}</span>{one_off_badge}{html.escape(note_str)}</div>"
            f"  </div>"
            f"  <div class='row-right'>"
            f"    <div class='amt-main' style='{amt_color}'>{sign}€{t['amount_eur']:,.2f}</div>"
            f"    <div class='amt-sub'>¥{t['amount_eur'] * cny_rate:,.0f}</div>"
            f"  </div>"
            f"</div>"
        )
    return "\n".join(rows)


def _build_dca_client_payload(
    dca_data: dict[str, Any] | None,
    other_cash_eur: float,
    initial_dca_amount: float,
) -> str:
    if dca_data is None:
        return "null"
    plan = dca_data["plan"]
    summary = dca_data["summary"]
    payload = {
        "start_month": str(plan["start_month"]),
        "starting_balance_eur": float(plan["starting_balance_eur"]),
        "saved_dca_amount": float(plan["monthly_target_eur"]),
        "initial_dca_amount": float(initial_dca_amount),
        "annual_return_rate": float(plan["annual_return_rate"]),
        "horizon_months": int(plan["horizon_months"]),
        "eur_to_cny_rate": float(dca_data["eur_to_cny_rate"]),
        "other_cash_eur": float(other_cash_eur),
        "end_home_equity_eur": float(summary["end_of_horizon_home_equity_eur"]),
        "recorded_overrides": dca_data.get("recorded_overrides") or {},
        "rows": [
            {
                "month": r["month"],
                "home_equity_eur": float(r["projected_home_equity_eur"]),
                "actual_amount_eur": r["actual_amount_eur"],
            }
            for r in dca_data["schedule"]
        ],
    }
    return json.dumps(payload, separators=(",", ":"))


def _render_dca_schedule_card(
    dca_data: dict[str, Any] | None,
    *,
    return_tab: str = "overview",
    include_custom_drawer: bool = False,
    initial_dca_amount: float | None = None,
) -> str:
    if dca_data is None:
        return (
            "<div class='card'><h3 id='dca-plan'>Monthly DCA Plan &amp; Check-In</h3>"
            "<div class='empty-state'>No active DCA plan yet. Create one via MCP (<code>upsert_dca_plan</code>).</div></div>"
        )

    plan = dca_data["plan"]
    summary = dca_data["summary"]
    rate_pct = plan["annual_return_rate"] * 100.0
    first_pending = next((r["month"] for r in dca_data["schedule"] if r["actual_amount_eur"] is None), plan["start_month"])

    def _fmt_cell_val(v: float) -> str:
        if v <= 0:
            return "0"
        return f"{int(v)}" if float(v).is_integer() else f"{v:.2f}"

    rows_html = []
    for r in dca_data["schedule"]:
        actual_dca = r["actual_amount_eur"]
        actual_nw = r.get("actual_net_worth_eur")
        var_nw = r.get("variance_nw_eur")
        dca_disp = 0.0 if actual_dca is None else float(actual_dca)

        dca_cls = "amt-unlogged" if actual_dca is None else ("amt-positive" if dca_disp > 0 else "amt-zero")
        nw_cls = "amt-unlogged" if actual_nw is None else "amt-positive"
        dca_str = _fmt_cell_val(dca_disp)
        nw_str = "" if actual_nw is None else f"{round(float(actual_nw))}"

        if var_nw is None:
            diff_cls = "diff-none"
            diff_str = "—"
        else:
            d_val = float(var_nw)
            diff_cls = "diff-pos" if d_val >= 0 else "diff-neg"
            diff_str = f"{'+' if d_val >= 0 else '−'}€{abs(d_val):,.0f}"

        tr_cls = "row-done" if dca_disp > 0 else ""
        rows_html.append(
            f"<tr class='{tr_cls}' data-dca-month='{html.escape(r['month'])}'>"
            f"  <td class='sticky-col'>{html.escape(r['month'])}</td>"
            f"  <td class='num cell-edit'>"
            f"    <div class='amt-cell-wrap {dca_cls}'>"
            f"      <span class='amt-cur'>€</span>"
            f"      <input class='amt-cell' type='number' inputmode='decimal' min='0' step='any' "
            f"             value='{dca_str}' data-prev='{dca_str}' "
            f"             data-plan='{html.escape(plan['plan_id'])}' data-month='{html.escape(r['month'])}' data-field='dca' "
            f"             aria-label='{html.escape(r['month'])} DCA EUR' "
            f"             onchange='saveMonthlyAmt(this)' />"
            f"    </div>"
            f"  </td>"
            f"  <td class='num c-inv'>€{r['projected_month_end_eur']:,.0f}</td>"
            f"  <td class='num'>€{r['projected_home_equity_eur']:,.0f}</td>"
            f"  <td class='num c-nw'><strong>€{r['projected_total_net_worth_eur']:,.0f}</strong></td>"
            f"  <td class='num c-nw-cny'><strong>¥{r['projected_total_net_worth_cny']:,.0f}</strong></td>"
            f"  <td class='num cell-edit'>"
            f"    <div class='amt-cell-wrap {nw_cls}'>"
            f"      <span class='amt-cur'>€</span>"
            f"      <input class='amt-cell amt-cell-wide' type='number' inputmode='decimal' step='any' "
            f"             value='{nw_str}' data-prev='{nw_str}' placeholder='—' "
            f"             data-plan='{html.escape(plan['plan_id'])}' data-month='{html.escape(r['month'])}' data-field='actual_nw' "
            f"             aria-label='{html.escape(r['month'])} Actual Net Worth EUR' "
            f"             onchange='saveMonthlyAmt(this)' />"
            f"    </div>"
            f"  </td>"
            f"  <td class='num c-nw-diff {diff_cls}'>{diff_str}</td>"
            f"</tr>"
        )

    shown_count = len(dca_data["schedule"])
    tab_hash = f"#{return_tab}"
    seg_1y = "active" if shown_count <= 12 else ""
    seg_5y = "active" if shown_count > 12 else ""

    drawer_html = ""
    if include_custom_drawer:
        drawer_html = f"""
      <details class="drawer" style="margin-top:12px;">
        <summary><span>Update Month DCA / Balance</span><span>＋</span></summary>
        <form class="ios-form" action="/web/dca-month-update" method="post">
          <input type="hidden" name="plan_id" value="{html.escape(plan['plan_id'])}" />
          <input type="hidden" name="return_tab" value="dca" />
          <input class="ios-input" type="text" name="month" value="{html.escape(first_pending)}" placeholder="YYYY-MM" required />
          <input class="ios-input" type="number" step="0.01" min="0" name="actual_amount_eur" placeholder="DCA EUR (0 if none)" />
          <input class="ios-input" type="number" step="0.01" min="0" name="actual_month_end_balance_eur" placeholder="Actual month-end portfolio EUR (optional)" />
          <input class="ios-input" type="text" name="note" placeholder="Note (e.g. Bought global index ETF)" />
          <button class="ios-btn" type="submit">Save Monthly Amounts</button>
        </form>
      </details>"""

    section_heading = (
        f"<div class='section-title'>DCA Goal &amp; Monthly Projection</div>"
        if return_tab == "overview"
        else ""
    )

    active_dca = round(float(initial_dca_amount if initial_dca_amount is not None else plan["monthly_target_eur"]))
    preset_buttons = "".join(
        f"<button type='button' class='dca-preset {'active' if amt == active_dca else ''}' "
        f"data-amount='{amt}' onclick='recalcDca({amt})'>€{amt:,}</button>"
        for amt in (500, 1000, 1500, 2000, 3000)
    )

    return f"""
    {section_heading}
    <div class="card" id="{'dca-plan' if include_custom_drawer else 'home-dca'}" style="padding:14px 16px;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <h3 style="margin:0;">Monthly DCA Plan — {html.escape(plan['name'])}</h3>
        <div style="display:flex;align-items:center;gap:6px;">
          <form class="inline-form" action="/web/month-end-snapshot" method="post">
            <input type="hidden" name="plan_id" value="{html.escape(plan['plan_id'])}" />
            <input type="hidden" name="return_tab" value="{html.escape(return_tab)}" />
            <button type="submit" class="snap-btn" title="Snapshot current Net Worth into this month">Snapshot NW</button>
          </form>
          <div class="seg-links">
            <a href="/web?dca_months=12{tab_hash}" class="{seg_1y}">1Y</a>
            <a href="/web?dca_months=60{tab_hash}" class="{seg_5y}">5Y</a>
          </div>
        </div>
      </div>
      <div class="dca-picker">
        {preset_buttons}
        <form class="dca-custom-wrap" action="/web/dca-plan-update" method="post">
          <input type="hidden" name="plan_id" value="{html.escape(plan['plan_id'])}" />
          <input type="hidden" name="return_tab" value="{html.escape(return_tab)}" />
          <input class="dca-custom-input" type="number" name="monthly_target_eur" min="100" step="50" value="{active_dca}" oninput="recalcDca(Number(this.value))" aria-label="Custom monthly DCA EUR" />
          <button type="submit" class="dca-save-btn" title="Save as default DCA target">Save</button>
        </form>
      </div>
      {drawer_html}
    </div>

    <div class="card card-flush">
      <div class="sheet-wrap">
        <table class="sheet">
          <thead>
            <tr>
              <th class="sticky-col">Month</th>
              <th class="num">DCA (EUR)</th>
              <th class="num">Invest End</th>
              <th class="num">Home Eq</th>
              <th class="num">Plan NW</th>
              <th class="num">Plan NW (CNY)</th>
              <th class="num">Actual NW</th>
              <th class="num">Diff vs Plan</th>
            </tr>
          </thead>
          <tbody>
            {"".join(rows_html)}
          </tbody>
        </table>
      </div>
    </div>
    """


def _render_dca_tab(dca_data: dict[str, Any] | None, *, initial_dca_amount: float | None = None) -> str:
    return _render_dca_schedule_card(
        dca_data,
        return_tab="dca",
        include_custom_drawer=True,
        initial_dca_amount=initial_dca_amount,
    )


def _render_sync_tab(
    cash_accounts: list[dict[str, Any]],
    bank_conns: list[dict[str, Any]],
    eb_configured: bool,
    *,
    auto_sync_times: tuple[str, ...] = ("12:40", "20:00"),
    auto_sync_tz: str = "Europe/Amsterdam",
) -> str:
    options = "\n".join(
        f"<option value='{html.escape(a['account_id'])}'>{html.escape(a['name'])} ({html.escape(a['account_id'])})</option>"
        for a in cash_accounts
    ) or "<option value='' disabled selected>Create a cash account via MCP first</option>"

    eb_status = (
        "<span class='badge badge-green'>Configured · Read-Only AIS</span>"
        if eb_configured
        else "<span class='badge badge-amber'>Set ENABLE_BANKING_* in .env to enable</span>"
    )
    sched_text = (
        f"Auto-sync: <strong>{html.escape(', '.join(auto_sync_times))}</strong> ({html.escape(auto_sync_tz)}) · Quiet 00:00–07:00"
        if (eb_configured and auto_sync_times)
        else "Auto-sync disabled"
    )

    if bank_conns:
        bank_rows = "\n".join(
            f"<div class='list-row'>"
            f"  <div style='min-width:0;flex:1'>"
            f"    <div class='row-title'>{html.escape(c['aspsp_name'])} ({html.escape(c['aspsp_country'])})</div>"
            f"    <div class='row-sub'>{html.escape(c['iban'] or c['account_id'])} · Synced {html.escape((c.get('last_synced_at') or 'never')[:16].replace('T', ' '))} · Valid {html.escape(c['valid_until'][:10])}</div>"
            f"  </div>"
            f"  <div class='row-right' style='display:flex;align-items:center;gap:8px;'>"
            f"    <span class='amt-main'>€{float(c['balance_eur']):,.2f}</span>"
            f"    <form class='inline-form' action='/web/bank/sync' method='post'>"
            f"      <input type='hidden' name='connection_id' value='{html.escape(c['connection_id'])}' />"
            f"      <button type='submit' class='status-btn' style='min-width:64px;'>Sync</button>"
            f"    </form>"
            f"  </div>"
            f"</div>"
            for c in bank_conns
        )
        sync_all_btn = (
            "<form class='ios-form' action='/web/bank/sync' method='post' style='margin-top:8px;'>"
            "  <input type='hidden' name='connection_id' value='' />"
            "  <button class='ios-btn ios-btn-dark' type='submit'>Sync All Connected Banks Now</button>"
            "</form>"
        )
    else:
        bank_rows = "<div class='empty-state'>No banks connected yet.</div>"
        sync_all_btn = ""

    return f"""
    <div class="card" id="banks">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
        <h3 style="margin:0;">Connected Banks (Enable Banking)</h3>
        {eb_status}
      </div>
      <div class="row-sub" style="margin-top:6px;">{sched_text}</div>
      {sync_all_btn}
      <form class="ios-form" action="/web/bank/connect" method="post">
        <div class="form-row-2">
          <input class="ios-input" type="text" name="aspsp_name" value="ING" placeholder="ING / Revolut" required />
          <input class="ios-input" type="text" name="aspsp_country" value="NL" placeholder="NL" required />
        </div>
        <button class="ios-btn" type="submit">Connect Bank (Read-Only)</button>
      </form>
    </div>

    <div class="card card-flush">
      {bank_rows}
    </div>

    <div class="card">
      <h3>Upload Bank CSV</h3>
      <div class="row-sub">Supports ING NL (Dutch/English), Revolut, and generic CSVs</div>
      <form class="ios-form" action="/web/upload-csv" method="post" enctype="multipart/form-data">
        <select class="ios-select" name="account_id" required>{options}</select>
        <input class="ios-input" type="file" name="csv_file" accept=".csv,text/csv" required />
        <button class="ios-btn ios-btn-dark" type="submit">Import CSV</button>
      </form>
    </div>
    """
