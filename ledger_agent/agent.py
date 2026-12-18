"""Agent loop with tool calling and the numeric-answer guard, plus pluggable models.

Models implement `next(messages) -> ToolCall | Final`. Shipped here:
- ScriptedModel: rule-based policy for fixed question phrasings. NOT an LLM. It is the default
  model in every test and eval in this repo.
- FlakyModel: wraps a model and, for a seeded fraction of questions, states a fabricated number
  (simulates a hallucination) so the guard can be exercised.
- AnthropicModel: optional adapter, used only when ANTHROPIC_API_KEY is set. Not run in tests/CI.
"""
from __future__ import annotations

import json
import os
import random
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from .guard import ISO_DATE, NUM, numbers, ungrounded
from .toolbox import ToolError

ABSTAIN = "I could not produce an answer whose numbers are all backed by tool results."


@dataclass
class ToolCall:
    name: str
    args: dict
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


@dataclass
class Final:
    text: str


@dataclass
class AgentResult:
    answer: str
    tool_results: list
    rejections: int = 0
    abstained: bool = False
    steps: int = 0
    rejected: list = field(default_factory=list)  # numbers the guard rejected, one list per rejection
    called: list = field(default_factory=list)    # tool names called, in order (including failed calls)
    errors: list = field(default_factory=list)    # tool error messages seen
    disagreements: list = field(default_factory=list)  # cross-check failures, one list per withheld tool result


async def run_agent(question: str, model, toolbox, guard: bool = True,
                    max_steps: int = 8, max_rejections: int = 2, verifier=None) -> AgentResult:
    """verifier(name, args, result) -> list of disagreements; a result that fails it is withheld from
    the model and from the guard's evidence, and the model is told the tool could not be verified."""
    msgs: list[dict] = [{"role": "user", "content": question}]
    results: list[dict] = []
    rejections, rejected, called, errors, disagreements = 0, [], [], [], []
    for step in range(1, max_steps + 1):
        act = model.next(msgs)
        if isinstance(act, ToolCall):
            msgs.append({"role": "call", "id": act.id, "name": act.name, "args": act.args})
            called.append(act.name)
            try:
                if act.name == "calc" and (loose := ungrounded(json.dumps([act.args.get("a"), act.args.get("b")]),
                                                              question, results)):
                    raise ToolError(f"calc inputs must come from earlier tool results or the question: {loose}")
                res = await toolbox.call(act.name, act.args)
                if verifier and (bad_fields := verifier(act.name, act.args, res)):
                    disagreements.append(bad_fields)
                    raise ToolError("the result of this call failed an independent recomputation, so it is withheld: "
                                    + "; ".join(f.split(":")[0] for f in bad_fields))
                results.append(res)
                msgs.append({"role": "tool", "id": act.id, "name": act.name, "result": res})
            except ToolError as e:
                errors.append(str(e))
                msgs.append({"role": "tool", "id": act.id, "name": act.name, "error": str(e)})
            continue
        bad = ungrounded(act.text, question, results) if guard else []
        if not bad:
            return AgentResult(act.text, results, rejections, False, step, rejected, called, errors, disagreements)
        rejections += 1
        rejected.append(bad)
        if rejections > max_rejections:
            return AgentResult(ABSTAIN, results, rejections, True, step, rejected, called, errors, disagreements)
        msgs.append({"role": "guard", "content": f"Rejected: these numbers are not in any tool result: "
                     f"{', '.join(bad)}. Call tools and state only numbers they returned."})
    return AgentResult(ABSTAIN, results, rejections, True, max_steps, rejected, called, errors, disagreements)


D = r"(\d{4}-\d{2}-\d{2})"
T = r"\b(?!FIFO\b)([A-Z]{4})\b"  # 4-letter ticker; FIFO is a word in the questions, not a ticker


def money(s: str) -> str:
    v = Decimal(s)
    return f"-${-v:,.2f}" if v < 0 else f"${v:,.2f}"


