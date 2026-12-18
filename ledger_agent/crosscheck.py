"""Runtime cross-check: recompute a tool result with the independent reference and compare.

The numeric guard only proves a figure is in some tool result. This proves the tool result itself
matches evals/reference.py, which reads the Delta tables directly with exact Fraction arithmetic and
shares no code with tools.py. A tool that is wrong in a way the reference is not (LIFO lots, an
off-by-one date) is caught here, before the model ever sees the number.
shortcut: this doubles the accounting code at runtime and is only as independent as the reference
is; it checks values, not whether the model used the right tool for the question.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from fractions import Fraction

from .evals.reference import Reference, dec


class Crosscheck:
    def __init__(self, ref: Reference):
        self.ref = ref

    def check(self, name: str, args: dict, res: dict) -> list[str]:
        """Disagreements as 'field: reported X, independent Y'. Fails closed: a result that cannot be
        recomputed is reported as a disagreement."""
        try:
            return getattr(self, f"_{name}")(args, res)
        except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError, IndexError) as e:
            return [f"{name}: could not be verified ({type(e).__name__})"]

    @staticmethod
    def _cmp(out: list, field: str, got, want, tol: str = "0") -> None:
        if abs(Decimal(str(got)) - Decimal(str(want))) > Decimal(tol):
            out.append(f"{field}: reported {got}, independent {want}")

    def _positions(self, a, r):
        ref, d, out = self.ref, date.fromisoformat(a["as_of"]), []
        held = sorted(t for t in ref.sec if ref.qty(t, d) > 0)
        if [p["ticker"] for p in r["positions"]] != held:
            out.append(f"positions: reported tickers {[p['ticker'] for p in r['positions']]}, independent {held}")
        for p in r["positions"]:
            t = p["ticker"]
            self._cmp(out, f"{t} quantity", p["quantity"], dec(ref.qty(t, d), 0))
            self._cmp(out, f"{t} price", p["price"], dec(ref.price(t, d)))
            self._cmp(out, f"{t} market_value", p["market_value"], dec(ref.qty(t, d) * ref.price(t, d)))
        self._cmp(out, "total_market_value", r["total_market_value"], dec(ref.value(d)))
        return out

    def _cost_basis(self, a, r):
        _, cost, qty = self.ref.fifo(a["ticker"], date.fromisoformat(a["as_of"]))
        out: list = []
        self._cmp(out, "cost_basis", r["cost_basis"], dec(cost))
        self._cmp(out, "quantity", r["quantity"], dec(qty, 0))
        return out

    def _pnl(self, a, r):
        ref, d, out = self.ref, date.fromisoformat(a["as_of"]), []
        ts = [a["ticker"]] if a.get("ticker") else list(ref.sec)
        real, unreal = sum(ref.fifo(t, d)[0] for t in ts), sum(ref.unrealized(t, d) for t in ts)
        self._cmp(out, "realized_pnl", r["realized_pnl"], dec(real))
        self._cmp(out, "unrealized_pnl", r["unrealized_pnl"], dec(unreal))
        self._cmp(out, "total_pnl", r["total_pnl"], dec(real + unreal), "0.01")
        return out

    def _allocation(self, a, r):
        ref, d, out = self.ref, date.fromisoformat(a["as_of"]), []
        for c in r["classes"]:
            self._cmp(out, f"{c['asset_class']} weight_pct", c["weight_pct"], dec(ref.alloc_pct(c["asset_class"], d)), "0.01")
        self._cmp(out, "total_market_value", r["total_market_value"], dec(ref.value(d)))
        return out

    def _twr(self, a, r):
        out: list = []
        want = self.ref.twr_pct(date.fromisoformat(a["start"]), date.fromisoformat(a["end"]))
        self._cmp(out, "twr_pct", r["twr_pct"], dec(want), "0.01")
        return out

    def _trades(self, a, r):
        s, e, out = date.fromisoformat(a["start"]), date.fromisoformat(a["end"]), []
        want = [x for x in self.ref.tx if s <= x["trade_date"] <= e and (not a.get("ticker") or x["ticker"] == a["ticker"])]
        want.sort(key=lambda x: (x["trade_date"], x["txn_id"]))
        if [t["txn_id"] for t in r["trades"]] != [x["txn_id"] for x in want] or r["count"] != len(want):
            out.append(f"trades: reported {r['count']} rows, independent {len(want)}")
        for t, x in zip(r["trades"], want, strict=False):
            self._cmp(out, f"{x['txn_id']} price", t["price"], dec(Fraction(x["price"])))
            self._cmp(out, f"{x['txn_id']} quantity", t["quantity"], dec(Fraction(x["quantity"]), 0))
        return out

    def _securities(self, a, r):
        got = {s["ticker"]: s["asset_class"] for s in r["securities"]}
        return [] if got == self.ref.sec else [f"securities: reported {got}, independent {self.ref.sec}"]

    def _calc(self, a, r):
        x, y = Fraction(Decimal(str(r["a"]))), Fraction(Decimal(str(r["b"])))
        want = {"add": x + y, "sub": x - y, "mul": x * y, "div": x / y if y else None,
                "pct": x / y * 100 if y else None}[r["op"]]
        out: list = []
        self._cmp(out, "calc result", r["result"], dec(want, {"add": 4, "sub": 4, "mul": 2, "div": 4, "pct": 2}[r["op"]]),
                  "0.0001" if r["op"] in ("add", "sub") else "0")
        return out
