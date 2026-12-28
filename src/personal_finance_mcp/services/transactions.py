from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import Counter
from datetime import date
from typing import Any

from personal_finance_mcp.db import (
    CATEGORY_SOURCES,
    RULE_MATCH_FIELDS,
    TX_DIRECTIONS,
    Database,
    utc_now_iso,
)
from personal_finance_mcp.services.fx import get_eur_to_cny_rate


def _validate_enum(value: str, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise ValueError(f"Invalid {field}='{value}'. Allowed values: {', '.join(allowed)}")
    return value


def normalize_category(value: str) -> str:
    cleaned = re.sub(r"[\s\-/]+", "_", value.strip().lower()).strip("_")
    if not cleaned:
        raise ValueError("category must be a non-empty string.")
    return cleaned


def _ensure_category_exists(conn: Any, category_id: str) -> None:
    label = category_id.replace("_", " ").title()
    conn.execute(
        "INSERT OR IGNORE INTO categories (category_id, label, description, created_at) VALUES (?, ?, '', ?)",
        (category_id, label, utc_now_iso()),
    )


def list_categories(db: Database) -> list[dict[str, Any]]:
    """List all available spending/income categories along with transaction counts."""
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT c.category_id, c.label, c.description, c.created_at,
                   COUNT(t.tx_id) AS tx_count
            FROM categories c
            LEFT JOIN transactions t ON t.category = c.category_id
            GROUP BY c.category_id
            ORDER BY tx_count DESC, c.category_id ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_category(
    db: Database,
    *,
    category_id: str,
    label: str = "",
    description: str = "",
) -> dict[str, Any]:
    cid = normalize_category(category_id)
    eff_label = label.strip() or cid.replace("_", " ").title()
    now = utc_now_iso()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO categories (category_id, label, description, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(category_id) DO UPDATE SET
                label = excluded.label,
                description = excluded.description
            """,
            (cid, eff_label, description.strip(), now),
        )
        row = conn.execute("SELECT * FROM categories WHERE category_id = ?", (cid,)).fetchone()
    return dict(row)


def _parse_amount(raw: str) -> float:
    cleaned = raw.strip().replace("€", "").replace(" ", "")
    if not cleaned:
        raise ValueError("Empty amount value in CSV.")
    # Handle European decimal comma (e.g. 1.234,56 or 12,50)
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    return round(abs(float(cleaned)), 2)


def _parse_date(raw: str) -> str:
    s = raw.strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    # Validate ISO YYYY-MM-DD
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        date.fromisoformat(s)
        return s
    # Support DD-MM-YYYY or DD/MM/YYYY
    m = re.fullmatch(r"(\d{2})[-/](\d{2})[-/](\d{4})", s)
    if m:
        iso = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
        date.fromisoformat(iso)
        return iso
    raise ValueError(f"Unsupported date format: '{raw}'. Expected YYYYMMDD, YYYY-MM-DD, or DD-MM-YYYY.")


def _detect_delimiter(csv_text: str) -> str:
    first_line = csv_text.lstrip("\ufeff").splitlines()[0] if csv_text.strip() else ""
    if first_line.count(";") > first_line.count(","):
        return ";"
    return ","


def _normalize_row(row: dict[str, str]) -> dict[str, Any]:
    norm = {k.strip().lstrip("\ufeff"): (v or "").strip() for k, v in row.items() if k is not None}

    # ING NL (Dutch headers)
    if "Datum" in norm and "Bedrag (EUR)" in norm and "Af Bij" in norm:
        af_bij = norm["Af Bij"].lower()
        if af_bij in {"af", "debit"}:
            direction = "out"
        elif af_bij in {"bij", "credit"}:
            direction = "in"
        else:
            raise ValueError(f"Unknown ING 'Af Bij' value: '{norm['Af Bij']}'")
        desc_parts = [p for p in (norm.get("Mutatiesoort", ""), norm.get("Mededelingen", "")) if p]
        return {
            "tx_date": _parse_date(norm["Datum"]),
            "amount_eur": _parse_amount(norm["Bedrag (EUR)"]),
            "direction": direction,
            "counterparty": norm.get("Naam / Omschrijving", ""),
            "bank_description": " | ".join(desc_parts),
        }

    # ING NL (English headers)
    if "Date" in norm and "Amount (EUR)" in norm and "Debit/credit" in norm:
        dc = norm["Debit/credit"].lower()
        if dc in {"debit", "af"}:
            direction = "out"
        elif dc in {"credit", "bij"}:
            direction = "in"
        else:
            raise ValueError(f"Unknown ING 'Debit/credit' value: '{norm['Debit/credit']}'")
        desc_parts = [p for p in (norm.get("Transaction type", ""), norm.get("Notifications", "")) if p]
        return {
            "tx_date": _parse_date(norm["Date"]),
            "amount_eur": _parse_amount(norm["Amount (EUR)"]),
            "direction": direction,
            "counterparty": norm.get("Name / Description", ""),
            "bank_description": " | ".join(desc_parts),
        }

    # Revolut CSV format (Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance)
    if "Started Date" in norm and "Description" in norm and "Amount" in norm and "Product" in norm:
        state = norm.get("State", "").upper()
        if state and state not in {"COMPLETED", "PENDING"}:
            return {"_skip": True}
        raw_amt_str = norm["Amount"].replace(" ", "").replace(",", ".")
        raw_amt = float(raw_amt_str)
        fee = abs(float((norm.get("Fee") or "0").replace(" ", "").replace(",", ".")))
        direction = "out" if raw_amt < 0 else "in"
        net_amt = round(abs(raw_amt) + (fee if direction == "out" else 0.0), 2)
        date_str = (norm.get("Completed Date") or norm["Started Date"]).split(" ")[0]
        return {
            "tx_date": _parse_date(date_str),
            "amount_eur": net_amt,
            "direction": direction,
            "counterparty": norm["Description"],
            "bank_description": f"Revolut {norm.get('Type', '')} ({norm.get('Currency', 'EUR')})".strip(),
        }

    # Generic CSV format
    if "tx_date" in norm and "amount_eur" in norm and "direction" in norm:
        direction = _validate_enum(norm["direction"].lower(), TX_DIRECTIONS, "direction")
        return {
            "tx_date": _parse_date(norm["tx_date"]),
            "amount_eur": _parse_amount(norm["amount_eur"]),
            "direction": direction,
            "counterparty": norm.get("counterparty", ""),
            "bank_description": norm.get("bank_description", norm.get("description", "")),
            "user_note": norm.get("user_note", ""),
        }

    raise ValueError(
        "Unrecognized CSV headers. Supported formats: ING NL Dutch ('Datum;Naam / Omschrijving;...;Af Bij;Bedrag (EUR)'), "
        "ING NL English ('Date,Name / Description,...,Debit/credit,Amount (EUR)'), or generic "
        "('tx_date,amount_eur,direction,counterparty,bank_description'). "
        f"Got headers: {list(norm.keys())}"
    )


def upsert_category_rule(
    db: Database,
    *,
    rule_id: str,
    match_pattern: str,
    category: str,
    match_field: str = "both",
    subcategory: str = "",
    is_fixed: bool = False,
    is_internal_transfer: bool = False,
    priority: int = 100,
    active: bool = True,
) -> dict[str, Any]:
    _validate_enum(match_field, RULE_MATCH_FIELDS, "match_field")
    cat_norm = normalize_category(category)
    # Validate regex early so invalid patterns fail explicitly
    re.compile(match_pattern, re.IGNORECASE)

    with db.connect() as conn:
        _ensure_category_exists(conn, cat_norm)
        conn.execute(
            """
            INSERT INTO category_rules (
                rule_id, match_field, match_pattern, category, subcategory,
                is_fixed, is_internal_transfer, priority, active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rule_id) DO UPDATE SET
                match_field = excluded.match_field,
                match_pattern = excluded.match_pattern,
                category = excluded.category,
                subcategory = excluded.subcategory,
                is_fixed = excluded.is_fixed,
                is_internal_transfer = excluded.is_internal_transfer,
                priority = excluded.priority,
                active = excluded.active
            """,
            (
                rule_id.strip(),
                match_field,
                match_pattern,
                cat_norm,
                subcategory.strip(),
                1 if is_fixed else 0,
                1 if is_internal_transfer else 0,
                int(priority),
                1 if active else 0,
            ),
        )
        row = conn.execute("SELECT * FROM category_rules WHERE rule_id = ?", (rule_id.strip(),)).fetchone()
    return _rule_to_dict(row)


def list_category_rules(db: Database, active_only: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT * FROM category_rules"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY priority ASC, rule_id ASC"
    with db.connect() as conn:
        rows = conn.execute(sql).fetchall()
    return [_rule_to_dict(r) for r in rows]


def _match_category_rule(
    rules: list[dict[str, Any]],
    *,
    counterparty: str,
    bank_description: str,
    direction: str,
) -> dict[str, Any] | None:
    for rule in rules:
        field = rule["match_field"]
        if field == "counterparty":
            haystack = counterparty
        elif field == "bank_description":
            haystack = bank_description
        else:
            haystack = f"{counterparty} {bank_description}"
        if re.search(rule["match_pattern"], haystack, re.IGNORECASE):
            return rule
    if direction == "in":
        return {
            "rule_id": None,
            "category": "income",
            "subcategory": "",
            "is_fixed": False,
            "is_internal_transfer": False,
            "match_pattern": "default_inflow",
        }
    return None


def ingest_normalized_transactions(
    db: Database,
    *,
    account_id: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Insert normalized transactions with same-day-safe deduplication and category_rules matching."""
    with db.connect() as conn:
        acct = conn.execute("SELECT account_id FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
        if acct is None:
            raise ValueError(f"Account '{account_id}' does not exist. Create it first via upsert_account.")

    rules = list_category_rules(db, active_only=True)
    occurrence_counter: Counter[str] = Counter()
    inserted = 0
    skipped_duplicates = 0
    auto_categorized = 0
    uncategorized = 0
    now = utc_now_iso()

    with db.connect() as conn:
        for item in items:
            if item.get("_skip"):
                continue
            base_key = (
                f"{account_id}|{item['tx_date']}|{float(item['amount_eur']):.2f}|"
                f"{item['direction']}|{item['counterparty']}|{item['bank_description']}"
            )
            occ = occurrence_counter[base_key]
            occurrence_counter[base_key] += 1
            dedup_hash = hashlib.sha256(f"{base_key}|{occ}".encode("utf-8")).hexdigest()

            exists = conn.execute("SELECT tx_id FROM transactions WHERE dedup_hash = ?", (dedup_hash,)).fetchone()
            if exists is not None:
                skipped_duplicates += 1
                continue

            matched = _match_category_rule(
                rules,
                counterparty=item["counterparty"],
                bank_description=item["bank_description"],
                direction=item["direction"],
            )
            if matched is not None:
                category = matched["category"]
                subcategory = matched["subcategory"]
                is_fixed = 1 if matched["is_fixed"] else 0
                is_internal_transfer = 1 if matched["is_internal_transfer"] else 0
                matched_rule_id = matched["rule_id"]
                reason = f"Matched rule: {matched['match_pattern']}"
                auto_categorized += 1
            else:
                category = "other"
                subcategory = ""
                is_fixed = 0
                is_internal_transfer = 0
                matched_rule_id = None
                reason = ""
                uncategorized += 1

            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_hash, account_id, tx_date, amount_eur, direction,
                    counterparty, bank_description, user_note, category, subcategory,
                    category_source, category_reason, matched_rule_id,
                    is_fixed, is_one_off, is_internal_transfer, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'rule', ?, ?, ?, 0, ?, ?)
                """,
                (
                    dedup_hash,
                    account_id,
                    item["tx_date"],
                    round(float(item["amount_eur"]), 2),
                    item["direction"],
                    item["counterparty"],
                    item["bank_description"],
                    item.get("user_note", ""),
                    category,
                    subcategory,
                    reason,
                    matched_rule_id,
                    is_fixed,
                    is_internal_transfer,
                    now,
                ),
            )
            inserted += 1

    return {
        "account_id": account_id,
        "inserted": inserted,
        "skipped_duplicates": skipped_duplicates,
        "auto_categorized": auto_categorized,
        "uncategorized": uncategorized,
    }


def import_bank_csv_text(
    db: Database,
    *,
    account_id: str,
    csv_text: str,
) -> dict[str, Any]:
    if not csv_text.strip():
        raise ValueError("CSV content is empty.")

    delimiter = _detect_delimiter(csv_text)
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")), delimiter=delimiter)
    if not reader.fieldnames:
        raise ValueError("CSV has no header row.")

    items: list[dict[str, Any]] = []
    for raw_row in reader:
        if not any((v or "").strip() for v in raw_row.values()):
            continue
        items.append(_normalize_row(raw_row))

    return ingest_normalized_transactions(db, account_id=account_id, items=items)


# Only non-transfer outflows can be assigned to an accounting month. Income
# and transfers always use their original posting date.
_CASH_MONTH = "substr(tx_date, 1, 7)"
_EXPENSE_MONTH = (
    "CASE WHEN direction = 'out' AND is_internal_transfer = 0 "
    "THEN COALESCE(expense_month, substr(tx_date, 1, 7)) "
    "ELSE substr(tx_date, 1, 7) END"
)


def _month_expression(month_basis: str) -> str:
    _validate_enum(month_basis, ("cash", "expense"), "month_basis")
    return _EXPENSE_MONTH if month_basis == "expense" else _CASH_MONTH


def _validate_month(month: str) -> str:
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month) or month.startswith("0000"):
        raise ValueError("month must be a valid YYYY-MM (e.g. '2026-12').")
    return month


def list_transaction_months(db: Database) -> list[str]:
    """Return distinct YYYY-MM months present in transactions, newest first."""
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT {_CASH_MONTH} AS month FROM transactions UNION "
            f"SELECT {_EXPENSE_MONTH} AS month FROM transactions ORDER BY month DESC"
        ).fetchall()
    return [str(r["month"]) for r in rows if r["month"]]


def list_transactions(
    db: Database,
    *,
    month: str | None = None,
    account_id: str | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    direction: str | None = None,
    include_internal_transfers: bool = True,
    include_one_off: bool = True,
    only_uncategorized: bool = False,
    limit: int = 200,
    month_basis: str = "cash",
) -> list[dict[str, Any]]:
    month_expr = _month_expression(month_basis)
    clauses: list[str] = []
    params: list[Any] = []
    if month:
        _validate_month(month)
        clauses.append(f"({month_expr}) = ?")
        params.append(month)
    if account_id:
        clauses.append("account_id = ?")
        params.append(account_id)
    if category:
        clauses.append("category = ?")
        params.append(normalize_category(category))
    if subcategory is not None:
        if subcategory == "__none__":
            clauses.append("(subcategory IS NULL OR trim(subcategory) = '')")
        else:
            clauses.append("lower(trim(subcategory)) = lower(trim(?))")
            params.append(subcategory)
    if direction:
        _validate_enum(direction, TX_DIRECTIONS, "direction")
        clauses.append("direction = ?")
        params.append(direction)
    if not include_internal_transfers:
        clauses.append("is_internal_transfer = 0")
    if not include_one_off:
        clauses.append("is_one_off = 0")
    if only_uncategorized:
        clauses.append("category = 'other'")

    sql = "SELECT * FROM transactions"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY tx_date DESC, tx_id DESC LIMIT ?"
    params.append(int(limit))

    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_tx_to_dict(r) for r in rows]


def update_transaction(
    db: Database,
    *,
    tx_id: int,
    category: str | None = None,
    subcategory: str | None = None,
    user_note: str | None = None,
    category_source: str | None = None,
    category_reason: str | None = None,
    is_fixed: bool | None = None,
    is_one_off: bool | None = None,
    is_internal_transfer: bool | None = None,
    force: bool = False,
    expense_month: str | None = None,
    clear_expense_month: bool = False,
) -> dict[str, Any]:
    if expense_month is not None:
        _validate_month(expense_month)
    if expense_month is not None and clear_expense_month:
        raise ValueError("Cannot set and clear expense_month at the same time.")
    norm_cat = normalize_category(category) if category is not None else None
    if category_source is not None:
        _validate_enum(category_source, CATEGORY_SOURCES, "category_source")

    with db.connect() as conn:
        row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
        if row is None:
            raise ValueError(f"Transaction tx_id={tx_id} does not exist.")

        changing_category = norm_cat is not None or subcategory is not None
        changing_month = expense_month is not None or clear_expense_month
        requested_source = category_source or "user"
        effective_source = requested_source if changing_category else row["category_source"]

        if (
            (changing_category or changing_month)
            and row["category_source"] == "user"
            and requested_source != "user"
            and not force
        ):
            raise ValueError(
                f"Transaction tx_id={tx_id} is manually locked (category_source='user'). "
                "Pass force=True to override."
            )

        new_category = row["category"] if norm_cat is None else norm_cat
        _ensure_category_exists(conn, new_category)
        new_subcategory = row["subcategory"] if subcategory is None else subcategory.strip()
        new_user_note = row["user_note"] if user_note is None else user_note
        new_reason = row["category_reason"] if category_reason is None else category_reason
        new_is_fixed = row["is_fixed"] if is_fixed is None else (1 if is_fixed else 0)
        new_is_one_off = row["is_one_off"] if is_one_off is None else (1 if is_one_off else 0)
        new_is_internal = (
            row["is_internal_transfer"]
            if is_internal_transfer is None
            else (1 if is_internal_transfer else 0)
        )
        if new_category == "internal_transfer" and is_internal_transfer is None:
            new_is_internal = 1

        if expense_month is not None and (row["direction"] != "out" or new_is_internal):
            raise ValueError("expense_month is only valid for non-transfer outflows.")
        new_expense_month = (
            None if clear_expense_month or new_is_internal or row["direction"] != "out"
            else expense_month if expense_month is not None else row["expense_month"]
        )

        conn.execute(
            """
            UPDATE transactions
            SET category = ?, subcategory = ?, user_note = ?,
                category_source = ?, category_reason = ?,
                is_fixed = ?, is_one_off = ?, is_internal_transfer = ?,
                expense_month = ?, updated_at = ?
            WHERE tx_id = ?
            """,
            (
                new_category,
                new_subcategory,
                new_user_note,
                effective_source,
                new_reason,
                new_is_fixed,
                new_is_one_off,
                new_is_internal,
                new_expense_month,
                utc_now_iso(),
                tx_id,
            ),
        )
        updated = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
    return _tx_to_dict(updated)


def batch_recategorize_transactions(
    db: Database,
    *,
    updates: list[dict[str, Any]],
    category_source: str = "ai",
    force: bool = False,
) -> dict[str, Any]:
    _validate_enum(category_source, CATEGORY_SOURCES, "category_source")
    updated_ids: list[int] = []
    skipped_user_locked: list[int] = []
    not_found: list[int] = []

    for item in updates:
        tx_id = int(item["tx_id"])
        try:
            update_transaction(
                db,
                tx_id=tx_id,
                category=item.get("category"),
                subcategory=item.get("subcategory"),
                user_note=item.get("user_note"),
                category_source=category_source,
                category_reason=item.get(
                    "category_reason",
                    "AI recategorization" if "category" in item or "subcategory" in item else None,
                ),
                is_fixed=item.get("is_fixed"),
                is_one_off=item.get("is_one_off"),
                is_internal_transfer=item.get("is_internal_transfer"),
                expense_month=item.get("expense_month"),
                clear_expense_month=item.get("clear_expense_month", False),
                force=force,
            )
            updated_ids.append(tx_id)
        except ValueError as exc:
            msg = str(exc)
            if "does not exist" in msg:
                not_found.append(tx_id)
            elif "manually locked" in msg:
                skipped_user_locked.append(tx_id)
            else:
                raise

    return {
        "updated_count": len(updated_ids),
        "updated_tx_ids": updated_ids,
        "skipped_user_locked": skipped_user_locked,
        "not_found": not_found,
    }


def get_monthly_spending(
    db: Database, *, month: str, include_one_off: bool = True, month_basis: str = "expense"
) -> dict[str, Any]:
    _validate_month(month)
    month_expr = _month_expression(month_basis)
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM transactions WHERE ({month_expr}) = ? ORDER BY tx_date ASC, tx_id ASC",
            (month,),
        ).fetchall()
        cash_spending = float(conn.execute(
            "SELECT COALESCE(SUM(amount_eur), 0) FROM transactions "
            "WHERE tx_date LIKE ? AND direction = 'out' AND is_internal_transfer = 0",
            (f"{month}-%",),
        ).fetchone()[0])

    total_spending = 0.0
    recurring_spending = 0.0
    one_off_spending = 0.0
    fixed_spending = 0.0
    variable_spending = 0.0
    total_income = 0.0
    internal_transfers_out = 0.0
    uncategorized_count = 0
    by_category: dict[str, float] = {}
    by_category_count: dict[str, int] = {}
    by_category_one_off: dict[str, float] = {}
    by_subcategory: dict[str, float] = {}
    by_subcategory_count: dict[str, int] = {}
    by_subcategory_one_off: dict[str, float] = {}

    for r in rows:
        amount = float(r["amount_eur"])
        is_internal = bool(r["is_internal_transfer"])
        if is_internal:
            if r["direction"] == "out":
                internal_transfers_out += amount
            continue

        if r["direction"] == "in":
            total_income += amount
            continue

        total_spending += amount
        if r["is_one_off"]:
            one_off_spending += amount
        else:
            recurring_spending += amount
        if r["is_fixed"]:
            fixed_spending += amount
        else:
            variable_spending += amount

        if not include_one_off and r["is_one_off"]:
            continue

        cat = r["category"]
        if cat == "other":
            uncategorized_count += 1
        by_category[cat] = round(by_category.get(cat, 0.0) + amount, 2)
        by_category_count[cat] = by_category_count.get(cat, 0) + 1
        if r["is_one_off"]:
            by_category_one_off[cat] = round(by_category_one_off.get(cat, 0.0) + amount, 2)
        if r["subcategory"]:
            sub_key = f"{cat}/{r['subcategory']}"
            by_subcategory[sub_key] = round(by_subcategory.get(sub_key, 0.0) + amount, 2)
            by_subcategory_count[sub_key] = by_subcategory_count.get(sub_key, 0) + 1
            if r["is_one_off"]:
                by_subcategory_one_off[sub_key] = round(by_subcategory_one_off.get(sub_key, 0.0) + amount, 2)
        else:
            none_key = f"{cat}/__none__"
            by_subcategory_count[none_key] = by_subcategory_count.get(none_key, 0) + 1
            if r["is_one_off"]:
                by_subcategory_one_off[none_key] = round(by_subcategory_one_off.get(none_key, 0.0) + amount, 2)

    sorted_cats = dict(sorted(by_category.items(), key=lambda kv: kv[1], reverse=True))
    sorted_subs = dict(sorted(by_subcategory.items(), key=lambda kv: kv[1], reverse=True))

    return {
        "month": month,
        "base_currency": "EUR",
        "include_one_off": include_one_off,
        "month_basis": month_basis,
        "cash_spending_eur": round(cash_spending, 2),
        "total_income_eur": round(total_income, 2),
        "total_spending_eur": round(total_spending, 2),
        "recurring_spending_eur": round(recurring_spending, 2),
        "one_off_spending_eur": round(one_off_spending, 2),
        "fixed_spending_eur": round(fixed_spending, 2),
        "variable_spending_eur": round(variable_spending, 2),
        "net_cashflow_eur": round(total_income - cash_spending, 2),
        "net_after_reported_spending_eur": round(total_income - total_spending, 2),
        "excluded_internal_transfers_out_eur": round(internal_transfers_out, 2),
        "uncategorized_expense_count": uncategorized_count,
        "by_category_eur": sorted_cats,
        "by_category_count": by_category_count,
        "by_category_one_off_eur": by_category_one_off,
        "by_subcategory_eur": sorted_subs,
        "by_subcategory_count": by_subcategory_count,
        "by_subcategory_one_off_eur": by_subcategory_one_off,
    }


def get_monthly_spending_trend(
    db: Database,
    *,
    months: int = 12,
    eur_to_cny_rate: float | None = None,
    month_basis: str = "expense",
) -> list[dict[str, Any]]:
    """Return monthly spending & income trend (EUR & CNY), excluding internal transfers."""
    month_expr = _month_expression(month_basis)
    cny_rate, _ = get_eur_to_cny_rate(eur_to_cny_rate)
    with db.connect() as conn:
        rows = conn.execute(
            f"""
            WITH reported AS (
            SELECT
                {month_expr} AS month,
                ROUND(SUM(CASE WHEN direction = 'out' AND is_internal_transfer = 0 THEN amount_eur ELSE 0 END), 2) AS total_spending_eur,
                ROUND(SUM(CASE WHEN direction = 'out' AND is_internal_transfer = 0 AND is_one_off = 0 THEN amount_eur ELSE 0 END), 2) AS recurring_spending_eur,
                ROUND(SUM(CASE WHEN direction = 'out' AND is_internal_transfer = 0 AND is_one_off = 1 THEN amount_eur ELSE 0 END), 2) AS one_off_spending_eur,
                ROUND(SUM(CASE WHEN direction = 'in' AND is_internal_transfer = 0 THEN amount_eur ELSE 0 END), 2) AS total_income_eur
            FROM transactions
            GROUP BY {month_expr}
            ), cash AS (
                SELECT substr(tx_date, 1, 7) AS month,
                    ROUND(SUM(CASE WHEN direction = 'out' AND is_internal_transfer = 0
                                   THEN amount_eur ELSE 0 END), 2) AS cash_spending_eur
                FROM transactions GROUP BY substr(tx_date, 1, 7)
            ), all_months AS (
                SELECT month FROM reported UNION SELECT month FROM cash
            )
            SELECT all_months.month, reported.total_spending_eur, reported.recurring_spending_eur,
                   reported.one_off_spending_eur, reported.total_income_eur, cash.cash_spending_eur
            FROM all_months LEFT JOIN reported USING(month) LEFT JOIN cash USING(month)
            ORDER BY all_months.month DESC
            LIMIT ?
            """,
            (int(months),),
        ).fetchall()

    results: list[dict[str, Any]] = []
    for r in reversed(rows):
        tot = float(r["total_spending_eur"] or 0.0)
        rec = float(r["recurring_spending_eur"] or 0.0)
        one = float(r["one_off_spending_eur"] or 0.0)
        inc = float(r["total_income_eur"] or 0.0)
        cash_spend = float(r["cash_spending_eur"] or 0.0)
        results.append(
            {
                "month": r["month"],
                "total_spending_eur": tot,
                "total_spending_cny": round(tot * cny_rate, 2),
                "recurring_spending_eur": rec,
                "recurring_spending_cny": round(rec * cny_rate, 2),
                "one_off_spending_eur": one,
                "total_income_eur": inc,
                "month_basis": month_basis,
                "cash_spending_eur": cash_spend,
                "net_cashflow_eur": round(inc - cash_spend, 2),
                "net_after_reported_spending_eur": round(inc - tot, 2),
            }
        )
    return results


def get_category_spending_trend(
    db: Database,
    *,
    categories: tuple[str, ...] = ("dining_out", "groceries", "transport"),
    months: int = 12,
    month_basis: str = "expense",
) -> list[dict[str, Any]]:
    """Return monthly spending totals (EUR) for specific categories, chronological order."""
    month_expr = _month_expression(month_basis)
    norm_cats = [normalize_category(c) for c in categories]
    placeholders = ",".join("?" for _ in norm_cats)
    with db.connect() as conn:
        month_rows = conn.execute(
            f"""
            SELECT DISTINCT {month_expr} AS month
            FROM transactions
            WHERE direction = 'out' AND is_internal_transfer = 0
            ORDER BY month DESC
            LIMIT ?
            """,
            (int(months),),
        ).fetchall()
        target_months = sorted(str(r["month"]) for r in month_rows if r["month"])
        if not target_months:
            return []

        m_placeholders = ",".join("?" for _ in target_months)
        rows = conn.execute(
            f"""
            SELECT {month_expr} AS month, category, ROUND(SUM(amount_eur), 2) AS total_eur
            FROM transactions
            WHERE direction = 'out' AND is_internal_transfer = 0
              AND {month_expr} IN ({m_placeholders})
              AND category IN ({placeholders})
            GROUP BY {month_expr}, category
            """,
            [*target_months, *norm_cats],
        ).fetchall()

    by_month: dict[str, dict[str, float]] = {m: {c: 0.0 for c in norm_cats} for m in target_months}
    for r in rows:
        ym = str(r["month"])
        cat = str(r["category"])
        if ym in by_month and cat in by_month[ym]:
            by_month[ym][cat] = round(float(r["total_eur"] or 0.0), 2)

    return [{"month": m, **by_month[m]} for m in target_months]


def _tx_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["is_fixed"] = bool(d["is_fixed"])
    d["is_one_off"] = bool(d["is_one_off"])
    d["is_internal_transfer"] = bool(d["is_internal_transfer"])
    d["effective_expense_month"] = (
        d["expense_month"] or d["tx_date"][:7]
        if d["direction"] == "out" and not d["is_internal_transfer"]
        else d["tx_date"][:7]
    )
    return d


def _rule_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["is_fixed"] = bool(d["is_fixed"])
    d["is_internal_transfer"] = bool(d["is_internal_transfer"])
    d["active"] = bool(d["active"])
    return d
