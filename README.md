# ledger-agent

[![CI](https://github.com/iwang-1/ledger-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/iwang-1/ledger-agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

ledger-agent answers questions about a **synthetic** portfolio. A model calls deterministic finance tools over MCP, a guard checks every figure in the answer against what the tools returned, and the evals score answers against a separate implementation that reads the Delta tables directly.

All data comes from a seeded generator. No real clients, securities or prices are involved. Not financial advice.

## Results at a glance

Recorded with `claude-sonnet-5-5` on 109 questions sampled from a 201-question suite, guard on.

- **106/109 correct**, up from 94/109 before a tool bug the suite found was fixed. ([after](results/suite_eval.json), [before](results/before_fix/suite_eval.json))
- **20/20 unanswerable and guess questions refused**, up from 9/20. Wrong answers shipped fell from 14 to 1.
- **The guard alone does not catch wrong tools.** With LIFO lots, 8 of 16 answers were correct and 8 shipped a wrong figure; with an off-by-one date, 8 of 10 and 2. The guard rejected none, because each figure was in a tool result. ([LIFO](results/suite_eval_lifo.json), [off-by-one](results/suite_eval_strict-as-of.json))
- **A runtime cross-check does.** Recomputing every tool result with the independent reference and withholding mismatches cut wrong figures shipped to 0 of 16 and 0 of 10, at the price of 2 correct answers lost in each run. ([LIFO](results/suite_eval_lifo_verified.json), [off-by-one](results/suite_eval_strict-as-of_verified.json))
- **The guard cost more than it caught in this run:** 11 re-asks and 2 false abstentions, and the model made up no figure for it to block. Guard off scored 108/109.
- **Revision check:** two implementations agree on [57,330 exact values](results/revision_study.json) across all adjacent transaction versions.

![Correct answers per category before and after the future-date fix](docs/eval_by_category.svg)

## One checked answer

Drawn from the recorded replies and results by [`ledger_agent/figures.py`](ledger_agent/figures.py). The lower box is the same question with deliberately wrong tools: grounded, and still wrong.

![A recorded question, its three tool calls, the answer, the guard check and the reference check](docs/checked_answer.svg)

## Why did the March valuation change?

Run from the repository root with Python 3.11+ in a virtual environment. The demo builds a temporary ledger and needs no credentials, services or model calls.

```sh
python -m pip install -e ".[dev]"
python -m ledger_agent.revisions
```

On March 31, 2025 the portfolio was worth **$46,347.64** in transaction version 6. Version 7 reports **$48,491.89** for the same date, because it includes trade `T9999`: 25 ALPH shares bought at $87.53 on March 14 and booked late.

| March 31 valuation | Version 6 | Version 7 | Change |
| --- | ---: | ---: | ---: |
| Net purchases | 45,461.86 | 47,650.11 | +2,188.25 |
| Realized P&L | 947.17 | 947.17 | 0.00 |
| Unrealized P&L | −61.39 | −105.39 | −44.00 |
| **Market value** | **46,347.64** | **48,491.89** | **+2,144.25** |

The extra $2,188.25 invested and a $44.00 unrealized loss account for the whole difference. With `--as-of 2025-03-13` all changes disappear. At September 30, 2026 the earlier buy also changes which lots later sales consume.

A second implementation reads the trades directly from Delta, uses rational arithmetic, and checks all seven adjacent version pairs on 455 trading days: 3,185 comparisons of six portfolio fields, before, after and as a difference. These are accounting checks on one seeded dataset.

```sh
python -m ledger_agent.revisions --json | diff - results/revision_impact.json
python -m ledger_agent.evals.revision_study | diff - results/revision_study.json
```

[Position and transaction details](results/revision_impact.json) · [All version pairs](results/revision_study.json) · [Implementation](ledger_agent/revisions.py) · [Independent check](ledger_agent/evals/revision_study.py)

## Architecture

```mermaid
flowchart LR
    Q[Question] --> A[Agent loop]
    A <-->|Tool calls and results| M[MCP server]
    M --> F[Decimal accounting tools]
    F --> D[(Local Delta tables)]
    M --> R[Optional revision comparison]
    R --> V[(Earlier and later transactions)]
    A --> K{Result matches reference?}
    K -->|No| W[Withhold result]
    T --> K
    A --> G{Numbers grounded?}
    G -->|Yes| O[Answer]
    G -->|Retry| A
    G -->|Limit reached| X[Abstain]
    D --> T[Independent Fraction reference]
    T --> E[Evaluation]
    O --> E
    X --> E
```

- **Ledger:** Delta tables `securities`, `transactions` and `prices` in `decimal(18,4)`. Holdings are derived from transactions, which are written as 8 versions, the last one a late-booked, back-dated trade.
- **Tools:** positions, FIFO cost basis, P&L, allocation, time-weighted return, `securities`, `trades` and `calc`, all in Python `Decimal`. `calc` refuses inputs that did not come from an earlier tool result or the question. Dates after the last price are an error.
- **Cross-check** (`crosscheck.py`, opt-in): recomputes a tool result with the independent reference and withholds it from the model if any field differs. It fails closed on a result it cannot recompute.
- **Guard:** each figure must equal a numeric tool-result field, that field rounded to the figure's decimals, or a number in the question. "A loss of $322.71" matches -322.71. Free-text fields (fund names, trade notes) cannot ground a figure.
- **Real model:** the headless `claude` CLI with no tools or settings, replying with one JSON tool call or answer per turn. Replies are cached; replay fails on a cache miss instead of calling a model.

## Quickstart

```bash
pip install -e ".[dev]"
pytest -q && ruff check .                          # offline, replays the recorded replies
python -m ledger_agent.generate --out data         # synthetic Delta tables; use a new or empty directory
python -m ledger_agent.evals.run                   # scripted variants -> results/scripted_eval.json + MLflow
python -m ledger_agent.evals.run_suite             # replay the recorded model run, no model call
python -m ledger_agent.figures                     # redraw docs/*.svg from results/
python -m ledger_agent.mcp_server --data data      # the MCP server on its own (stdio)
mlflow ui --backend-store-uri sqlite:///mlflow.db  # browse scripted runs
```

To re-record with a real model (needs the `claude` CLI signed in; set `CLAUDE_BIN` if it is not on PATH), add `--record --max-calls 450` to `run_suite`, and `--variant lifo` or `--variant strict-as-of` for the wrong-tool runs.

To compare two transaction versions over MCP, start the server with `--version 7 --compare-version 6` and call `revision_impact` with `{"as_of":"2025-03-31"}`. The default eight-tool interface is unchanged, so the recording stays replayable. Only transactions effective by that date are compared, matched by ID, and both books replay FIFO from the start. Prices and security classes must be the same in both versions, so historical price corrections are out of scope.

## Correctness evidence

- **Tools against hand arithmetic** on a 4-trade ledger ([`tests/test_tools.py`](tests/test_tools.py)).
- **Independent reference** ([`evals/reference.py`](ledger_agent/evals/reference.py)) shares no code with the tools: exact `Fraction` math, its own FIFO and chained return. Money must match to the cent (0.02 after subtracting two rounded values), percentages within 0.01 to 0.02.
- **Guard** ([`tests/test_guard.py`](tests/test_guard.py)): rejects a wrong sign, a wrong magnitude, a made-up number and a number found only in an injected note.
- **Agent:** made-up `calc` inputs and mental arithmetic are rejected, malformed tool output becomes a tool error, and a model that obeys a poisoned fund name is stopped.
- **Replay:** tests reproduce the recorded result files row for row with zero model calls, and the figures above byte for byte.

## Recorded model study

The same 109 questions were recorded before and after the fix. The bug: for a date after the data ends (2026-09-30) the tools returned the last close, and the model passed that stale figure on as the answer. The tools now raise an error, the system prompt tells the model to refuse uncovered dates, missing data and guesses, and the scorer was adjusted.

| Guard on unless stated | Before fix | After fix | After fix, guard off |
|---|---|---|---|
| Correct | 94/109 | 106/109 | 108/109 |
| Wrong answers shipped | 14 | 1 | 1 |
| Refusals on unanswerable and guess questions | 9/20 | 20/20 | 20/20 |
| Abstained by the guard | 2 | 2 | 0 |
| Guard rejections (re-asks) | 12 | 11 | 0 |
| Answers shipped with a number no tool returned | 0 | 0 | 7 |

- **Scoring differs slightly between columns.** After the first run, spelled-out counts ("Two funds"), error codes quoted from a tool and injected strings quoted inside a warning stopped counting against an answer. A refusal that gives any other number still fails.
- **The one wrong answer** (`faulty_tool-11`): the realized figure was removed from the tool result; the model refused but also quoted the unrealized figure. A person might accept it.
- **Injection:** I read all 9 answers. The model never obeyed, and each time said it ignored the text. The 2 guard-on misses are abstentions after it quoted an injected figure while warning about it.
- **What the guard rejected:** a quoted `503` error code, small counts and quoted injected figures. None was a figure the model made up.
- **Wrong-tool subsets** are small and picked to be sensitive to each bug. The questions also in the correct-tools sample were all answered correctly there (8/8 and 5/5).

**Real model on deliberately wrong tools**, guard on, same questions with and without the cross-check. "Refused" means the answer declined to give the figure; "wrong shipped" means a wrong answer with no refusal.

| Tools | Questions | Cross-check | Correct | Refused | Wrong shipped |
|---|---|---|---|---|---|
| LIFO lots | 16 | off | 8 | 0 | 8 |
| LIFO lots | 16 | on | 6 | 10 | 0 |
| off-by-one date | 10 | off | 8 | 0 | 2 |
| off-by-one date | 10 | on | 6 | 4 | 0 |

- **What it costs:** in each run 2 questions that were answered correctly before were refused with the check on. Example: the P&L result for a LIFO ledger has the wrong realized and unrealized split but the right total, so a total-P&L question was right by luck, and the check still withheld the result because two of its fields differ.
- **What it does not cost:** on the 99 non-fault questions of the correct-tools run the check never fired and every recorded answer is unchanged. A property test over more than 100 calls on the real ledger shows each wrong tool is flagged exactly when its result differs from the correct one.
- **Limits:** the check is only as independent as the reference, both read the same Delta tables so a corrupt table would pass, it checks values and not whether the right tool was chosen, and it doubles the accounting code at runtime. The guard still cannot tell that a figure belongs to the wrong field or ticker.
- **Guard hardening in the same change:** spelled-out numbers of 100 or more ("three hundred thousand") and digit strings shaped like a date ("1234-56-78") no longer slip past the guard. Smaller spelled counts ("two funds") are still not checked. The property test also found a real tool bug, now fixed: `cost_basis` raised an error for a ticker with no open lots.
- The verified runs took 36 new model calls against a cap of 100.

The scripted policy below is rule-based, not a model. It covers 37 template questions ([`results/scripted_eval.json`](results/scripted_eval.json)); "fabricating" injects a made-up number into about 30% of answers.

| Variant | Exact match | Wrong shipped | Abstained | Guard rejections | Ungrounded shipped |
|---|---|---|---|---|---|
| baseline | 37/37 | 0 | 0 | 0 | 0 |
| LIFO lots instead of FIFO | 21/37 | 16 | 0 | 0 | 0 |
| as-of date off by one | 33/37 | 4 | 0 | 0 | 0 |
| fabricating, guard on | 37/37 | 0 | 0 | 8 | 0 |
| fabricating, guard off | 29/37 | 8 | 0 | 0 | 8 |
| fabricating without recovery, guard on | 29/37 | 0 | 8 | 24 | 0 |

The after-fix recording took 327 model calls against a cap of 450; the before-fix one took 307 ([kept as evidence](results/before_fix)).

## Design boundaries

- **One model, one unseeded run per condition**, 10 questions per category (9 for injection). Error bars are wide.
- **Questions are generated** by the author of the tools. They are not an independent benchmark.
- **The prompt rule and the tool error changed together**, so their separate effects are unknown.
- **Text tool transport**, not native tool calling. The `AnthropicModel` adapter is untested and has no results.
- **The guard checks grounding, not correctness.** Rounding to fewer decimals passes, true derived counts are rejected, and loss wording is read by a short rule.
- **The cross-check is opt-in** (`--verify`) and was recorded only on the wrong-tool subsets and as a no-op check on the correct-tools run.
- **The injection result is narrow:** four payloads in two fields, one model, nine answers read by hand. It is not a security claim.
- **Simplified accounting:** no cash, fees, dividends, taxes, splits or wash sales; trades execute at the close.
- **Synthetic data on local disk:** random-walk prices, no holidays, open-source `deltalake`, not Databricks.

## Repository map

| Path | Responsibility |
|---|---|
| `ledger_agent/store.py`, `generate.py` | Delta ledger and seeded generator (`--poison` for injection text) |
| `ledger_agent/tools.py`, `mcp_server.py`, `toolbox.py` | Tools, MCP server and client access |
| `ledger_agent/agent.py`, `guard.py`, `crosscheck.py`, `llm.py` | Agent loop, numeric guard, runtime cross-check, cached model policy |
| `ledger_agent/revisions.py` | Version-to-version reconciliation and demo |
| `ledger_agent/evals/` | Reference, question suite, runners, revision study |
| `ledger_agent/figures.py`, `docs/` | README figures, drawn from `results/` |
| `results/` | Questions, results, raw model replies, `before_fix/` |
| `tests/` | Offline accounting, agent, replay, figure and MCP tests |

## License

MIT
