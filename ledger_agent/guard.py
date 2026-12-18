"""Numeric-answer guard: every number in the final answer must trace to a tool result.

A figure in the answer is grounded if it equals a number from a tool result of this run, or
that number rounded half-up to the figure's own decimal places (so "$1,234.57" grounds
"1234.5678"), or it appears in the question itself. ISO dates are ignored. The guard checks
grounding, NOT correctness: a number a wrong tool returned is still grounded (the evals catch that).

Sign: a figure written without a minus sign but governed by a loss word ("a realized loss of
$322.71", "down 3.10%") is read as negative, so it grounds a tool value of -322.71, and "a loss of
$322.71" does NOT ground +322.71. Without such a cue an unsigned figure is positive.
Sources: only numeric tool-result values count. Numbers inside free-text fields (fund names, trade
notes) are ignored, so text injected into the ledger cannot ground a number.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
NUM = re.compile(r"(?<![\w.])(-?)\$?(\d[\d,]*(?:\.\d+)?)%?")
# A loss word, then up to 3 plain words, then the figure ("loss of about $5", "down 3.1%").
# "down from $5 to $4" and "fell to $5" are about levels, so from/to/at/in/on/and/than break the link.
NEG_CUE = re.compile(r"\b(?:loss(?:es)?|lost|negative|deficit|drawdown|down|declined?|decreased?|dropped|drop|fell)\b"
                     r"(?:\s+(?!(?:to|from|at|in|on|and|than)\b)[A-Za-z']+){0,3}[\s:$(]*$", re.IGNORECASE)


def _is_date(s: str) -> bool:
    """Only a real calendar date is ignored; '1234-56-78' is a number dressed up as a date."""
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


UNITS = {w: i for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"])}
TENS = {w: 10 * i for i, w in enumerate(["_", "_", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]) if w != "_"}
SCALES = {"hundred": 100, "thousand": 1000, "million": 10**6, "billion": 10**9}


def spelled_numbers(text: str) -> list[tuple[str, Decimal]]:
    """Numbers written in words that are 100 or more ("three hundred thousand"). Smaller spelled-out
    counts ("two funds") are not checked: shortcut, they would reject ordinary prose."""
    out, run, prev = [], [], ""
    for tok in re.findall(r"[a-z]+|[^a-z]", text.lower()) + ["."]:
        if tok in UNITS or tok in TENS or tok in SCALES or (tok == "and" and run):
            run.append(tok)
            continue
        if tok in (" ", "-") and run:
            continue
        while run and run[-1] == "and":
            run.pop()
        if any(w in SCALES for w in run) and not (len(run) == 1 and prev[-1:].isdigit()):  # "1.5 million" is digits
            total = cur = 0
            for w in run:
                if w == "and":
                    continue
                if w in SCALES and SCALES[w] == 100:
                    cur = (cur or 1) * 100
                elif w in SCALES:
                    total, cur = total + (cur or 1) * SCALES[w], 0
                else:
                    cur += UNITS.get(w) or TENS[w]
            out.append((" ".join(run), Decimal(total + cur)))
        run = []
        if tok.strip() and tok != "-":
            prev = tok
    return out


def numbers(text: str) -> list[tuple[str, Decimal, int]]:
    """(as written, value, decimals) for each number in text, ISO dates removed. The value is
    negative for an explicit minus sign or when a loss word governs the figure."""
    text = text.replace("\u2212", "-")  # unicode minus
    text = ISO_DATE.sub(lambda m: " " * len(m.group()) if _is_date(m.group()) else m.group(), text)
    out = []
    for m in NUM.finditer(text):
        digits = m.group(2).replace(",", "")
        neg = bool(m.group(1)) or bool(NEG_CUE.search(text[max(0, m.start() - 40):m.start()]))
        out.append((m.group(0), Decimal(digits) * (-1 if neg else 1),
                    len(digits.split(".")[1]) if "." in digits else 0))
    return out


def _leaf_values(obj) -> list[Decimal]:
    """Numeric values in a tool result: JSON numbers and strings that are entirely a number."""
    if isinstance(obj, dict):
        return [v for x in obj.values() for v in _leaf_values(x)]
    if isinstance(obj, list):
        return [v for x in obj for v in _leaf_values(x)]
    if isinstance(obj, bool) or obj is None:
        return []
    if isinstance(obj, (int, float)):
        return [Decimal(str(obj))]
    if isinstance(obj, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", obj):
        return [Decimal(obj)]
    return []


def ungrounded(answer: str, question: str, tool_results: list[dict]) -> list[str]:
    source = [s for _, v, _ in numbers(question) for s in (v, abs(v))]
    for r in tool_results:
        source += _leaf_values(r)
    bad = [raw for raw, v in spelled_numbers(answer) if v not in source]
    for raw, v, dec in numbers(answer):
        unit = Decimal(1).scaleb(-dec)
        if not any(s.quantize(unit, ROUND_HALF_UP) == v for s in source):
            bad.append(raw)
    return bad
