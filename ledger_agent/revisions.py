"""Explain how revising transactions changes a fixed historical valuation."""

from __future__ import annotations

import argparse
import json
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from .generate import generate
from .store import Ledger
from .tools import Tools

ZERO = Decimal(0)
MONEY = (
    "market_value",
    "net_purchases",
    "cost_basis",
    "realized_pnl",
    "unrealized_pnl",
    "total_pnl",
)


def _number(value: Decimal, minimum_places: int = 2) -> str:
    """Keep every significant decimal place, even for fractional lots worth less than one cent."""
    whole, _, frac = format(value or ZERO, "f").partition(".")
    frac = frac.rstrip("0").ljust(minimum_places, "0")
    return f"{whole}.{frac}" if frac else whole


def _effective(ledger: Ledger, as_of: date) -> dict[str, dict]:
    """Compare economic trade fields only. A changed note cannot change a valuation."""
    rows = {}
    seen = set()
    for trade in ledger.txns:
        key = trade["txn_id"]
        if key in seen:
            raise ValueError(f"duplicate transaction ID {key} in version {ledger.version}")
        seen.add(key)
        if trade["trade_date"] > as_of:
            continue
        if trade["ticker"] not in ledger.securities:
            raise ValueError(f"unknown ticker in {key}")
        if trade["side"] not in ("BUY", "SELL") or trade["quantity"] <= 0:
            raise ValueError(f"invalid side or quantity for {key}")
        rows[key] = {
            "trade_date": trade["trade_date"].isoformat(),
            "ticker": trade["ticker"],
            "side": trade["side"],
            "quantity": _number(trade["quantity"], 0),
            "price": _number(trade["price"]),
        }
    return rows


def _book(ledger: Ledger, as_of: date) -> dict[str, dict[str, Decimal]]:
    tools = Tools(ledger)
    lots, realized = tools._lots(as_of)
    net = dict.fromkeys(ledger.securities, ZERO)
    for trade in ledger.txns:
        if trade["trade_date"] <= as_of:
            sign = 1 if trade["side"] == "BUY" else -1
            net[trade["ticker"]] += sign * trade["quantity"] * trade["price"]

    book = {}
    for ticker in sorted(ledger.securities):
        qty = sum((n for n, _ in lots[ticker]), ZERO)
        cost = sum((n * p for n, p in lots[ticker]), ZERO)
        value = tools._price(ticker, as_of) * qty if qty else ZERO
        unrealized = value - cost
        pnl = realized[ticker] + unrealized
        if value != net[ticker] + pnl:
            raise ValueError(f"unreconciled value for {ticker} in version {ledger.version}")
        book[ticker] = {
            "quantity": qty,
            "market_value": value,
            "net_purchases": net[ticker],
            "cost_basis": cost,
            "realized_pnl": realized[ticker],
            "unrealized_pnl": unrealized,
            "total_pnl": pnl,
        }
    return book


def _compare(old: dict[str, Decimal], new: dict[str, Decimal]) -> dict:
    rows = {}
    for key, value in old.items():
        places = 0 if key == "quantity" else 2
        rows[key] = {
            "before": _number(value, places),
            "after": _number(new[key], places),
            "change": _number(new[key] - value, places),
        }
    return rows


def revision_impact(before: Ledger, after: Ledger, as_of: date) -> dict:
    """Attribute a valuation change to effective trade additions, removals and corrections."""
    if not 0 <= before.version < after.version:
        raise ValueError("expected an earlier nonnegative version and a later version")
    if before.prices != after.prices or before.securities != after.securities:
        raise ValueError("both snapshots must use identical prices and security classifications")

    if not any(prices and prices[0][0] <= as_of for prices in before.prices.values()):
        raise ValueError(f"no price history on or before {as_of}")
    old, new = _effective(before, as_of), _effective(after, as_of)
    changes = []
    affected = set()
    for key in sorted(old.keys() | new.keys()):
        first, last = old.get(key), new.get(key)
        if first == last:
            continue
        affected.update(row["ticker"] for row in (first, last) if row)
        kind = "added" if first is None else "removed" if last is None else "corrected"
        changes.append({"txn_id": key, "kind": kind, "before": first, "after": last})

    with localcontext() as ctx:
        # Products of two decimal(18,4) fields need up to 36 digits before accumulation.
        ctx.prec = 40 + len(str(max(len(old), len(new))))
        left, right = _book(before, as_of), _book(after, as_of)

        def total(book):
            return {k: sum((pos[k] for pos in book.values()), ZERO) for k in MONEY}

        return {
            "as_of": as_of.isoformat(),
            "from_version": before.version,
            "to_version": after.version,
            "transactions": changes,
            "positions": [{"ticker": t, **_compare(left[t], right[t])} for t in sorted(affected)],
            "portfolio": _compare(total(left), total(right)),
        }


def _display(report):
    print(
        f"Valuation on {report['as_of']}   ·   transactions "
        f"v{report['from_version']} → v{report['to_version']}"
    )
    if not report["transactions"]:
        print("No effective trade changes.")
    for change in report["transactions"]:
        print(f"{change['txn_id']}   {change['kind']}")
        for field, op in (("before", "-"), ("after", "+")):
            trade = change[field]
            if trade:
                print(
                    f"  {op} {trade['trade_date']}  {trade['side']} {trade['quantity']} "
                    f"{trade['ticker']} @ {trade['price']}"
                )
    print(f"\n{'Portfolio':18} {'Before':>15} {'After':>15} {'Change':>15}")
    for key, row in report["portfolio"].items():
        name = key.replace("_pnl", " P&L").replace("_", " ")
        print(f"{name:18} {row['before']:>15} {row['after']:>15} {row['change']:>15}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data", type=Path, help="existing ledger (default: temporary seed-7 demo)"
    )
    parser.add_argument("--from-version", type=int, help="defaults to the previous version")
    parser.add_argument("--to-version", type=int, help="defaults to the latest version")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2025, 3, 31))
    parser.add_argument("--json", action="store_true", help="include all position-level changes")
    args = parser.parse_args()
    with TemporaryDirectory() as scratch:
        root = args.data or Path(scratch) / "ledger"
        if args.data is None:
            generate(root)
        if not (root / "transactions").is_dir():
            parser.error(f"no transaction table at {root}")
        latest = Ledger.versions(root)
        end = latest if args.to_version is None else args.to_version
        start = end - 1 if args.from_version is None else args.from_version
        if not 0 <= start < end <= latest:
            parser.error(f"versions must satisfy 0 <= from < to <= {latest}")
        try:
            report = revision_impact(Ledger.load(root, start), Ledger.load(root, end), args.as_of)
        except ValueError as exc:
            parser.error(str(exc))
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            _display(report)


if __name__ == "__main__":
    main()
