"""Accounting-period overrides must not change actual bank records."""
from pathlib import Path

import pytest

from personal_finance_mcp.db import Database
from personal_finance_mcp.services import net_worth, transactions


def test_expense_month_allocation(tmp_path: Path) -> None:
    db = Database(tmp_path / "finance.db")
    db.init()
    net_worth.upsert_account(
        db, account_id="test", name="Test cash", side="asset", category="cash",
        current_balance=1000, source="bank_csv",
    )
    csv = (
        "tx_date,amount_eur,direction,counterparty,bank_description\n"
        "2026-01-31,100,out,Rent,Cash rent part 1\n"
        "2026-01-31,500,out,Rent,Cash rent part 2\n"
        "2026-01-15,2000,in,Employer,Salary\n"
        "2026-01-20,20,out,Grocer,Food\n"
        "2026-01-21,100,out,Own account,Transfer\n"
    )
    transactions.import_bank_csv_text(db, account_id="test", csv_text=csv)
    original = transactions.list_transactions(db, month="2026-01")
    rent = [t for t in original if t["counterparty"] == "Rent"]
    income = next(t for t in original if t["direction"] == "in")
    transfer = next(t for t in original if t["counterparty"] == "Own account")
    transactions.update_transaction(db, tx_id=transfer["tx_id"], category="internal_transfer")
    result = transactions.batch_recategorize_transactions(
        db, category_source="user",
        updates=[
            {"tx_id": t["tx_id"], "category": "housing", "subcategory": "rent",
             "is_fixed": True, "expense_month": "2026-02"}
            for t in rent
        ],
    )
    assert result["updated_count"] == 2

    jan = transactions.get_monthly_spending(db, month="2026-01")
    feb = transactions.get_monthly_spending(db, month="2026-02")
    assert jan["total_spending_eur"] == 20
    assert jan["cash_spending_eur"] == 620
    assert jan["net_cashflow_eur"] == 1380
    assert jan["excluded_internal_transfers_out_eur"] == 100
    assert feb["total_spending_eur"] == 600
    assert feb["by_subcategory_eur"]["housing/rent"] == 600
    assert feb["fixed_spending_eur"] == 600
    assert feb["cash_spending_eur"] == 0
    assert feb["net_cashflow_eur"] == 0
    assert feb["net_after_reported_spending_eur"] == -600
    assert transactions.get_monthly_spending(db, month="2026-01", month_basis="cash")["total_spending_eur"] == 620
    assert transactions.list_transaction_months(db) == ["2026-02", "2026-01"]
    assert len(transactions.list_transactions(db, month="2026-02")) == 0
    assert len(transactions.list_transactions(db, month="2026-02", month_basis="expense")) == 2
    trend = transactions.get_monthly_spending_trend(db, eur_to_cny_rate=7.8)
    assert [r["total_spending_eur"] for r in trend] == [20, 600]
    assert [r["cash_spending_eur"] for r in trend] == [620, 0]
    assert [r["net_cashflow_eur"] for r in trend] == [1380, 0]
    assert transactions.get_category_spending_trend(db, categories=("housing",)) == [
        {"month": "2026-01", "housing": 0.0}, {"month": "2026-02", "housing": 600.0}
    ]
    assert transactions.import_bank_csv_text(db, account_id="test", csv_text=csv)["skipped_duplicates"] == 5
    db.init()  # Migration is idempotent.
    current = transactions.list_transactions(db, month="2026-01")
    for previous in rent:
        updated = next(t for t in current if t["tx_id"] == previous["tx_id"])
        assert updated["expense_month"] == "2026-02"
        for field in ("tx_date", "dedup_hash", "amount_eur", "bank_description"):
            assert updated[field] == previous[field]
    assert transactions.batch_recategorize_transactions(
        db, updates=[{"tx_id": rent[0]["tx_id"], "expense_month": "2026-03"}],
    )["skipped_user_locked"] == [rent[0]["tx_id"]]
    for tx, month in [(rent[0], "2026-13"), (income, "2026-02"), (transfer, "2026-02")]:
        with pytest.raises(ValueError):
            transactions.update_transaction(db, tx_id=tx["tx_id"], expense_month=month)
    restored = transactions.update_transaction(db, tx_id=rent[0]["tx_id"], clear_expense_month=True)
    assert restored["expense_month"] is None
    assert restored["effective_expense_month"] == "2026-01"


def test_existing_database_migration(tmp_path: Path) -> None:
    db = Database(tmp_path / "old.db")
    db.init()
    net_worth.upsert_account(
        db, account_id="test", name="Test cash", side="asset", category="cash",
        current_balance=1000, source="bank_csv",
    )
    transactions.import_bank_csv_text(
        db, account_id="test",
        csv_text="tx_date,amount_eur,direction,counterparty,bank_description\n2026-03-01,10,out,Shop,Food\n",
    )
    before = transactions.list_transactions(db)[0]
    with db.connect() as conn:
        conn.execute("DROP INDEX idx_transactions_expense_month")
        conn.execute("ALTER TABLE transactions DROP COLUMN expense_month")
    db.init()
    db.init()
    after = transactions.list_transactions(db)[0]
    assert after == before


def test_expense_month_mcp_and_dashboard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient
    from personal_finance_mcp.app import create_app
    from personal_finance_mcp.config import Settings

    monkeypatch.setenv("EUR_TO_CNY_RATE", "7.8")
    cfg = Settings(
        db_path=tmp_path / "mcp.db", domain="finance.example.com",
        mcp_bearer_token="test-token", web_basic_user="test", web_basic_pass="test-password",
        allow_insecure_local_dev=False, host="127.0.0.1", port=8000, bank_auto_sync_times=(),
    )
    db = Database(cfg.db_path)
    db.init()
    net_worth.upsert_account(db, account_id="test", name="Test", side="asset", category="cash",
                             source="bank_csv", current_balance=1000)
    transactions.import_bank_csv_text(
        db, account_id="test",
        csv_text="tx_date,amount_eur,direction,counterparty,bank_description\n2026-01-31,600,out,Rent,February rent\n",
    )
    tx = transactions.list_transactions(db)[0]
    with TestClient(create_app(cfg), base_url="https://finance.example.com") as client:
        headers = {"Accept": "application/json, text/event-stream",
                   "Content-Type": "application/json", "Authorization": "Bearer test-token"}

        def rpc(method: str, params: dict) -> dict:
            response = client.post("/mcp", headers=headers, json={
                "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
            })
            assert response.status_code == 200
            body = response.json()
            assert "error" not in body, body
            assert not body["result"].get("isError"), body
            return body["result"]

        rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "pytest", "version": "1.0"}})
        schema = next(t for t in rpc("tools/list", {})["tools"] if t["name"] == "update_transaction")
        assert "expense_month" in schema["inputSchema"]["properties"]
        rpc("tools/call", {"name": "update_transaction", "arguments": {
            "tx_id": tx["tx_id"], "expense_month": "2026-02", "category": "housing",
            "subcategory": "rent",
        }})
        response = rpc("tools/call", {"name": "get_monthly_spending", "arguments": {"month": "2026-02"}})
        assert response["structuredContent"]["total_spending_eur"] == 600
        assert response["structuredContent"]["cash_spending_eur"] == 0
        dashboard = client.get("/web?month=2026-02&category=housing", auth=("test", "test-password"))
        assert dashboard.status_code == 200
        assert "Expense month: 2026-02" in dashboard.text
        assert "2026-01-31" in dashboard.text
