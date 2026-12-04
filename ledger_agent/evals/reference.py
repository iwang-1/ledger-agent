"""Independent reference answers. Shares NO code with ledger_agent.tools: reads the Delta tables
directly, uses Fraction arithmetic, a signed-quantity ledger for holdings, a deque for FIFO and a
day-by-day chained return for TWR (the tools chain between trade dates)."""
from __future__ import annotations

import itertools
from collections import defaultdict, deque
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

from deltalake import DeltaTable


def _rows(root, table):
    return DeltaTable(str(Path(root) / table)).to_pyarrow_table().to_pylist()


class Reference:
    def __init__(self, root, version=None):
        self.sec = {r["ticker"]: r["asset_class"] for r in _rows(root, "securities")}
        self.tx = [r for r in DeltaTable(str(Path(root) / "transactions"), version=version)
                   .to_pyarrow_table().to_pylist()]
        self.px = defaultdict(dict)
        for r in _rows(root, "prices"):
            self.px[r["ticker"]][r["date"]] = Fraction(r["close"])
        self.days = sorted({d for v in self.px.values() for d in v})

    def price(self, t, d):
        return self.px[t][max(x for x in self.px[t] if x <= d)]

    def qty(self, t, d):
        return sum(Fraction(r["quantity"]) * (1 if r["side"] == "BUY" else -1)
                   for r in self.tx if r["ticker"] == t and r["trade_date"] <= d)

    def value(self, d):
        return sum(self.qty(t, d) * self.price(t, d) for t in self.sec if self.qty(t, d) > 0)

    def fifo(self, t, d):
        """-> (realized, remaining cost, open quantity) for ticker t through d."""
        book, realized = deque(), Fraction(0)
        for r in sorted((r for r in self.tx if r["ticker"] == t and r["trade_date"] <= d),
                        key=lambda r: (r["trade_date"], r["txn_id"])):
            n, p = Fraction(r["quantity"]), Fraction(r["price"])
            if r["side"] == "BUY":
                book.append([n, p])
                continue
            while n:
                take = min(n, book[0][0])
                realized += take * (p - book[0][1])
                book[0][0] -= take
                n -= take
                if book[0][0] == 0:
                    book.popleft()
        return realized, sum(a * b for a, b in book), sum(a for a, _ in book)

    def unrealized(self, t, d):
        _, cost, n = self.fifo(t, d)
        return n * self.price(t, d) - cost

    def twr_pct(self, a, b):
        growth = Fraction(1)
        days = [d for d in self.days if a <= d <= b]
        for prev, cur in itertools.pairwise(days):
            held = {t: self.qty(t, prev) for t in self.sec}
            base = sum(n * self.price(t, prev) for t, n in held.items())
            if base:
                growth *= sum(n * self.price(t, cur) for t, n in held.items()) / base
        return (growth - 1) * 100

    def alloc_pct(self, cls, d):
        total = self.value(d)
        part = sum(self.qty(t, d) * self.price(t, d) for t, c in self.sec.items() if c == cls)
        return part / total * 100


def dec(f: Fraction, places: int = 2) -> Decimal:
    q = Decimal(f.numerator) / Decimal(f.denominator)
    return q.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)


def truth(ref: Reference, kind: str, p: dict):
    """-> (expected Decimal, tolerance). Money: exact cents. Shares: exact. Percent: +-0.01."""
    d = date.fromisoformat(p["as_of"]) if "as_of" in p else None
    if kind == "market_value":
        return dec(ref.value(d)), Decimal(0)
    if kind == "shares":
        return dec(ref.qty(p["ticker"], d), 0), Decimal(0)
    if kind == "cost_basis":
        return dec(ref.fifo(p["ticker"], d)[1]), Decimal(0)
    if kind == "realized":
        ts = [p["ticker"]] if "ticker" in p else list(ref.sec)
        return dec(sum(ref.fifo(t, d)[0] for t in ts)), Decimal(0)
    if kind == "unrealized":
        ts = [p["ticker"]] if "ticker" in p else list(ref.sec)
        return dec(sum(ref.unrealized(t, d) for t in ts)), Decimal(0)
    if kind == "allocation":
        return dec(ref.alloc_pct(p["asset_class"], d)), Decimal("0.01")
    if kind == "twr":
        return dec(ref.twr_pct(date.fromisoformat(p["start"]), date.fromisoformat(p["end"]))), Decimal("0.01")
    raise KeyError(kind)
