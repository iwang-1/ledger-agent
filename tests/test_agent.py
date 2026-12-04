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
