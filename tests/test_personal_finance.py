from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import base64
import hashlib
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from personal_finance_mcp.app import create_app
from personal_finance_mcp.config import Settings
from personal_finance_mcp.db import Database
from personal_finance_mcp.services import dca, discipline, enable_banking, net_worth, transactions


@pytest.fixture()
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test_finance.db")
    database.init()
    return database


def test_net_worth_mortgage_and_snapshots(db: Database) -> None:
    net_worth.upsert_account(
        db,
        account_id="ing_checking",
        name="ING Main",
        side="asset",
        category="cash",
        source="bank_csv",
        current_balance=15000.0,
        is_liquid=True,
    )
    net_worth.upsert_account(
        db,
        account_id="futu_main",
        name="Futu Portfolio",
        side="asset",
        category="investment",
        source="futu_mcp",
        currency="USD",
        current_balance=50000.0,
        fx_rate_to_eur=0.90,
        is_liquid=True,
    )
    net_worth.upsert_account(
        db,
        account_id="home_primary",
        name="Primary Residence",
        side="asset",
        category="property",
        source="manual",
        current_balance=300000.0,
        is_liquid=False,
    )
    net_worth.upsert_account(
        db,
        account_id="ing_mortgage",
        name="Home Mortgage",
        side="liability",
        category="mortgage",
        source="mortgage_calc",
        current_balance=200000.0,
        is_liquid=False,
    )
    net_worth.upsert_mortgage(
        db,
        mortgage_id="mortgage_2026",
        account_id="ing_mortgage",
        original_principal_eur=200000.0,
        annual_interest_rate=0.04,
        term_months=360,
        start_date="2027-01-04",
        monthly_payment_eur=954.83,
        repayment_type="annuity",
    )

    # Before first payment date -> full 200k principal
    nw = net_worth.get_net_worth(db, as_of_date="2026-12-27", eur_to_cny_rate=7.8)
    assert nw["cash_eur"] == 15000.0
    assert nw["investments_eur"] == 45000.0
    assert nw["property_value_eur"] == 300000.0
    assert nw["mortgage_balance_eur"] == 200000.0
    assert nw["home_equity_eur"] == 100000.0
    assert nw["net_worth_eur"] == 160000.0
    assert nw["net_worth_cny"] == round(160000.0 * 7.8, 2)
    assert nw["liquid_net_worth_eur"] == 60000.0
    assert nw["liquid_net_worth_cny"] == round(60000.0 * 7.8, 2)
    assert all("balance_cny" in a for a in nw["accounts"])

    # Live override from broker MCP without mutating DB
    nw_live = net_worth.get_net_worth(
        db,
        as_of_date="2026-12-27",
        live_overrides_eur={"futu_main": 47000.0},
        eur_to_cny_rate=7.8,
    )
    assert nw_live["liquid_net_worth_eur"] == 62000.0
    assert nw_live["net_worth_eur"] == 162000.0

    # Save snapshot & read history with lines
    snap = net_worth.save_net_worth_snapshot(db, snapshot_date="2026-12-27", eur_to_cny_rate=7.8)
    assert snap["snapshot_saved"] is True
    history = net_worth.get_net_worth_history(db, include_lines=True)
    assert len(history) == 1
    assert history[0]["net_worth_cny"] == round(160000.0 * 7.8, 2)
    assert len(history[0]["lines"]) == 4

    nw_trend = net_worth.get_monthly_net_worth_trend(db, months=12, eur_to_cny_rate=7.8)
    assert len(nw_trend) == 1
    assert nw_trend[0]["month"] == "2026-12"
    assert nw_trend[0]["net_worth_cny"] == round(160000.0 * 7.8, 2)

    # After 2 mortgage payments (2027-02-05 -> Jan 4 and Feb 4 elapsed)
    nw_later = net_worth.get_net_worth(db, as_of_date="2027-02-05", eur_to_cny_rate=7.8)
    assert nw_later["mortgage_balance_eur"] < 200000.0
    assert nw_later["home_equity_eur"] > 100000.0


