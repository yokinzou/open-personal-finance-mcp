from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

ACCOUNT_SIDES = ("asset", "liability")
ACCOUNT_CATEGORIES = (
    "cash",
    "investment",
    "property",
    "other_asset",
    "mortgage",
    "credit_card",
    "loan",
)
ACCOUNT_SOURCES = ("bank_csv", "enable_banking", "futu_mcp", "mortgage_calc", "manual")
REPAYMENT_TYPES = ("annuity", "linear")
TX_DIRECTIONS = ("in", "out")
DEFAULT_TX_CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("housing", "Housing", "Mortgage, HOA/VvE, notary, home maintenance"),
    ("moving", "Moving & Furnishing", "Moving costs, furniture, home setup"),
    ("groceries", "Groceries", "Supermarkets and daily food shopping"),
    ("dining_out", "Dining Out", "Restaurants, takeout, social meals"),
    ("coffee", "Coffee", "Cafes and coffee"),
    ("bubble_tea", "Bubble Tea & Drinks", "Bubble tea and beverages"),
    ("transport", "Transport & Commute", "NS train, public transit, travel"),
    ("utilities", "Utilities", "Water, electricity, gas, internet, municipal tax"),
    ("health_fitness", "Health & Fitness", "Gym, tennis, health insurance, pharmacy"),
    ("clothing", "Clothing", "Clothes, suits, shoes"),
    ("shopping", "Shopping", "Electronics, household items, general retail"),
    ("income", "Income", "Salary, bonus, rental income, reimbursements"),
    ("internal_transfer", "Internal Transfer", "Transfers between own bank/broker accounts"),
    ("other", "Other / Uncategorized", "Default bucket for uncategorized items"),
)
TX_CATEGORIES = tuple(c[0] for c in DEFAULT_TX_CATEGORIES)
CATEGORY_SOURCES = ("rule", "ai", "user")
RULE_MATCH_FIELDS = ("counterparty", "bank_description", "both")
INVESTMENT_RULE_TYPES = (
    "max_single_position_pct",
    "min_cash_reserve_eur",
    "target_allocation_pct",
    "monthly_dca_budget_eur",
    "cooling_off_hours",
)
TRADE_ACTIONS = ("buy", "sell", "pre_check")
RULE_CHECK_STATUSES = ("pass", "warn", "violation")
DCA_CHECKIN_STATUSES = ("pending", "done", "partial", "missed")

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('asset', 'liability')),
    category TEXT NOT NULL CHECK (
        category IN ('cash', 'investment', 'property', 'other_asset', 'mortgage', 'credit_card', 'loan')
    ),
    source TEXT NOT NULL CHECK (source IN ('bank_csv', 'enable_banking', 'futu_mcp', 'mortgage_calc', 'manual')),
    currency TEXT NOT NULL DEFAULT 'EUR',
    current_balance REAL NOT NULL CHECK (current_balance >= 0),
    fx_rate_to_eur REAL NOT NULL DEFAULT 1.0 CHECK (fx_rate_to_eur > 0),
    balance_eur REAL NOT NULL CHECK (balance_eur >= 0),
    is_liquid INTEGER NOT NULL CHECK (is_liquid IN (0, 1)),
    updated_at TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mortgages (
    mortgage_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL UNIQUE REFERENCES accounts(account_id) ON DELETE CASCADE,
    original_principal_eur REAL NOT NULL CHECK (original_principal_eur > 0),
    annual_interest_rate REAL NOT NULL CHECK (annual_interest_rate >= 0),
    term_months INTEGER NOT NULL CHECK (term_months > 0),
    start_date TEXT NOT NULL,
    monthly_payment_eur REAL NOT NULL CHECK (monthly_payment_eur > 0),
    repayment_type TEXT NOT NULL CHECK (repayment_type IN ('annuity', 'linear')),
    extra_repaid_eur REAL NOT NULL DEFAULT 0.0 CHECK (extra_repaid_eur >= 0)
);

