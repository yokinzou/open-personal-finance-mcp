# Open Personal Finance MCP

Self-hosted personal finance backend, mobile-friendly web dashboard, and **Streamable HTTP / stdio MCP** server (with OAuth 2.1 + PKCE and Bearer token auth).

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="docs/screenshots/overview.jpg" alt="Real-Time Net Worth and DCA Projection" width="340" /><br />
      <sub><strong>Overview</strong> — Net worth, home equity, mortgage amortization &amp; DCA check-ins</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="docs/screenshots/assets_trends.jpg" alt="All Assets and Live Trends" width="340" /><br />
      <sub><strong>Assets &amp; Trends</strong> — Auto-sync all asset balances, real-time net worth &amp; 12M spending trends</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="docs/screenshots/spending.jpg" alt="AI-Categorized Monthly Spending" width="340" /><br />
      <sub><strong>Spending</strong> — Auto-rules, AI batch recategorization, expense-month allocation &amp; notes</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="docs/screenshots/banks.jpg" alt="One-Click Sync 2,700+ EU Banks" width="340" /><br />
      <sub><strong>Banks</strong> — Scheduled read-only PSD2 sync via Enable Banking &amp; CSV upload</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="docs/screenshots/agent_categorize.jpg" alt="AI Batch-Categorizes Expenses in Dot" width="340" /><br />
      <sub><strong>AI Categorization (Dot MCP)</strong> — Batch-classifies synced transactions &amp; confirms edge cases</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="docs/screenshots/agent_analyze.jpg" alt="Ask Your AI Agent Anything in Dot" width="340" /><br />
      <sub><strong>AI Spending Analysis (Dot MCP)</strong> — Queries live MCP data for baselines &amp; ad-hoc Q&amp;A</sub>
    </td>
  </tr>
</table>

<sub><em>All screenshots above use synthetic demo data.</em></sub>

