from __future__ import annotations

import calendar
import re
from datetime import date, datetime
from typing import Any

from personal_finance_mcp.db import DCA_CHECKIN_STATUSES, Database, utc_now_iso
from personal_finance_mcp.services.fx import get_eur_to_cny_rate
from personal_finance_mcp.services.net_worth import (
    calculate_remaining_mortgage_principal,
    get_net_worth,
    save_net_worth_snapshot,
)


def _validate_month(month: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError(f"Invalid month '{month}'. Expected YYYY-MM (e.g. '2027-01').")
    y, m = int(month[:4]), int(month[5:7])
    if not (1 <= m <= 12):
        raise ValueError(f"Invalid month number in '{month}'.")
    return month


def _add_months(ym: str, offset: int) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    total = (y * 12 + (m - 1)) + offset
    ny, nm = divmod(total, 12)
    return f"{ny:04d}-{nm + 1:02d}"


def _month_end_iso(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    last_day = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-{last_day:02d}"


def upsert_dca_plan(
    db: Database,
    *,
    plan_id: str,
    name: str,
    monthly_target_eur: float,
    annual_return_rate: float = 0.08,
    start_month: str | None = None,
    horizon_months: int = 60,
    starting_balance_eur: float | None = None,
    account_id: str | None = None,
    active: bool = True,
) -> dict[str, Any]:
    if monthly_target_eur <= 0:
        raise ValueError("monthly_target_eur must be > 0.")
    if annual_return_rate < 0:
        raise ValueError("annual_return_rate must be >= 0.")
    if horizon_months <= 0:
        raise ValueError("horizon_months must be > 0.")

    start_ym = _validate_month(start_month or date.today().strftime("%Y-%m"))
    if starting_balance_eur is None:
        nw = get_net_worth(db, sync_mortgages=False, eur_to_cny_rate=1.0)
        start_bal = float(nw["investments_eur"])
    else:
        if starting_balance_eur < 0:
            raise ValueError("starting_balance_eur must be >= 0.")
        start_bal = round(float(starting_balance_eur), 2)

    now = utc_now_iso()
    with db.connect() as conn:
        if account_id is not None:
            acct = conn.execute("SELECT account_id FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            if acct is None:
                raise ValueError(f"Account '{account_id}' does not exist.")
        conn.execute(
            """
            INSERT INTO dca_plans (
                plan_id, name, account_id, monthly_target_eur,
                annual_return_rate, start_month, horizon_months, starting_balance_eur,
                active, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(plan_id) DO UPDATE SET
                name = excluded.name,
                account_id = excluded.account_id,
                monthly_target_eur = excluded.monthly_target_eur,
                annual_return_rate = excluded.annual_return_rate,
                start_month = excluded.start_month,
                horizon_months = excluded.horizon_months,
                starting_balance_eur = excluded.starting_balance_eur,
                active = excluded.active,
                updated_at = excluded.updated_at
            """,
            (
                plan_id.strip(),
                name.strip(),
                account_id,
                round(float(monthly_target_eur), 2),
                float(annual_return_rate),
                start_ym,
                int(horizon_months),
                start_bal,
                1 if active else 0,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM dca_plans WHERE plan_id = ?", (plan_id.strip(),)).fetchone()
    return _plan_to_dict(row)


def list_dca_plans(db: Database, *, active_only: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT * FROM dca_plans"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY start_month ASC, plan_id ASC"
    with db.connect() as conn:
        rows = conn.execute(sql).fetchall()
    return [_plan_to_dict(r) for r in rows]


def checkin_dca_month(
    db: Database,
    *,
    plan_id: str,
    month: str,
    actual_amount_eur: float,
    actual_month_end_balance_eur: float | None = None,
    actual_net_worth_eur: float | None = None,
    note: str = "",
    status: str | None = None,
    checkin_date: str | None = None,
) -> dict[str, Any]:
    ym = _validate_month(month)
    if actual_amount_eur < 0:
        raise ValueError("actual_amount_eur must be >= 0.")
    if actual_month_end_balance_eur is not None and actual_month_end_balance_eur < 0:
        raise ValueError("actual_month_end_balance_eur must be >= 0.")

    with db.connect() as conn:
        plan = conn.execute("SELECT * FROM dca_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if plan is None:
            raise ValueError(f"DCA plan '{plan_id}' does not exist.")
        planned = float(plan["monthly_target_eur"])

        if status is None:
            if actual_amount_eur >= planned:
                eff_status = "done"
            elif actual_amount_eur > 0:
                eff_status = "partial"
            else:
                eff_status = "missed"
        else:
            if status not in DCA_CHECKIN_STATUSES:
                raise ValueError(f"Invalid status='{status}'. Allowed: {', '.join(DCA_CHECKIN_STATUSES)}")
            eff_status = status

        c_date = checkin_date or date.today().isoformat()
        date.fromisoformat(c_date)
        now = utc_now_iso()

        if eff_status == "pending" and actual_net_worth_eur is None:
            conn.execute("DELETE FROM dca_checkins WHERE plan_id = ? AND month = ?", (plan_id, ym))
            return {
                "plan_id": plan_id,
                "month": ym,
                "planned_amount_eur": round(planned, 2),
                "actual_amount_eur": 0.0,
                "status": "pending",
                "actual_month_end_balance_eur": None,
                "actual_net_worth_eur": None,
                "checkin_date": None,
                "note": "",
                "updated_at": now,
            }

        conn.execute(
            """
            INSERT INTO dca_checkins (
                plan_id, month, planned_amount_eur, actual_amount_eur, status,
                actual_month_end_balance_eur, actual_net_worth_eur, checkin_date, note, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(plan_id, month) DO UPDATE SET
                planned_amount_eur = excluded.planned_amount_eur,
                actual_amount_eur = excluded.actual_amount_eur,
                status = excluded.status,
                actual_month_end_balance_eur = excluded.actual_month_end_balance_eur,
                actual_net_worth_eur = excluded.actual_net_worth_eur,
                checkin_date = excluded.checkin_date,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (
                plan_id,
                ym,
                round(planned, 2),
                round(float(actual_amount_eur), 2),
                eff_status,
                None if actual_month_end_balance_eur is None else round(float(actual_month_end_balance_eur), 2),
                None if actual_net_worth_eur is None else round(float(actual_net_worth_eur), 2),
                c_date,
                note,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM dca_checkins WHERE plan_id = ? AND month = ?",
            (plan_id, ym),
        ).fetchone()
    return dict(row)


def update_dca_month(
    db: Database,
    *,
    plan_id: str,
    month: str,
    actual_amount_eur: float | None = None,
    actual_month_end_balance_eur: float | None = None,
    actual_net_worth_eur: float | None = None,
    note: str | None = None,
    checkin_date: str | None = None,
) -> dict[str, Any]:
    """Update actual monthly DCA investment amount (EUR) and/or month-end Net Worth (EUR).
    Pass 0 for months with no DCA. Omitting any field preserves its existing value."""
    ym = _validate_month(month)
    if actual_amount_eur is not None and actual_amount_eur < 0:
        raise ValueError("actual_amount_eur must be >= 0.")
    if actual_month_end_balance_eur is not None and actual_month_end_balance_eur < 0:
        raise ValueError("actual_month_end_balance_eur must be >= 0.")

    with db.connect() as conn:
        plan = conn.execute("SELECT * FROM dca_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if plan is None:
            raise ValueError(f"DCA plan '{plan_id}' does not exist.")
        existing = conn.execute(
            "SELECT * FROM dca_checkins WHERE plan_id = ? AND month = ?",
            (plan_id, ym),
        ).fetchone()

    planned = float(plan["monthly_target_eur"])
    if actual_amount_eur is not None:
        eff_dca = round(float(actual_amount_eur), 2)
        if eff_dca >= planned:
            eff_status = "done"
        elif eff_dca > 0:
            eff_status = "partial"
        else:
            eff_status = "missed"
    else:
        eff_dca = 0.0 if existing is None else float(existing["actual_amount_eur"])
        eff_status = "pending" if existing is None else str(existing["status"])

    eff_bal = (
        round(float(actual_month_end_balance_eur), 2)
        if actual_month_end_balance_eur is not None
        else (None if existing is None else existing["actual_month_end_balance_eur"])
    )
    eff_nw = (
        round(float(actual_net_worth_eur), 2)
        if actual_net_worth_eur is not None
        else (None if existing is None else existing["actual_net_worth_eur"])
    )
    eff_note = note if note is not None else ("" if existing is None else str(existing["note"]))

    return checkin_dca_month(
        db,
        plan_id=plan_id,
        month=ym,
        actual_amount_eur=eff_dca,
        actual_month_end_balance_eur=eff_bal,
        actual_net_worth_eur=eff_nw,
        note=eff_note,
        status=eff_status,
        checkin_date=checkin_date,
    )


def next_month_end_snapshot_dt(
    now_local: datetime,
    *,
    hour: int = 23,
    minute: int = 50,
) -> datetime:
    """Return the next month-end local datetime (last day of month at HH:MM)."""
    y, m = now_local.year, now_local.month
    last_day = calendar.monthrange(y, m)[1]
    cand = now_local.replace(day=last_day, hour=hour, minute=minute, second=0, microsecond=0)
    if cand > now_local:
        return cand
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    next_last_day = calendar.monthrange(ny, nm)[1]
    return now_local.replace(year=ny, month=nm, day=next_last_day, hour=hour, minute=minute, second=0, microsecond=0)


def snapshot_month_end_net_worth(
    db: Database,
    *,
    plan_id: str | None = None,
    month: str | None = None,
    snapshot_date: str | None = None,
    note: str = "Month-end net worth snapshot",
    eur_to_cny_rate: float | None = None,
) -> dict[str, Any]:
    """Take a real-time net worth snapshot and record Actual NW + Investments into active DCA plan(s) for YYYY-MM."""
    eff_date = snapshot_date or date.today().isoformat()
    date.fromisoformat(eff_date)
    ym = _validate_month(month or eff_date[:7])

    snap = save_net_worth_snapshot(
        db,
        snapshot_date=eff_date,
        eur_to_cny_rate=eur_to_cny_rate,
    )
    nw_eur = round(float(snap["net_worth_eur"]), 2)
    inv_eur = round(float(snap["investments_eur"]), 2)

    if plan_id:
        target_plans = [plan_id]
    else:
        target_plans = [p["plan_id"] for p in list_dca_plans(db, active_only=True)]

    updated_plans: list[dict[str, Any]] = []
    for pid in target_plans:
        ci = update_dca_month(
            db,
            plan_id=pid,
            month=ym,
            actual_month_end_balance_eur=inv_eur,
            actual_net_worth_eur=nw_eur,
            checkin_date=eff_date,
        )
        updated_plans.append(
            {
                "plan_id": pid,
                "month": ym,
                "actual_net_worth_eur": ci["actual_net_worth_eur"],
                "actual_month_end_balance_eur": ci["actual_month_end_balance_eur"],
            }
        )

    return {
        "month": ym,
        "snapshot_date": eff_date,
        "net_worth_eur": nw_eur,
        "net_worth_cny": snap["net_worth_cny"],
        "investments_eur": inv_eur,
        "cash_eur": snap["cash_eur"],
        "home_equity_eur": snap["home_equity_eur"],
        "updated_plans": updated_plans,
    }


def toggle_dca_checkin(db: Database, *, plan_id: str, month: str) -> dict[str, Any]:
    """Toggle a month's DCA check-in between done and pending while preserving notes and balance."""
    ym = _validate_month(month)
    with db.connect() as conn:
        plan = conn.execute("SELECT * FROM dca_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if plan is None:
            raise ValueError(f"DCA plan '{plan_id}' does not exist.")
        existing = conn.execute(
            "SELECT * FROM dca_checkins WHERE plan_id = ? AND month = ?",
            (plan_id, ym),
        ).fetchone()

    existing_bal = None if existing is None else existing["actual_month_end_balance_eur"]
    existing_note = "" if existing is None else str(existing["note"])

    if existing is not None and existing["status"] == "done":
        return checkin_dca_month(
            db,
            plan_id=plan_id,
            month=ym,
            actual_amount_eur=0.0,
            actual_month_end_balance_eur=existing_bal,
            note=existing_note,
            status="pending",
        )

    return checkin_dca_month(
        db,
        plan_id=plan_id,
        month=ym,
        actual_amount_eur=float(plan["monthly_target_eur"]),
        actual_month_end_balance_eur=existing_bal,
        note=existing_note,
        status="done",
    )


def get_dca_schedule(
    db: Database,
    *,
    plan_id: str,
    months_to_show: int | None = None,
    eur_to_cny_rate: float | None = None,
) -> dict[str, Any]:
    with db.connect() as conn:
        plan_row = conn.execute("SELECT * FROM dca_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if plan_row is None:
            raise ValueError(f"DCA plan '{plan_id}' does not exist.")
        checkin_rows = conn.execute(
            "SELECT * FROM dca_checkins WHERE plan_id = ? ORDER BY month ASC",
            (plan_id,),
        ).fetchall()
        prop_row = conn.execute(
            "SELECT COALESCE(SUM(balance_eur), 0.0) AS total FROM accounts WHERE side = 'asset' AND category = 'property'"
        ).fetchone()
        cash_row = conn.execute(
            "SELECT COALESCE(SUM(balance_eur), 0.0) AS total FROM accounts WHERE side = 'asset' AND category = 'cash'"
        ).fetchone()
        mortgage_rows = conn.execute("SELECT * FROM mortgages").fetchall()
        manual_mortgage_row = conn.execute(
            """
            SELECT COALESCE(SUM(a.balance_eur), 0.0) AS total
            FROM accounts a
            LEFT JOIN mortgages m ON m.account_id = a.account_id
            WHERE a.side = 'liability' AND a.category = 'mortgage' AND m.mortgage_id IS NULL
            """
        ).fetchone()
        snap_rows = conn.execute(
            """
            SELECT substr(snapshot_date, 1, 7) AS ym, net_worth_eur, snapshot_date
            FROM net_worth_snapshots
            ORDER BY snapshot_date ASC
            """
        ).fetchall()

    plan = _plan_to_dict(plan_row)
    checkins_by_month = {r["month"]: dict(r) for r in checkin_rows}
    snap_nw_by_month = {r["ym"]: round(float(r["net_worth_eur"]), 2) for r in snap_rows if r["ym"]}
    cny_rate, cny_date = get_eur_to_cny_rate(eur_to_cny_rate)

    property_value_eur = round(float(prop_row["total"]), 2)
    other_cash_eur = round(float(cash_row["total"]), 2)
    manual_mortgage_eur = round(float(manual_mortgage_row["total"]), 2)
    mortgages = [dict(m) for m in mortgage_rows]

    annual_rate = float(plan["annual_return_rate"])
    monthly_rate = (1.0 + annual_rate) ** (1.0 / 12.0) - 1.0
    monthly_target = float(plan["monthly_target_eur"])
    start_balance = float(plan["starting_balance_eur"])
    horizon = int(plan["horizon_months"])

    projected_balance = start_balance
    cum_principal = start_balance
    schedule: list[dict[str, Any]] = []

    done_count = 0
    partial_count = 0
    missed_count = 0
    total_actual_invested = 0.0
    total_planned_checked = 0.0

    for idx in range(horizon):
        ym = _add_months(plan["start_month"], idx)
        month_end_date = _month_end_iso(ym)

        ci = checkins_by_month.get(ym)
        if ci is not None:
            status = ci["status"]
            actual_amt = float(ci["actual_amount_eur"]) if status != "pending" else None
            actual_bal = ci["actual_month_end_balance_eur"]
            actual_nw = ci.get("actual_net_worth_eur")
            checkin_date = ci["checkin_date"]
            note = ci["note"]
            if status != "pending":
                total_actual_invested += float(ci["actual_amount_eur"])
                total_planned_checked += monthly_target
            if status == "done":
                done_count += 1
            elif status == "partial":
                partial_count += 1
            elif status == "missed":
                missed_count += 1
        else:
            status = "pending"
            actual_amt = None
            actual_bal = None
            actual_nw = None
            checkin_date = None
            note = ""

        if actual_nw is None and ym in snap_nw_by_month:
            actual_nw = snap_nw_by_month[ym]
        elif actual_nw is not None:
            actual_nw = round(float(actual_nw), 2)

        # Pure DCA compounding: uses recorded actual DCA (including €0) when logged, otherwise planned monthly target
        month_dca_for_proj = float(actual_amt) if actual_amt is not None else monthly_target
        projected_balance = projected_balance * (1.0 + monthly_rate) + month_dca_for_proj
        cum_principal += month_dca_for_proj
        proj_eur = round(projected_balance, 2)
        cum_princ_eur = round(cum_principal, 2)
        proj_gain_eur = round(proj_eur - cum_princ_eur, 2)

        # Home equity grows only from mortgage principal paydown (0% property appreciation)
        rem_mortgage_eur = round(
            manual_mortgage_eur
            + sum(calculate_remaining_mortgage_principal(m, as_of_date=month_end_date) for m in mortgages),
            2,
        )
        home_equity_eur = round(property_value_eur - rem_mortgage_eur, 2)
        total_nw_eur = round(proj_eur + other_cash_eur + home_equity_eur, 2)
        total_nw_cny = round(total_nw_eur * cny_rate, 2)

        variance_eur = None if actual_bal is None else round(float(actual_bal) - proj_eur, 2)
        variance_nw_eur = None if actual_nw is None else round(actual_nw - total_nw_eur, 2)
        variance_nw_cny = None if variance_nw_eur is None else round(variance_nw_eur * cny_rate, 2)

        schedule.append(
            {
                "month_index": idx + 1,
                "month": ym,
                "planned_amount_eur": round(monthly_target, 2),
                "planned_amount_cny": round(monthly_target * cny_rate, 2),
                "actual_amount_eur": actual_amt,
                "display_dca_eur": 0.0 if actual_amt is None else round(float(actual_amt), 2),
                "status": status,
                "cumulative_principal_eur": cum_princ_eur,
                "projected_month_end_eur": proj_eur,
                "projected_month_end_cny": round(proj_eur * cny_rate, 2),
                "projected_gain_eur": proj_gain_eur,
                "projected_mortgage_balance_eur": rem_mortgage_eur,
                "projected_home_equity_eur": home_equity_eur,
                "projected_total_net_worth_eur": total_nw_eur,
                "projected_total_net_worth_cny": total_nw_cny,
                "actual_month_end_balance_eur": actual_bal,
                "actual_month_end_balance_cny": None if actual_bal is None else round(float(actual_bal) * cny_rate, 2),
                "actual_net_worth_eur": actual_nw,
                "actual_net_worth_cny": None if actual_nw is None else round(actual_nw * cny_rate, 2),
                "variance_vs_projected_eur": variance_eur,
                "variance_nw_eur": variance_nw_eur,
                "variance_nw_cny": variance_nw_cny,
                "checkin_date": checkin_date,
                "note": note,
            }
        )

    checked_months = done_count + partial_count + missed_count
    adherence_pct = (
        round((total_actual_invested / total_planned_checked) * 100.0, 2)
        if total_planned_checked > 0
        else None
    )

    visible_schedule = schedule if months_to_show is None else schedule[: int(months_to_show)]
    final_row = schedule[-1]
    recorded_overrides = {
        r["month"]: {
            "actual_amount_eur": r["actual_amount_eur"],
            "actual_net_worth_eur": r["actual_net_worth_eur"],
        }
        for r in schedule
        if r["actual_amount_eur"] is not None or r["actual_net_worth_eur"] is not None
    }

    return {
        "plan": plan,
        "compounding_formula": (
            "invest_t = invest_{t-1} * (1 + r_annual)^(1/12) + monthly_dca; "
            "total_nw_t = invest_t + cash_eur + (property_value - remaining_mortgage_t)"
        ),
        "effective_monthly_rate": round(monthly_rate, 6),
        "eur_to_cny_rate": cny_rate,
        "eur_to_cny_date": cny_date,
        "recorded_overrides": recorded_overrides,
        "summary": {
            "checked_months": checked_months,
            "done_months": done_count,
            "partial_months": partial_count,
            "missed_months": missed_count,
            "total_actual_invested_eur": round(total_actual_invested, 2),
            "adherence_pct": adherence_pct,
            "property_value_eur": property_value_eur,
            "end_of_horizon_month": final_row["month"],
            "end_of_horizon_projected_eur": final_row["projected_month_end_eur"],
            "end_of_horizon_projected_cny": final_row["projected_month_end_cny"],
            "end_of_horizon_home_equity_eur": final_row["projected_home_equity_eur"],
            "end_of_horizon_total_nw_eur": final_row["projected_total_net_worth_eur"],
            "end_of_horizon_total_nw_cny": final_row["projected_total_net_worth_cny"],
            "end_of_horizon_principal_eur": final_row["cumulative_principal_eur"],
            "end_of_horizon_gain_eur": final_row["projected_gain_eur"],
        },
        "schedule": visible_schedule,
    }


def _plan_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["active"] = bool(d["active"])
    return d
