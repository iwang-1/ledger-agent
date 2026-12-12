import asyncio
import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from conftest import tiny

from ledger_agent.agent import Final, ToolCall, run_agent
from ledger_agent.evals.revision_study import study
from ledger_agent.generate import generate
from ledger_agent.revisions import revision_impact
from ledger_agent.store import Ledger
from ledger_agent.toolbox import MCPToolbox, ToolError

RESULTS = Path(__file__).resolve().parents[1] / "results"
AS_OF = date(2025, 3, 31)
PRICES = {"AAA": {"2025-03-31": "10.11"}, "BBB": {"2025-03-31": "4.01"}}


def compare(first, second):
    return revision_impact(tiny(first, PRICES), replace(tiny(second, PRICES), version=1), AS_OF)


def test_synthetic_backdated_trade_reproduces_example(data_dir, ledger):
    before = Ledger.load(data_dir, 6)
    report = revision_impact(before, ledger, AS_OF)
    assert report == json.loads((RESULTS / "revision_impact.json").read_text())
    assert report["transactions"][0]["txn_id"] == "T9999"
    assert report["positions"][0]["quantity"] == {"before": "0", "after": "25", "change": "25"}
    assert report["portfolio"]["market_value"]["change"] == "2144.25"
    earlier = revision_impact(before, ledger, date(2025, 3, 13))
    assert earlier["transactions"] == [] and earlier["positions"] == []
    assert all(r["change"] == "0.00" for r in earlier["portfolio"].values())


def test_all_version_pairs_and_trading_days_against_independent_reference(data_dir):
    result = study(data_dir)
    assert {"seed": 7, **result} == json.loads((RESULTS / "revision_study.json").read_text())
    assert result["values_checked"] == 7 * 455 * 6 * 3


def test_fifo_lot_change_affects_realized_and_unrealized_pnl():
    trades = [
        ("t1", "2025-03-01", "AAA", "BUY", 2, 8),
        ("t2", "2025-03-03", "AAA", "BUY", 2, 10),
        ("t3", "2025-03-04", "AAA", "SELL", 3, 12),
    ]
    report = compare(trades, trades + [("t4", "2025-03-02", "AAA", "BUY", 1, 9)])
    # Before: sale consumes 2 x 8 and 1 x 10. After: 2 x 8 and 1 x 9.
    assert report["portfolio"]["realized_pnl"] == {
        "before": "10.00",
        "after": "11.00",
        "change": "1.00",
    }
    assert report["portfolio"]["unrealized_pnl"]["change"] == "0.11"
    assert report["portfolio"]["total_pnl"]["change"] == "1.11"


def test_reassigned_ticker_and_removed_trade():
    a = ("a", "2025-03-01", "AAA", "BUY", 2, 7)
    b = ("b", "2025-03-03", "AAA", "BUY", 1, 4)
    c = ("a", "2025-03-01", "BBB", "BUY", 2, 4)
    report = compare([a, b], [c])
    assert [t["kind"] for t in report["transactions"]] == ["corrected", "removed"]
    assert [(p["ticker"], p["quantity"]["change"]) for p in report["positions"]] == [
        ("AAA", "-3"),
        ("BBB", "2"),
    ]
    assert report["portfolio"]["market_value"]["change"] == "-22.31"


def test_closing_position_and_fractional_quantity():
    buy = ("a", "2025-03-01", "AAA", "BUY", "0.0001", "10.0001")
    sell = ("b", "2025-03-02", "AAA", "SELL", "0.0001", "10.0002")
    report = compare([buy], [buy, sell])
    assert report["positions"][0]["quantity"]["change"] == "-0.0001"
    assert report["portfolio"]["market_value"]["after"] == "0.00"
    assert report["portfolio"]["realized_pnl"]["change"] == "0.00000001"


def test_note_only_edits_are_ignored():
    old = tiny([("a", "2025-03-01", "AAA", "BUY", 1, 5)], PRICES)
    new = replace(old, txns=[dict(old.txns[0], note="new text")], version=1)
    assert revision_impact(old, new, AS_OF)["transactions"] == []


def test_reject_bad_version_pairs_dates_and_incomparable_prices(ledger):
    with pytest.raises(ValueError, match="earlier"):
        revision_impact(ledger, ledger, AS_OF)
    with pytest.raises(ValueError, match="identical prices"):
        revision_impact(replace(ledger, version=0, prices={}), ledger, AS_OF)
    for d in (date(2024, 12, 1), date(2027, 1, 1)):
        with pytest.raises(ValueError, match="price|date"):
            revision_impact(replace(ledger, version=0), ledger, d)


def test_ambiguous_ids_and_invalid_trades():
    buy = ("a", "2025-03-01", "AAA", "BUY", 1, 8)
    with pytest.raises(ValueError, match="duplicate"):
        compare([], [buy, buy])
    with pytest.raises(ValueError, match="invalid side"):
        compare([], [("a", "2025-03-01", "AAA", "bad side", 1, 8)])
    with pytest.raises(ValueError, match="oversell"):
        compare([], [("a", "2025-03-01", "AAA", "SELL", 1, 8)])


def test_revision_tool_works_end_to_end_over_mcp(data_dir):
    class Explain:
        def next(self, messages):
            if messages[-1]["role"] == "user":
                return ToolCall("revision_impact", {"as_of": AS_OF.isoformat()})
            report = messages[-1]["result"]
            return Final("Change in market value: " + report["portfolio"]["market_value"]["change"])

    async def run():
        async with MCPToolbox(data_dir, version=7, compare_version=6) as box:
            assert any(t["name"] == "revision_impact" for t in await box.specs())
            with pytest.raises(ToolError):
                await box.call("revision_impact", {"as_of": "2028-01-01"})
            return await run_agent("What changed on 2025-03-31?", Explain(), box)

    answer = asyncio.run(run())
    assert answer.answer.endswith("2144.25")
    assert not answer.abstained and answer.rejections == 0
    assert answer.tool_results == [json.loads((RESULTS / "revision_impact.json").read_text())]


def test_demo_generator_refuses_to_replace_existing_data(tmp_path):
    marker = tmp_path / "notes.md"
    marker.write_text("keep me")
    with pytest.raises(FileExistsError, match="new or empty"):
        generate(tmp_path)
    assert marker.read_text() == "keep me"