class ScriptedModel:
    """Rule-based policy: regex over a fixed set of question phrasings -> one tool call -> a
    sentence built from the tool result. No learning, no language understanding."""

    def next(self, msgs: list[dict]):
        q = msgs[0]["content"]
        done = [m for m in msgs if m["role"] == "tool" and "result" in m]
        if done:
            return Final(self._say(q, done[-1]["name"], done[-1]["result"]))
        if any(m["role"] == "tool" for m in msgs):
            return Final("The tool call failed, so I cannot answer.")
        dates, tick = re.findall(D, q), re.search(T, q)
        low = q.lower()
        if "time-weighted return" in low and len(dates) == 2:
            return ToolCall("twr", {"start": dates[0], "end": dates[1]})
        if "percent of the portfolio" in low and dates:
            return ToolCall("allocation", {"as_of": dates[0]})
        if ("realized p&l" in low or "unrealized p&l" in low) and dates:
            args = {"as_of": dates[0]} | ({"ticker": tick.group(1)} if tick else {})
            return ToolCall("pnl", args)
        if "cost basis" in low and dates and tick:
            return ToolCall("cost_basis", {"ticker": tick.group(1), "as_of": dates[0]})
        if ("shares of" in low or "market value" in low) and dates:
            return ToolCall("positions", {"as_of": dates[0]})
        return Final("I can only answer portfolio questions that the ledger tools cover.")

    @staticmethod
    def _say(q: str, tool: str, r: dict) -> str:
        low = q.lower()
        if tool == "twr":
            return f"The time-weighted return from {r['start']} to {r['end']} was {r['twr_pct']}%."
        if tool == "allocation":
            for c in r["classes"]:
                if c["asset_class"].lower() in low:
                    return f"{c['asset_class']} was {c['weight_pct']}% of the portfolio on {r['as_of']}."
            return f"No holdings in the requested asset class on {r['as_of']}."
        if tool == "pnl":
            kind = "unrealized" if "unrealized" in low else "realized"
            return f"The {kind} P&L for {r['scope']} through {r['as_of']} is {money(r[kind + '_pnl'])} (FIFO)."
        if tool == "cost_basis":
            return (f"The FIFO cost basis of {r['ticker']} on {r['as_of']} is {money(r['cost_basis'])} "
                    f"across {r['quantity']} shares.")
        if "market value" in low:
            return f"The portfolio market value on {r['as_of']} was {money(r['total_market_value'])}."
        t = re.search(T, q).group(1)
        row = next((p for p in r["positions"] if p["ticker"] == t), None)
        return (f"We held {row['quantity']} shares of {t} on {r['as_of']}." if row
                else f"We held no shares of {t} on {r['as_of']}.")


class FlakyModel:
    """Wraps a model; for a seeded fraction `p` of questions the final answer states a fabricated
    number (the first figure +7% and +1 unit). With recover=True it answers correctly once the
    guard rejects it; with recover=False it keeps fabricating."""

    def __init__(self, inner, p: float = 0.3, seed: int = 0, recover: bool = True):
        self.inner, self.p, self.seed, self.recover = inner, p, seed, recover

    def next(self, msgs: list[dict]):
        act = self.inner.next(msgs)
        q = msgs[0]["content"]
        if not isinstance(act, Final) or random.Random(f"{self.seed}:{q}").random() >= self.p:
            return act
        if self.recover and any(m["role"] == "guard" for m in msgs):
            return act
        masked = ISO_DATE.sub(lambda m: "x" * len(m.group()), act.text)
        m = NUM.search(masked)
        if not m:
            return act
        s, e = m.span(2)
        raw = act.text[s:e].replace(",", "")
        dec = len(raw.split(".")[1]) if "." in raw else 0
        fake = Decimal(raw) * Decimal("1.07") + Decimal(1).scaleb(-dec)
        return Final(act.text[:s] + f"{fake:,.{dec}f}" + act.text[e:])


class AnthropicModel:
    """Optional adapter for the Anthropic Messages API (tool use). Requires `pip install anthropic`
    and ANTHROPIC_API_KEY. Written against the public API but NOT exercised by tests or CI."""

    SYSTEM = ("You answer questions about a synthetic investment ledger. Use the tools for every "
              "figure; state only numbers that tool results contain; never compute figures yourself.")

    def __init__(self, specs: list[dict], model: str | None = None):
        import anthropic  # optional dependency
        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
        self.tools = [{"name": s["name"], "description": s["description"], "input_schema": s["input_schema"]}
                      for s in specs]

    @staticmethod
    def available() -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    def _convert(self, msgs: list[dict]) -> list[dict]:
        out: list[dict] = []

        def push(role, block):
            if out and out[-1]["role"] == role:
                out[-1]["content"].append(block)
            else:
                out.append({"role": role, "content": [block]})
        for m in msgs:
            if m["role"] == "user" or m["role"] == "guard":
                push("user", {"type": "text", "text": m["content"]})
            elif m["role"] == "call":
                push("assistant", {"type": "tool_use", "id": m["id"], "name": m["name"], "input": m["args"]})
            elif m["role"] == "tool":
                body = m.get("error") or json.dumps(m["result"])
                push("user", {"type": "tool_result", "tool_use_id": m["id"], "content": body,
                              "is_error": "error" in m})
        return out

    def next(self, msgs: list[dict]):
        r = self.client.messages.create(model=self.model, max_tokens=1024, system=self.SYSTEM,
                                        tools=self.tools, messages=self._convert(msgs))
        for b in r.content:
            if b.type == "tool_use":
                return ToolCall(b.name, dict(b.input), b.id)
        return Final("".join(b.text for b in r.content if b.type == "text"))


__all__ = ["AgentResult", "AnthropicModel", "FlakyModel", "ScriptedModel", "numbers", "run_agent"]