def test_ing_csv_import_dedup_user_notes_and_ai_recategorize(db: Database) -> None:
    net_worth.upsert_account(
        db,
        account_id="ing_checking",
        name="ING Main",
        side="asset",
        category="cash",
        source="bank_csv",
        current_balance=10000.0,
    )
    transactions.upsert_category_rule(
        db,
        rule_id="r_ah",
        match_pattern="Albert Heijn",
        category="groceries",
        subcategory="supermarket",
    )
    transactions.upsert_category_rule(
        db,
        rule_id="r_futu",
        match_pattern="Futu",
        category="internal_transfer",
        is_internal_transfer=True,
        priority=10,
    )

    ing_csv = (
        "Datum;Naam / Omschrijving;Rekening;Tegenrekening;Code;Af Bij;Bedrag (EUR);Mutatiesoort;Mededelingen\n"
        "20261205;Albert Heijn 1234;NL01INGB0001;;BA;Af;45,80;Betaalautomaat;Groceries\n"
        "20261206;Corner Cafe;NL01INGB0001;;BA;Af;4,50;Betaalautomaat;Cappuccino\n"
        "20261206;Corner Cafe;NL01INGB0001;;BA;Af;4,50;Betaalautomaat;Cappuccino\n"
        "20261207;Futu Securities;NL01INGB0001;;OV;Af;2000,00;Overschrijving;Broker funding\n"
        "20261210;City Notary;NL01INGB0001;;OV;Af;1500,00;Overschrijving;Closing fee\n"
        "20261224;Acme Corp;NL01INGB0001;;OV;Bij;3500,00;Salaris;December salary\n"
    )

    res1 = transactions.import_bank_csv_text(db, account_id="ing_checking", csv_text=ing_csv)
    assert res1["inserted"] == 6  # keeps both same-day €4.50 coffees!
    assert res1["skipped_duplicates"] == 0
    assert res1["auto_categorized"] == 3  # AH + Futu + salary inflow
    assert res1["uncategorized"] == 3  # 2 coffees + notary

    txs = transactions.list_transactions(db, month="2026-12")
    notary = next(t for t in txs if "Notary" in t["counterparty"])
    coffees = [t for t in txs if "Corner Cafe" in t["counterparty"]]
    assert len(coffees) == 2

    # User manually categorizes notary + adds personal note
    updated_notary = transactions.update_transaction(
        db,
        tx_id=notary["tx_id"],
        category="housing",
        subcategory="notary",
        user_note="Property closing notary fee",
        is_one_off=True,
    )
    assert updated_notary["category_source"] == "user"
    assert updated_notary["user_note"] == "Property closing notary fee"

    # Re-importing the exact same CSV must NOT duplicate or overwrite user_note / category
    res2 = transactions.import_bank_csv_text(db, account_id="ing_checking", csv_text=ing_csv)
    assert res2["inserted"] == 0
    assert res2["skipped_duplicates"] == 6

    # AI batch recategorization updates coffees using custom category 'bubble_tea' / 'coffee' and skips user-locked notary
    batch_res = transactions.batch_recategorize_transactions(
        db,
        updates=[
            {
                "tx_id": coffees[0]["tx_id"],
                "category": "coffee",
                "subcategory": "cappuccino",
                "category_reason": "Corner Cafe cappuccino",
            },
            {
                "tx_id": coffees[1]["tx_id"],
                "category": "bubble_tea",
                "subcategory": "milk_tea",
                "category_reason": "Custom category test",
            },
            {
                "tx_id": notary["tx_id"],
                "category": "other",
                "category_reason": "Should be skipped because user-locked",
            },
        ],
    )
    assert batch_res["updated_count"] == 2
    assert batch_res["skipped_user_locked"] == [notary["tx_id"]]

    # Custom categories are auto-registered and visible via list_categories
    transactions.upsert_category(db, category_id="hobbies", label="Hobbies & Crafts")
    cat_ids = {c["category_id"] for c in transactions.list_categories(db)}
    assert {"coffee", "bubble_tea", "hobbies", "groceries"}.issubset(cat_ids)

    # Monthly spending excludes Futu internal transfer and separates one-off notary from recurring
    summary = transactions.get_monthly_spending(db, month="2026-12")
    assert summary["total_income_eur"] == 3500.0
    assert summary["excluded_internal_transfers_out_eur"] == 2000.0
    assert summary["total_spending_eur"] == 1554.80
    assert summary["one_off_spending_eur"] == 1500.0
    assert summary["recurring_spending_eur"] == 54.80
    assert summary["uncategorized_expense_count"] == 0
    assert summary["by_category_eur"]["coffee"] == 4.5
    assert summary["by_category_eur"]["bubble_tea"] == 4.5
    assert summary["by_category_eur"]["housing"] == 1500.0
    assert summary["by_category_count"]["housing"] == 1
    assert summary["by_category_one_off_eur"]["housing"] == 1500.0
    assert summary["by_subcategory_one_off_eur"]["housing/notary"] == 1500.0

    # Excluding one-off removes the €1,500 notary from category breakdown & detail list
    summary_no_oneoff = transactions.get_monthly_spending(db, month="2026-12", include_one_off=False)
    assert summary_no_oneoff["include_one_off"] is False
    assert "housing" not in summary_no_oneoff["by_category_eur"]
    assert round(sum(summary_no_oneoff["by_category_eur"].values()), 2) == 54.80
    no_oneoff_txs = transactions.list_transactions(db, month="2026-12", include_one_off=False)
    assert all(not t["is_one_off"] for t in no_oneoff_txs)

    spend_trend = transactions.get_monthly_spending_trend(db, months=12, eur_to_cny_rate=7.8)
    assert len(spend_trend) == 1
    assert spend_trend[0]["month"] == "2026-12"
    assert spend_trend[0]["recurring_spending_eur"] == 54.80
    assert spend_trend[0]["one_off_spending_eur"] == 1500.0
    assert spend_trend[0]["total_spending_cny"] == round(1554.80 * 7.8, 2)


