from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from personal_finance_mcp.config import Settings
from personal_finance_mcp.db import Database
from personal_finance_mcp.services import dca, discipline, enable_banking, net_worth, transactions


def create_mcp_server(db: Database, settings: Settings | None = None) -> MCPServer:
    cfg = settings or Settings.from_env()
    mcp = MCPServer(
        name="personal-finance-mcp",
        version="0.1.0",
    )

    # ---- Accounts, Mortgages & Net Worth ----

    @mcp.tool()
    def list_accounts(side: str | None = None, category: str | None = None) -> list[dict[str, Any]]:
        """List all asset and liability accounts. Optional filters: side ('asset'|'liability'), category."""
        return net_worth.list_accounts(db, side=side, category=category)

    @mcp.tool()
    def upsert_account(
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
        """Create or update an asset/liability account. current_balance is always >= 0; side determines +/-."""
        return net_worth.upsert_account(
            db,
            account_id=account_id,
            name=name,
            side=side,
            category=category,
            source=source,
            currency=currency,
            current_balance=current_balance,
            fx_rate_to_eur=fx_rate_to_eur,
            is_liquid=is_liquid,
            notes=notes,
        )

    @mcp.tool()
    def update_account_balance(
        account_id: str,
        current_balance: float,
        fx_rate_to_eur: float | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Update an existing account's balance (e.g. syncing live Futu portfolio value or bank cash)."""
        return net_worth.update_account_balance(
            db,
            account_id=account_id,
            current_balance=current_balance,
            fx_rate_to_eur=fx_rate_to_eur,
            notes=notes,
        )

    @mcp.tool()
    def upsert_mortgage(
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
        """Register or update mortgage amortization parameters linked to a mortgage liability account."""
        return net_worth.upsert_mortgage(
            db,
            mortgage_id=mortgage_id,
            account_id=account_id,
            original_principal_eur=original_principal_eur,
            annual_interest_rate=annual_interest_rate,
            term_months=term_months,
            start_date=start_date,
            monthly_payment_eur=monthly_payment_eur,
            repayment_type=repayment_type,
            extra_repaid_eur=extra_repaid_eur,
        )

    @mcp.tool()
    def get_net_worth(
        as_of_date: str | None = None,
        sync_mortgages: bool = True,
        live_overrides_eur: dict[str, float] | None = None,
        eur_to_cny_rate: float | None = None,
    ) -> dict[str, Any]:
        """Compute real-time total net worth, liquid net worth, and home equity in EUR and CNY.
        Pass live_overrides_eur (e.g. {'futu_main': 45200.50}) to combine live Futu MCP data on the fly."""
        return net_worth.get_net_worth(
            db,
            as_of_date=as_of_date,
            sync_mortgages=sync_mortgages,
            live_overrides_eur=live_overrides_eur,
            eur_to_cny_rate=eur_to_cny_rate,
        )

    @mcp.tool()
    def save_net_worth_snapshot(
        snapshot_date: str | None = None,
        sync_mortgages: bool = True,
        eur_to_cny_rate: float | None = None,
    ) -> dict[str, Any]:
        """Persist today's (or snapshot_date's) net worth summary (EUR & CNY) and per-account lines into history tables."""
        return net_worth.save_net_worth_snapshot(
            db,
            snapshot_date=snapshot_date,
            sync_mortgages=sync_mortgages,
            eur_to_cny_rate=eur_to_cny_rate,
        )

    @mcp.tool()
    def get_net_worth_history(
        start_date: str | None = None,
        end_date: str | None = None,
        include_lines: bool = False,
    ) -> list[dict[str, Any]]:
        """Query historical net worth snapshots between start_date and end_date (YYYY-MM-DD)."""
        return net_worth.get_net_worth_history(
            db,
            start_date=start_date,
            end_date=end_date,
            include_lines=include_lines,
        )

    @mcp.tool()
    def get_monthly_net_worth_trend(
        months: int = 12,
        eur_to_cny_rate: float | None = None,
    ) -> list[dict[str, Any]]:
        """Get monthly net worth trend (latest snapshot per YYYY-MM) in EUR and CNY."""
        return net_worth.get_monthly_net_worth_trend(
            db,
            months=months,
            eur_to_cny_rate=eur_to_cny_rate,
        )

    # ---- Bank CSV Transactions & Monthly Spending ----

    @mcp.tool()
    def import_bank_csv_text(account_id: str, csv_text: str) -> dict[str, Any]:
        """Import ING NL (Dutch/English) or generic bank CSV text with deduplication and auto-categorization."""
        return transactions.import_bank_csv_text(db, account_id=account_id, csv_text=csv_text)

    @mcp.tool()
    def list_transactions(
        month: str | None = None,
        account_id: str | None = None,
        category: str | None = None,
        direction: str | None = None,
        include_internal_transfers: bool = True,
        only_uncategorized: bool = False,
        limit: int = 200,
        month_basis: str = "cash",
    ) -> list[dict[str, Any]]:
        """List bank transactions. month_basis='cash' filters posting dates (default); 'expense' filters accounting months."""
        return transactions.list_transactions(
            db,
            month=month,
            account_id=account_id,
            category=category,
            direction=direction,
            include_internal_transfers=include_internal_transfers,
            only_uncategorized=only_uncategorized,
            limit=limit,
            month_basis=month_basis,
        )

    @mcp.tool()
    def get_monthly_spending(month: str, include_one_off: bool = True, month_basis: str = "expense") -> dict[str, Any]:
        """Get monthly spending breakdown (EUR), excluding internal transfers.
        Expense basis follows expense_month overrides; cash basis follows bank dates.
        cash_spending_eur and net_cashflow_eur always reflect actual posting dates.
        Set include_one_off=False for recurring-only category/subcategory totals and counts."""
        return transactions.get_monthly_spending(
            db, month=month, include_one_off=include_one_off, month_basis=month_basis
        )

    @mcp.tool()
    def get_monthly_spending_trend(
        months: int = 12,
        eur_to_cny_rate: float | None = None,
        month_basis: str = "expense",
    ) -> list[dict[str, Any]]:
        """Get monthly spending & income trend (EUR & CNY). Expense basis honors expense_month; cash basis uses posting dates."""
        return transactions.get_monthly_spending_trend(
            db,
            months=months,
            eur_to_cny_rate=eur_to_cny_rate,
            month_basis=month_basis,
        )

    @mcp.tool()
    def list_categories() -> list[dict[str, Any]]:
        """List all available spending/income categories (with tx_count). Custom categories can be added freely."""
        return transactions.list_categories(db)

    @mcp.tool()
    def upsert_category(
        category_id: str,
        label: str = "",
        description: str = "",
    ) -> dict[str, Any]:
        """Create or update a custom transaction category (e.g. 'bubble_tea', 'coffee', 'moving', 'clothing')."""
        return transactions.upsert_category(
            db,
            category_id=category_id,
            label=label,
            description=description,
        )

    @mcp.tool()
    def update_transaction(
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
        """Edit a transaction's category, subcategory, spending note (user_note), or flags.
        Any lowercase snake_case category is allowed (auto-registered in categories; call list_categories first to stay consistent).
        Set expense_month='YYYY-MM' to assign an outflow to an accounting month without changing its bank date or amount.
        Set clear_expense_month=True to restore the posting month.
        Protects user-locked categories and their expense month from AI overwrites unless force=True."""
        return transactions.update_transaction(
            db,
            tx_id=tx_id,
            category=category,
            subcategory=subcategory,
            user_note=user_note,
            category_source=category_source,
            category_reason=category_reason,
            is_fixed=is_fixed,
            is_one_off=is_one_off,
            is_internal_transfer=is_internal_transfer,
            force=force,
            expense_month=expense_month,
            clear_expense_month=clear_expense_month,
        )

    @mcp.tool()
    def batch_recategorize_transactions(
        updates: list[dict[str, Any]],
        category_source: str = "ai",
        force: bool = False,
    ) -> dict[str, Any]:
        """Batch-recategorize multiple transactions. Any lowercase snake_case category is accepted and auto-registered (call list_categories first to reuse existing names).
        Each item requires tx_id and optional category/subcategory/user_note/category_reason/is_fixed/is_one_off/is_internal_transfer/expense_month/clear_expense_month."""
        return transactions.batch_recategorize_transactions(
            db,
            updates=updates,
            category_source=category_source,
            force=force,
        )

    @mcp.tool()
    def upsert_category_rule(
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
        """Create or update a regex/keyword auto-categorization rule for future bank CSV imports."""
        return transactions.upsert_category_rule(
            db,
            rule_id=rule_id,
            match_pattern=match_pattern,
            category=category,
            match_field=match_field,
            subcategory=subcategory,
            is_fixed=is_fixed,
            is_internal_transfer=is_internal_transfer,
            priority=priority,
            active=active,
        )

    @mcp.tool()
    def list_category_rules(active_only: bool = True) -> list[dict[str, Any]]:
        """List auto-categorization rules ordered by priority."""
        return transactions.list_category_rules(db, active_only=active_only)

    # ---- Investment Discipline & Trade Journal ----

    @mcp.tool()
    def upsert_investment_rule(
        rule_id: str,
        name: str,
        rule_type: str,
        threshold_value: float,
        target_scope: str = "ALL",
        active: bool = True,
    ) -> dict[str, Any]:
        """Create or update an investment discipline rule (e.g. min_cash_reserve_eur, max_single_position_pct, cooling_off_hours)."""
        return discipline.upsert_investment_rule(
            db,
            rule_id=rule_id,
            name=name,
            rule_type=rule_type,
            threshold_value=threshold_value,
            target_scope=target_scope,
            active=active,
        )

    @mcp.tool()
    def list_investment_rules(active_only: bool = True) -> list[dict[str, Any]]:
        """List investment discipline guardrails."""
        return discipline.list_investment_rules(db, active_only=active_only)

    @mcp.tool()
    def check_investment_discipline(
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
        """Evaluate a planned buy/sell trade against all active investment rules before trading."""
        return discipline.check_investment_discipline(
            db,
            ticker=ticker,
            action=action,
            amount_eur=amount_eur,
            current_position_eur=current_position_eur,
            total_portfolio_eur=total_portfolio_eur,
            current_cash_eur=current_cash_eur,
            target_bucket=target_bucket,
            current_bucket_eur=current_bucket_eur,
            rationale=rationale,
            account_id=account_id,
            save_pre_check=save_pre_check,
        )

    @mcp.tool()
    def log_trade_journal(
        account_id: str,
        ticker: str,
        action: str,
        amount_eur: float,
        rationale: str = "",
        rule_check_status: str = "pass",
        violated_rule_ids: list[str] | None = None,
        executed: bool = True,
    ) -> dict[str, Any]:
        """Record an executed trade or pre-trade decision in trade_journal."""
        return discipline.log_trade_journal(
            db,
            account_id=account_id,
            ticker=ticker,
            action=action,
            amount_eur=amount_eur,
            rationale=rationale,
            rule_check_status=rule_check_status,
            violated_rule_ids=violated_rule_ids,
            executed=executed,
        )

    @mcp.tool()
    def list_trade_journal(ticker: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """List recent trade journal entries."""
        return discipline.list_trade_journal(db, ticker=ticker, limit=limit)

    # ---- Monthly DCA Plan & Check-In Projection ----

    @mcp.tool()
    def upsert_dca_plan(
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
        """Create or update a monthly DCA investment plan (e.g. €1,000/mo at 8% p.a.)."""
        return dca.upsert_dca_plan(
            db,
            plan_id=plan_id,
            name=name,
            monthly_target_eur=monthly_target_eur,
            annual_return_rate=annual_return_rate,
            start_month=start_month,
            horizon_months=horizon_months,
            starting_balance_eur=starting_balance_eur,
            account_id=account_id,
            active=active,
        )

    @mcp.tool()
    def list_dca_plans(active_only: bool = True) -> list[dict[str, Any]]:
        """List configured monthly DCA investment plans."""
        return dca.list_dca_plans(db, active_only=active_only)

    @mcp.tool()
    def update_dca_month(
        plan_id: str,
        month: str,
        actual_amount_eur: float | None = None,
        actual_month_end_balance_eur: float | None = None,
        actual_net_worth_eur: float | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Set concrete monthly DCA investment (EUR) and/or month-end actual Net Worth (EUR) for YYYY-MM.
        Pass 0 when no DCA was invested. Omitting any field keeps its existing value."""
        return dca.update_dca_month(
            db,
            plan_id=plan_id,
            month=month,
            actual_amount_eur=actual_amount_eur,
            actual_month_end_balance_eur=actual_month_end_balance_eur,
            actual_net_worth_eur=actual_net_worth_eur,
            note=note,
        )

    @mcp.tool()
    def snapshot_month_end_net_worth(
        plan_id: str | None = None,
        month: str | None = None,
        note: str = "Month-end net worth snapshot",
    ) -> dict[str, Any]:
        """Snapshot current total Net Worth (EUR & CNY) and store it into the DCA projection table for YYYY-MM (defaults to current month) to compare Actual NW vs Plan."""
        return dca.snapshot_month_end_net_worth(
            db,
            plan_id=plan_id,
            month=month,
            note=note,
        )

    @mcp.tool()
    def checkin_dca_month(
        plan_id: str,
        month: str,
        actual_amount_eur: float,
        actual_month_end_balance_eur: float | None = None,
        note: str = "",
        status: str | None = None,
        checkin_date: str | None = None,
    ) -> dict[str, Any]:
        """Record concrete monthly DCA investment amount (EUR) for YYYY-MM (pass 0 if none)."""
        return dca.checkin_dca_month(
            db,
            plan_id=plan_id,
            month=month,
            actual_amount_eur=actual_amount_eur,
            actual_month_end_balance_eur=actual_month_end_balance_eur,
            note=note,
            status=status,
            checkin_date=checkin_date,
        )

    @mcp.tool()
    def get_dca_schedule(
        plan_id: str,
        months_to_show: int | None = 12,
        eur_to_cny_rate: float | None = None,
    ) -> dict[str, Any]:
        """Get month-by-month compounded month-end asset projection (EUR & CNY) merged with actual check-ins."""
        return dca.get_dca_schedule(
            db,
            plan_id=plan_id,
            months_to_show=months_to_show,
            eur_to_cny_rate=eur_to_cny_rate,
        )

    # ---- Enable Banking (EU PSD2 Read-Only AIS: ING NL, Revolut, etc.) ----

    @mcp.tool()
    def list_supported_banks(country: str = "NL") -> list[dict[str, Any]]:
        """List supported Enable Banking banks (ASPSPs) in an EU country (e.g. 'NL')."""
        eb_client = enable_banking.EnableBankingClient.from_settings(cfg)
        return eb_client.list_aspsps(country=country)

    @mcp.tool()
    def list_bank_connections() -> list[dict[str, Any]]:
        """List connected read-only Enable Banking accounts, consent expiry dates, and last sync times."""
        return enable_banking.list_bank_connections(db)

    @mcp.tool()
    def start_bank_connection(
        aspsp_name: str,
        aspsp_country: str = "NL",
        consent_days: int = 90,
    ) -> dict[str, Any]:
        """Start a read-only AIS bank login flow (e.g. aspsp_name='ING' or 'Revolut') and return the browser auth URL."""
        if not cfg.enable_banking_redirect_url:
            raise RuntimeError("ENABLE_BANKING_REDIRECT_URL is not configured in .env.")
        eb_client = enable_banking.EnableBankingClient.from_settings(cfg)
        return enable_banking.start_bank_connection(
            db,
            eb_client,
            aspsp_name=aspsp_name,
            aspsp_country=aspsp_country,
            redirect_url=cfg.enable_banking_redirect_url,
            consent_days=consent_days,
        )

    @mcp.tool()
    def sync_bank_accounts(
        connection_id: str | None = None,
        date_from: str | None = None,
    ) -> dict[str, Any]:
        """Pull live balances and transactions from connected ING / Revolut Enable Banking accounts."""
        eb_client = enable_banking.EnableBankingClient.from_settings(cfg)
        return enable_banking.sync_bank_accounts(
            db,
            eb_client,
            connection_id=connection_id,
            date_from=date_from,
        )

    return mcp


def run_stdio() -> None:
    settings = Settings.from_env()
    db = Database(settings.db_path)
    db.init()
    mcp = create_mcp_server(db)
    mcp.run(transport="stdio")
