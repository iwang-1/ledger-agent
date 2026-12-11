"""Run the eval with the real model (record) or from the committed cache (replay), write results/llm_eval.json.

  python -m ledger_agent.evals.run_llm --record   # calls the `claude` CLI on cache misses (needs it signed in)
  python -m ledger_agent.evals.run_llm            # replay only, no model call
Budget: guard-on needs ~2 turns per question; guard-off replays the same prompts from the cache, so
it costs a call only where the guard-on run was rejected and re-asked.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from ..generate import generate
from .run import LLM_VARIANTS, evaluate

OUT = Path(__file__).resolve().parents[2] / "results" / "llm_eval.json"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--data", default="data")
    a = ap.parse_args()
    if not (Path(a.data) / "transactions").exists():
        generate(a.data)
    out = {}
    for v in LLM_VARIANTS:
        r = asyncio.run(evaluate(a.data, v, "record" if a.record else "replay"))
        out[v] = {"params": r["params"], "metrics": r["metrics"], "rows": r["rows"]}
        print(v, json.dumps(r["metrics"]))
    OUT.write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    main()
