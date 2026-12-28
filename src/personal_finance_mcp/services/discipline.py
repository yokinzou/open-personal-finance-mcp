from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from personal_finance_mcp.db import (
    INVESTMENT_RULE_TYPES,
    RULE_CHECK_STATUSES,
    TRADE_ACTIONS,
    Database,
    utc_now_iso,
)
from personal_finance_mcp.services.net_worth import get_net_worth


def _validate_enum(value: str, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise ValueError(f"Invalid {field}='{value}'. Allowed values: {', '.join(allowed)}")
    return value


def upsert_investment_rule(
    db: Database,
    *,
    rule_id: str,
    name: str,
    rule_type: str,
    threshold_value: float,
    target_scope: str = "ALL",
    active: bool = True,
) -> dict[str, Any]:
    _validate_enum(rule_type, INVESTMENT_RULE_TYPES, "rule_type")
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO investment_rules (rule_id, name, rule_type, target_scope, threshold_value, active)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(rule_id) DO UPDATE SET
                name = excluded.name,
                rule_type = excluded.rule_type,
                target_scope = excluded.target_scope,
                threshold_value = excluded.threshold_value,
                active = excluded.active
            """,
            (
                rule_id.strip(),
                name.strip(),
                rule_type,
                target_scope.strip().upper(),
                float(threshold_value),
                1 if active else 0,
            ),
        )
        row = conn.execute("SELECT * FROM investment_rules WHERE rule_id = ?", (rule_id.strip(),)).fetchone()
    d = dict(row)
    d["active"] = bool(d["active"])
    return d


def list_investment_rules(db: Database, active_only: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT * FROM investment_rules"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY rule_type ASC, rule_id ASC"
    with db.connect() as conn:
        rows = conn.execute(sql).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["active"] = bool(d["active"])
        result.append(d)
    return result


def check_investment_discipline(
    db: Database,
    *,
    ticker: str,
    action: str,
    amount_eur: float,
    current_position_eur: float = 0.0,
    total_portfolio_eur: float | None = None,
    current_cash_eur: float | None = None,
    target_bucket: str | None = None,
    current_bucket_eur: float | None = None,
    rationale: str = "",
    account_id: str | None = None,
    save_pre_check: bool = False,
) -> dict[str, Any]:
    _validate_enum(action, ("buy", "sell"), "action")
    if amount_eur < 0:
        raise ValueError("amount_eur must be >= 0.")

    ticker_norm = ticker.strip().upper()
    bucket_norm = target_bucket.strip().upper() if target_bucket else None
    nw = get_net_worth(db, sync_mortgages=False, eur_to_cny_rate=1.0)
    cash_eur = nw["cash_eur"] if current_cash_eur is None else float(current_cash_eur)
    portfolio_eur = nw["investments_eur"] if total_portfolio_eur is None else float(total_portfolio_eur)

    rules = list_investment_rules(db, active_only=True)
    checks: list[dict[str, Any]] = []
    violated_ids: list[str] = []
    has_warn = False

    now_dt = datetime.now(timezone.utc)
    month_prefix = now_dt.strftime("%Y-%m")

    with db.connect() as conn:
        monthly_bought_row = conn.execute(
            """
            SELECT COALESCE(SUM(amount_eur), 0.0) AS total
            FROM trade_journal
            WHERE action = 'buy' AND executed = 1 AND created_at LIKE ?
            """,
            (f"{month_prefix}-%",),
        ).fetchone()
        monthly_bought_eur = float(monthly_bought_row["total"])

        recent_trades = conn.execute(
            """
            SELECT ticker, action, created_at
            FROM trade_journal
            WHERE executed = 1
            ORDER BY created_at DESC
            LIMIT 50
            """
        ).fetchall()

    for rule in rules:
        rtype = rule["rule_type"]
        scope = rule["target_scope"].upper()
        threshold = float(rule["threshold_value"])

        if rtype == "min_cash_reserve_eur" and action == "buy":
            post_cash = round(cash_eur - amount_eur, 2)
            passed = post_cash >= threshold
            status = "pass" if passed else "violation"
            if not passed:
                violated_ids.append(rule["rule_id"])
            checks.append(
                {
                    "rule_id": rule["rule_id"],
                    "name": rule["name"],
                    "status": status,
                    "detail": f"Post-trade cash €{post_cash:,.2f} vs minimum reserve €{threshold:,.2f}",
                }
            )

        elif rtype == "max_single_position_pct" and action == "buy" and scope in {"ALL", ticker_norm}:
            post_portfolio = portfolio_eur + amount_eur
            if post_portfolio <= 0:
                pct = 0.0
            else:
                pct = round((current_position_eur + amount_eur) / post_portfolio * 100.0, 2)
            passed = pct <= threshold
            status = "pass" if passed else "violation"
            if not passed:
                violated_ids.append(rule["rule_id"])
            checks.append(
                {
                    "rule_id": rule["rule_id"],
                    "name": rule["name"],
                    "status": status,
                    "detail": f"Post-trade {ticker_norm} weight {pct:.2f}% vs max {threshold:.2f}%",
                }
            )

        elif rtype == "target_allocation_pct" and action == "buy" and bucket_norm and scope == bucket_norm:
            if current_bucket_eur is None:
                has_warn = True
                checks.append(
                    {
                        "rule_id": rule["rule_id"],
                        "name": rule["name"],
                        "status": "warn",
                        "detail": f"Skipped exact check for bucket {bucket_norm}: current_bucket_eur not provided.",
                    }
                )
            else:
                post_portfolio = portfolio_eur + amount_eur
                pct = round((current_bucket_eur + amount_eur) / post_portfolio * 100.0, 2) if post_portfolio > 0 else 0.0
                passed = pct <= threshold
                status = "pass" if passed else "violation"
                if not passed:
                    violated_ids.append(rule["rule_id"])
                checks.append(
                    {
                        "rule_id": rule["rule_id"],
                        "name": rule["name"],
                        "status": status,
                        "detail": f"Post-trade {bucket_norm} allocation {pct:.2f}% vs target cap {threshold:.2f}%",
                    }
                )

        elif rtype == "monthly_dca_budget_eur" and action == "buy":
            post_month = round(monthly_bought_eur + amount_eur, 2)
            passed = post_month <= threshold
            status = "pass" if passed else "violation"
            if not passed:
                violated_ids.append(rule["rule_id"])
            checks.append(
                {
                    "rule_id": rule["rule_id"],
                    "name": rule["name"],
                    "status": status,
                    "detail": f"Month-to-date buys €{post_month:,.2f} vs budget €{threshold:,.2f}",
                }
            )

        elif rtype == "cooling_off_hours" and scope in {"ALL", ticker_norm}:
            cutoff = now_dt - timedelta(hours=threshold)
            matching_recent = []
            for rt in recent_trades:
                if scope != "ALL" and rt["ticker"].upper() != ticker_norm:
                    continue
                if scope == "ALL" and rt["ticker"].upper() != ticker_norm:
                    continue
                ts = datetime.fromisoformat(rt["created_at"].replace("Z", "+00:00"))
                if ts >= cutoff:
                    matching_recent.append(rt["created_at"])
            passed = len(matching_recent) == 0
            status = "pass" if passed else "violation"
            if not passed:
                violated_ids.append(rule["rule_id"])
            checks.append(
                {
                    "rule_id": rule["rule_id"],
                    "name": rule["name"],
                    "status": status,
                    "detail": (
                        f"No executed trades on {ticker_norm} in last {threshold:g}h"
                        if passed
                        else f"Found executed trade on {ticker_norm} at {matching_recent[0]} within {threshold:g}h cooling-off window"
                    ),
                }
            )

    if violated_ids:
        overall = "violation"
    elif has_warn or not rationale.strip():
        overall = "warn"
        if not rationale.strip():
            checks.append(
                {
                    "rule_id": "_rationale_required",
                    "name": "Trade rationale check",
                    "status": "warn",
                    "detail": "No written rationale provided. Write down your thesis before executing.",
                }
            )
    else:
        overall = "pass"

    journal_entry = None
    if save_pre_check:
        if not account_id:
            raise ValueError("account_id is required when save_pre_check=True.")
        journal_entry = log_trade_journal(
            db,
            account_id=account_id,
            ticker=ticker_norm,
            action="pre_check",
            amount_eur=amount_eur,
            rationale=rationale,
            rule_check_status=overall,
            violated_rule_ids=violated_ids,
            executed=False,
        )

    return {
        "ticker": ticker_norm,
        "action": action,
        "amount_eur": round(float(amount_eur), 2),
        "overall_status": overall,
        "violated_rule_ids": violated_ids,
        "checks": checks,
        "journal_entry": journal_entry,
    }


def log_trade_journal(
    db: Database,
    *,
    account_id: str,
    ticker: str,
    action: str,
    amount_eur: float,
    rationale: str = "",
    rule_check_status: str = "pass",
    violated_rule_ids: list[str] | None = None,
    executed: bool = True,
) -> dict[str, Any]:
    _validate_enum(action, TRADE_ACTIONS, "action")
    _validate_enum(rule_check_status, RULE_CHECK_STATUSES, "rule_check_status")
    if amount_eur < 0:
        raise ValueError("amount_eur must be >= 0.")

    now = utc_now_iso()
    violated_json = json.dumps(violated_rule_ids or [])

    with db.connect() as conn:
        acct = conn.execute("SELECT account_id FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
        if acct is None:
            raise ValueError(f"Account '{account_id}' does not exist.")
        cur = conn.execute(
            """
            INSERT INTO trade_journal (
                account_id, created_at, ticker, action, amount_eur,
                rationale, rule_check_status, violated_rule_ids, executed
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                now,
                ticker.strip().upper(),
                action,
                round(float(amount_eur), 2),
                rationale,
                rule_check_status,
                violated_json,
                1 if executed else 0,
            ),
        )
        row = conn.execute("SELECT * FROM trade_journal WHERE entry_id = ?", (cur.lastrowid,)).fetchone()
    return _journal_to_dict(row)


def list_trade_journal(
    db: Database,
    *,
    ticker: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if ticker:
        clauses.append("ticker = ?")
        params.append(ticker.strip().upper())
    sql = "SELECT * FROM trade_journal"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY created_at DESC, entry_id DESC LIMIT ?"
    params.append(int(limit))
    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_journal_to_dict(r) for r in rows]


def _journal_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["violated_rule_ids"] = json.loads(d["violated_rule_ids"])
    d["executed"] = bool(d["executed"])
    return d