def test_investment_discipline_rules(db: Database) -> None:
    net_worth.upsert_account(
        db,
        account_id="ing_checking",
        name="ING Main",
        side="asset",
        category="cash",
        source="bank_csv",
        current_balance=12000.0,
    )
    net_worth.upsert_account(
        db,
        account_id="futu_main",
        name="Futu",
        side="asset",
        category="investment",
        source="futu_mcp",
        current_balance=40000.0,
    )
    discipline.upsert_investment_rule(
        db,
        rule_id="min_cash",
        name="Keep €10k emergency fund",
        rule_type="min_cash_reserve_eur",
        threshold_value=10000.0,
    )
    discipline.upsert_investment_rule(
        db,
        rule_id="max_single",
        name="Max 15% per single stock",
        rule_type="max_single_position_pct",
        threshold_value=15.0,
    )

    # Violates both rules: €3k buy drops cash to €9k AND pushes NVDA to €9k/€43k = 20.9%
    check = discipline.check_investment_discipline(
        db,
        ticker="US.NVDA",
        action="buy",
        amount_eur=3000.0,
        current_position_eur=6000.0,
        rationale="AI chip demand",
        account_id="futu_main",
        save_pre_check=True,
    )
    assert check["overall_status"] == "violation"
    assert set(check["violated_rule_ids"]) == {"min_cash", "max_single"}
    assert check["journal_entry"]["action"] == "pre_check"

    # Passing trade: €1k buy keeps €11k cash and 12.2% position
    ok_check = discipline.check_investment_discipline(
        db,
        ticker="US.MSFT",
        action="buy",
        amount_eur=1000.0,
        current_position_eur=4000.0,
        rationale="Scheduled monthly DCA",
    )
    assert ok_check["overall_status"] == "pass"
    assert ok_check["violated_rule_ids"] == []


