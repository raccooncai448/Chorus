"""Deterministic mock market data (spec 6.3).

Every value is a pure function of (asset, day, hour) and a fixed seed, derived with
hashlib.sha256. Nothing here reads a clock: "today" is a fixed epoch day that a caller
may override, so two runs (or two machines) always see the same numbers.
"""
from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass

SEED = "chorus-market-v1"
ASSETS: tuple[str, ...] = ("BTC", "ETH", "SOL", "AVAX", "DOGE")
# Days since 1970-01-01 for 2026-01-01. A fixed "today" keeps answers reproducible.
DEFAULT_TODAY = 20454
NOW_HOUR = 12  # the hour of "today" that spot values are read at

_BASE_PRICE = {"BTC": 97000.0, "ETH": 3400.0, "SOL": 190.0, "AVAX": 38.0, "DOGE": 0.32}
_BASE_OI_USD = {"BTC": 3.1e10, "ETH": 1.4e10, "SOL": 4.2e9, "AVAX": 6.5e8, "DOGE": 1.9e9}
# Mean hourly funding rate in percent; each asset gets its own bias so comparisons are interesting.
_FUNDING_BIAS = {"BTC": 0.0012, "ETH": 0.0010, "SOL": 0.0018, "AVAX": 0.0004, "DOGE": 0.0022}


class UnknownAsset(ValueError):
    def __init__(self, asset: str) -> None:
        super().__init__(f"Unknown asset {asset!r}. Supported assets: {', '.join(ASSETS)}.")
        self.asset = asset


def normalize_asset(asset: object) -> str:
    """Upper-case ticker, or raise UnknownAsset."""
    name = str(asset).strip().upper().removeprefix("$")
    if name not in ASSETS:
        raise UnknownAsset(str(asset))
    return name


def unit(*parts: object) -> float:
    """A uniform value in [0, 1) from sha256 of the seed and the parts."""
    digest = hashlib.sha256("|".join([SEED, *map(str, parts)]).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def _signed(*parts: object) -> float:
    return 2.0 * unit(*parts) - 1.0


@dataclass(frozen=True)
class FundingRow:
    day: int  # epoch day
    hour: int | None  # None for a daily row
    rate_pct: float


@dataclass(frozen=True)
class MarketData:
    today: int = DEFAULT_TODAY

    # ---- primitives: pure functions of (asset, day, hour) ----
    def price_at(self, asset: str, day: int, hour: int) -> float:
        a = normalize_asset(asset)
        daily = 0.06 * _signed("price-day", a, day)
        hourly = 0.008 * _signed("price-hour", a, day, hour)
        value = _BASE_PRICE[a] * (1.0 + daily + hourly)
        return round(value, 2 if value >= 1 else 5)

    def funding_at(self, asset: str, day: int, hour: int) -> float:
        """Hourly funding rate, in percent."""
        a = normalize_asset(asset)
        regime = 0.0015 * _signed("funding-day", a, day)
        noise = 0.0020 * _signed("funding-hour", a, day, hour)
        return round(_FUNDING_BIAS[a] + regime + noise, 6)

    def open_interest_at(self, asset: str, day: int, hour: int) -> float:
        a = normalize_asset(asset)
        return round(_BASE_OI_USD[a] * (1.0 + 0.04 * _signed("oi-day", a, day) + 0.01 * _signed("oi-hour", a, day, hour)))

    # ---- what the tools return ----
    def price(self, asset: str) -> float:
        return self.price_at(asset, self.today, NOW_HOUR)

    def funding_daily(self, asset: str, day: int) -> float:
        """Mean of the day's 24 hourly rates, in percent."""
        return round(sum(self.funding_at(asset, day, h) for h in range(24)) / 24, 6)

    def funding_rows(self, asset: str, days: int, granularity: str) -> list[FundingRow]:
        """Oldest first. The window is the `days` days ending today (inclusive)."""
        a = normalize_asset(asset)
        if not 1 <= days <= 90:
            raise ValueError("days must be between 1 and 90")
        if granularity not in ("daily", "hourly"):
            raise ValueError("granularity must be 'daily' or 'hourly'")
        rows: list[FundingRow] = []
        for day in range(self.today - days + 1, self.today + 1):
            if granularity == "daily":
                rows.append(FundingRow(day, None, self.funding_daily(a, day)))
            else:
                rows.extend(FundingRow(day, h, self.funding_at(a, day, h)) for h in range(24))
        return rows

    def open_interest(self, asset: str) -> tuple[float, float]:
        """(open interest in USD, 24 h change in percent)."""
        now = self.open_interest_at(asset, self.today, NOW_HOUR)
        prev = self.open_interest_at(asset, self.today - 1, NOW_HOUR)
        return now, round(100.0 * (now - prev) / prev, 2)


def iso_day(day: int) -> str:
    """Epoch day -> 'YYYY-MM-DD' without touching any clock."""
    return (datetime.date(1970, 1, 1) + datetime.timedelta(days=day)).isoformat()
