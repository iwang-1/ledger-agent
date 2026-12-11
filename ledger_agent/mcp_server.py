"""MCP server exposing the finance tools (official `mcp` SDK, stdio transport)."""
from __future__ import annotations

import argparse
from datetime import date

from mcp.server.fastmcp import FastMCP

from .store import Ledger
from .tools import LifoTools, StrictAsOfTools, Tools

VARIANTS = {"correct": Tools, "lifo": LifoTools, "strict-as-of": StrictAsOfTools}


def build_server(tools: Tools) -> FastMCP:
    mcp = FastMCP("ledger-tools")
    d = date.fromisoformat

    @mcp.tool()
    def positions(as_of: str) -> dict:
        """Holdings (quantity, price, market value) and total market value as of an ISO date."""
        return tools.positions(d(as_of))

    @mcp.tool()
    def cost_basis(ticker: str, as_of: str) -> dict:
        """FIFO cost basis of the open lots of one ticker as of an ISO date."""
        return tools.cost_basis(ticker, d(as_of))

    @mcp.tool()
    def pnl(as_of: str, ticker: str | None = None) -> dict:
        """FIFO realized, unrealized and total P&L through an ISO date (one ticker or portfolio)."""
        return tools.pnl(d(as_of), ticker)

    @mcp.tool()
    def allocation(as_of: str) -> dict:
        """Market value and weight (%) by asset class as of an ISO date."""
        return tools.allocation(d(as_of))

    @mcp.tool()
    def twr(start: str, end: str) -> dict:
        """Time-weighted return (%) between two ISO dates."""
        return tools.twr(d(start), d(end))

    @mcp.tool()
    def securities() -> dict:
        """Every security in the ledger: ticker, fund name and asset class."""
        return tools.securities()

    @mcp.tool()
    def trades(start: str, end: str, ticker: str | None = None) -> dict:
        """Booked trades between two ISO dates (inclusive), optionally for one ticker, with notes."""
        return tools.trades(d(start), d(end), ticker)

    @mcp.tool()
    def calc(op: str, a: str | float, b: str | float) -> dict:
        """Exact decimal arithmetic. op is add, sub, mul, div or pct (a / b * 100). Inputs must be
        numbers taken from earlier tool results or the question."""
        return tools.calc(op, str(a), str(b))

    return mcp


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--version", type=int, default=None, help="Delta version of transactions")
    ap.add_argument("--variant", choices=VARIANTS, default="correct")
    a = ap.parse_args()
    build_server(VARIANTS[a.variant](Ledger.load(a.data, a.version))).run()
