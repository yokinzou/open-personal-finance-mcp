from __future__ import annotations

import html
from typing import Any


def _fmt_exact_eur(val: float) -> str:
    return f"€{round(val):,}"


def _fmt_k(val: float) -> str:
    abs_v = abs(val)
    if abs_v >= 1_000_000:
        return f"€{val / 1_000_000:.1f}M"
    if abs_v >= 1_000:
        return f"€{val / 1_000:.1f}k"
    return f"€{val:.0f}"


def _smooth_path(points: list[tuple[float, float]]) -> str:
    """Build a smooth cubic Bezier SVG path through (x, y) points."""
    if not points:
        return ""
    if len(points) == 1:
        return f"M {points[0][0]:.1f},{points[0][1]:.1f}"
    cmds = [f"M {points[0][0]:.1f},{points[0][1]:.1f}"]
    for i in range(len(points) - 1):
        x0, y0 = points[i]
        x1, y1 = points[i + 1]
        cx = (x0 + x1) / 2.0
        cmds.append(f"C {cx:.1f},{y0:.1f} {cx:.1f},{y1:.1f} {x1:.1f},{y1:.1f}")
    return " ".join(cmds)


def _fmt_cny_w(val_cny: float) -> str:
    abs_v = abs(val_cny)
    if abs_v >= 10_000:
        return f"¥{val_cny / 10_000:.1f}w"
    if abs_v >= 1_000:
        return f"¥{val_cny / 1_000:.1f}k"
    return f"¥{val_cny:.0f}"


