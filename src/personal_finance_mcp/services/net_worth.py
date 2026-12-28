from __future__ import annotations

from datetime import date
from typing import Any

from personal_finance_mcp.db import (
    ACCOUNT_CATEGORIES,
    ACCOUNT_SIDES,
    ACCOUNT_SOURCES,
    REPAYMENT_TYPES,
    Database,
    utc_now_iso,
)
from personal_finance_mcp.services.fx import get_currency_to_eur_rate, get_eur_to_cny_rate


def _validate_enum(value: str, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise ValueError(f"Invalid {field}='{value}'. Allowed values: {', '.join(allowed)}")
    return value


def _months_elapsed(start_iso: str, as_of_iso: str) -> int:
    start = date.fromisoformat(start_iso)
    as_of = date.fromisoformat(as_of_iso)
    if as_of < start:
        return 0
    months = (as_of.year - start.year) * 12 + (as_of.month - start.month)
    if as_of.day >= start.day:
        months += 1
    return max(0, months)


def calculate_remaining_mortgage_principal(
    mortgage: dict[str, Any],
    as_of_date: str | None = None,
) -> float:
    """Compute remaining mortgage principal in EUR as of as_of_date."""
    target_date = as_of_date or date.today().isoformat()
    elapsed = min(int(mortgage["term_months"]), _months_elapsed(mortgage["start_date"], target_date))
    principal = float(mortgage["original_principal_eur"])
    extra_repaid = float(mortgage["extra_repaid_eur"])

    if elapsed == 0:
        return round(max(0.0, principal - extra_repaid), 2)

    repayment_type = mortgage["repayment_type"]
    if repayment_type == "linear":
        monthly_principal = principal / int(mortgage["term_months"])
        remaining = principal - (monthly_principal * elapsed) - extra_repaid
        return round(max(0.0, remaining), 2)

    # Annuity amortization
    monthly_rate = float(mortgage["annual_interest_rate"]) / 12.0
    monthly_payment = float(mortgage["monthly_payment_eur"])
    balance = principal
    for _ in range(elapsed):
        interest = balance * monthly_rate
        principal_paid = monthly_payment - interest
        if principal_paid <= 0:
            break
        balance = max(0.0, balance - principal_paid)
    balance = max(0.0, balance - extra_repaid)
    return round(balance, 2)


def upsert_account(
    db: Database,
    *,
    account_id: str,
    name: str,
    side: str,
    category: str,
    source: str,
    currency: str = "EUR",
    current_balance: float = 0.0,
    fx_rate_to_eur: float = 1.0,
    is_liquid: bool = True,
    notes: str = "",
) -> dict[str, Any]:
    _validate_enum(side, ACCOUNT_SIDES, "side")
    _validate_enum(category, ACCOUNT_CATEGORIES, "category")
    _validate_enum(source, ACCOUNT_SOURCES, "source")
    if current_balance < 0:
        raise ValueError("current_balance must be >= 0 (use side='liability' for debt).")
    if fx_rate_to_eur <= 0:
        raise ValueError("fx_rate_to_eur must be > 0.")

    currency_norm = currency.strip().upper()
    balance_eur = round(float(current_balance) * float(fx_rate_to_eur), 2)
    now = utc_now_iso()

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO accounts (
                account_id, name, side, category, source, currency,
                current_balance, fx_rate_to_eur, balance_eur, is_liquid, updated_at, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                name = excluded.name,
                side = excluded.side,
                category = excluded.category,
                source = excluded.source,
                currency = excluded.currency,
                current_balance = excluded.current_balance,
                fx_rate_to_eur = excluded.fx_rate_to_eur,
                balance_eur = excluded.balance_eur,
                is_liquid = excluded.is_liquid,
                updated_at = excluded.updated_at,
                notes = excluded.notes
            """,
            (
                account_id.strip(),
                name.strip(),
                side,
                category,
                source,
                currency_norm,
                round(float(current_balance), 2),
                float(fx_rate_to_eur),
                balance_eur,
                1 if is_liquid else 0,
                now,
                notes,
            ),
        )
        row = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id.strip(),)).fetchone()
    return _account_to_dict(row)


def update_account_balance(
    db: Database,
    *,
    account_id: str,
    current_balance: float,
    fx_rate_to_eur: float | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    if current_balance < 0:
        raise ValueError("current_balance must be >= 0.")
    with db.connect() as conn:
        existing = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
        if existing is None:
            raise ValueError(f"Account '{account_id}' does not exist.")
        rate = float(existing["fx_rate_to_eur"]) if fx_rate_to_eur is None else float(fx_rate_to_eur)
        if rate <= 0:
            raise ValueError("fx_rate_to_eur must be > 0.")
        balance_eur = round(float(current_balance) * rate, 2)
        new_notes = existing["notes"] if notes is None else notes
        now = utc_now_iso()
        conn.execute(
            """
            UPDATE accounts
            SET current_balance = ?, fx_rate_to_eur = ?, balance_eur = ?, notes = ?, updated_at = ?
            WHERE account_id = ?
            """,
            (round(float(current_balance), 2), rate, balance_eur, new_notes, now, account_id),
        )
        row = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
    return _account_to_dict(row)


def list_accounts(db: Database, side: str | None = None, category: str | None = None) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if side is not None:
        _validate_enum(side, ACCOUNT_SIDES, "side")
        clauses.append("side = ?")
        params.append(side)
    if category is not None:
        _validate_enum(category, ACCOUNT_CATEGORIES, "category")
        clauses.append("category = ?")
        params.append(category)

    sql = "SELECT * FROM accounts"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY side ASC, category ASC, account_id ASC"

    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_account_to_dict(r) for r in rows]


def upsert_mortgage(
    db: Database,
    *,
    mortgage_id: str,
    account_id: str,
    original_principal_eur: float,
    annual_interest_rate: float,
    term_months: int,
    start_date: str,
    monthly_payment_eur: float,
    repayment_type: str = "annuity",
    extra_repaid_eur: float = 0.0,
) -> dict[str, Any]:
    _validate_enum(repayment_type, REPAYMENT_TYPES, "repayment_type")
    date.fromisoformat(start_date)  # validate ISO date

    with db.connect() as conn:
        acct = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
        if acct is None:
            raise ValueError(f"Account '{account_id}' does not exist. Create the mortgage liability account first.")
        if acct["side"] != "liability" or acct["category"] != "mortgage":
            raise ValueError(f"Account '{account_id}' must have side='liability' and category='mortgage'.")

        conn.execute(
            """
            INSERT INTO mortgages (
                mortgage_id, account_id, original_principal_eur, annual_interest_rate,
                term_months, start_date, monthly_payment_eur, repayment_type, extra_repaid_eur
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(mortgage_id) DO UPDATE SET
                account_id = excluded.account_id,
                original_principal_eur = excluded.original_principal_eur,
                annual_interest_rate = excluded.annual_interest_rate,
                term_months = excluded.term_months,
                start_date = excluded.start_date,
                monthly_payment_eur = excluded.monthly_payment_eur,
                repayment_type = excluded.repayment_type,
                extra_repaid_eur = excluded.extra_repaid_eur
            """,
            (
                mortgage_id.strip(),
                account_id.strip(),
                round(float(original_principal_eur), 2),
                float(annual_interest_rate),
                int(term_months),
                start_date,
                round(float(monthly_payment_eur), 2),
                repayment_type,
                round(float(extra_repaid_eur), 2),
            ),
        )
        row = conn.execute("SELECT * FROM mortgages WHERE mortgage_id = ?", (mortgage_id.strip(),)).fetchone()
    result = dict(row)
    result["estimated_remaining_principal_eur"] = calculate_remaining_mortgage_principal(result)
    return result


def sync_mortgage_balances(db: Database, as_of_date: str | None = None) -> list[dict[str, Any]]:
    """Recalculate remaining principal for accounts with source='mortgage_calc'."""
    target_date = as_of_date or date.today().isoformat()
    updated: list[dict[str, Any]] = []
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT m.*, a.source
            FROM mortgages m
            JOIN accounts a ON a.account_id = m.account_id
            WHERE a.source = 'mortgage_calc'
            """
        ).fetchall()
        now = utc_now_iso()
        for row in rows:
            remaining = calculate_remaining_mortgage_principal(dict(row), target_date)
            conn.execute(
                """
                UPDATE accounts
                SET current_balance = ?, fx_rate_to_eur = 1.0, balance_eur = ?, updated_at = ?
                WHERE account_id = ?
                """,
                (remaining, remaining, now, row["account_id"]),
            )
            updated.append({"account_id": row["account_id"], "remaining_principal_eur": remaining})
    return updated


def get_net_worth(
    db: Database,
    *,
    as_of_date: str | None = None,
    sync_mortgages: bool = True,
    live_overrides_eur: dict[str, float] | None = None,
    eur_to_cny_rate: float | None = None,
    refresh_live_fx: bool | None = None,
) -> dict[str, Any]:
    target_date = as_of_date or date.today().isoformat()
    if sync_mortgages:
        sync_mortgage_balances(db, as_of_date=target_date)

    cny_rate, cny_rate_date = get_eur_to_cny_rate(eur_to_cny_rate)
    use_live_acct_fx = (
        (cny_rate_date not in {"explicit", "env"}) if refresh_live_fx is None else bool(refresh_live_fx)
    )
    accounts = list_accounts(db)
    overrides = live_overrides_eur or {}

    total_assets = 0.0
    total_liabilities = 0.0
    liquid_assets = 0.0
    liquid_liabilities = 0.0
    cash_eur = 0.0
    investments_eur = 0.0
    property_value_eur = 0.0
    mortgage_balance_eur = 0.0

    breakdown: list[dict[str, Any]] = []
    for acct in accounts:
        acct_copy = dict(acct)
        if acct["account_id"] in overrides:
            override_val = round(float(overrides[acct["account_id"]]), 2)
            if override_val < 0:
                raise ValueError(f"Override for '{acct['account_id']}' must be >= 0.")
            acct_copy["balance_eur"] = override_val
            acct_copy["is_live_override"] = True
        else:
            if use_live_acct_fx and str(acct_copy["currency"]).upper() != "EUR":
                live_rate, _ = get_currency_to_eur_rate(str(acct_copy["currency"]))
                acct_copy["fx_rate_to_eur"] = live_rate
                acct_copy["balance_eur"] = round(float(acct_copy["current_balance"]) * live_rate, 2)
            acct_copy["is_live_override"] = False

        val = float(acct_copy["balance_eur"])
        acct_copy["balance_cny"] = round(val * cny_rate, 2)
        if acct_copy["side"] == "asset":
            total_assets += val
            if acct_copy["is_liquid"]:
                liquid_assets += val
            if acct_copy["category"] == "cash":
                cash_eur += val
            elif acct_copy["category"] == "investment":
                investments_eur += val
            elif acct_copy["category"] == "property":
                property_value_eur += val
        else:
            total_liabilities += val
            if acct_copy["is_liquid"]:
                liquid_liabilities += val
            if acct_copy["category"] == "mortgage":
                mortgage_balance_eur += val

        breakdown.append(acct_copy)

    total_assets = round(total_assets, 2)
    total_liabilities = round(total_liabilities, 2)
    net_worth = round(total_assets - total_liabilities, 2)
    liquid_net_worth = round(liquid_assets - liquid_liabilities, 2)
    home_equity = round(property_value_eur - mortgage_balance_eur, 2)
    cash_eur = round(cash_eur, 2)
    investments_eur = round(investments_eur, 2)
    property_value_eur = round(property_value_eur, 2)
    mortgage_balance_eur = round(mortgage_balance_eur, 2)

    return {
        "as_of_date": target_date,
        "base_currency": "EUR",
        "eur_to_cny_rate": cny_rate,
        "eur_to_cny_date": cny_rate_date,
        "total_assets_eur": total_assets,
        "total_assets_cny": round(total_assets * cny_rate, 2),
        "total_liabilities_eur": total_liabilities,
        "total_liabilities_cny": round(total_liabilities * cny_rate, 2),
        "net_worth_eur": net_worth,
        "net_worth_cny": round(net_worth * cny_rate, 2),
        "liquid_net_worth_eur": liquid_net_worth,
        "liquid_net_worth_cny": round(liquid_net_worth * cny_rate, 2),
        "cash_eur": cash_eur,
        "cash_cny": round(cash_eur * cny_rate, 2),
        "investments_eur": investments_eur,
        "investments_cny": round(investments_eur * cny_rate, 2),
        "property_value_eur": property_value_eur,
        "property_value_cny": round(property_value_eur * cny_rate, 2),
        "mortgage_balance_eur": mortgage_balance_eur,
        "mortgage_balance_cny": round(mortgage_balance_eur * cny_rate, 2),
        "home_equity_eur": home_equity,
        "home_equity_cny": round(home_equity * cny_rate, 2),
        "accounts": breakdown,
    }


def save_net_worth_snapshot(
    db: Database,
    *,
    snapshot_date: str | None = None,
    sync_mortgages: bool = True,
    eur_to_cny_rate: float | None = None,
) -> dict[str, Any]:
    target_date = snapshot_date or date.today().isoformat()
    date.fromisoformat(target_date)
    summary = get_net_worth(
        db,
        as_of_date=target_date,
        sync_mortgages=sync_mortgages,
        eur_to_cny_rate=eur_to_cny_rate,
    )
    now = utc_now_iso()

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO net_worth_snapshots (
                snapshot_date, total_assets_eur, total_liabilities_eur, net_worth_eur,
                liquid_net_worth_eur, cash_eur, investments_eur, property_value_eur,
                mortgage_balance_eur, home_equity_eur,
                eur_to_cny_rate, net_worth_cny, liquid_net_worth_cny, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_date) DO UPDATE SET
                total_assets_eur = excluded.total_assets_eur,
                total_liabilities_eur = excluded.total_liabilities_eur,
                net_worth_eur = excluded.net_worth_eur,
                liquid_net_worth_eur = excluded.liquid_net_worth_eur,
                cash_eur = excluded.cash_eur,
                investments_eur = excluded.investments_eur,
                property_value_eur = excluded.property_value_eur,
                mortgage_balance_eur = excluded.mortgage_balance_eur,
                home_equity_eur = excluded.home_equity_eur,
                eur_to_cny_rate = excluded.eur_to_cny_rate,
                net_worth_cny = excluded.net_worth_cny,
                liquid_net_worth_cny = excluded.liquid_net_worth_cny,
                created_at = excluded.created_at
            """,
            (
                target_date,
                summary["total_assets_eur"],
                summary["total_liabilities_eur"],
                summary["net_worth_eur"],
                summary["liquid_net_worth_eur"],
                summary["cash_eur"],
                summary["investments_eur"],
                summary["property_value_eur"],
                summary["mortgage_balance_eur"],
                summary["home_equity_eur"],
                summary["eur_to_cny_rate"],
                summary["net_worth_cny"],
                summary["liquid_net_worth_cny"],
                now,
            ),
        )
        conn.execute("DELETE FROM net_worth_snapshot_lines WHERE snapshot_date = ?", (target_date,))
        for acct in summary["accounts"]:
            conn.execute(
                """
                INSERT INTO net_worth_snapshot_lines (
                    snapshot_date, account_id, side, category, currency,
                    native_balance, fx_rate_to_eur, balance_eur
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target_date,
                    acct["account_id"],
                    acct["side"],
                    acct["category"],
                    acct["currency"],
                    acct["current_balance"],
                    acct["fx_rate_to_eur"],
                    acct["balance_eur"],
                ),
            )

    summary["snapshot_saved"] = True
    summary["snapshot_date"] = target_date
    return summary


def get_net_worth_history(
    db: Database,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    include_lines: bool = False,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if start_date:
        clauses.append("snapshot_date >= ?")
        params.append(start_date)
    if end_date:
        clauses.append("snapshot_date <= ?")
        params.append(end_date)

    sql = "SELECT * FROM net_worth_snapshots"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY snapshot_date ASC"

    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
        results = [dict(r) for r in rows]
        if include_lines and results:
            for snap in results:
                line_rows = conn.execute(
                    """
                    SELECT * FROM net_worth_snapshot_lines
                    WHERE snapshot_date = ?
                    ORDER BY side ASC, category ASC, account_id ASC
                    """,
                    (snap["snapshot_date"],),
                ).fetchall()
                snap["lines"] = [dict(lr) for lr in line_rows]
    return results


def get_monthly_net_worth_trend(
    db: Database,
    *,
    months: int = 12,
    eur_to_cny_rate: float | None = None,
) -> list[dict[str, Any]]:
    """Return latest snapshot per calendar month (YYYY-MM), chronologically, up to the last `months` months."""
    cny_rate, _ = get_eur_to_cny_rate(eur_to_cny_rate)
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT s.*
            FROM net_worth_snapshots s
            JOIN (
                SELECT substr(snapshot_date, 1, 7) AS ym, MAX(snapshot_date) AS max_date
                FROM net_worth_snapshots
                GROUP BY substr(snapshot_date, 1, 7)
            ) latest ON s.snapshot_date = latest.max_date
            ORDER BY s.snapshot_date DESC
            LIMIT ?
            """,
            (int(months),),
        ).fetchall()

    results: list[dict[str, Any]] = []
    for r in reversed(rows):
        d = dict(r)
        rate = float(d["eur_to_cny_rate"]) if d.get("eur_to_cny_rate") else cny_rate
        nw_eur = float(d["net_worth_eur"])
        liq_eur = float(d["liquid_net_worth_eur"])
        results.append(
            {
                "month": d["snapshot_date"][:7],
                "snapshot_date": d["snapshot_date"],
                "total_assets_eur": float(d["total_assets_eur"]),
                "total_liabilities_eur": float(d["total_liabilities_eur"]),
                "net_worth_eur": nw_eur,
                "net_worth_cny": (
                    float(d["net_worth_cny"]) if d.get("net_worth_cny") is not None else round(nw_eur * rate, 2)
                ),
                "liquid_net_worth_eur": liq_eur,
                "liquid_net_worth_cny": (
                    float(d["liquid_net_worth_cny"])
                    if d.get("liquid_net_worth_cny") is not None
                    else round(liq_eur * rate, 2)
                ),
                "home_equity_eur": float(d["home_equity_eur"]),
                "cash_eur": float(d["cash_eur"]),
                "investments_eur": float(d["investments_eur"]),
            }
        )
    return results


def _account_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["is_liquid"] = bool(d["is_liquid"])
    return d