CREATE TABLE IF NOT EXISTS net_worth_snapshots (
    snapshot_date TEXT PRIMARY KEY,
    total_assets_eur REAL NOT NULL,
    total_liabilities_eur REAL NOT NULL,
    net_worth_eur REAL NOT NULL,
    liquid_net_worth_eur REAL NOT NULL,
    cash_eur REAL NOT NULL,
    investments_eur REAL NOT NULL,
    property_value_eur REAL NOT NULL,
    mortgage_balance_eur REAL NOT NULL,
    home_equity_eur REAL NOT NULL,
    eur_to_cny_rate REAL,
    net_worth_cny REAL,
    liquid_net_worth_cny REAL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS net_worth_snapshot_lines (
    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_date TEXT NOT NULL REFERENCES net_worth_snapshots(snapshot_date) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    side TEXT NOT NULL CHECK (side IN ('asset', 'liability')),
    category TEXT NOT NULL,
    currency TEXT NOT NULL,
    native_balance REAL NOT NULL,
    fx_rate_to_eur REAL NOT NULL,
    balance_eur REAL NOT NULL,
    UNIQUE (snapshot_date, account_id)
);

CREATE TABLE IF NOT EXISTS categories (
    category_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS category_rules (
    rule_id TEXT PRIMARY KEY,
    match_field TEXT NOT NULL CHECK (match_field IN ('counterparty', 'bank_description', 'both')),
    match_pattern TEXT NOT NULL,
    category TEXT NOT NULL CHECK (length(trim(category)) > 0),
    subcategory TEXT NOT NULL DEFAULT '',
    is_fixed INTEGER NOT NULL DEFAULT 0 CHECK (is_fixed IN (0, 1)),
    is_internal_transfer INTEGER NOT NULL DEFAULT 0 CHECK (is_internal_transfer IN (0, 1)),
    priority INTEGER NOT NULL DEFAULT 100,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS transactions (
    tx_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    tx_date TEXT NOT NULL,
    amount_eur REAL NOT NULL CHECK (amount_eur >= 0),
    direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    counterparty TEXT NOT NULL DEFAULT '',
    bank_description TEXT NOT NULL DEFAULT '',
    user_note TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other' CHECK (length(trim(category)) > 0),
    subcategory TEXT NOT NULL DEFAULT '',
    category_source TEXT NOT NULL DEFAULT 'rule' CHECK (category_source IN ('rule', 'ai', 'user')),
    category_reason TEXT NOT NULL DEFAULT '',
    matched_rule_id TEXT REFERENCES category_rules(rule_id) ON DELETE SET NULL,
    is_fixed INTEGER NOT NULL DEFAULT 0 CHECK (is_fixed IN (0, 1)),
    is_one_off INTEGER NOT NULL DEFAULT 0 CHECK (is_one_off IN (0, 1)),
    is_internal_transfer INTEGER NOT NULL DEFAULT 0 CHECK (is_internal_transfer IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS investment_rules (
    rule_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    rule_type TEXT NOT NULL CHECK (
        rule_type IN (
            'max_single_position_pct',
            'min_cash_reserve_eur',
            'target_allocation_pct',
            'monthly_dca_budget_eur',
            'cooling_off_hours'
        )
    ),
    target_scope TEXT NOT NULL DEFAULT 'ALL',
    threshold_value REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS trade_journal (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    ticker TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('buy', 'sell', 'pre_check')),
    amount_eur REAL NOT NULL CHECK (amount_eur >= 0),
    rationale TEXT NOT NULL DEFAULT '',
    rule_check_status TEXT NOT NULL CHECK (rule_check_status IN ('pass', 'warn', 'violation')),
    violated_rule_ids TEXT NOT NULL DEFAULT '[]',
    executed INTEGER NOT NULL DEFAULT 0 CHECK (executed IN (0, 1))
);

CREATE TABLE IF NOT EXISTS dca_plans (
    plan_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    account_id TEXT REFERENCES accounts(account_id) ON DELETE SET NULL,
    monthly_target_eur REAL NOT NULL CHECK (monthly_target_eur > 0),
    annual_return_rate REAL NOT NULL CHECK (annual_return_rate >= 0),
    start_month TEXT NOT NULL,
    horizon_months INTEGER NOT NULL CHECK (horizon_months > 0),
    starting_balance_eur REAL NOT NULL CHECK (starting_balance_eur >= 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dca_checkins (
    checkin_id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL REFERENCES dca_plans(plan_id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    planned_amount_eur REAL NOT NULL CHECK (planned_amount_eur > 0),
    actual_amount_eur REAL NOT NULL DEFAULT 0.0 CHECK (actual_amount_eur >= 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'done', 'partial', 'missed')),
    actual_month_end_balance_eur REAL CHECK (actual_month_end_balance_eur IS NULL OR actual_month_end_balance_eur >= 0),
    actual_net_worth_eur REAL,
    checkin_date TEXT,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE (plan_id, month)
);

CREATE TABLE IF NOT EXISTS bank_connections (
    connection_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL DEFAULT 'enable_banking',
    aspsp_name TEXT NOT NULL,
    aspsp_country TEXT NOT NULL,
    session_id TEXT NOT NULL,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
    iban TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT 'EUR',
    valid_until TEXT NOT NULL,
    last_synced_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bank_auth_states (
    state TEXT PRIMARY KEY,
    aspsp_name TEXT NOT NULL,
    aspsp_country TEXT NOT NULL,
    valid_until TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    client_secret TEXT NOT NULL DEFAULT '',
    client_name TEXT NOT NULL,
    redirect_uris_json TEXT NOT NULL,
    token_endpoint_auth_method TEXT NOT NULL DEFAULT 'none',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_codes (
    code TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    scope TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT NOT NULL,
    resource TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    access_token TEXT PRIMARY KEY,
    refresh_token TEXT NOT NULL UNIQUE,
    client_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    resource TEXT NOT NULL DEFAULT '',
    access_expires_at TEXT NOT NULL,
    refresh_expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(tx_date);
CREATE INDEX IF NOT EXISTS idx_transactions_category ON transactions(category);
CREATE INDEX IF NOT EXISTS idx_transactions_account_date ON transactions(account_id, tx_date);
CREATE INDEX IF NOT EXISTS idx_snapshot_lines_date ON net_worth_snapshot_lines(snapshot_date);
CREATE INDEX IF NOT EXISTS idx_trade_journal_ticker_created ON trade_journal(ticker, created_at);
CREATE INDEX IF NOT EXISTS idx_dca_checkins_plan_month ON dca_checkins(plan_id, month);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Database:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(net_worth_snapshots)").fetchall()
            }
            for col_name, col_type in (
                ("eur_to_cny_rate", "REAL"),
                ("net_worth_cny", "REAL"),
                ("liquid_net_worth_cny", "REAL"),
            ):
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE net_worth_snapshots ADD COLUMN {col_name} {col_type}")

            # Migrate category_rules & transactions to remove fixed category enum CHECK while preserving all rows
            rules_ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='category_rules'"
            ).fetchone()
            if rules_ddl and "dining_coffee" in (rules_ddl["sql"] or ""):
                conn.execute("PRAGMA foreign_keys = OFF;")
                conn.executescript(
                    """
                    CREATE TABLE category_rules_new (
                        rule_id TEXT PRIMARY KEY,
                        match_field TEXT NOT NULL CHECK (match_field IN ('counterparty', 'bank_description', 'both')),
                        match_pattern TEXT NOT NULL,
                        category TEXT NOT NULL CHECK (length(trim(category)) > 0),
                        subcategory TEXT NOT NULL DEFAULT '',
                        is_fixed INTEGER NOT NULL DEFAULT 0 CHECK (is_fixed IN (0, 1)),
                        is_internal_transfer INTEGER NOT NULL DEFAULT 0 CHECK (is_internal_transfer IN (0, 1)),
                        priority INTEGER NOT NULL DEFAULT 100,
                        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
                    );
                    INSERT INTO category_rules_new SELECT * FROM category_rules;
                    DROP TABLE category_rules;
                    ALTER TABLE category_rules_new RENAME TO category_rules;
                    """
                )
                conn.execute("PRAGMA foreign_keys = ON;")

            tx_ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='transactions'"
            ).fetchone()
            if tx_ddl and "dining_coffee" in (tx_ddl["sql"] or ""):
                conn.execute("PRAGMA foreign_keys = OFF;")
                conn.executescript(
                    """
                    CREATE TABLE transactions_new (
                        tx_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        dedup_hash TEXT NOT NULL UNIQUE,
                        account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
                        tx_date TEXT NOT NULL,
                        amount_eur REAL NOT NULL CHECK (amount_eur >= 0),
                        direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
                        counterparty TEXT NOT NULL DEFAULT '',
                        bank_description TEXT NOT NULL DEFAULT '',
                        user_note TEXT NOT NULL DEFAULT '',
                        category TEXT NOT NULL DEFAULT 'other' CHECK (length(trim(category)) > 0),
                        subcategory TEXT NOT NULL DEFAULT '',
                        category_source TEXT NOT NULL DEFAULT 'rule' CHECK (category_source IN ('rule', 'ai', 'user')),
                        category_reason TEXT NOT NULL DEFAULT '',
                        matched_rule_id TEXT REFERENCES category_rules(rule_id) ON DELETE SET NULL,
                        is_fixed INTEGER NOT NULL DEFAULT 0 CHECK (is_fixed IN (0, 1)),
                        is_one_off INTEGER NOT NULL DEFAULT 0 CHECK (is_one_off IN (0, 1)),
                        is_internal_transfer INTEGER NOT NULL DEFAULT 0 CHECK (is_internal_transfer IN (0, 1)),
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO transactions_new SELECT * FROM transactions;
                    DROP TABLE transactions;
                    ALTER TABLE transactions_new RENAME TO transactions;
                    CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(tx_date);
                    CREATE INDEX IF NOT EXISTS idx_transactions_category ON transactions(category);
                    CREATE INDEX IF NOT EXISTS idx_transactions_account_date ON transactions(account_id, tx_date);
                    """
                )
                conn.execute("PRAGMA foreign_keys = ON;")

            # Add after the legacy table rebuild so existing rows and dedup hashes survive.
            tx_cols = {row["name"] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()}
            if "expense_month" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN expense_month TEXT DEFAULT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_transactions_expense_month ON transactions(expense_month)")

            # Seed default categories (idempotent; custom categories can be added freely)
            now = utc_now_iso()
            for cid, label, desc in DEFAULT_TX_CATEGORIES:
                conn.execute(
                    "INSERT OR IGNORE INTO categories (category_id, label, description, created_at) VALUES (?, ?, ?, ?)",
                    (cid, label, desc, now),
                )
            # Also register any categories already present in transactions or rules
            conn.execute(
                """
                INSERT OR IGNORE INTO categories (category_id, label, description, created_at)
                SELECT DISTINCT category, category, '', ? FROM transactions WHERE length(trim(category)) > 0
                """,
                (now,),
            )
            acct_ddl_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='accounts'"
            ).fetchone()
            if acct_ddl_row and "enable_banking" not in (acct_ddl_row["sql"] or ""):
                conn.execute("PRAGMA foreign_keys = OFF;")
                conn.executescript(
                    """
                    CREATE TABLE accounts_new (
                        account_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        side TEXT NOT NULL CHECK (side IN ('asset', 'liability')),
                        category TEXT NOT NULL CHECK (
                            category IN ('cash', 'investment', 'property', 'other_asset', 'mortgage', 'credit_card', 'loan')
                        ),
                        source TEXT NOT NULL CHECK (source IN ('bank_csv', 'enable_banking', 'futu_mcp', 'mortgage_calc', 'manual')),
                        currency TEXT NOT NULL DEFAULT 'EUR',
                        current_balance REAL NOT NULL CHECK (current_balance >= 0),
                        fx_rate_to_eur REAL NOT NULL DEFAULT 1.0 CHECK (fx_rate_to_eur > 0),
                        balance_eur REAL NOT NULL CHECK (balance_eur >= 0),
                        is_liquid INTEGER NOT NULL CHECK (is_liquid IN (0, 1)),
                        updated_at TEXT NOT NULL,
                        notes TEXT NOT NULL DEFAULT ''
                    );
                    INSERT INTO accounts_new SELECT * FROM accounts;
                    DROP TABLE accounts;
                    ALTER TABLE accounts_new RENAME TO accounts;
                    """
                )
                conn.execute("PRAGMA foreign_keys = ON;")

            ci_cols = {row["name"] for row in conn.execute("PRAGMA table_info(dca_checkins)").fetchall()}
            if "actual_net_worth_eur" not in ci_cols:
                conn.execute("ALTER TABLE dca_checkins ADD COLUMN actual_net_worth_eur REAL")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