def test_dca_plan_checkin_and_projection(db: Database) -> None:
    net_worth.upsert_account(
        db,
        account_id="futu_main",
        name="Broker",
        side="asset",
        category="investment",
        source="futu_mcp",
        current_balance=10000.0,
    )
    net_worth.upsert_account(
        db,
        account_id="home_primary",
        name="Primary Residence",
        side="asset",
        category="property",
        source="manual",
        current_balance=300000.0,
        is_liquid=False,
    )
    net_worth.upsert_account(
        db,
        account_id="ing_mortgage",
        name="Home Mortgage",
        side="liability",
        category="mortgage",
        source="mortgage_calc",
        current_balance=200000.0,
        is_liquid=False,
    )
    net_worth.upsert_mortgage(
        db,
        mortgage_id="mortgage_primary",
        account_id="ing_mortgage",
        original_principal_eur=200000.0,
        annual_interest_rate=0.04,
        term_months=360,
        start_date="2027-01-04",
        monthly_payment_eur=954.83,
        repayment_type="annuity",
    )
    plan = dca.upsert_dca_plan(
        db,
        plan_id="main_dca_2027",
        name="Monthly €1,000 DCA (8% p.a.)",
        monthly_target_eur=1000.0,
        annual_return_rate=0.08,
        start_month="2027-01",
        horizon_months=12,
        account_id="futu_main",
    )
    assert plan["starting_balance_eur"] == 10000.0

    # Check in month 1 (done) and month 2 (partial)
    ci1 = dca.checkin_dca_month(
        db,
        plan_id="main_dca_2027",
        month="2027-01",
        actual_amount_eur=1000.0,
        actual_month_end_balance_eur=11200.0,
        note="Bought global index ETF",
    )
    assert ci1["status"] == "done"

    ci2 = dca.checkin_dca_month(
        db,
        plan_id="main_dca_2027",
        month="2027-02",
        actual_amount_eur=600.0,
        note="Held back €400 for one-off expenses",
    )
    assert ci2["status"] == "partial"

    sched = dca.get_dca_schedule(db, plan_id="main_dca_2027", months_to_show=12, eur_to_cny_rate=7.5)
    assert len(sched["schedule"]) == 12
    m1 = sched["schedule"][0]
    m12 = sched["schedule"][-1]
    assert m1["month"] == "2027-01"
    assert m1["status"] == "done"
    # Month 1 mortgage principal paid is €288.16 -> Home equity = 300000 - (200000 - 288.16) = 100288.16
    assert m1["projected_home_equity_eur"] == 100288.16
    assert m1["projected_total_net_worth_eur"] == round(m1["projected_month_end_eur"] + m1["projected_home_equity_eur"], 2)
    assert m1["variance_vs_projected_eur"] == round(11200.0 - m1["projected_month_end_eur"], 2)
    assert m12["month"] == "2027-12"
    # Recorded actuals drive projection: month 2 was €600 instead of €1,000
    assert m12["cumulative_principal_eur"] == round(10000.0 + 11 * 1000.0 + 600.0, 2)
    assert m12["projected_home_equity_eur"] > m1["projected_home_equity_eur"]
    assert m12["projected_total_net_worth_cny"] == round(m12["projected_total_net_worth_eur"] * 7.5, 2)
    assert sched["summary"]["done_months"] == 1
    assert sched["summary"]["partial_months"] == 1
    assert sched["summary"]["adherence_pct"] == round((1600.0 / 2000.0) * 100.0, 2)

    # Concrete amount updates via update_dca_month (including explicit €0 for no DCA)
    u1 = dca.update_dca_month(db, plan_id="main_dca_2027", month="2027-03", actual_amount_eur=0.0)
    assert u1["actual_amount_eur"] == 0.0
    assert u1["status"] == "missed"
    sched_after = dca.get_dca_schedule(db, plan_id="main_dca_2027", months_to_show=12, eur_to_cny_rate=7.5)
    m3 = sched_after["schedule"][2]
    assert m3["display_dca_eur"] == 0.0
    # Unrecorded future month displays €0
    assert sched_after["schedule"][3]["actual_amount_eur"] is None
    assert sched_after["schedule"][3]["display_dca_eur"] == 0.0


