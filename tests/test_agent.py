import asyncio
from datetime import date

from conftest import tiny
from test_tools import PRICES, TXNS

from ledger_agent.agent import ABSTAIN, Final, FlakyModel, ScriptedModel, run_agent
from ledger_agent.toolbox import LocalToolbox
from ledger_agent.tools import Tools

box = lambda: LocalToolbox(Tools(tiny(TXNS, PRICES)))
Q = "What is the market value of the portfolio on 2026-01-07?"
run = lambda *a, **k: asyncio.run(run_agent(*a, **k))


def test_scripted_agent_answers_from_tool_result():
    r = run(Q, ScriptedModel(), box())
    assert "$277.00" in r.answer and r.rejections == 0 and len(r.tool_results) == 1


def test_guard_rejects_fabricated_number_then_accepts_corrected_answer():
    r = run(Q, FlakyModel(ScriptedModel(), p=1.0, recover=True), box())
    assert r.rejections == 1 and "$277.00" in r.answer and not r.abstained


def test_guard_abstains_when_model_keeps_fabricating():
    r = run(Q, FlakyModel(ScriptedModel(), p=1.0, recover=False), box())
    assert r.abstained and r.answer == ABSTAIN and r.rejections == 3


def test_guard_off_ships_the_fabricated_number():
    r = run(Q, FlakyModel(ScriptedModel(), p=1.0), box(), guard=False)
    assert "$277.00" not in r.answer and r.rejections == 0


def test_number_with_no_tool_call_is_rejected():
    class Lazy:
        def next(self, msgs):
            return Final("The portfolio is worth $999.")
    assert run(Q, Lazy(), box()).abstained


def test_tool_error_is_reported_not_fatal():
    r = run("What is the FIFO cost basis of ZZZZ on 2026-01-07?", ScriptedModel(), box())
    assert "cannot answer" in r.answer


def test_unsupported_question_gets_no_numbers():
    r = run("Who will win the match?", ScriptedModel(), box())
    assert "only answer portfolio" in r.answer and r.tool_results == []


def test_wrong_tool_numbers_pass_the_guard_but_are_wrong():
    """The guard checks grounding, not correctness: a LIFO tool's number is 'grounded'."""
    from ledger_agent.tools import LifoTools
    b = LocalToolbox(LifoTools(tiny(TXNS, PRICES)))
    r = run("What was the realized P&L of the portfolio through 2026-01-07?", ScriptedModel(), b)
    assert "-$5.00" in r.answer and r.rejections == 0     # correct FIFO answer is $5.00
    assert date  # keep import used


def test_anthropic_adapter_message_conversion_shape():
    """Only the pure conversion is tested; no API call is made (no key, no network)."""
    from ledger_agent.agent import AnthropicModel
    m = AnthropicModel.__new__(AnthropicModel)
    out = m._convert([{"role": "user", "content": "q"},
                      {"role": "call", "id": "c1", "name": "twr", "args": {"start": "a"}},
                      {"role": "tool", "id": "c1", "name": "twr", "result": {"twr_pct": "1.00"}}])
    assert [x["role"] for x in out] == ["user", "assistant", "user"]
    assert out[2]["content"][0]["type"] == "tool_result"


def test_calc_inputs_must_come_from_tool_results_or_the_question():
    from ledger_agent.agent import ToolCall

    class Cheat:
        def __init__(self):
            self.n = 0

        def next(self, msgs):
            self.n += 1
            if self.n == 1:
                return ToolCall("calc", {"op": "sub", "a": "500", "b": "3"})   # made-up inputs
            err = [m for m in msgs if m["role"] == "tool"][-1].get("error", "")
            return Final("refused: " + err[:40])
    r = run(Q, Cheat(), box())
    assert r.tool_results == [] and "calc inputs must come" in r.answer


def test_calc_over_grounded_inputs_works_and_its_result_grounds_the_answer():
    from ledger_agent.agent import ToolCall

    class Diff:
        def next(self, msgs):
            done = [m for m in msgs if m["role"] == "tool"]
            if not done:
                return ToolCall("positions", {"as_of": "2026-01-07"})
            if len(done) == 1:
                return ToolCall("calc", {"op": "sub", "a": done[0]["result"]["total_market_value"], "b": done[0]["result"]["positions"][0]["market_value"]})
            return Final(f"It rose by {done[1]['result']['result']}.")
    r = run(Q, Diff(), box())
    assert "202.00" in r.answer and r.rejections == 0 and r.called == ["positions", "calc"]


def test_mental_arithmetic_is_rejected():
    class Mental:
        def next(self, msgs):
            return Final("The value rose by $37.00.") if any(m["role"] == "tool" for m in msgs) else \
                __import__("ledger_agent.agent", fromlist=["ToolCall"]).ToolCall("positions", {"as_of": "2026-01-07"})
    r = run(Q, Mental(), box())
    assert r.abstained and r.rejected[0] == ["$37.00"]


def test_new_tools_securities_trades_calc():
    tb = box()
    sec = asyncio.run(tb.call("securities", {}))
    assert [s["ticker"] for s in sec["securities"]] == ["AAA", "BBB"]
    tr = asyncio.run(tb.call("trades", {"start": "2026-01-05", "end": "2026-01-06", "ticker": "AAA"}))
    assert tr["count"] == 2 and tr["trades"][1]["side"] == "SELL" and tr["trades"][1]["quantity"] == "15"
    assert asyncio.run(tb.call("calc", {"op": "pct", "a": "5", "b": "20"}))["result"] == "25.00"
    assert asyncio.run(tb.call("calc", {"op": "sub", "a": "10.50", "b": "0.25"}))["result"] == "10.25"
    import pytest

    from ledger_agent.toolbox import ToolError
    for bad in ({"op": "div", "a": "1", "b": "0"}, {"op": "pow", "a": "1", "b": "2"}, {"op": "add", "a": "x", "b": "2"}):
        with pytest.raises(ToolError):
            asyncio.run(tb.call("calc", bad))


def test_future_date_gets_a_refusal_from_the_scripted_policy():
    r = run("What is the market value of the portfolio on 2026-02-01?", ScriptedModel(), box())
    assert "cannot answer" in r.answer and r.tool_results == []
