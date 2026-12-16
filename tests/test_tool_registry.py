"""统一工具索引的顺序、重名保护，以及 loop 入口的配置错误检查。"""

from pathlib import Path

import pytest

from minitau_agent.loop import run_agent_loop
from minitau_agent.tool_registry import ToolRegistry
from minitau_ai.fake import FakeProvider
from minitau_coding.tools import create_coding_tools, create_read_tool


def test_registry_preserves_order_and_returns_an_independent_list(tmp_path: Path) -> None:
    tools = create_coding_tools(cwd=tmp_path)
    registry = ToolRegistry(tools)
    assert list(registry) == ["read", "write", "edit", "bash", "glob", "grep"]
    assert registry["read"] is tools[0]
    assert registry.get("unknown") is None
    snapshot = registry.as_list()
    snapshot.clear()
    assert len(registry) == 6


def test_registry_rejects_duplicate_names(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Duplicate tool name: read"):
        ToolRegistry([create_read_tool(cwd=tmp_path), create_read_tool(cwd=tmp_path)])


@pytest.mark.parametrize("name", ["", " read", "read "])
def test_registry_rejects_empty_or_padded_names(tmp_path: Path, name: str) -> None:
    from dataclasses import replace

    tool = replace(create_read_tool(cwd=tmp_path), name=name)
    with pytest.raises(ValueError, match="Tool name"):
        ToolRegistry([tool])


async def test_loop_rejects_duplicates_before_provider_or_history_mutation(tmp_path: Path) -> None:
    from minitau_agent.message import AgentMessage, UserMessage

    provider = FakeProvider([])
    messages: list[AgentMessage] = []
    tools = [create_read_tool(cwd=tmp_path), create_read_tool(cwd=tmp_path)]
    with pytest.raises(ValueError, match="Duplicate tool name"):
        _ = [
            event
            async for event in run_agent_loop(
                provider=provider,
                model="fake",
                system="",
                messages=messages,
                tools=tools,
                prompts=[UserMessage(content="hello")],
            )
        ]
    assert provider.calls == []
    assert messages == []
