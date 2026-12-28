from __future__ import annotations

import os
import time
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

_FX_CACHE: dict[str, tuple[float, dict[str, float], str]] = {}
_CACHE_TTL_SECONDS = 900.0  # 15 minutes
LIVE_FX_URL = "https://open.er-api.com/v6/latest/EUR"


def get_live_eur_rates() -> tuple[dict[str, float], str]:
    """Fetch today's live FX rates (base EUR) from open.er-api.com. Fails explicitly if unreachable."""
    now = time.monotonic()
    cached = _FX_CACHE.get("EUR")
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
        return cached[1], cached[2]

    resp = httpx.get(LIVE_FX_URL, follow_redirects=True, timeout=8.0)
    resp.raise_for_status()
    data: dict[str, Any] = resp.json()
    if data.get("result") != "success" or "rates" not in data:
        raise RuntimeError(f"Unexpected FX API response: {data}")

    rates = {k.upper(): float(v) for k, v in data["rates"].items()}
    raw_ts = str(data.get("time_last_update_utc") or "")
    try:
        fx_date = parsedate_to_datetime(raw_ts).date().isoformat()
    except Exception:
        fx_date = raw_ts[:16] or "live"

    _FX_CACHE["EUR"] = (now, rates, fx_date)
    return rates, fx_date


def get_eur_to_cny_rate(override_rate: float | None = None) -> tuple[float, str]:
    """Return (eur_to_cny_rate, source_date). Fails explicitly if live FX fetch fails and no override is set."""
    if override_rate is not None:
        if override_rate <= 0:
            raise ValueError("eur_to_cny_rate must be > 0.")
        return float(override_rate), "explicit"

    env_val = (os.getenv("EUR_TO_CNY_RATE") or "").strip()
    if env_val:
        rate = float(env_val)
        if rate <= 0:
            raise ValueError("EUR_TO_CNY_RATE must be > 0.")
        return rate, "env"

    rates, fx_date = get_live_eur_rates()
    if "CNY" not in rates:
        raise RuntimeError("CNY rate missing from live FX response.")
    return round(float(rates["CNY"]), 4), fx_date


def get_currency_to_eur_rate(currency: str) -> tuple[float, str]:
    """Return (currency_to_eur_rate, fx_date) using today's live market rates."""
    curr = currency.strip().upper()
    if curr == "EUR":
        return 1.0, "base"
    rates, fx_date = get_live_eur_rates()
    eur_to_curr = rates.get(curr)
    if not eur_to_curr or eur_to_curr <= 0:
        raise ValueError(f"Unsupported currency '{curr}' in live FX feed.")
    return round(1.0 / float(eur_to_curr), 6), fx_date