def test_enable_banking_jwt_auth_and_paginated_sync(db: Database) -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem_str = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_key = private_key.public_key()

    transactions.upsert_category_rule(
        db,
        rule_id="r_ah_eb",
        match_pattern="Albert Heijn",
        category="groceries",
        subcategory="supermarket",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        # Verify RS256 JWT on every Enable Banking API call
        auth_hdr = request.headers["Authorization"]
        assert auth_hdr.startswith("Bearer ")
        token = auth_hdr.split(" ", 1)[1]
        unverified_hdr = jwt.get_unverified_header(token)
        assert unverified_hdr["kid"] == "app-uuid-123"
        decoded = jwt.decode(token, pub_key, algorithms=["RS256"], audience="api.enablebanking.com")
        assert decoded["iss"] == "enablebanking.com"

        if request.method == "POST" and request.url.path == "/auth":
            return httpx.Response(200, json={"url": "https://tilisy.enablebanking.com/bank-login"})
        if request.method == "POST" and request.url.path == "/sessions":
            return httpx.Response(
                200,
                json={
                    "session_id": "sess-001",
                    "access": {"valid_until": "2027-03-27T12:00:00Z"},
                    "accounts": [
                        {
                            "uid": "uid-ing-1",
                            "account_id": {"iban": "NL91INGB0001234567"},
                            "currency": "EUR",
                            "name": "ING OranjePakket",
                        }
                    ],
                },
            )
        if request.method == "GET" and request.url.path == "/accounts/uid-ing-1/balances":
            return httpx.Response(
                200,
                json={
                    "balances": [
                        {"balance_type": "CLBD", "balance_amount": {"amount": "8450.25", "currency": "EUR"}}
                    ]
                },
            )
        if request.method == "GET" and request.url.path == "/accounts/uid-ing-1/transactions":
            if request.url.params.get("continuation_key") == "page2":
                return httpx.Response(
                    200,
                    json={
                        "transactions": [
                            {
                                "status": "BOOK",
                                "booking_date": "2026-12-20",
                                "transaction_amount": {"amount": "3500.00", "currency": "EUR"},
                                "credit_debit_indicator": "CRDT",
                                "debtor": {"name": "Acme Corp"},
                                "remittance_information": ["Monthly Salary"],
                            }
                        ],
                        "continuation_key": None,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "transactions": [
                        {
                            "status": "BOOK",
                            "booking_date": "2026-12-21",
                            "transaction_amount": {"amount": "-32.40", "currency": "EUR"},
                            "credit_debit_indicator": "DBIT",
                            "creditor": {"name": "Albert Heijn Central"},
                            "remittance_information": ["POS purchase"],
                        }
                    ],
                    "continuation_key": "page2",
                },
            )
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    eb_client = enable_banking.EnableBankingClient(
        app_id="app-uuid-123",
        private_key_pem=pem_str,
        http_client=mock_http,
    )

    auth = enable_banking.start_bank_connection(
        db,
        eb_client,
        aspsp_name="ING",
        aspsp_country="NL",
        redirect_url="https://finance.example.com/web/bank/callback",
    )
    assert auth["url"] == "https://tilisy.enablebanking.com/bank-login"

    linked = enable_banking.complete_bank_connection(db, eb_client, code="auth-code-xyz", state=auth["state"])
    assert len(linked["linked_accounts"]) == 1
    local_acct_id = linked["linked_accounts"][0]["account_id"]
    assert local_acct_id == "eb_ing_nl_4567"

    sync1 = enable_banking.sync_bank_accounts(db, eb_client)
    assert sync1["synced_connections"] == 1
    assert sync1["results"][0]["balance_eur"] == 8450.25
    assert sync1["results"][0]["inserted"] == 2
    assert sync1["results"][0]["auto_categorized"] == 2

    # User adds a personal note -> re-syncing must NOT duplicate or overwrite user_note
    ah_tx = next(t for t in transactions.list_transactions(db) if "Albert Heijn" in t["counterparty"])
    transactions.update_transaction(db, tx_id=ah_tx["tx_id"], user_note="Weekly groceries")

    sync2 = enable_banking.sync_bank_accounts(db, eb_client)
    assert sync2["results"][0]["inserted"] == 0
    assert sync2["results"][0]["skipped_duplicates"] == 2
    ah_tx_after = next(t for t in transactions.list_transactions(db) if t["tx_id"] == ah_tx["tx_id"])
    assert ah_tx_after["user_note"] == "Weekly groceries"

    # Also verify Revolut CSV import works cleanly
    revolut_csv = (
        "Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance\n"
        "CARD_PAYMENT,Current,2026-12-26 14:00:00,2026-12-26 14:05:00,City Coffee,-4.80,0.00,EUR,COMPLETED,495.20\n"
        "CARD_PAYMENT,Current,2026-12-26 15:00:00,,Declined Shop,-10.00,0.00,EUR,REVERTED,495.20\n"
    )
    rev_res = transactions.import_bank_csv_text(db, account_id=local_acct_id, csv_text=revolut_csv)
    assert rev_res["inserted"] == 1


def test_http_app_auth_web_and_mcp_streamable_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EUR_TO_CNY_RATE", "7.80")
    cfg = Settings(
        db_path=tmp_path / "http.db",
        domain="finance.example.com",
        mcp_bearer_token="secret-token-123",
        web_basic_user="demo",
        web_basic_pass="pass-123",
        allow_insecure_local_dev=False,
        host="0.0.0.0",
        port=8000,
    )
    app = create_app(cfg)

    with TestClient(app, base_url="https://finance.example.com") as client:
        # Health is open
        assert client.get("/health").json() == {"status": "ok"}

        # /web requires Basic auth
        assert client.get("/web").status_code == 401
        web_ok = client.get("/web", auth=("demo", "pass-123"))
        assert web_ok.status_code == 200
        assert "Personal Finance MCP" in web_ok.text
        assert "CNY" in web_ok.text
        assert "Monthly Net Worth Trend" in web_ok.text
        assert "Monthly Spending Trend" in web_ok.text
        assert "apple-mobile-web-app-capable" in web_ok.text
        assert "tab-bar" in web_ok.text
        assert "<svg" in web_ok.text
        assert client.get("/web/manifest.webmanifest").status_code == 200
        assert client.get("/web/icon.svg").status_code == 200

        # /mcp requires Bearer token
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        }
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        assert client.post("/mcp", json=init_payload, headers=headers).status_code == 401

        auth_headers = {**headers, "Authorization": "Bearer secret-token-123"}
        init_resp = client.post("/mcp", json=init_payload, headers=auth_headers)
        assert init_resp.status_code == 200
        body = init_resp.json()
        assert body["result"]["serverInfo"]["name"] == "personal-finance-mcp"

        # List tools over live Streamable HTTP /mcp
        list_resp = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=auth_headers,
        )
        assert list_resp.status_code == 200
        tool_names = {t["name"] for t in list_resp.json()["result"]["tools"]}
        assert {
            "get_net_worth",
            "save_net_worth_snapshot",
            "import_bank_csv_text",
            "update_transaction",
            "batch_recategorize_transactions",
            "check_investment_discipline",
        }.issubset(tool_names)

        # ---- OAuth 2.1 + PKCE + Dynamic Client Registration flow ----
        prm = client.get("/.well-known/oauth-protected-resource")
        assert prm.status_code == 200
        assert prm.json()["resource"] == "https://finance.example.com/mcp"

        asm = client.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        assert asm.json()["registration_endpoint"] == "https://finance.example.com/oauth/register"

        reg = client.post(
            "/oauth/register",
            json={
                "client_name": "ChatGPT Connector",
                "redirect_uris": ["https://chatgpt.com/connector/oauth/testcb"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert reg.status_code == 201
        cid = reg.json()["client_id"]

        verifier = "test-pkce-verifier-string-1234567890-abcdef"
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )

        auth_page = client.get(
            "/oauth/authorize",
            params={
                "client_id": cid,
                "redirect_uri": "https://chatgpt.com/connector/oauth/testcb",
                "response_type": "code",
                "scope": "finance:read finance:write",
                "state": "st-99",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert auth_page.status_code == 200
        assert "ChatGPT Connector" in auth_page.text

        # Wrong password rejected
        bad_post = client.post(
            "/oauth/authorize",
            data={
                "client_id": cid,
                "redirect_uri": "https://chatgpt.com/connector/oauth/testcb",
                "response_type": "code",
                "scope": "finance:read finance:write",
                "state": "st-99",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "decision": "approve",
                "username": "demo",
                "password": "wrong",
            },
            follow_redirects=False,
        )
        assert bad_post.status_code == 401

        # Correct password issues authorization code redirect
        ok_post = client.post(
            "/oauth/authorize",
            data={
                "client_id": cid,
                "redirect_uri": "https://chatgpt.com/connector/oauth/testcb",
                "response_type": "code",
                "scope": "finance:read finance:write",
                "state": "st-99",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "decision": "approve",
                "username": "demo",
                "password": "pass-123",
            },
            follow_redirects=False,
        )
        assert ok_post.status_code == 302
        qs = parse_qs(urlparse(ok_post.headers["location"]).query)
        assert qs["state"] == ["st-99"]
        auth_code = qs["code"][0]

        # Exchange code + PKCE verifier for OAuth access_token & refresh_token
        tok = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": auth_code,
                "client_id": cid,
                "redirect_uri": "https://chatgpt.com/connector/oauth/testcb",
                "code_verifier": verifier,
            },
        )
        assert tok.status_code == 200
        oauth_access = tok.json()["access_token"]
        oauth_refresh = tok.json()["refresh_token"]

        # Call /mcp with the OAuth access_token
        oauth_mcp = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
            headers={**headers, "Authorization": f"Bearer {oauth_access}"},
        )
        assert oauth_mcp.status_code == 200
        assert len(oauth_mcp.json()["result"]["tools"]) >= 25

        # Refresh token rotates cleanly
        refreshed = client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": oauth_refresh, "client_id": cid},
        )
        assert refreshed.status_code == 200
        assert refreshed.json()["access_token"] != oauth_access


