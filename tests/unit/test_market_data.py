import subprocess
import sys

import pytest

from chorus.agents.market_data import (
    ASSETS,
    DEFAULT_TODAY,
    MarketData,
    UnknownAsset,
    iso_day,
    normalize_asset,
    unit,
)


def test_values_are_pinned() -> None:
    """A change to the seed or the derivation would silently change every recorded live answer."""
    md = MarketData()
    assert md.today == DEFAULT_TODAY
    assert iso_day(md.today) == "2026-01-01"
    assert md.price("BTC") == 98672.7
    assert md.price("doge") == 0.31605
    assert md.funding_at("BTC", 20454, 0) == 0.002822
    assert md.funding_daily("ETH", md.today) == 0.001696


def test_pure_function_of_inputs() -> None:
    a, b = MarketData(), MarketData()
    for asset in ASSETS:
        assert a.price(asset) == b.price(asset)
        assert a.open_interest(asset) == b.open_interest(asset)
        assert a.funding_rows(asset, 5, "hourly") == b.funding_rows(asset, 5, "hourly")
    assert unit("x", 1, 2) == unit("x", 1, 2)
    assert unit("x", 1, 2) != unit("x", 1, 3)
    assert 0.0 <= unit("anything") < 1.0


def test_stable_across_processes() -> None:
    """Built-in hash() is salted per process; sha256 is not."""
    code = "from chorus.agents.market_data import MarketData as M; print(M().price('SOL'), M().funding_at('AVAX', 20000, 7))"
    runs = [
        subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env={"PYTHONHASHSEED": seed}).stdout
        for seed in ("1", "2")
    ]
    assert runs[0] == runs[1]
    assert runs[0].split()[0] == str(MarketData().price("SOL"))


def test_today_is_injectable_and_changes_values() -> None:
    assert MarketData(today=20000).price("BTC") != MarketData(today=20001).price("BTC")
    assert MarketData(today=20000).price("BTC") == MarketData(today=20000).price("BTC")


def test_funding_rows_shape() -> None:
    md = MarketData()
    daily = md.funding_rows("ETH", 7, "daily")
    hourly = md.funding_rows("ETH", 7, "hourly")
    assert len(daily) == 7 and len(hourly) == 7 * 24
    assert [r.day for r in daily] == list(range(md.today - 6, md.today + 1))
    assert daily[-1].hour is None and hourly[-1].hour == 23
    # a daily row is the mean of that day's hourly rows
    last_day = [r.rate_pct for r in hourly if r.day == md.today]
    assert daily[-1].rate_pct == pytest.approx(sum(last_day) / 24, abs=1e-6)


def test_bad_inputs() -> None:
    md = MarketData()
    assert normalize_asset(" $eth ") == "ETH"
    with pytest.raises(UnknownAsset, match="Supported assets"):
        md.price("XRP")
    with pytest.raises(ValueError):
        md.funding_rows("BTC", 0, "daily")
    with pytest.raises(ValueError):
        md.funding_rows("BTC", 91, "daily")
    with pytest.raises(ValueError):
        md.funding_rows("BTC", 7, "weekly")


def test_plausible_ranges() -> None:
    md = MarketData()
    for asset in ASSETS:
        oi, change = md.open_interest(asset)
        assert oi > 0 and abs(change) < 15
        assert all(abs(r.rate_pct) < 0.01 for r in md.funding_rows(asset, 3, "hourly"))
