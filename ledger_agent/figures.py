"""Draw the README figures from the committed recordings. No model call, no ledger access.

  python -m ledger_agent.figures     # writes docs/eval_by_category.svg and docs/checked_answer.svg
tests/test_figures.py fails if the committed SVGs differ from what the recordings produce.
"""
from __future__ import annotations

import json
import textwrap
from html import escape
from pathlib import Path

from .guard import numbers, ungrounded

ROOT = Path(__file__).resolve().parent.parent
RESULTS, DOCS = ROOT / "results", ROOT / "docs"
BEFORE, AFTER, INK, MUTED, LINE, GOOD, BAD = "#eb6834", "#2a78d6", "#0b0b0b", "#52514e", "#e4e3df", "#006300", "#b3261e"
EXAMPLE = "multi_step-02"   # also in the LIFO run, so one question shows both checks


def load(name: str) -> dict:
    return json.loads((RESULTS / name).read_text())


def text(x, y, s, size=13, fill=INK, weight=400, anchor="start", mono=False) -> str:
    family = "ui-monospace,SFMono-Regular,Menlo,monospace" if mono else "system-ui,-apple-system,Segoe UI,sans-serif"
    return (f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" fill="{fill}" '
            f'font-weight="{weight}" text-anchor="{anchor}">{escape(s)}</text>')


def rect(x, y, w, h, fill, stroke="none", rx=4) -> str:
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}"/>'


def svg(width: int, height: int, title: str, body: list[str]) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{escape(title)}">\n<title>{escape(title)}</title>\n'
            + rect(0, 0, width, height, "#fcfcfb", LINE, 8) + "\n" + "\n".join(body) + "\n</svg>\n")


def category_chart() -> str:
    old = load("before_fix/suite_eval.json")["guard_on"]["metrics"]
    new = load("suite_eval.json")["guard_on"]["metrics"]
    title = (f"Correct answers by category, guard on: {old['correct']}/{old['n_questions']} before the fix, "
             f"{new['correct']}/{new['n_questions']} after")
    left, full, row = 160, 460, 34
    out = [text(20, 30, title, 15, weight=600),
           rect(20, 44, 12, 12, BEFORE, rx=2), text(38, 55, "before the future-date fix", fill=MUTED),
           rect(220, 44, 12, 12, AFTER, rx=2), text(238, 55, "after", fill=MUTED)]
    for i, (cat, o) in enumerate(old["by_category"].items()):
        y, n = 74 + i * row, new["by_category"][cat]
        out.append(text(left - 10, y + 17, cat, anchor="end"))
        for k, (v, colour) in enumerate(((o, BEFORE), (n, AFTER))):
            w = round(full * v["correct"] / v["n"], 1)
            out.append(rect(left, y + k * 14, w, 12, colour, rx=2))
            out.append(text(left + w + 6, y + k * 14 + 10, f"{v['correct']}/{v['n']}", 11, MUTED))
    end = 74 + len(old["by_category"]) * row
    out.append(text(20, end + 16, "One recorded run each, claude-sonnet-5-5. The refusal scorer was also "
                    "tightened between the runs.", 11, MUTED))
    return svg(680, end + 32, title, out)


def recorded_turns(question: str, answer: str) -> list[tuple[dict, dict]]:
    """(call, result) pairs the model saw before giving `answer`, read back from the replay cache."""
    for line in (RESULTS / "llm_cache.jsonl").read_text().splitlines():
        r = json.loads(line)
        if r["prompt"].startswith(f"Question: {question}\n") and json.dumps(answer)[1:-1] in r["reply"]:
            rows = r["prompt"].splitlines()
            calls = [json.loads(x.removeprefix("You called: ")) for x in rows if x.startswith("You called: ")]
            results = [json.loads(x.removeprefix("Tool result: ")) for x in rows if x.startswith("Tool result: ")]
            return list(zip(calls, results, strict=True))
    raise LookupError(f"no recorded turns for {question!r}")


def checked_answer() -> str:
    def row(name):
        return next(r for r in load(name)["guard_on"]["rows"] if r["id"] == EXAMPLE)
    good, bad = row("suite_eval.json"), row("suite_eval_lifo.json")
    turns, q = recorded_turns(good["question"], good["answer"]), good["question"]
    assert good["correct"] and not bad["correct"] and not good["guard_rejections"] + bad["guard_rejections"]
    assert not ungrounded(good["answer"], q, [res for _, res in turns])
    assert not ungrounded(bad["answer"], q, [res for _, res in recorded_turns(q, bad["answer"])])
    title = "One recorded answer, checked against tool results and against an independent reference"
    out = [text(20, 30, title, 15, weight=600), text(20, 58, "Question", 11, MUTED, 600), text(20, 77, q, 14)]
    y = 108
    out.append(text(20, y, "Tool calls over MCP (recorded)", 11, MUTED, 600))
    for i, (call, res) in enumerate(turns, 1):
        args = ", ".join(str(v) for v in call["args"].values())
        got = f"result {res['result']}" if "result" in res else f"realized_pnl {res['realized_pnl']}"
        out += [rect(20, y + 10, 640, 26, "#f1f0ec"), text(30, y + 28, f"{i}. {call['tool']}({args})", 12, mono=True),
                text(650, y + 28, got, 12, anchor="end", mono=True)]
        y += 32
    y += 30
    out.append(text(20, y, "Answer", 11, MUTED, 600))
    for line in textwrap.wrap(good["answer"], 88):
        y += 19
        out.append(text(20, y, line, 14))
    y += 32
    out.append(text(20, y, "Guard: every figure in the answer must match a tool result", 11, MUTED, 600))
    for raw, value, _ in numbers(good["answer"]):
        y += 19
        i, call = next((i, c) for i, (c, res) in enumerate(turns, 1)
                       if str(value) in (res.get("result"), res.get("realized_pnl")))
        field = "result" if call["tool"] == "calc" else "realized_pnl"
        out.append(text(20, y, f"✓ {raw.rstrip('.,')}  is {field} of call {i}", 13, GOOD))
    expected = good["expect"]["numbers"][0][0]
    y += 26
    out.append(text(20, y, f"✓ Independent reference: {expected}. Scored correct.", 13, GOOD, 600))
    y += 22
    out += [rect(20, y, 640, 96, "none", BAD, 6),
            text(32, y + 22, "Same question, tools deliberately changed to LIFO lots", 11, MUTED, 600),
            text(32, y + 42, textwrap.shorten(bad["answer"], 90), 13),
            text(32, y + 63, "✓ Guard passes it: every figure is in a tool result", 13, GOOD),
            text(32, y + 82, f"✗ Reference says {expected}. Scored wrong.", 13, BAD, 600)]
    return svg(680, y + 116, title, out)


FIGURES = {"eval_by_category.svg": category_chart, "checked_answer.svg": checked_answer}


def main() -> None:
    DOCS.mkdir(exist_ok=True)
    for name, draw in FIGURES.items():
        (DOCS / name).write_text(draw(), encoding="utf-8")
        print(f"wrote docs/{name}")


if __name__ == "__main__":
    main()