def render_hero_net_worth_sparkline_svg(
    nw: dict[str, Any],
    nw_trend: list[dict[str, Any]] | None = None,
    dca_data: dict[str, Any] | None = None,
) -> str:
    """Render a compact dark-theme monthly Total Net Worth curve (CNY) for the Hero card."""
    w, h = 360, 118
    pad_l, pad_r, pad_t, pad_b = 14, 16, 28, 22
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    cny_rate = float(nw.get("eur_to_cny_rate") or 7.15)

    actual_by_month: dict[str, float] = {}
    for r in nw_trend or []:
        ym = str(r.get("month") or "")
        if ym:
            actual_by_month[ym] = round(float(r["net_worth_eur"]), 2)

    plan_by_month: dict[str, float] = {}
    if dca_data and dca_data.get("schedule"):
        for r in dca_data["schedule"][:12]:
            ym = str(r["month"])
            plan_by_month[ym] = round(float(r["projected_total_net_worth_eur"]), 2)
            if r.get("actual_net_worth_eur") is not None:
                actual_by_month[ym] = round(float(r["actual_net_worth_eur"]), 2)

    cur_month = str(nw.get("as_of_date") or "")[:7]
    if cur_month:
        actual_by_month[cur_month] = round(float(nw["net_worth_eur"]), 2)

    all_months = sorted(set(actual_by_month.keys()) | set(plan_by_month.keys()))
    if len(all_months) > 13:
        all_months = all_months[-13:]
    if not all_months:
        return ""

    vals = [actual_by_month[m] * cny_rate for m in all_months if m in actual_by_month] + [
        plan_by_month[m] * cny_rate for m in all_months if m in plan_by_month
    ]
    v_min = min(vals)
    v_max = max(vals)
    span = v_max - v_min
    if span < 1.0:
        v_min -= 5000.0
        v_max += 5000.0
    else:
        v_min -= span * 0.14
        v_max += span * 0.22

    def sx(idx: int) -> float:
        if len(all_months) == 1:
            return pad_l + plot_w / 2.0
        return pad_l + (idx / (len(all_months) - 1)) * plot_w

    def sy(val_cny: float) -> float:
        return pad_t + plot_h - ((val_cny - v_min) / (v_max - v_min)) * plot_h

    base_y = pad_t + plot_h
    parts: list[str] = [
        f"<svg viewBox='0 0 {w} {h}' class='hero-spark-svg' role='img' aria-label='Monthly Total Net Worth Curve (CNY)'>",
        "<defs>",
        "  <linearGradient id='heroActualGrad' x1='0' y1='0' x2='0' y2='1'>",
        "    <stop offset='0%' stop-color='#34d399' stop-opacity='0.34'/>",
        "    <stop offset='100%' stop-color='#34d399' stop-opacity='0.0'/>",
        "  </linearGradient>",
        "  <linearGradient id='heroPlanGrad' x1='0' y1='0' x2='0' y2='1'>",
        "    <stop offset='0%' stop-color='#94a3b8' stop-opacity='0.18'/>",
        "    <stop offset='100%' stop-color='#94a3b8' stop-opacity='0.0'/>",
        "  </linearGradient>",
        "</defs>",
        # Micro header + legend
        f"<text x='{pad_l}' y='13' fill='rgba(255,255,255,0.72)' font-size='9.5' font-weight='600'>Monthly Net Worth (CNY)</text>",
        f"<circle cx='{w - 94}' cy='10' r='3' fill='#34d399'/>",
        f"<text x='{w - 88}' y='13' fill='rgba(255,255,255,0.82)' font-size='9'>Actual</text>",
    ]
    if plan_by_month:
        parts.append(
            f"<line x1='{w - 50}' y1='10' x2='{w - 39}' y2='10' stroke='#94a3b8' stroke-width='1.8' stroke-dasharray='3,2'/>"
        )
        parts.append(
            f"<text x='{w - 35}' y='13' fill='rgba(255,255,255,0.68)' font-size='9'>Plan</text>"
        )

    parts.append(
        f"<line x1='{pad_l}' y1='{base_y:.1f}' x2='{w - pad_r}' y2='{base_y:.1f}' stroke='rgba(255,255,255,0.10)' stroke-width='1'/>"
    )

    plan_pts: list[tuple[float, float, str, float, float]] = []
    for i, m in enumerate(all_months):
        if m in plan_by_month:
            eur = plan_by_month[m]
            cny = eur * cny_rate
            plan_pts.append((sx(i), sy(cny), m, eur, cny))
        elif m in actual_by_month and i + 1 < len(all_months) and all_months[i + 1] in plan_by_month and not plan_pts:
            eur = actual_by_month[m]
            cny = eur * cny_rate
            plan_pts.append((sx(i), sy(cny), m, eur, cny))

    if len(plan_pts) >= 2:
        p_xy = [(x, y) for x, y, _, _, _ in plan_pts]
        d_line = _smooth_path(p_xy)
        d_area = f"{d_line} L {p_xy[-1][0]:.1f},{base_y:.1f} L {p_xy[0][0]:.1f},{base_y:.1f} Z"
        parts.append(f"<path d='{d_area}' fill='url(#heroPlanGrad)'/>")
        parts.append(
            f"<path d='{d_line}' fill='none' stroke='rgba(203,213,225,0.65)' stroke-width='1.8' stroke-dasharray='4,3'/>"
        )
        for idx_p, (x, y, m, eur, cny) in enumerate(plan_pts):
            if m in actual_by_month and idx_p == 0:
                continue
            tip = f"{m} Plan NW: ¥{cny:,.0f} (€{eur:,.0f})"
            parts.append(
                f"<circle cx='{x:.1f}' cy='{y:.1f}' r='2.5' fill='#cbd5e1' fill-opacity='0.75'>"
                f"<title>{html.escape(tip)}</title></circle>"
            )
        last_x, last_y, _, _, last_cny = plan_pts[-1]
        parts.append(
            f"<text x='{last_x - 2:.1f}' y='{max(26.0, last_y - 7):.1f}' text-anchor='end' "
            f"fill='rgba(226,232,240,0.92)' font-size='9.5' font-weight='600'>{html.escape(_fmt_cny_w(last_cny))}</text>"
        )

    act_pts = [
        (sx(i), sy(actual_by_month[m] * cny_rate), m, actual_by_month[m], actual_by_month[m] * cny_rate)
        for i, m in enumerate(all_months)
        if m in actual_by_month
    ]
    if len(act_pts) >= 2:
        a_xy = [(x, y) for x, y, _, _, _ in act_pts]
        d_line = _smooth_path(a_xy)
        d_area = f"{d_line} L {a_xy[-1][0]:.1f},{base_y:.1f} L {a_xy[0][0]:.1f},{base_y:.1f} Z"
        parts.append(f"<path d='{d_area}' fill='url(#heroActualGrad)'/>")
        parts.append(f"<path d='{d_line}' fill='none' stroke='#34d399' stroke-width='2.4' stroke-linecap='round'/>")

    for idx_a, (x, y, m, eur, cny) in enumerate(act_pts):
        tip = f"{m} Actual NW: ¥{cny:,.0f} (€{eur:,.2f})"
        parts.append(
            f"<circle cx='{x:.1f}' cy='{y:.1f}' r='3.8' fill='#34d399' stroke='#0f172a' stroke-width='1.5'>"
            f"<title>{html.escape(tip)}</title></circle>"
        )
        if idx_a == 0 or idx_a == len(act_pts) - 1 or len(act_pts) <= 4:
            anchor = "start" if x < pad_l + 30 else ("end" if x > w - pad_r - 30 else "middle")
            lbl_y = max(26.0, y - 13) if idx_a == 0 else max(26.0, y - 8)
            parts.append(
                f"<text x='{x:.1f}' y='{lbl_y:.1f}' text-anchor='{anchor}' "
                f"fill='#6ee7b7' font-size='9.5' font-weight='700'>{html.escape(_fmt_cny_w(cny))}</text>"
            )

    n_m = len(all_months)
    tick_indices = sorted({0, n_m - 1, *(range(0, n_m, max(1, (n_m - 1) // 3)))}) if n_m > 1 else [0]
    for idx_m in tick_indices:
        x = sx(idx_m)
        lbl = all_months[idx_m][2:]
        anchor = "start" if idx_m == 0 else ("end" if idx_m == n_m - 1 else "middle")
        parts.append(
            f"<text x='{x:.1f}' y='{h - 6}' text-anchor='{anchor}' fill='rgba(255,255,255,0.58)' font-size='9'>{html.escape(lbl)}</text>"
        )

    parts.append("</svg>")
    return "".join(parts)


def render_net_worth_trend_svg(rows: list[dict[str, Any]]) -> str:
    """Render an inline SVG multi-series line chart for monthly net worth."""
    w, h = 460, 220
    pad_l, pad_r, pad_t, pad_b = 58, 18, 18, 34
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    if not rows:
        return (
            f"<svg viewBox='0 0 {w} {h}' class='chart-svg' role='img' aria-label='Monthly Net Worth Trend'>"
            f"<rect width='{w}' height='{h}' fill='#ffffff' rx='8'/>"
            f"<text x='{w // 2}' y='{h // 2}' text-anchor='middle' fill='#6b7280' font-size='13'>"
            f"No net worth snapshots yet. Call save_net_worth_snapshot via MCP."
            f"</text></svg>"
        )

    all_vals = [0.0]
    for r in rows:
        all_vals.extend(
            [
                float(r["net_worth_eur"]),
                float(r["liquid_net_worth_eur"]),
                float(r["home_equity_eur"]),
            ]
        )
    y_min = min(all_vals)
    y_max = max(all_vals)
    if y_max == y_min:
        y_max = y_min + 1000.0
    else:
        y_max += (y_max - y_min) * 0.12

    def sx(idx: int) -> float:
        if len(rows) == 1:
            return pad_l + plot_w / 2.0
        return pad_l + (idx / (len(rows) - 1)) * plot_w

    def sy(val: float) -> float:
        return pad_t + plot_h - ((val - y_min) / (y_max - y_min)) * plot_h

    parts: list[str] = [
        f"<svg viewBox='0 0 {w} {h}' class='chart-svg' role='img' aria-label='Monthly Net Worth Trend'>",
        f"<rect width='{w}' height='{h}' fill='#ffffff' rx='8'/>",
    ]

    # Horizontal gridlines (4 steps)
    for i in range(5):
        v = y_min + (y_max - y_min) * (i / 4.0)
        y = sy(v)
        parts.append(f"<line x1='{pad_l}' y1='{y:.1f}' x2='{w - pad_r}' y2='{y:.1f}' stroke='#e5e7eb' stroke-width='1'/>")
        parts.append(
            f"<text x='{pad_l - 6}' y='{y + 4:.1f}' text-anchor='end' fill='#6b7280' font-size='10'>{html.escape(_fmt_k(v))}</text>"
        )

    series_spec = [
        ("net_worth_eur", "net_worth_cny", "Total Net Worth", "#111827"),
        ("liquid_net_worth_eur", "liquid_net_worth_cny", "Liquid Net Worth", "#0d9488"),
        ("home_equity_eur", None, "Home Equity", "#d97706"),
    ]

    for key_eur, key_cny, label, color in series_spec:
        pts = [(sx(i), sy(float(r[key_eur])), r) for i, r in enumerate(rows)]
        if len(pts) > 1:
            polyline = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in pts)
            parts.append(
                f"<polyline fill='none' stroke='{color}' stroke-width='2.2' points='{polyline}'/>"
            )
        for x, y, r in pts:
            val_eur = float(r[key_eur])
            cny_str = f" (¥{float(r[key_cny]):,.2f})" if key_cny and r.get(key_cny) is not None else ""
            tip = f"{r['month']} ({r['snapshot_date']}) | {label}: €{val_eur:,.2f}{cny_str}"
            parts.append(
                f"<circle cx='{x:.1f}' cy='{y:.1f}' r='4' fill='{color}' stroke='#ffffff' stroke-width='1.5'>"
                f"<title>{html.escape(tip)}</title></circle>"
            )
            if len(rows) <= 6:
                dy = -8 if key_eur == "net_worth_eur" else (13 if key_eur == "home_equity_eur" else -8)
                parts.append(
                    f"<text x='{x:.1f}' y='{max(pad_t + 10, min(h - pad_b - 2, y + dy)):.1f}' "
                    f"text-anchor='middle' fill='{color}' font-size='9.5' font-weight='600'>"
                    f"{html.escape(_fmt_exact_eur(val_eur))}</text>"
                )

    # X-axis labels
    step = max(1, len(rows) // 6)
    for i, r in enumerate(rows):
        if i % step == 0 or i == len(rows) - 1:
            x = sx(i)
            parts.append(
                f"<text x='{x:.1f}' y='{h - 10}' text-anchor='middle' fill='#6b7280' font-size='10'>{html.escape(r['month'])}</text>"
            )

    parts.append("</svg>")
    return "".join(parts)


def render_spending_trend_svg(rows: list[dict[str, Any]]) -> str:
    """Render an inline SVG stacked bar chart for monthly spending (recurring + one-off)."""
    w, h = 460, 220
    pad_l, pad_r, pad_t, pad_b = 58, 18, 18, 34
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    if not rows:
        return (
            f"<svg viewBox='0 0 {w} {h}' class='chart-svg' role='img' aria-label='Monthly Spending Trend'>"
            f"<rect width='{w}' height='{h}' fill='#ffffff' rx='8'/>"
            f"<text x='{w // 2}' y='{h // 2}' text-anchor='middle' fill='#6b7280' font-size='13'>"
            f"No bank transactions yet. Import a CSV or connect a bank in the Banks tab."
            f"</text></svg>"
        )

    y_max = max([float(r["total_spending_eur"]) for r in rows] + [100.0]) * 1.15

    def sy(val: float) -> float:
        return pad_t + plot_h - (val / y_max) * plot_h

    parts: list[str] = [
        f"<svg viewBox='0 0 {w} {h}' class='chart-svg' role='img' aria-label='Monthly Spending Trend'>",
        f"<rect width='{w}' height='{h}' fill='#ffffff' rx='8'/>",
    ]

    for i in range(5):
        v = y_max * (i / 4.0)
        y = sy(v)
        parts.append(f"<line x1='{pad_l}' y1='{y:.1f}' x2='{w - pad_r}' y2='{y:.1f}' stroke='#e5e7eb' stroke-width='1'/>")
        parts.append(
            f"<text x='{pad_l - 6}' y='{y + 4:.1f}' text-anchor='end' fill='#6b7280' font-size='10'>{html.escape(_fmt_k(v))}</text>"
        )

    n = len(rows)
    slot_w = plot_w / max(1, n)
    bar_w = min(56.0, slot_w * 0.68)
    base_y = sy(0.0)

    for i, r in enumerate(rows):
        cx = pad_l + slot_w * (i + 0.5)
        x = cx - bar_w / 2.0
        rec = float(r["recurring_spending_eur"])
        one = float(r["one_off_spending_eur"])
        tot = float(r["total_spending_eur"])
        tot_cny = float(r["total_spending_cny"])

        rec_y = sy(rec)
        rec_h = max(0.0, base_y - rec_y)
        tot_y = sy(rec + one)
        one_h = max(0.0, rec_y - tot_y)

        tip = (
            f"{r['month']} | Total: €{tot:,.2f} (¥{tot_cny:,.2f}) | "
            f"Recurring: €{rec:,.2f} | One-off: €{one:,.2f}"
        )
        if rec_h > 0:
            parts.append(
                f"<rect x='{x:.1f}' y='{rec_y:.1f}' width='{bar_w:.1f}' height='{rec_h:.1f}' fill='#2563eb' rx='2'>"
                f"<title>{html.escape(tip)}</title></rect>"
            )
            if rec_h >= 16 and bar_w >= 34:
                parts.append(
                    f"<text x='{cx:.1f}' y='{rec_y + rec_h / 2 + 3.5:.1f}' text-anchor='middle' "
                    f"fill='#ffffff' font-size='9.5' font-weight='700'>{html.escape(_fmt_exact_eur(rec))}</text>"
                )
        if one_h > 0:
            parts.append(
                f"<rect x='{x:.1f}' y='{tot_y:.1f}' width='{bar_w:.1f}' height='{one_h:.1f}' fill='#f97316' rx='2'>"
                f"<title>{html.escape(tip)}</title></rect>"
            )
            if one_h >= 16 and bar_w >= 34:
                parts.append(
                    f"<text x='{cx:.1f}' y='{tot_y + one_h / 2 + 3.5:.1f}' text-anchor='middle' "
                    f"fill='#ffffff' font-size='9.5' font-weight='700'>{html.escape(_fmt_exact_eur(one))}</text>"
                )

        # Always show clean data label above every bar
        lbl_txt = _fmt_exact_eur(tot) if n <= 6 else _fmt_k(tot)
        lbl_size = "10" if n <= 6 else "8.2"
        parts.append(
            f"<text x='{cx:.1f}' y='{max(pad_t + 8, tot_y - 4):.1f}' text-anchor='middle' "
            f"fill='#111827' font-size='{lbl_size}' font-weight='700'>{html.escape(lbl_txt)}</text>"
        )

        # Compact non-overlapping X-axis labels (every month fits cleanly as '26-01'..'26-12')
        if n <= 6:
            x_lbl = r["month"]
            x_size = "10"
            show_x = True
        else:
            x_lbl = r["month"][2:]  # e.g. '26-11', '26-12'
            x_size = "8.5"
            show_x = True
        if show_x:
            parts.append(
                f"<text x='{cx:.1f}' y='{h - 10}' text-anchor='middle' fill='#6b7280' font-size='{x_size}'>{html.escape(x_lbl)}</text>"
            )

    parts.append("</svg>")
    return "".join(parts)


def render_category_trend_svg(
    rows: list[dict[str, Any]],
    *,
    active_month: str | None = None,
    cny_rate: float = 7.15,
) -> str:
    """Render a compact multi-line SVG trend chart for dining_out, groceries, and transport by month."""
    w, h = 380, 152
    pad_l, pad_r, pad_t, pad_b = 38, 14, 24, 22
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    series_spec = [
        ("dining_out", "Dining Out", "#f97316"),
        ("groceries", "Groceries", "#10b981"),
        ("transport", "Transport", "#2563eb"),
    ]

    if not rows:
        return (
            f"<svg viewBox='0 0 {w} {h}' class='cat-trend-svg' role='img' aria-label='Category Spending Trend'>"
            f"<text x='{w // 2}' y='{h // 2}' text-anchor='middle' fill='#6b7280' font-size='11'>"
            f"No category history yet."
            f"</text></svg>"
        )

    vals = [0.0]
    for r in rows:
        for key, _, _ in series_spec:
            vals.append(float(r.get(key, 0.0)))
    y_max = max(vals)
    y_max = 100.0 if y_max <= 0 else y_max * 1.18

    n = len(rows)

    def sx(idx: int) -> float:
        if n == 1:
            return pad_l + plot_w / 2.0
        return pad_l + (idx / (n - 1)) * plot_w

    def sy(val: float) -> float:
        return pad_t + plot_h - (val / y_max) * plot_h

    parts: list[str] = [
        f"<svg viewBox='0 0 {w} {h}' class='cat-trend-svg' role='img' aria-label='Dining Out, Groceries, Transport Monthly Trend'>",
        # Header & Legend
        f"<text x='{pad_l}' y='12' fill='#475569' font-size='9.5' font-weight='700'>By Month (EUR)</text>",
        f"<circle cx='{w - 178}' cy='9' r='3' fill='#f97316'/>",
        f"<text x='{w - 172}' y='12' fill='#334155' font-size='9' font-weight='600'>Dining</text>",
        f"<circle cx='{w - 124}' cy='9' r='3' fill='#10b981'/>",
        f"<text x='{w - 118}' y='12' fill='#334155' font-size='9' font-weight='600'>Groceries</text>",
        f"<circle cx='{w - 58}' cy='9' r='3' fill='#2563eb'/>",
        f"<text x='{w - 52}' y='12' fill='#334155' font-size='9' font-weight='600'>Transport</text>",
    ]

    # Gridlines (3 steps)
    for i in range(4):
        v = y_max * (i / 3.0)
        y = sy(v)
        parts.append(
            f"<line x1='{pad_l}' y1='{y:.1f}' x2='{w - pad_r}' y2='{y:.1f}' stroke='#e2e8f0' stroke-width='0.9'/>"
        )
        parts.append(
            f"<text x='{pad_l - 5}' y='{y + 3:.1f}' text-anchor='end' fill='#64748b' font-size='8.5'>{html.escape(_fmt_k(v))}</text>"
        )

    # Subtle vertical highlight for active_month
    active_idx = next((i for i, r in enumerate(rows) if r["month"] == active_month), None)
    if active_idx is not None:
        ax = sx(active_idx)
        parts.append(
            f"<line x1='{ax:.1f}' y1='{pad_t}' x2='{ax:.1f}' y2='{pad_t + plot_h:.1f}' "
            f"stroke='#cbd5e1' stroke-width='1.2' stroke-dasharray='3,2'/>"
        )

    # Lines + dots
    for key, label, color in series_spec:
        pts = [(sx(i), sy(float(r.get(key, 0.0))), r, float(r.get(key, 0.0))) for i, r in enumerate(rows)]
        if len(pts) >= 2:
            d_line = _smooth_path([(x, y) for x, y, _, _ in pts])
            parts.append(
                f"<path d='{d_line}' fill='none' stroke='{color}' stroke-width='2.0' stroke-linecap='round'/>"
            )
        for i, (x, y, r, val) in enumerate(pts):
            is_act = i == active_idx
            rad = "3.8" if is_act else "2.5"
            tip = f"{r['month']} | {label}: €{val:,.2f} (¥{val * cny_rate:,.0f})"
            parts.append(
                f"<circle cx='{x:.1f}' cy='{y:.1f}' r='{rad}' fill='{color}' stroke='#ffffff' stroke-width='1.2'>"
                f"<title>{html.escape(tip)}</title></circle>"
            )

    # Labels on active_month (or latest month if active_month not in list)
    lbl_idx = active_idx if active_idx is not None else (n - 1)
    lbl_row = rows[lbl_idx]
    lx = sx(lbl_idx)
    lbl_items = sorted(
        [(float(lbl_row.get(k, 0.0)), sy(float(lbl_row.get(k, 0.0))), color) for k, _, color in series_spec],
        key=lambda t: t[1],
    )
    placed_ys: list[float] = []
    anchor = "end" if lbl_idx >= n - 2 else ("start" if lbl_idx <= 1 else "middle")
    tx = lx - 6 if anchor == "end" else (lx + 6 if anchor == "start" else lx)
    for val, y, color in lbl_items:
        ty = max(pad_t + 8.0, min(pad_t + plot_h - 3.0, y - 4.0))
        for py in placed_ys:
            if abs(ty - py) < 10.5:
                ty = min(pad_t + plot_h - 3.0, py + 10.5)
        placed_ys.append(ty)
        parts.append(
            f"<text x='{tx:.1f}' y='{ty:.1f}' text-anchor='{anchor}' "
            f"fill='{color}' font-size='8.5' font-weight='700'>{html.escape(_fmt_exact_eur(val))}</text>"
        )

    # X-axis month labels
    for i, r in enumerate(rows):
        x = sx(i)
        is_act = i == active_idx
        lbl = r["month"][5:] if n > 8 else r["month"][2:]  # '01'..'12' when 12 months
        fill = "#111827" if is_act else "#64748b"
        weight = "700" if is_act else "400"
        parts.append(
            f"<text x='{x:.1f}' y='{h - 6}' text-anchor='middle' fill='{fill}' font-size='8.5' font-weight='{weight}'>{html.escape(lbl)}</text>"
        )

    parts.append("</svg>")
    return "".join(parts)
