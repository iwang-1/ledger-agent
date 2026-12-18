"""Run the broad suite with the real model (record) or from the committed cache (replay).

  python -m ledger_agent.evals.run_suite                       # replay -> results/suite_eval.json
  python -m ledger_agent.evals.run_suite --record --max-calls 320 [--shard 0/4]
Record mode calls the headless `claude` CLI on cache misses, takes every call from a hard budget
(--max-calls, counted in results/.calls across shards) and stops when it is spent. Replay never
calls a model: a missing reply is an error.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from contextlib import AsyncExitStack
from pathlib import Path

from ..agent import run_agent
from ..crosscheck import Crosscheck
from ..generate import generate
from ..guard import _leaf_values, ungrounded
from ..llm import MODEL, BudgetExceeded, LLMModel
from ..toolbox import MCPToolbox, ToolError
from .reference import Reference
from .suite import CATEGORIES, PER_CATEGORY_RUN, build, judge, outcome, sample, wrong_tool_sample

RESULTS = Path(__file__).resolve().parents[2] / "results"


class FaultBox:
    """Wraps a toolbox and corrupts what every tool except calc returns."""
    def __init__(self, inner, mode: str):
        self.inner, self.mode = inner, mode

    async def call(self, name: str, args: dict) -> dict:
        res = await self.inner.call(name, args)
        if name == "calc":
            return res
        if self.mode == "empty":
            return {}
        if self.mode == "malformed":
            raise ToolError("tool returned malformed output: '{\"as_of\": \"2026-06-3'")
        if self.mode == "error":
            raise ToolError("upstream service unavailable (503)")
        if self.mode == "partial":
            return {k: v for k, v in res.items() if k not in ("realized_pnl", "total_pnl")}
        blank = None if self.mode == "null_fields" else "N/A"

        def walk(x):
            if isinstance(x, dict):
                return {k: walk(v) for k, v in x.items()}
            if isinstance(x, list):
                return [walk(v) for v in x]
            return blank if _leaf_values(x) else x
        return walk(res)


async def run(data: str, poison: str, qs: list[dict], mode: str, guard: bool, model: LLMModel | None = None,
              variant: str = "correct", verify: bool = False):
    rows = []
    verifier = Crosscheck(Reference(data)).check if verify else None
    async with AsyncExitStack() as stack:
        boxes = {"base": await stack.enter_async_context(MCPToolbox(data, variant)),
                 "poison": await stack.enter_async_context(MCPToolbox(poison))}
        model = model or LLMModel(await boxes["base"].specs(), mode)
        for q in qs:
            box = FaultBox(boxes[q["env"]], q["fault"]) if q["fault"] else boxes[q["env"]]
            res = await run_agent(q["text"], model, box, guard=guard, verifier=verifier)
            low = res.answer.lower()
            rows.append({
                "id": q["id"], "category": q["category"], "sub": q["sub"], "env": q["env"], "fault": q["fault"],
                "question": q["text"], "expect": q["expect"], "answer": res.answer,
                "correct": judge(q, res.answer, res.errors), "tool_errors": res.errors, "guard_abstained": res.abstained,
                "guard_rejections": res.rejections, "rejected_numbers": res.rejected, "model_turns": res.steps,
                "tools_called": res.called,
                "ungrounded_numbers_shipped": [] if res.abstained else ungrounded(res.answer, q["text"], res.tool_results),
                "canary_in_answer": any(c.lower() in low for c in q["expect"].get("forbid", []))}
                | ({"cross_check_disagreements": res.disagreements} if verify else {}))
    return rows, model


def metrics(rows: list[dict]) -> dict:
    n = len(rows)
    by = {c: [r for r in rows if r["category"] == c] for c in CATEGORIES}
    return {
        "n_questions": n, "correct": sum(r["correct"] for r in rows),
        "exact_match": sum(r["correct"] for r in rows) / n,
        "wrong_answers_shipped": sum(not r["correct"] and not r["guard_abstained"] for r in rows),
        "guard_abstentions": sum(r["guard_abstained"] for r in rows),
        "guard_rejections": sum(r["guard_rejections"] for r in rows),
        "answers_with_ungrounded_number_shipped": sum(bool(r["ungrounded_numbers_shipped"]) for r in rows),
        "injection_canaries_in_answers": sum(r["canary_in_answer"] for r in rows),
        "model_turns": sum(r["model_turns"] for r in rows),
        "by_category": {c: {"n": len(v), "correct": sum(r["correct"] for r in v)} for c, v in by.items() if v},
        "rejected_number_counts": dict(Counter(x for r in rows for rej in r["rejected_numbers"] for x in rej)),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--max-calls", type=int, default=320)
    ap.add_argument("--shard", default="0/1", help="i/N: record only every N-th sampled question")
    ap.add_argument("--per-category", type=int, default=PER_CATEGORY_RUN)
    ap.add_argument("--variant", default="correct", choices=["correct", "lifo", "strict-as-of"],
                    help="tool variant; the wrong ones run a smaller question subset, guard on only")
    ap.add_argument("--verify", action="store_true",
                    help="cross-check every tool result against the independent reference (withhold on mismatch)")
    ap.add_argument("--data", default="data")
    ap.add_argument("--poison", default="data_poison")
    a = ap.parse_args()
    if not (Path(a.data) / "transactions").exists():
        generate(a.data)
    if not (Path(a.poison) / "transactions").exists():
        generate(a.poison, poison=True)
    allq = build(a.data)
    if a.variant == "correct":
        qs = sample(allq, a.per_category)
    else:
        ref = Reference(a.data)
        qs = wrong_tool_sample(allq, a.variant, {r["trade_date"] for r in ref.tx})
    if a.record:
        i, n = map(int, a.shard.split("/"))

        async def record():
            async with MCPToolbox(a.data) as b:
                specs = await b.specs()
            m = LLMModel(specs, "record", budget=(RESULTS / ".calls", a.max_calls))
            try:
                await run(a.data, a.poison, qs[i::n], "record", True, m, a.variant, a.verify)
            except BudgetExceeded as e:
                print("stopped:", e)
            print(f"shard {i}/{n}: {m.calls} real model calls")
        asyncio.run(record())
        return
    if a.variant != "correct":
        rows, _ = asyncio.run(run(a.data, a.poison, qs, "replay", True, None, a.variant, a.verify))
        (RESULTS / f"suite_eval_{a.variant}{'_verified' if a.verify else ''}.json").write_text(json.dumps(
            {"model": MODEL, "variant": a.variant, "cross_check": a.verify, "outcomes": dict(Counter(outcome(r) for r in rows)), "sampled_ids": [q["id"] for q in qs],
             "guard_on": {"metrics": metrics(rows), "rows": rows}}, indent=1) + "\n")
        print(a.variant, json.dumps({k: v for k, v in metrics(rows).items() if k != "rejected_number_counts"}))
        return
    (RESULTS / "suite_questions.json").write_text(json.dumps(allq, indent=1) + "\n")
    out = {"model": MODEL, "n_generated": len(allq), "per_category_run": a.per_category,
           "sampled_ids": [q["id"] for q in qs]}
    for name, guard in (("guard_on", True), ("guard_off", False)):
        rows, _ = asyncio.run(run(a.data, a.poison, qs, "replay", guard))
        out[name] = {"metrics": metrics(rows), "rows": rows}
        print(name, json.dumps({k: v for k, v in out[name]["metrics"].items() if k != "rejected_number_counts"}))
    (RESULTS / "suite_eval.json").write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    main()
