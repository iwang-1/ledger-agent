"""Check every adjacent Delta transaction version on every fixture trading day."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from ..generate import generate
from ..revisions import revision_impact
from ..store import Ledger
from .reference import Reference


def expected(ref: Reference, day):
    """Rebuild portfolio totals directly from reference trades and fractional FIFO lots."""
    value = cost = realized = net = Fraction(0)
    for ticker in ref.sec:
        gains, remaining, quantity = ref.fifo(ticker, day)
        realized += gains
        value += quantity * ref.price(ticker, day)
        cost += remaining
    for row in ref.tx:
        if row["trade_date"] <= day:
            sign = 1 if row["side"] == "BUY" else -1
            net += sign * Fraction(row["quantity"]) * Fraction(row["price"])
    return {
        "market_value": value,
        "net_purchases": net,
        "cost_basis": cost,
        "realized_pnl": realized,
        "unrealized_pnl": value - cost,
        "total_pnl": realized + value - cost,
    }


def study(root: Path) -> dict:
    """Fail at the first mismatch. Reuse each day's oracle totals across neighboring versions."""
    versions = Ledger.versions(root) + 1
    previous = Ledger.load(root, 0)
    first = Reference(root, 0)
    days = first.days
    old = [expected(first, d) for d in days]
    pairs = []
    checked = 0
    for version in range(1, versions):
        current = Ledger.load(root, version)
        ref = Reference(root, version)
        new = [expected(ref, d) for d in days]
        changed = []
        for day, left, right in zip(days, old, new, strict=True):
            observed = revision_impact(previous, current, day)["portfolio"]
            for key in left:
                for field, value in (
                    ("before", left[key]),
                    ("after", right[key]),
                    ("change", right[key] - left[key]),
                ):
                    if Fraction(observed[key][field]) != value:
                        raise ValueError(f"v{version} on {day}: mismatch in {key}.{field}")
                    checked += 1
            if left != right:
                changed.append(day)
        pairs.append(
            {
                "from_version": version - 1,
                "to_version": version,
                "first_changed_date": changed[0].isoformat() if changed else None,
                "days_with_changes": len(changed),
            }
        )
        previous, old = current, new
    return {
        "versions": versions,
        "trading_days": len(days),
        "comparisons": len(days) * len(pairs),
        "values_checked": checked,
        "pairs": pairs,
    }


def main():
    with TemporaryDirectory() as scratch:
        root = Path(scratch) / "ledger"
        generate(root, seed=7)
        print(json.dumps({"seed": 7, **study(root)}, indent=2))


if __name__ == "__main__":
    main()
