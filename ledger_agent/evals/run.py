"""Run the eval set against agent/tool variants, score against the independent reference, and log every run to MLflow (local file store)."""
from __future__ import annotations

import argparse
import asyncio
from decimal import Decimal
from pathlib import Path

import mlflow

from ..agent import FlakyModel, ScriptedModel, run_agent
from ..generate import generate
from ..guard import numbers, ungrounded
from ..llm import MODEL, LLMModel
from ..store import Ledger
from ..toolbox import MCPToolbox
from .questions import QUESTIONS
from .reference import Reference, truth

# name -> (tool variant, model factory, guard on).
VARIANTS = {
    "baseline": ("correct", lambda: ScriptedModel(), True),
    "wrong-tools-lifo": ("lifo", lambda: ScriptedModel(), True),
    "wrong-tools-strict-as-of": ("strict-as-of", lambda: ScriptedModel(), True),
    "flaky-model-guard-on": ("correct", lambda: FlakyModel(ScriptedModel(), 0.3, 0, True), True),
    "flaky-model-guard-off": ("correct", lambda: FlakyModel(ScriptedModel(), 0.3, 0, True), False),
    "flaky-no-recover-guard-on": ("correct", lambda: FlakyModel(ScriptedModel(), 0.3, 0, False), True),
}
LLM_VARIANTS = {"llm-guard-on": True, "llm-guard-off": False}  # real model; see run_llm.py


def matches(answer: str, expected: Decimal, tol: Decimal) -> bool:
    return any(abs(v - expected) <= tol for _, v, _ in numbers(answer))


async def evaluate(data: str, variant: str, llm_mode: str = "replay") -> dict:
    llm = variant in LLM_VARIANTS
    tools_variant, make_model, guard = ("correct", None, LLM_VARIANTS[variant]) if llm else VARIANTS[variant]
    ref, rows = Reference(data), []
    async with MCPToolbox(data, tools_variant) as box:
        if llm:
            model = LLMModel(await box.specs(), llm_mode)
            make_model = lambda: model
        for kind, text, params in QUESTIONS:
            exp, tol = truth(ref, kind, params)
            res = await run_agent(text, make_model(), box, guard=guard)
            ok = (not res.abstained) and matches(res.answer, exp, tol)
            rows.append({"question": text, "kind": kind, "expected": str(exp), "tolerance": str(tol),
                         "answer": res.answer, "correct": ok, "abstained": res.abstained,
                         "guard_rejections": res.rejections, "model_turns": res.steps,
                         "ungrounded_numbers_shipped": [] if res.abstained else
                         ungrounded(res.answer, text, res.tool_results)})
    n = len(rows)
    metrics = {
        "n_questions": n,
        "exact_match_accuracy": sum(r["correct"] for r in rows) / n,
        "correct": sum(r["correct"] for r in rows),
        "wrong_answers_shipped": sum((not r["correct"]) and not r["abstained"] for r in rows),
        "abstentions": sum(r["abstained"] for r in rows),
        "guard_rejections": sum(r["guard_rejections"] for r in rows),
        "ungrounded_answers_shipped": sum(bool(r["ungrounded_numbers_shipped"]) for r in rows),
        "model_turns": sum(r["model_turns"] for r in rows),
    }
    if llm:
        metrics["real_model_calls_this_run"] = model.calls
    return {"variant": variant, "metrics": metrics, "rows": rows,
            "params": {"variant": variant, "tools": tools_variant, "guard": guard,
                       "model": MODEL if llm else "scripted-policy (no LLM)" + (" + fabrication injector" if "flaky" in variant else ""),
                       "tool_transport": "MCP stdio", "ledger_version": Ledger.load(data).version,
                       "tolerance_rules": "money exact to the cent; shares exact; percent +-0.01"}}


def log(result: dict, tracking_uri: str, experiment: str = "ledger-agent-evals") -> str:
    mlflow.set_tracking_uri(tracking_uri)
    mlflow.set_experiment(experiment)
    with mlflow.start_run(run_name=result["variant"]) as run:
        mlflow.log_params(result["params"])
        mlflow.log_metrics(result["metrics"])
        mlflow.log_dict({"rows": result["rows"]}, "per_question.json")
        failures = [r for r in result["rows"] if not r["correct"]]
        mlflow.log_dict({"failures": failures}, "failures.json")
        return run.info.run_id


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--variant", default="all", choices=["all", *VARIANTS])
    ap.add_argument("--data", default="data")
    ap.add_argument("--tracking-uri", default="sqlite:///mlflow.db")
    a = ap.parse_args()
    if not (Path(a.data) / "transactions").exists():
        generate(a.data)
    names = list(VARIANTS) if a.variant == "all" else [a.variant]
    print(f"{'variant':28} {'acc':>6} {'ok/n':>7} {'wrong':>5} {'abst':>4} {'rejected':>8} {'ungrounded shipped':>18}")
    for v in names:
        r = asyncio.run(evaluate(a.data, v))
        m = r["metrics"]
        log(r, a.tracking_uri)
        print(f"{v:28} {m['exact_match_accuracy']:6.1%} {m['correct']:>3}/{m['n_questions']:<3} "
              f"{m['wrong_answers_shipped']:5} {m['abstentions']:4} {m['guard_rejections']:8} "
              f"{m['ungrounded_answers_shipped']:18}")
    print(f"logged to MLflow at {a.tracking_uri}; open with: mlflow ui --backend-store-uri {a.tracking_uri}")


if __name__ == "__main__":
    main()