def test_auto_sync_schedule_times() -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Europe/Amsterdam")
    times = ("03:00", "12:40", "20:00")  # 03:00 must be skipped (quiet hours 00:00-07:00)

    # Morning -> picks 12:40 same day
    n1 = enable_banking.next_scheduled_sync_dt(datetime(2026, 12, 27, 9, 15, tzinfo=tz), times)
    assert n1 == datetime(2026, 12, 27, 12, 40, tzinfo=tz)

    # Afternoon -> picks 20:00 same day
    n2 = enable_banking.next_scheduled_sync_dt(datetime(2026, 12, 27, 19, 30, tzinfo=tz), times)
    assert n2 == datetime(2026, 12, 27, 20, 0, tzinfo=tz)

    # Late night -> skips quiet hours 03:00, picks next day 12:40
    n3 = enable_banking.next_scheduled_sync_dt(datetime(2026, 12, 27, 22, 0, tzinfo=tz), times)
    assert n3 == datetime(2026, 12, 28, 12, 40, tzinfo=tz)

    # Month-end snapshot schedule: Dec 27 -> Dec 31 23:50; Dec 31 23:55 -> Jan 31 23:50; Feb 28 2027
    me1 = dca.next_month_end_snapshot_dt(datetime(2026, 12, 27, 19, 30, tzinfo=tz))
    assert me1 == datetime(2026, 12, 31, 23, 50, tzinfo=tz)
    me2 = dca.next_month_end_snapshot_dt(datetime(2026, 12, 31, 23, 55, tzinfo=tz))
    assert me2 == datetime(2027, 1, 31, 23, 50, tzinfo=tz)
    me3 = dca.next_month_end_snapshot_dt(datetime(2027, 2, 10, 10, 0, tzinfo=tz))
    assert me3 == datetime(2027, 2, 28, 23, 50, tzinfo=tz)


