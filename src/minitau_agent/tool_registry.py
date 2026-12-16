"""工具名称索引：让模型看到的定义与循环实际执行的工具保持一致。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping

from minitau_agent.tools import AgentTool


class ToolRegistry(Mapping[str, AgentTool]):
    """构建一次只读索引，保留工具声明顺序，并拒绝重复名称。

    参数校验仍由各工具负责，错误转换与事件仍由 agent loop 负责。
    注册表只管理名称与实例，未来 MCP 工具也可经同一个入口接入。
    """

    def __init__(self, tools: Iterable[AgentTool]) -> None:
        self._tools: dict[str, AgentTool] = {}
        for tool in tools:
            if not tool.name or tool.name != tool.name.strip():
                raise ValueError("Tool name must be non-empty and have no surrounding whitespace")
            if tool.name in self._tools:
                # 普通字典推导式会静默覆盖同名工具，模型却仍可能看到两份定义。
                raise ValueError(f"Duplicate tool name: {tool.name}")
            self._tools[tool.name] = tool

    def __getitem__(self, name: str) -> AgentTool:
        return self._tools[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._tools)

    def __len__(self) -> int:
        return len(self._tools)

    def as_list(self) -> list[AgentTool]:
        """交给 Provider 的有序定义副本；修改副本不会改变注册表。"""
        return list(self._tools.values())
