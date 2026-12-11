import asyncio

import pytest

from ledger_agent.agent import ScriptedModel, run_agent
from ledger_agent.toolbox import MCPToolbox, ToolError


def test_agent_end_to_end_over_mcp_stdio(data_dir):
    async def go():
        async with MCPToolbox(data_dir) as box:
            names = {s["name"] for s in await box.specs()}
            r = await run_agent("What was the time-weighted return from 2025-06-30 to 2026-06-30?",
                                ScriptedModel(), box)
            with pytest.raises(ToolError):
                await box.call("cost_basis", {"ticker": "ZZZZ", "as_of": "2026-06-30"})
            return names, r
    names, r = asyncio.run(go())
    assert names == {"positions", "cost_basis", "pnl", "allocation", "twr", "securities", "trades", "calc"}
    assert "time-weighted return" in r.answer and len(r.tool_results) == 1


def test_mcp_server_time_travel_flag(data_dir):
    async def get(version):
        async with MCPToolbox(data_dir, version=version) as box:
            return await box.call("positions", {"as_of": "2025-03-31"})
    old, new = asyncio.run(get(6)), asyncio.run(get(None))
    assert old["ledger_version"] == 6 and new["ledger_version"] == 7
    assert old["total_market_value"] != new["total_market_value"]
