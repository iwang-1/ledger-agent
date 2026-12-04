from datetime import date

from ledger_agent.generate import generate
from ledger_agent.store import Ledger
from ledger_agent.tools import Tools


def test_tables_roundtrip_exact_decimals(ledger):
    assert len(ledger.securities) == 8 and len(ledger.txns) == 71
    assert str(ledger.txns[0]["price"]).count(".") == 1          # Decimal, not float
    assert all(r["side"] in ("BUY", "SELL") for r in ledger.txns)


def test_generator_is_seeded(tmp_path):
    generate(tmp_path / "a", seed=3)
    generate(tmp_path / "b", seed=3)
    generate(tmp_path / "c", seed=4)
    a, b, c = (Ledger.load(tmp_path / x) for x in "abc")
    assert a.txns == b.txns and a.prices == b.prices
    assert a.txns != c.txns


def test_never_oversells_for_any_seed(tmp_path):
    for seed in range(5):
        generate(tmp_path / str(seed), seed=seed)
        Tools(Ledger.load(tmp_path / str(seed))).positions(date(2026, 9, 30))   # raises on oversell


def test_delta_time_travel_sees_late_booked_trade(data_dir):
    """Last Delta version appends a back-dated BUY of 25 ALPH (2025-03-14). Reading the previous
    version must not see it; reading the latest must."""
    latest = Ledger.load(data_dir)
    before = Ledger.load(data_dir, version=latest.version - 1)
    d = date(2025, 3, 31)
    held = lambda l: {p["ticker"]: p["quantity"] for p in Tools(l).positions(d)["positions"]}
    assert "ALPH" not in held(before) and held(latest)["ALPH"] == "25"
    assert len(latest.txns) - len(before.txns) == 1