> [!IMPORTANT]
> **Star required before use.** This project is source-available under the custom Starware License 1.0. Before first using, modifying, or redistributing material released under this license, please [star this repository on GitHub](https://github.com/yokinzou/open-personal-finance-mcp) (or obtain separate written permission). Personal and commercial use are free of monetary charge, subject to the [license terms](LICENSE).

## Local Development

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"
pytest

# Run locally (HTTP MCP at http://127.0.0.1:8000/mcp, dashboard at http://127.0.0.1:8000/web)
ALLOW_INSECURE_LOCAL_DEV=true personal-finance-mcp
```

## VPS Deployment (Docker + Caddy Auto-HTTPS)

Runs cleanly on any lightweight Linux VPS with Docker — for example, a budget **Contabo** Cloud VPS (or Hetzner / DigitalOcean).

1. Point your domain's DNS `A` record to your VPS IP (ports `80` and `443` open).
2. Copy `.env.example` to `.env` and fill in `DOMAIN`, `MCP_BEARER_TOKEN`, `WEB_BASIC_USER`, and `WEB_BASIC_PASS`:
   ```bash
   cp .env.example .env
   openssl rand -hex 32   # use as MCP_BEARER_TOKEN
   ```
3. Start the stack:
   ```bash
   docker compose up -d --build
   ```
4. Verify:
   ```bash
   curl https://finance.yourdomain.com/health
   ```

## Connect Any AI Agent / MCP Client

Works with any standard **Model Context Protocol (MCP)** client (Claude, ChatGPT, Cursor, Windsurf, OpenCode, Codex, etc.) over **Streamable HTTP** or **stdio**:

### Option A: Remote Streamable HTTP (Bearer Token)

Point your MCP client to `https://finance.yourdomain.com/mcp` with an `Authorization: Bearer <MCP_BEARER_TOKEN>` header:

```json
{
  "mcpServers": {
    "open-personal-finance": {
      "url": "https://finance.yourdomain.com/mcp",
      "headers": {
        "Authorization": "Bearer <your-MCP_BEARER_TOKEN>"
      }
    }
  }
}
```

### Option B: Remote Streamable HTTP (OAuth 2.1 + PKCE)

For hosted AI clients/connectors that use OAuth (e.g., ChatGPT or Claude connectors), enter your server URL `https://finance.yourdomain.com/mcp` directly. OAuth metadata and dynamic client registration are served automatically at `/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server` — sign in with `WEB_BASIC_USER` / `WEB_BASIC_PASS` to approve access.

### Option C: Local stdio

```json
{
  "mcpServers": {
    "open-personal-finance": {
      "command": "personal-finance-mcp-stdio",
      "env": {
        "DB_PATH": "/path/to/finance.db"
      }
    }
  }
}
```

## Optional: Auto-Sync European Banks via Enable Banking (Read-Only AIS)

Enable Banking connects to **2,700+ banks across 30 European/EEA countries** via regulated PSD2 read-only Account Information Services (AIS). Major supported institutions include:

| Region / Country | Major Supported Banks (Examples) |
|---|---|
| **Pan-European / Digital** | Revolut, N26, Wise, bunq |
| **Netherlands (`NL`)** | ING, ABN AMRO, Rabobank, bunq |
| **Germany (`DE`)** | Deutsche Bank, Commerzbank, ING, N26, Sparkassen, Volksbanken |
| **Belgium (`BE`)** | KBC / CBC, BNP Paribas Fortis, ING |
| **France (`FR`)** | BNP Paribas, Société Générale, Crédit Agricole |
| **Spain (`ES`)** | Santander, BBVA, CaixaBank |
| **Italy (`IT`)** | Intesa Sanpaolo, UniCredit, Crédit Agricole Italia |
| **Nordics (`SE`/`DK`/`NO`/`FI`)** | Nordea, Swedbank, SEB, Danske Bank, DNB |
| **Austria (`AT`)** | Erste Bank, UniCredit Bank Austria |

Check the full live bank directory at [enablebanking.com/open-banking-apis](https://enablebanking.com/open-banking-apis), or call the built-in MCP tool `list_supported_banks(country="NL")` (replace `"NL"` with your 2-letter country code).

### Setup

1. Sign up free for personal own-account access at [enablebanking.com/cp](https://enablebanking.com/cp), create an app, and register your callback URL:
   - Local: `http://127.0.0.1:8000/web/bank/callback`
   - VPS: `https://finance.yourdomain.com/web/bank/callback`
2. Download the generated RSA private key `.pem` into `./secrets/enable_banking.pem` (`chmod 600 ./secrets/enable_banking.pem`, never commit to Git).
3. Add to `.env`:
   ```env
   ENABLE_BANKING_APP_ID=<your-app-uuid>
   ENABLE_BANKING_PRIVATE_KEY_PATH=./secrets/enable_banking.pem
   ENABLE_BANKING_REDIRECT_URL=https://finance.yourdomain.com/web/bank/callback
   ```
4. Open `/web#banks` (or ask AI to call `start_bank_connection(aspsp_name="ING", aspsp_country="NL")` / `"Revolut"`) to approve 90-day read-only access, then run `sync_bank_accounts` anytime.


### Spending month vs. bank posting month

For pre-paid or late-paid expenses, use `update_transaction(tx_id=..., expense_month="YYYY-MM")`
(or provide `expense_month` on each item in `batch_recategorize_transactions`). The original
bank posting date, amount and deduplication identity remain unchanged. Set
`clear_expense_month=True` to restore the default posting month. Overrides apply only
to non-transfer outflows; income and internal transfers always follow bank posting dates.
A single transaction is assigned as a whole; separate payments can be assigned independently.

Monthly spending, trends, and dashboard details default to expense-month reporting.
Pass `month_basis="cash"` to spending tools for the original bank-date view.
`list_transactions` defaults to cash/posting dates and accepts `month_basis="expense"`
for accounting-month filters. `cash_spending_eur` and `net_cashflow_eur` always report
actual cash movements (excluding internal transfers); `net_after_reported_spending_eur`
uses spending as reported in the selected basis. Existing rows default to their
posting month. Database initialization adds the nullable column without changing
historical transactions.


## License

[Starware License 1.0](LICENSE) — a project-specific, source-available license requiring a GitHub Star before first use (or separate written permission). It is not the standard MIT License or an OSI-approved open-source license.

Previously granted MIT rights remain unchanged; see the [original MIT-licensed commit](https://github.com/yokinzou/open-personal-finance-mcp/tree/7b182645709bf4581016ab060a5b830e5b2e03e7). Third-party licenses remain unchanged.
