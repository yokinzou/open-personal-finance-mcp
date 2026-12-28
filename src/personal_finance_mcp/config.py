from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    db_path: Path
    domain: str | None
    mcp_bearer_token: str | None
    web_basic_user: str | None
    web_basic_pass: str | None
    allow_insecure_local_dev: bool
    host: str
    port: int
    enable_banking_app_id: str | None = None
    enable_banking_private_key_path: Path | None = None
    enable_banking_redirect_url: str | None = None
    bank_auto_sync_times: tuple[str, ...] = ("12:40", "20:00")
    bank_auto_sync_tz: str = "Europe/Amsterdam"

    @classmethod
    def from_env(cls) -> "Settings":
        pk_raw = (os.getenv("ENABLE_BANKING_PRIVATE_KEY_PATH") or "").strip()
        sync_times_raw = os.getenv("BANK_AUTO_SYNC_TIMES")
        if sync_times_raw is None:
            sync_times: tuple[str, ...] = ("12:40", "20:00")
        else:
            sync_times = tuple(t.strip() for t in sync_times_raw.split(",") if t.strip())
        return cls(
            db_path=Path(os.getenv("DB_PATH", "./data/finance.db")).expanduser(),
            domain=(os.getenv("DOMAIN") or "").strip() or None,
            mcp_bearer_token=os.getenv("MCP_BEARER_TOKEN") or None,
            web_basic_user=os.getenv("WEB_BASIC_USER") or None,
            web_basic_pass=os.getenv("WEB_BASIC_PASS") or None,
            allow_insecure_local_dev=_env_bool("ALLOW_INSECURE_LOCAL_DEV", False),
            host=os.getenv("HOST", "0.0.0.0"),
            port=int(os.getenv("PORT", "8000")),
            enable_banking_app_id=(os.getenv("ENABLE_BANKING_APP_ID") or "").strip() or None,
            enable_banking_private_key_path=Path(pk_raw).expanduser() if pk_raw else None,
            enable_banking_redirect_url=(os.getenv("ENABLE_BANKING_REDIRECT_URL") or "").strip() or None,
            bank_auto_sync_times=sync_times,
            bank_auto_sync_tz=(os.getenv("BANK_AUTO_SYNC_TZ") or "Europe/Amsterdam").strip() or "Europe/Amsterdam",
        )

    def validate_security(self) -> None:
        if not self.allow_insecure_local_dev and not self.mcp_bearer_token:
            raise RuntimeError(
                "MCP_BEARER_TOKEN is required when ALLOW_INSECURE_LOCAL_DEV is false. "
                "Set MCP_BEARER_TOKEN in your environment or explicitly opt in with ALLOW_INSECURE_LOCAL_DEV=true for local development."
            )
        if not self.allow_insecure_local_dev and (not self.web_basic_user or not self.web_basic_pass):
            raise RuntimeError(
                "WEB_BASIC_USER and WEB_BASIC_PASS are required when ALLOW_INSECURE_LOCAL_DEV is false."
            )
