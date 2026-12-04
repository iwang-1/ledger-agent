"""Numeric-answer guard: every number in the final answer must trace to a tool result.

A figure in the answer is grounded if it equals a number from a tool result of this run, or
that number rounded half-up to the figure's own decimal places (so "$1,234.57" grounds
"1234.5678"), or it appears in the question itself. ISO dates are ignored. The guard checks
grounding, NOT correctness: a number a wrong tool returned is still grounded (the evals catch that).
"""
from __future__ import annotations

import json
import re
from decimal import ROUND_HALF_UP, Decimal

ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
NUM = re.compile(r"(?<![\w.])(-?)\$?(\d[\d,]*(?:\.\d+)?)%?")


def numbers(text: str) -> list[tuple[str, Decimal, int]]:
    """(as written, value, decimals) for each number in text, ISO dates removed."""
    out = []
    for m in NUM.finditer(ISO_DATE.sub(" ", text)):
        digits = m.group(2).replace(",", "")
        v = Decimal(digits) * (-1 if m.group(1) else 1)
        out.append((m.group(0), v, len(digits.split(".")[1]) if "." in digits else 0))
    return out


def ungrounded(answer: str, question: str, tool_results: list[dict]) -> list[str]:
    source = [v for _, v, _ in numbers(question)]
    for r in tool_results:
        source += [v for _, v, _ in numbers(json.dumps(r))]
    bad = []
    for raw, v, dec in numbers(answer):
        unit = Decimal(1).scaleb(-dec)
        if not any(s.quantize(unit, ROUND_HALF_UP) == v for s in source):
            bad.append(raw)
    return bad
