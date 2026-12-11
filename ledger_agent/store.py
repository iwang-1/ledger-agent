"""Delta Lake ledger store: three tables (securities, transactions, prices), local files."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

DEC = pa.decimal128(18, 4)
SCHEMAS = {
    "securities": pa.schema([("ticker", pa.string()), ("name", pa.string()),
                             ("asset_class", pa.string())]),
    "transactions": pa.schema([("txn_id", pa.string()), ("trade_date", pa.date32()),
                               ("ticker", pa.string()), ("side", pa.string()),
                               ("quantity", DEC), ("price", DEC), ("note", pa.string())]),
    "prices": pa.schema([("date", pa.date32()), ("ticker", pa.string()), ("close", DEC)]),
}


def append(root: str | Path, table: str, rows: list[dict], mode: str = "append") -> None:
    """Write rows as one Delta commit (one new table version)."""
    data = pa.Table.from_pylist(rows, schema=SCHEMAS[table])
    write_deltalake(str(Path(root) / table), data, mode=mode)


@dataclass(frozen=True)
class Ledger:
    """In-memory snapshot of the three tables at one Delta version of `transactions`."""
    securities: dict[str, str]                       # ticker -> asset class
    txns: list[dict]                                  # sorted by (trade_date, txn_id)
    prices: dict[str, list[tuple[date, Decimal]]]     # ticker -> sorted (date, close)
    version: int
    names: dict[str, str] = field(default_factory=dict)  # ticker -> fund name (free text)

    @staticmethod
    def load(root: str | Path, version: int | None = None) -> Ledger:
        """`version` time-travels the transactions table (None = latest)."""
        root = Path(root)
        tx = DeltaTable(str(root / "transactions"), version=version)
        txns = sorted(tx.to_pyarrow_table().to_pylist(),
                      key=lambda r: (r["trade_date"], r["txn_id"]))
        rows = DeltaTable(str(root / "securities")).to_pyarrow_table().to_pylist()
        sec = {r["ticker"]: r["asset_class"] for r in rows}
        prices: dict[str, list] = {t: [] for t in sec}
        for r in DeltaTable(str(root / "prices")).to_pyarrow_table().to_pylist():
            prices[r["ticker"]].append((r["date"], r["close"]))
        for v in prices.values():
            v.sort()
        return Ledger(sec, txns, prices, tx.version(), {r["ticker"]: r["name"] for r in rows})

    @staticmethod
    def versions(root: str | Path) -> int:
        return DeltaTable(str(Path(root) / "transactions")).version()
