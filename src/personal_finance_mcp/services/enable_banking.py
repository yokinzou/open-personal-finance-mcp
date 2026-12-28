from __future__ import annotations

import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import jwt

from personal_finance_mcp.config import Settings
from personal_finance_mcp.db import Database, utc_now_iso
from personal_finance_mcp.services import net_worth, transactions
from personal_finance_mcp.services.fx import get_currency_to_eur_rate

ENABLE_BANKING_BASE_URL = "https://api.enablebanking.com"


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return cleaned or "bank"


def _get_fx_to_eur(currency: str) -> float:
    rate, _ = get_currency_to_eur_rate(currency)
    return rate


class EnableBankingClient:
    """Read-only AIS client for Enable Banking (EU PSD2 Open Banking)."""

    def __init__(
        self,
        *,
        app_id: str,
        private_key_pem: str,
        base_url: str = ENABLE_BANKING_BASE_URL,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.app_id = app_id.strip()
        self.private_key_pem = private_key_pem
        self.base_url = base_url.rstrip("/")
        self._http_client = http_client

    @classmethod
    def from_settings(cls, settings: Settings) -> "EnableBankingClient":
        if not settings.enable_banking_app_id:
            raise RuntimeError(
                "ENABLE_BANKING_APP_ID is not configured. Register a free personal app at "
                "https://enablebanking.com/cp and set ENABLE_BANKING_APP_ID in .env."
            )
        if not settings.enable_banking_private_key_path:
            raise RuntimeError(
                "ENABLE_BANKING_PRIVATE_KEY_PATH is not configured. Download your RSA .pem key "
                "from Enable Banking Control Panel and set ENABLE_BANKING_PRIVATE_KEY_PATH in .env."
            )
        key_path = Path(settings.enable_banking_private_key_path)
        if not key_path.is_file():
            raise RuntimeError(f"Enable Banking private key file not found: {key_path}")
        return cls(
            app_id=settings.enable_banking_app_id,
            private_key_pem=key_path.read_text(encoding="utf-8"),
        )

    def make_jwt(self, ttl_seconds: int = 3600) -> str:
        now = int(time.time())
        payload = {
            "iss": "enablebanking.com",
            "aud": "api.enablebanking.com",
            "iat": now,
            "exp": now + ttl_seconds,
        }
        headers = {"typ": "JWT", "alg": "RS256", "kid": self.app_id}
        token = jwt.encode(payload, self.private_key_pem, algorithm="RS256", headers=headers)
        return token if isinstance(token, str) else token.decode("utf-8")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = {
            "Authorization": f"Bearer {self.make_jwt()}",
            "Accept": "application/json",
        }
        if self._http_client is not None:
            resp = self._http_client.request(method, url, headers=headers, params=params, json=json_body)
        else:
            with httpx.Client(timeout=20.0) as client:
                resp = client.request(method, url, headers=headers, params=params, json=json_body)
        resp.raise_for_status()
        return resp.json()

    def list_aspsps(self, country: str = "NL") -> list[dict[str, Any]]:
        data = self._request("GET", "/aspsps", params={"country": country.strip().upper()})
        aspsps = data.get("aspsps", [])
        return [
            {
                "name": a.get("name", ""),
                "country": a.get("country", country.upper()),
                "bic": a.get("bic", ""),
                "maximum_consent_validity": a.get("maximum_consent_validity"),
                "psu_types": a.get("psu_types", []),
            }
            for a in aspsps
        ]

    def start_auth(
        self,
        *,
        aspsp_name: str,
        aspsp_country: str,
        redirect_url: str,
        state: str,
        consent_days: int = 90,
    ) -> dict[str, Any]:
        valid_until = (
            (datetime.now(timezone.utc) + timedelta(days=int(consent_days)))
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        body = {
            "access": {
                "balances": True,
                "transactions": True,
                "valid_until": valid_until,
            },
            "aspsp": {
                "name": aspsp_name.strip(),
                "country": aspsp_country.strip().upper(),
            },
            "state": state,
            "redirect_url": redirect_url,
            "psu_type": "personal",
        }
        data = self._request("POST", "/auth", json_body=body)
        return {
            "url": data["url"],
            "state": state,
            "valid_until": valid_until,
            "aspsp_name": aspsp_name.strip(),
            "aspsp_country": aspsp_country.strip().upper(),
        }

    def create_session(self, code: str) -> dict[str, Any]:
        return self._request("POST", "/sessions", json_body={"code": code})

    def get_balances(self, account_uid: str) -> list[dict[str, Any]]:
        data = self._request("GET", f"/accounts/{account_uid}/balances")
        return data.get("balances", [])

    def get_transactions(
        self,
        account_uid: str,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        max_pages: int = 20,
    ) -> list[dict[str, Any]]:
        all_txs: list[dict[str, Any]] = []
        continuation_key: str | None = None
        for _ in range(max_pages):
            params: dict[str, Any] = {}
            if date_from:
                params["date_from"] = date_from
            if date_to:
                params["date_to"] = date_to
            if continuation_key:
                params["continuation_key"] = continuation_key
            data = self._request("GET", f"/accounts/{account_uid}/transactions", params=params)
            all_txs.extend(data.get("transactions", []))
            continuation_key = data.get("continuation_key")
            if not continuation_key:
                break
        return all_txs


def start_bank_connection(
    db: Database,
    client: EnableBankingClient,
    *,
    aspsp_name: str,
    aspsp_country: str = "NL",
    redirect_url: str,
    consent_days: int = 90,
) -> dict[str, Any]:
    state = secrets.token_urlsafe(24)
    result = client.start_auth(
        aspsp_name=aspsp_name,
        aspsp_country=aspsp_country,
        redirect_url=redirect_url,
        state=state,
        consent_days=consent_days,
    )
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO bank_auth_states (state, aspsp_name, aspsp_country, valid_until, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                state,
                result["aspsp_name"],
                result["aspsp_country"],
                result["valid_until"],
                utc_now_iso(),
            ),
        )
    return result


def complete_bank_connection(
    db: Database,
    client: EnableBankingClient,
    *,
    code: str,
    state: str,
) -> dict[str, Any]:
    with db.connect() as conn:
        state_row = conn.execute("SELECT * FROM bank_auth_states WHERE state = ?", (state,)).fetchone()
        if state_row is None:
            raise ValueError("Invalid or expired OAuth state parameter.")
        aspsp_name = state_row["aspsp_name"]
        aspsp_country = state_row["aspsp_country"]
        valid_until = state_row["valid_until"]
        conn.execute("DELETE FROM bank_auth_states WHERE state = ?", (state,))

    session_data = client.create_session(code)
    session_id = session_data["session_id"]
    session_valid_until = (session_data.get("access") or {}).get("valid_until") or valid_until
    eb_accounts = session_data.get("accounts", [])
    if not eb_accounts:
        raise ValueError("Enable Banking session returned no accessible accounts.")

    linked: list[dict[str, Any]] = []
    now = utc_now_iso()

    has_eur_account = any(str(a.get("currency") or "EUR").upper() == "EUR" for a in eb_accounts)
    for eb_acct in eb_accounts:
        uid = str(eb_acct["uid"])
        acct_id_obj = eb_acct.get("account_id") or {}
        iban = str(acct_id_obj.get("iban") or "")
        currency = str(eb_acct.get("currency") or "EUR").upper()
        if _slugify(aspsp_name) == "revolut" and has_eur_account and currency != "EUR":
            continue
        suffix = iban[-4:] if len(iban) >= 4 else uid[:8]
        ccy_suffix = "" if currency == "EUR" else f"_{_slugify(currency)}"
        local_account_id = f"eb_{_slugify(aspsp_name)}_{_slugify(aspsp_country)}_{_slugify(suffix)}{ccy_suffix}"
        base_name = str(eb_acct.get("name") or f"{aspsp_name} ({suffix})")
        display_name = f"{aspsp_name} {currency} ({suffix})" if currency != "EUR" else base_name

        net_worth.upsert_account(
            db,
            account_id=local_account_id,
            name=display_name,
            side="asset",
            category="cash",
            source="enable_banking",
            currency=currency,
            current_balance=0.0,
            fx_rate_to_eur=1.0,
            is_liquid=True,
            notes=f"Enable Banking AIS read-only ({aspsp_name} {aspsp_country}, IBAN {iban or 'N/A'})",
        )

        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO bank_connections (
                    connection_id, provider, aspsp_name, aspsp_country, session_id,
                    account_id, iban, currency, valid_until, last_synced_at, created_at
                )
                VALUES (?, 'enable_banking', ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                ON CONFLICT(connection_id) DO UPDATE SET
                    session_id = excluded.session_id,
                    account_id = excluded.account_id,
                    iban = excluded.iban,
                    currency = excluded.currency,
                    valid_until = excluded.valid_until
                """,
                (
                    uid,
                    aspsp_name,
                    aspsp_country,
                    session_id,
                    local_account_id,
                    iban,
                    currency,
                    session_valid_until,
                    now,
                ),
            )
        linked.append(
            {
                "connection_id": uid,
                "account_id": local_account_id,
                "name": display_name,
                "iban": iban,
                "currency": currency,
                "valid_until": session_valid_until,
            }
        )

    return {"session_id": session_id, "linked_accounts": linked}


def list_bank_connections(db: Database) -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT bc.*, a.name AS account_name, a.balance_eur
            FROM bank_connections bc
            JOIN accounts a ON a.account_id = bc.account_id
            ORDER BY bc.aspsp_name ASC, bc.account_id ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def _pick_preferred_balance(balances: list[dict[str, Any]]) -> tuple[float, str] | None:
    if not balances:
        return None
    priority = {"CLBD": 0, "ITBD": 1, "ITAV": 2, "XPCD": 3}
    sorted_bals = sorted(balances, key=lambda b: priority.get(str(b.get("balance_type", "")), 99))
    amt_obj = sorted_bals[0].get("balance_amount") or {}
    if "amount" not in amt_obj:
        return None
    val = abs(float(amt_obj["amount"]))
    curr = str(amt_obj.get("currency") or "EUR").upper()
    return round(val, 2), curr


def next_scheduled_sync_dt(
    now_local: datetime,
    sync_times: tuple[str, ...],
    *,
    quiet_start_hour: int = 0,
    quiet_end_hour: int = 7,
) -> datetime | None:
    """Return the next scheduled local datetime for auto-sync, skipping quiet hours [00:00, 07:00)."""
    parsed: list[tuple[int, int]] = []
    for raw in sync_times:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw.strip())
        if not m:
            continue
        hh, mm = int(m.group(1)), int(m.group(2))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            continue
        if quiet_start_hour <= hh < quiet_end_hour:
            continue
        parsed.append((hh, mm))
    if not parsed:
        return None
    parsed = sorted(set(parsed))

    for day_offset in (0, 1):
        base_day = now_local + timedelta(days=day_offset)
        for hh, mm in parsed:
            cand = base_day.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand > now_local:
                return cand
    return None


def sync_bank_accounts(
    db: Database,
    client: EnableBankingClient,
    *,
    connection_id: str | None = None,
    date_from: str | None = None,
    fx_rates_to_eur: dict[str, float] | None = None,
) -> dict[str, Any]:
    with db.connect() as conn:
        if connection_id:
            rows = conn.execute(
                "SELECT * FROM bank_connections WHERE connection_id = ?",
                (connection_id,),
            ).fetchall()
            if not rows:
                raise ValueError(f"Bank connection '{connection_id}' not found.")
        else:
            rows = conn.execute("SELECT * FROM bank_connections ORDER BY account_id ASC").fetchall()

    fx_cache: dict[str, float] = {"EUR": 1.0}
    if fx_rates_to_eur:
        fx_cache.update({k.upper(): float(v) for k, v in fx_rates_to_eur.items()})

    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    now_utc = datetime.now(timezone.utc)
    initial_date_from = (now_utc - timedelta(days=89)).strftime("%Y-%m-%d")

    for row in rows:
        uid = row["connection_id"]
        account_id = row["account_id"]

        if date_from:
            eff_date_from = date_from
        elif row["last_synced_at"]:
            try:
                last_dt = datetime.fromisoformat(str(row["last_synced_at"]).replace("Z", "+00:00"))
                eff_date_from = (last_dt - timedelta(days=7)).strftime("%Y-%m-%d")
            except ValueError:
                eff_date_from = (now_utc - timedelta(days=7)).strftime("%Y-%m-%d")
        else:
            eff_date_from = initial_date_from

        try:
            # 1. Sync balance
            balances = client.get_balances(uid)
            picked = _pick_preferred_balance(balances)
            balance_eur: float | None = None
            if picked is not None:
                native_bal, curr = picked
                if curr not in fx_cache:
                    fx_cache[curr] = _get_fx_to_eur(curr)
                updated_acct = net_worth.update_account_balance(
                    db,
                    account_id=account_id,
                    current_balance=native_bal,
                    fx_rate_to_eur=fx_cache[curr],
                )
                balance_eur = float(updated_acct["balance_eur"])

            # 2. Sync transactions via shared deduplication + category_rules engine
            raw_txs = client.get_transactions(uid, date_from=eff_date_from)
            normalized_items: list[dict[str, Any]] = []
            for tx in raw_txs:
                if tx.get("status") not in (None, "BOOK", "PDNG"):
                    continue
                tx_date = str(tx.get("booking_date") or tx.get("value_date") or tx.get("transaction_date") or "")[:10]
                if len(tx_date) != 10:
                    continue
                amt_obj = tx.get("transaction_amount") or {}
                raw_amt = float(amt_obj.get("amount", 0.0))
                curr = str(amt_obj.get("currency") or row["currency"] or "EUR").upper()
                if curr not in fx_cache:
                    fx_cache[curr] = _get_fx_to_eur(curr)
                amount_eur = round(abs(raw_amt) * fx_cache[curr], 2)

                indicator = str(tx.get("credit_debit_indicator") or "").upper()
                if indicator == "DBIT" or (not indicator and raw_amt < 0):
                    direction = "out"
                else:
                    direction = "in"

                creditor_name = str((tx.get("creditor") or {}).get("name") or "")
                debtor_name = str((tx.get("debtor") or {}).get("name") or "")
                counterparty = creditor_name if direction == "out" else debtor_name
                if not counterparty:
                    counterparty = creditor_name or debtor_name

                remit = tx.get("remittance_information") or []
                if isinstance(remit, list):
                    bank_description = " | ".join(str(x).strip() for x in remit if str(x).strip())
                else:
                    bank_description = str(remit).strip()

                normalized_items.append(
                    {
                        "tx_date": tx_date,
                        "amount_eur": amount_eur,
                        "direction": direction,
                        "counterparty": counterparty,
                        "bank_description": bank_description,
                    }
                )

            ingest_stats = transactions.ingest_normalized_transactions(
                db,
                account_id=account_id,
                items=normalized_items,
            )

            now = utc_now_iso()
            with db.connect() as conn:
                conn.execute(
                    "UPDATE bank_connections SET last_synced_at = ? WHERE connection_id = ?",
                    (now, uid),
                )

            results.append(
                {
                    "connection_id": uid,
                    "account_id": account_id,
                    "aspsp_name": row["aspsp_name"],
                    "date_from": eff_date_from,
                    "balance_eur": balance_eur,
                    "synced_at": now,
                    **ingest_stats,
                }
            )
        except Exception as exc:
            errors.append(
                {
                    "connection_id": uid,
                    "account_id": account_id,
                    "aspsp_name": row["aspsp_name"],
                    "error": str(exc),
                }
            )

    return {"synced_connections": len(results), "results": results, "errors": errors}
