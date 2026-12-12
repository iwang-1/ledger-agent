"""How the agent reaches the tools: in-process, or over MCP (stdio) to a server subprocess."""
from __future__ import annotations

import json
import sys
from contextlib import AsyncExitStack
from datetime import date

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .tools import Tools


class ToolError(Exception):
    pass


class LocalToolbox:
    """Calls Tools directly (no MCP); used by fast unit tests."""
    def __init__(self, tools: Tools):
        self.tools = tools

    async def call(self, name: str, args: dict) -> dict:
        args = dict(args)
        try:
            for k in ("as_of", "start", "end"):
                if k in args:
                    args[k] = date.fromisoformat(args[k])
            return getattr(self.tools, name)(**args)
        except (ValueError, TypeError, AttributeError, ArithmeticError) as e:
            raise ToolError(str(e)) from e

    async def specs(self) -> list[dict]:
        return []


class MCPToolbox:
    """Spawns `python -m ledger_agent.mcp_server` and talks MCP over stdio."""
    def __init__(self, data: str, variant: str = "correct", version: int | None = None,
                 compare_version: int | None = None):
        argv = ["-m", "ledger_agent.mcp_server", "--data", str(data), "--variant", variant]
        if version is not None:
            argv += ["--version", str(version)]
        if compare_version is not None:
            argv += ["--compare-version", str(compare_version)]
        self.params = StdioServerParameters(command=sys.executable, args=argv)
        self._stack = AsyncExitStack()

    async def __aenter__(self):
        read, write = await self._stack.enter_async_context(stdio_client(self.params))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()

    async def call(self, name: str, args: dict) -> dict:
        res = await self.session.call_tool(name, args)
        text = "".join(c.text for c in res.content if getattr(c, "type", "") == "text")
        if res.isError:
            raise ToolError(text)
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise ToolError(f"tool returned malformed output: {text[:80]!r}") from e

    async def specs(self) -> list[dict]:
        return [{"name": t.name, "description": t.description, "input_schema": t.inputSchema}
                for t in (await self.session.list_tools()).tools]
