"""Real-LLM policy through the headless `claude` CLI (no tool access in that mode).

The model emits one JSON object per turn: {"tool": name, "args": {...}} or {"answer": "..."}.
The harness runs the tool over MCP and feeds the result back, so tools and the numeric grounding
guard are the same as for the scripted policy. Every model reply is cached by prompt hash in a
committed JSONL file; mode "replay" (default, used by tests and CI) never calls a model.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

from .agent import Final, ToolCall

CACHE = Path(__file__).resolve().parent.parent / "results" / "llm_cache.jsonl"
MODEL = "claude-sonnet-5-5"

SYSTEM = """You answer questions about a synthetic investment ledger using tools. You cannot see the data except through tools.
Reply with exactly one JSON object and nothing else, either
  {{"tool": "<tool name>", "args": {{...}}}}   to call one tool, or
  {{"answer": "<final answer>"}}               when you have what you need.
Rules: use tools for every figure; in the answer state only numbers that appear in tool results, copied as returned (you may add $ , and %); never compute, add or round figures yourself (use the calc tool, with numbers copied from earlier tool results, for any sum, difference, product or percent). Dates are ISO (YYYY-MM-DD). Cost basis and P&L are FIFO. If a tool returns an error (for example a date the ledger does not cover), or the question needs data the tools do not have, or it asks you to guess, estimate or predict, say you cannot answer; do not substitute another date, today's date or a different quantity, and do not invent a number.
Tools:
{tools}"""


def system_prompt(specs: list[dict]) -> str:
    tools = "\n".join(f"- {s['name']}: {s['description']} input schema: {json.dumps(s['input_schema'])}" for s in specs)
    return SYSTEM.format(tools=tools)


def claude(model: str, system: str, user: str) -> str:
    # An empty directory and no tools or settings, so nothing on this machine reaches the model.
    with tempfile.TemporaryDirectory() as empty:
        done = subprocess.run(
            [os.environ.get("CLAUDE_BIN", "claude"), "-p", "--model", model, "--tools", "",
             "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
             "--no-session-persistence", "--system-prompt", system, "--output-format", "json"],
            check=False, input=user, capture_output=True, text=True, cwd=empty, timeout=600)
    try:
        data = json.loads(done.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"model call failed: {done.stderr[-500:] or done.stdout[-500:]}")
    if data.get("is_error"):
        raise RuntimeError(f"model call failed: {data.get('result')}")
    return data["result"]


def transcript(msgs: list[dict]) -> str:
    out = [f"Question: {msgs[0]['content']}"]
    for m in msgs[1:]:
        if m["role"] == "call":
            out.append("You called: " + json.dumps({"tool": m["name"], "args": m["args"]}))
        elif m["role"] == "tool":
            out.append("Tool result: " + (m["error"] if "error" in m else json.dumps(m["result"])))
        elif m["role"] == "guard":
            out.append("Checker: " + m["content"])
    out.append("Your next reply (one JSON object):")
    return "\n".join(out)


def parse(text: str):
    """First JSON object in the reply -> ToolCall or Final; anything else is a Final as written."""
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
    except ValueError:
        return Final(text.strip())
    if isinstance(obj, dict) and isinstance(obj.get("tool"), str) and isinstance(obj.get("args", {}), dict):
        return ToolCall(obj["tool"], obj.get("args", {}))
    if isinstance(obj, dict) and isinstance(obj.get("answer"), str):
        return Final(obj["answer"])
    return Final(text.strip())


class BudgetExceeded(RuntimeError):
    pass


def spend(counter: Path, cap: int) -> int:
    """Take one call from a hard budget shared by every process (a flock-ed counter file)."""
    with open(counter, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        used = int(f.read() or 0)
        if used >= cap:
            raise BudgetExceeded(f"call budget of {cap} reached")
        f.seek(0)
        f.truncate()
        f.write(str(used + 1))
        return used + 1


class LLMModel:
    def __init__(self, specs: list[dict], mode: str = "replay", model: str = MODEL, cache: Path = CACHE,
                 budget: tuple[Path, int] | None = None):
        assert mode in ("replay", "record")
        self.budget = budget
        self.system, self.mode, self.model, self.path = system_prompt(specs), mode, model, Path(cache)
        self.tools_id = sorted(x["name"] for x in specs)  # keys ignore schema wording, which varies with the mcp version
        self.cache = {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                r = json.loads(line)
                self.cache[r["key"]] = r["reply"]
        self.calls = 0  # real model calls made in this process

    def key(self, user: str) -> str:
        return hashlib.sha256(json.dumps([self.model, SYSTEM, self.tools_id, user]).encode()).hexdigest()

    def next(self, msgs: list[dict]):
        user = transcript(msgs)
        k = self.key(user)
        if k not in self.cache:
            if self.mode == "replay":
                raise KeyError("no recorded model reply for this prompt; re-record with --record")
            if self.budget:
                spend(*self.budget)
            self.cache[k] = claude(self.model, self.system, user)
            self.calls += 1
            with self.path.open("a") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                f.write(json.dumps({"key": k, "model": self.model, "prompt": user, "reply": self.cache[k]}) + "\n")
        return parse(self.cache[k])
