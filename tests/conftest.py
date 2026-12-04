from datetime import date
from decimal import Decimal as D

import pytest

from ledger_agent.generate import generate
from ledger_agent.store import Ledger


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory):
    p = tmp_path_factory.mktemp("ledger")
    generate(p, seed=7)
    return p


@pytest.fixture(scope="session")
def ledger(data_dir):
    return Ledger.load(data_dir)


def tiny(txns, prices):
    """Hand-built ledger: txns = (id, 'YYYY-MM-DD', ticker, side, qty, price)."""
    return Ledger(
        securities={"AAA": "US Equity", "BBB": "Fixed Income"},
        txns=sorted(({"txn_id": i, "trade_date": date.fromisoformat(d), "ticker": t, "side": s,
                      "quantity": D(q), "price": D(p)} for i, d, t, s, q, p in txns),
                    key=lambda r: (r["trade_date"], r["txn_id"])),
        prices={t: sorted((date.fromisoformat(d), D(c)) for d, c in v.items()) for t, v in prices.items()},
        version=0)
