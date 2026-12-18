"""Tools vs HAND-COMPUTED values on a tiny ledger (see the arithmetic in each comment)."""
from datetime import date

import pytest
from conftest import tiny

from ledger_agent.tools import LifoTools, StrictAsOfTools, Tools

D = date.fromisoformat
PRICES = {"AAA": {"2026-01-02": 10, "2026-01-05": 12, "2026-01-06": 11, "2026-01-07": 15},
          "BBB": {"2026-01-02": 100, "2026-01-05": 100, "2026-01-06": 102, "2026-01-07": 101}}
TXNS = [("t1", "2026-01-02", "AAA", "BUY", 10, 10), ("t2", "2026-01-05", "AAA", "BUY", 10, 12),
        ("t3", "2026-01-06", "AAA", "SELL", 15, 11), ("t4", "2026-01-06", "BBB", "BUY", 2, 102)]


@pytest.fixture
def t():
    return Tools(tiny(TXNS, PRICES))


def test_positions(t):
    r = t.positions(D("2026-01-07"))   # AAA 5*15=75, BBB 2*101=202
    assert r["total_market_value"] == "277.00"
    assert {p["ticker"]: p["market_value"] for p in r["positions"]} == {"AAA": "75.00", "BBB": "202.00"}
    assert t.positions(D("2026-01-05"))["total_market_value"] == "240.00"   # 20 AAA @ 12


def test_price_carries_forward_over_non_trading_day(t):
    assert t.positions(D("2026-01-03"))["total_market_value"] == "100.00"   # Saturday: 10 AAA at the 01-02 close


def test_dates_after_the_last_price_are_refused_not_carried_forward(t):
    for call in (lambda: t.positions(D("2026-01-08")), lambda: t.cost_basis("AAA", D("2026-01-08")),
                 lambda: t.pnl(D("2026-02-01")), lambda: t.allocation(D("2026-01-08")),
                 lambda: t.twr(D("2026-01-02"), D("2026-01-08")),
                 lambda: t.trades(D("2026-01-02"), D("2026-01-08"))):
        with pytest.raises(ValueError, match="after the last date the ledger covers"):
            call()
    assert t.positions(D("2026-01-07"))["total_market_value"] == "277.00"   # the last day itself is fine


def test_fifo_cost_basis(t):
    r = t.cost_basis("AAA", D("2026-01-07"))   # sell 15: 10 from lot@10, 5 from lot@12 -> 5@12 left
    assert (r["quantity"], r["cost_basis"], r["avg_cost_per_share"], r["open_lots"]) == ("5", "60.00", "12.00", 1)


def test_pnl(t):
    r = t.pnl(D("2026-01-07"))
    # realized: 10*(11-10) + 5*(11-12) = 5 ; unrealized: AAA 5*(15-12)=15, BBB 2*(101-102)=-2
    assert (r["realized_pnl"], r["unrealized_pnl"], r["total_pnl"]) == ("5.00", "13.00", "18.00")
    assert t.pnl(D("2026-01-07"), "BBB")["unrealized_pnl"] == "-2.00"


def test_allocation(t):
    r = t.allocation(D("2026-01-07"))   # 75/277 = 27.0758%, 202/277 = 72.9242%
    assert {c["asset_class"]: c["weight_pct"] for c in r["classes"]} == {"US Equity": "27.08",
                                                                       "Fixed Income": "72.92"}


def test_twr_chains_sub_periods(t):
    # 01-02->01-05: 120/100 ; ->01-06 (20 AAA): 220/240 ; ->01-07 (5 AAA, 2 BBB): 277/259
    # product = 1.2 * 0.91667 * 1.06950 = 1.176448 -> 17.64%
    r = t.twr(D("2026-01-02"), D("2026-01-07"))
    assert (r["twr_pct"], r["sub_periods"]) == ("17.64", 3)


def test_errors(t):
    with pytest.raises(ValueError, match="unknown ticker"):
        t.cost_basis("ZZZZ", D("2026-01-07"))
    with pytest.raises(ValueError, match="after start"):
        t.twr(D("2026-01-07"), D("2026-01-02"))
    with pytest.raises(ValueError, match="oversell"):
        Tools(tiny([("x", "2026-01-02", "AAA", "SELL", 1, 10)], PRICES)).positions(D("2026-01-07"))


def test_lifo_variant_is_actually_different():
    l = tiny(TXNS, PRICES)
    # LIFO sell 15: 10 from lot@12 (-10), 5 from lot@10 (+5) = -5 realized; 5@10 left
    assert LifoTools(l).pnl(D("2026-01-07"))["realized_pnl"] == "-5.00"
    assert LifoTools(l).cost_basis("AAA", D("2026-01-07"))["cost_basis"] == "50.00"


def test_strict_as_of_variant_drops_same_day_trades():
    assert StrictAsOfTools(tiny(TXNS, PRICES)).positions(D("2026-01-05"))["total_market_value"] == "120.00"


def test_cost_basis_of_a_ticker_with_no_open_lots_is_zero_not_an_error(t):
    r = t.cost_basis("BBB", D("2026-01-02"))   # BBB is first bought on 01-06
    assert (r["quantity"], r["cost_basis"], r["avg_cost_per_share"], r["open_lots"]) == ("0", "0.00", None, 0)
