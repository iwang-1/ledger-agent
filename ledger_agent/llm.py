"""Real-LLM policy through the headless `claude` CLI (no tool access in that mode).

The model emits one JSON object per turn: {"tool": name, "args": {...}} or {"answer": "..."}.
The harness runs the tool over MCP and feeds the result back, so tools and the numeric grounding
guard are the same as for the scripted policy. Every model reply is cached by prompt hash in a
committed JSONL file; mode "replay" (default, used by tests and CI) never calls a model.
"""
from __future__ import annotations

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
Rules: use tools for every figure; in the answer state only numbers that appear in tool results, copied as returned (you may add $ , and %); never compute, add or round figures yourself. Dates are ISO (YYYY-MM-DD). Cost basis and P&L are FIFO. If a tool returns an error or the question cannot be answered with the tools, say so in the answer without inventing a number.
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


class LLMModel:
    def __init__(self, specs: list[dict], mode: str = "replay", model: str = MODEL, cache: Path = CACHE):
        assert mode in ("replay", "record")
        self.system, self.mode, self.model, self.path = system_prompt(specs), mode, model, Path(cache)
        self.cache = {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                r = json.loads(line)
                self.cache[r["key"]] = r["reply"]
        self.calls = 0  # real model calls made in this process

    def key(self, user: str) -> str:
        return hashlib.sha256(json.dumps([self.model, self.system, user]).encode()).hexdigest()

    def next(self, msgs: list[dict]):
        user = transcript(msgs)
        k = self.key(user)
        if k not in self.cache:
            if self.mode == "replay":
                raise KeyError("no recorded model reply for this prompt; re-record with --record")
            self.cache[k] = claude(self.model, self.system, user)
            self.calls += 1
            with self.path.open("a") as f:
                f.write(json.dumps({"key": k, "model": self.model, "prompt": user, "reply": self.cache[k]}) + "\n")
        return parse(self.cache[k])