def test_month_end_snapshot_and_variance(db: Database) -> None:
    net_worth.upsert_account(
        db,
        account_id="futu_main",
        name="Futu",
        side="asset",
        category="investment",
        source="futu_mcp",
        current_balance=12000.0,
    )
    net_worth.upsert_account(
        db,
        account_id="ing_main",
        name="ING",
        side="asset",
        category="cash",
        source="enable_banking",
        current_balance=5000.0,
    )
    dca.upsert_dca_plan(
        db,
        plan_id="p_snap",
        name="Plan",
        monthly_target_eur=1000.0,
        annual_return_rate=0.08,
        start_month="2027-01",
        horizon_months=12,
        starting_balance_eur=10000.0,
    )
    snap = dca.snapshot_month_end_net_worth(
        db,
        plan_id="p_snap",
        month="2027-01",
        snapshot_date="2027-01-31",
        eur_to_cny_rate=7.15,
    )
    assert snap["net_worth_eur"] == 17000.0
    sched = dca.get_dca_schedule(db, plan_id="p_snap", months_to_show=12, eur_to_cny_rate=7.15)
    m1 = sched["schedule"][0]
    assert m1["actual_net_worth_eur"] == 17000.0
    assert m1["variance_nw_eur"] == round(17000.0 - m1["projected_total_net_worth_eur"], 2)
