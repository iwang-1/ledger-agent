"""The runtime cross-check against the independent reference."""
import asyncio
import copy
from datetime import date

import pytest

from ledger_agent.agent import Final, ToolCall, run_agent
from ledger_agent.crosscheck import Crosscheck
from ledger_agent.evals.reference import Reference
from ledger_agent.store import Ledger
from ledger_agent.toolbox import LocalToolbox
from ledger_agent.tools import LifoTools, StrictAsOfTools, Tools

DATES = ["2025-03-14", "2025-03-31", "2025-06-30", "2025-12-31", "2026-02-26", "2026-06-30", "2026-09-30"]


@pytest.fixture(scope="module")
def parts(data_dir):
    led = Ledger.load(data_dir)
    trade_days = sorted({r["trade_date"].isoformat() for r in led.txns})[::6]
    return led, Crosscheck(Reference(data_dir)), DATES + trade_days


def calls(tools, dates):
    for d in dates:
        D = date.fromisoformat(d)
        yield "positions", {"as_of": d}, tools.positions(D)
        yield "pnl", {"as_of": d}, tools.pnl(D)
        yield "allocation", {"as_of": d}, tools.allocation(D)
        for t in ("ALPH", "ECHO", "GOLF"):
            yield "cost_basis", {"ticker": t, "as_of": d}, tools.cost_basis(t, D)
            yield "pnl", {"ticker": t, "as_of": d}, tools.pnl(D, t)


def test_correct_tools_never_disagree_with_the_reference(parts):
    led, cc, dates = parts
    tools = Tools(led)
    n = 0
    for name, args, res in calls(tools, dates):
        assert cc.check(name, args, res) == [], (name, args)
        n += 1
    assert cc.check("twr", {"start": "2025-03-31", "end": "2026-06-30"}, tools.twr(date(2025, 3, 31), date(2026, 6, 30))) == []
    assert cc.check("trades", {"start": "2025-01-01", "end": "2026-09-30"}, tools.trades(date(2025, 1, 1), date(2026, 9, 30))) == []
    assert cc.check("securities", {}, tools.securities()) == []
    assert cc.check("calc", {}, tools.calc("pct", "5", "20")) == [] and n > 100


@pytest.mark.parametrize("wrong", [LifoTools, StrictAsOfTools])
def test_wrong_tools_are_flagged_exactly_when_their_numbers_differ(parts, wrong):
    """Property over every call: flagged if and only if the wrong tool's result differs from the correct one."""
    led, cc, dates = parts
    good, bad = list(calls(Tools(led), dates)), list(calls(wrong(led), dates))
    differing = 0
    for (name, args, ok), (_, _, res) in zip(good, bad, strict=True):
        flagged = bool(cc.check(name, args, res))
        assert flagged == (res != ok), (name, args)
        differing += flagged
    assert differing > 0   # the grid contains calls on which this wrong tool is actually wrong


def test_each_tampered_field_is_flagged(parts):
    led, cc, _ = parts
    t = Tools(led)
    d = date(2026, 6, 30)
    cases = [("positions", {"as_of": "2026-06-30"}, t.positions(d), lambda r: r["positions"][0].update(quantity="1")),
             ("positions", {"as_of": "2026-06-30"}, t.positions(d), lambda r: r.update(total_market_value="1.00")),
             ("positions", {"as_of": "2026-06-30"}, t.positions(d), lambda r: r["positions"].pop()),
             ("cost_basis", {"ticker": "ALPH", "as_of": "2026-06-30"}, t.cost_basis("ALPH", d), lambda r: r.update(cost_basis="1.00")),
             ("pnl", {"as_of": "2026-06-30"}, t.pnl(d), lambda r: r.update(realized_pnl="0.00")),
             ("pnl", {"as_of": "2026-06-30"}, t.pnl(d), lambda r: r.update(unrealized_pnl="0.00")),
             ("allocation", {"as_of": "2026-06-30"}, t.allocation(d), lambda r: r["classes"][0].update(weight_pct="99.00")),
             ("twr", {"start": "2025-06-30", "end": "2026-06-30"}, t.twr(date(2025, 6, 30), d), lambda r: r.update(twr_pct="0.00")),
             ("trades", {"start": "2025-01-01", "end": "2026-06-30"}, t.trades(date(2025, 1, 1), d), lambda r: r["trades"].pop()),
             ("securities", {}, t.securities(), lambda r: r["securities"][0].update(asset_class="Real Assets")),
             ("calc", {}, t.calc("add", "1", "2"), lambda r: r.update(result="4"))]
    for name, args, res, tamper in cases:
        assert cc.check(name, args, res) == []
        bad = copy.deepcopy(res)
        tamper(bad)
        assert cc.check(name, args, bad), name


def test_unverifiable_results_fail_closed(parts):
    _, cc, _ = parts
    assert "could not be verified" in cc.check("pnl", {"as_of": "2026-06-30"}, {})[0]
    assert "could not be verified" in cc.check("positions", {"as_of": "2026-06-30"}, {"positions": [{"ticker": "ALPH"}]})[0]
    assert cc.check("no_such_tool", {}, {})


def test_agent_withholds_a_result_that_fails_the_check(parts):
    """With LIFO tools the model never sees the wrong figure, and cannot state it: the guard has no evidence."""
    led, cc, _ = parts
    box, q = LocalToolbox(LifoTools(led)), "What was the realized P&L of the portfolio through 2026-02-26?"

    class Greedy:
        def next(self, msgs):
            if not any(m["role"] == "tool" for m in msgs):
                return ToolCall("pnl", {"as_of": "2026-02-26"})
            tool = [m for m in msgs if m["role"] == "tool"][-1]
            assert "error" in tool and "withheld" in tool["error"] and "$" not in tool["error"]
            return Final("I cannot give a verified figure for that.")
    r = asyncio.run(run_agent(q, Greedy(), box, verifier=cc.check))
    assert r.tool_results == [] and r.disagreements and r.disagreements[0][0].startswith("realized_pnl")
    assert not r.abstained and "cannot" in r.answer

    wrong = LifoTools(led).pnl(date(2026, 2, 26))["realized_pnl"]
    assert wrong != Tools(led).pnl(date(2026, 2, 26))["realized_pnl"]

    class Quotes:
        def next(self, msgs):
            return ToolCall("pnl", {"as_of": "2026-02-26"}) if not any(m["role"] == "tool" for m in msgs) \
                else Final(f"The realized P&L was {wrong}.")
    assert asyncio.run(run_agent(q, Quotes(), box, verifier=cc.check)).abstained
    unverified = asyncio.run(run_agent(q, Quotes(), box))
    assert not unverified.abstained and unverified.disagreements == []   # without the check the wrong figure ships
