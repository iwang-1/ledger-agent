"""Deterministic finance tools. Exact Decimal arithmetic; no model involved.

Conventions (a deliberately simple, cash-less model, see README Limits):
- a trade executes at that day's closing price and takes effect at the close;
- the portfolio holds only the ledger's securities; no cash, fees, dividends or taxes;
- an as-of date with no price uses the last close on or before it.
"""
from __future__ import annotations

import itertools
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

from .store import Ledger

CENT, PCT = Decimal("0.01"), Decimal("0.0001")


def q(x: Decimal, unit: Decimal = CENT) -> str:
    return str(x.quantize(unit, ROUND_HALF_UP))


class Tools:
    """Tool implementations over one Ledger snapshot. Subclass to build a deliberately wrong
    variant (see tests/ and evals: LifoTools, StrictAsOfTools)."""

    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    # -- hooks the wrong variants override ---------------------------------------------------
    def _lot_index(self, lots: list) -> int:
        return 0  # FIFO: oldest lot first

    def _included(self, trade_date: date, as_of: date) -> bool:
        return trade_date <= as_of

    # -- helpers -----------------------------------------------------------------------------
    def _price(self, ticker: str, d: date) -> Decimal:
        last = None
        for pd, c in self.ledger.prices[ticker]:
            if pd > d:
                break
            last = c
        if last is None:
            raise ValueError(f"no price for {ticker} on or before {d}")
        return last

    def _check_ticker(self, ticker: str) -> str:
        if ticker not in self.ledger.securities:
            raise ValueError(f"unknown ticker {ticker!r}")
        return ticker

    def _lots(self, as_of: date):
        """FIFO lot book per ticker and realized P&L per ticker through as_of."""
        lots: dict[str, list[list[Decimal]]] = defaultdict(list)   # [qty, unit_cost]
        realized: dict[str, Decimal] = defaultdict(Decimal)
        for r in self.ledger.txns:
            if not self._included(r["trade_date"], as_of):
                continue
            t, qty, px = r["ticker"], r["quantity"], r["price"]
            if r["side"] == "BUY":
                lots[t].append([qty, px])
                continue
            while qty > 0:
                if not lots[t]:
                    raise ValueError(f"oversell of {t} in {r['txn_id']}")
                lot = lots[t][self._lot_index(lots[t])]
                take = min(qty, lot[0])
                realized[t] += take * (px - lot[1])
                lot[0] -= take
                qty -= take
                if lot[0] == 0:
                    lots[t].remove(lot)
        return lots, realized

    def _held(self, as_of: date) -> dict[str, Decimal]:
        lots, _ = self._lots(as_of)
        return {t: sum(l[0] for l in ls) for t, ls in lots.items() if ls}

    # -- tools -------------------------------------------------------------------------------
    def positions(self, as_of: date) -> dict:
        rows, total = [], Decimal(0)
        for t, qty in sorted(self._held(as_of).items()):
            mv = qty * self._price(t, as_of)
            total += mv
            rows.append({"ticker": t, "asset_class": self.ledger.securities[t], "quantity": q(qty, Decimal(1)),
                         "price": q(self._price(t, as_of)), "market_value": q(mv)})
        return {"as_of": as_of.isoformat(), "positions": rows, "total_market_value": q(total),
                "ledger_version": self.ledger.version}

    def cost_basis(self, ticker: str, as_of: date) -> dict:
        lots, _ = self._lots(as_of)
        ls = lots[self._check_ticker(ticker)]
        qty, cost = sum(l[0] for l in ls), sum(l[0] * l[1] for l in ls)
        return {"ticker": ticker, "as_of": as_of.isoformat(), "method": "FIFO", "quantity": q(qty, Decimal(1)),
                "cost_basis": q(cost), "avg_cost_per_share": q(cost / qty) if qty else None,
                "open_lots": len(ls)}

    def pnl(self, as_of: date, ticker: str | None = None) -> dict:
        lots, realized = self._lots(as_of)
        names = [self._check_ticker(ticker)] if ticker else sorted(self.ledger.securities)
        real = sum((realized[t] for t in names), Decimal(0))
        unreal = sum((sum(l[0] * (self._price(t, as_of) - l[1]) for l in lots[t]) for t in names), Decimal(0))
        return {"scope": ticker or "portfolio", "as_of": as_of.isoformat(), "method": "FIFO",
                "realized_pnl": q(real), "unrealized_pnl": q(unreal), "total_pnl": q(real + unreal)}

    def allocation(self, as_of: date) -> dict:
        by_class: dict[str, Decimal] = defaultdict(Decimal)
        for t, qty in self._held(as_of).items():
            by_class[self.ledger.securities[t]] += qty * self._price(t, as_of)
        total = sum(by_class.values(), Decimal(0))
        return {"as_of": as_of.isoformat(), "total_market_value": q(total),
                "classes": [{"asset_class": c, "market_value": q(v), "weight_pct": q(v / total * 100)}
                            for c, v in sorted(by_class.items())] if total else []}

    def twr(self, start: date, end: date) -> dict:
        """Time-weighted return (%) from close of `start` to close of `end`, chained between
        flow dates; flows happen at the close so they never distort a sub-period."""
        if end <= start:
            raise ValueError("end must be after start")
        flow_days = sorted({r["trade_date"] for r in self.ledger.txns if start < r["trade_date"] <= end})
        bounds = sorted({start, end, *flow_days})
        with localcontext() as ctx:
            ctx.prec = 40
            growth, periods = Decimal(1), 0
            for a, b in itertools.pairwise(bounds):
                held = self._held(a)
                begin = sum((n * self._price(t, a) for t, n in held.items()), Decimal(0))
                if begin == 0:
                    continue  # nothing invested yet
                growth *= sum((n * self._price(t, b) for t, n in held.items()), Decimal(0)) / begin
                periods += 1
            if periods == 0:
                raise ValueError("portfolio is empty over the whole period")
            return {"start": start.isoformat(), "end": end.isoformat(), "sub_periods": periods,
                    "twr_pct": q((growth - 1) * 100)}


class LifoTools(Tools):
    """DELIBERATELY WRONG: consumes the newest lot first. For tests/evals only."""
    def _lot_index(self, lots):
        return len(lots) - 1


class StrictAsOfTools(Tools):
    """DELIBERATELY WRONG: drops trades booked on the as-of date itself (off-by-one)."""
    def _included(self, trade_date, as_of):
        return trade_date < as_of


TOOL_NAMES = ["positions", "cost_basis", "pnl", "allocation", "twr"]
