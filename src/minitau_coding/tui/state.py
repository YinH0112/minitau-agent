"""Display state for MiniTau's Textual TUI.

This state is strictly presentation-only: it never mutates persisted
session messages or JSONL logs.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass, field

from minitau_agent.message import (
    AgentMessage,
    AssistantMessage,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from minitau_agent.tools import AgentToolResult
from minitau_agent.types import JSONValue
from minitau_coding.tui.themes import TranscriptRole

ChatItemRole = TranscriptRole
TOOL_RESULT_PREVIEW_LINES = 10
TOOL_RESULT_PREVIEW_CHARS = 2_400
TOOL_TIMER_MIN_SECONDS = 1.0
FALLBACK_INVOCATION_ARGS_CHARS = 140


@dataclass(slots=True)
class ChatItem:
    """One rendered item in the TUI transcript."""

    role: ChatItemRole
    text: str
    tool_call_id: str | None = None
    tool_name: str | None = None
    tool_arguments: dict[str, JSONValue] | None = None
    tool_result_text: str | None = None
    tool_is_error: bool = False
    update_text: str | None = None
    started_at: float | None = None
    duration_seconds: float | None = None
    badge: str | None = None


@dataclass(slots=True)
class TuiState:
    """Mutable display state projected from session history and live events."""

    items: list[ChatItem] = field(default_factory=list)
    assistant_buffer: str = ""
    running: bool = False
    activity_label: str = "Thinking"
    error: str | None = None
    show_tool_results: bool = False
    _tool_items_by_call_id: dict[str, ChatItem] = field(
        default_factory=dict,
        init=False,
        repr=False,
        compare=False,
    )

    def add_item(
        self,
        role: ChatItemRole,
        text: str,
        *,
        tool_call_id: str | None = None,
        tool_name: str | None = None,
        tool_result_text: str | None = None,
        tool_is_error: bool = False,
        badge: str | None = None,
    ) -> ChatItem:
        """Append a transcript item and index tool calls for O(1) updates."""
        item = ChatItem(
            role=role,
            text=text,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            tool_result_text=tool_result_text,
            tool_is_error=tool_is_error,
            badge=badge,
        )
        self.items.append(item)
        if tool_call_id is not None and role == "tool":
            self._tool_items_by_call_id[tool_call_id] = item
        return item

    def add_user_message(self, content: str) -> ChatItem:
        """Append a user prompt item."""
        return self.add_item("user", content)

    def add_assistant_message(
        self,
        message: AssistantMessage,
        *,
        include_tool_calls: bool = True,
    ) -> None:
        """Project canonical assistant message text (and optionally tool calls)."""
        text = message.text
        if text:
            self.add_item("assistant", text)
        if include_tool_calls:
            for call in message.tool_calls:
                self.add_tool_call(call)

    def add_assistant_error(self, message: AssistantMessage) -> None:
        """Project any partial assistant text followed by its terminal error."""
        if message.text:
            self.add_item("assistant", message.text)
        err_text = message.error_message or message.stop_reason
        self.error = err_text
        self.add_item("error", err_text, badge=message.stop_reason.upper())

    def add_tool_call(self, tool_call: ToolCall) -> ChatItem:
        """Append a pending tool-call item."""
        item = ChatItem(
            role="tool",
            text=format_tool_call_block(tool_call),
            tool_call_id=tool_call.id,
            tool_name=tool_call.name,
            tool_arguments=dict(tool_call.arguments),
            started_at=time.monotonic(),
        )
        self.items.append(item)
        self._tool_items_by_call_id[tool_call.id] = item
        return item

    def find_tool_item(self, tool_call_id: str) -> ChatItem | None:
        """Look up a tool call item in O(1)."""
        return self._tool_items_by_call_id.get(tool_call_id)

    def record_tool_update(self, tool_call_id: str, message: str) -> ChatItem | None:
        """Attach live progress to a pending tool call."""
        item = self.find_tool_item(tool_call_id)
        if item is None or item.tool_result_text is not None:
            return None
        item.update_text = message
        return item

    def record_tool_result(
        self,
        tool_call_id: str,
        tool_name: str,
        result: AgentToolResult,
        is_error: bool,
    ) -> ChatItem:
        """Attach a tool execution result to its matching call item."""
        formatted = format_tool_result_block(
            name=tool_name,
            ok=not is_error,
            content=result.content,
        )
        item = self.find_tool_item(tool_call_id)
        if item is not None:
            if item.started_at is not None:
                item.duration_seconds = max(0.0, time.monotonic() - item.started_at)
            item.tool_result_text = formatted
            item.tool_is_error = is_error
            item.update_text = None
            return item
        status = "✓" if not is_error else "✗"
        item = ChatItem(
            role="tool",
            text=f"{status} {tool_name}",
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            tool_result_text=formatted,
            tool_is_error=is_error,
        )
        self.items.append(item)
        self._tool_items_by_call_id[tool_call_id] = item
        return item

    def toggle_tool_results(self) -> bool:
        """Toggle expanded display for tool results."""
        self.show_tool_results = not self.show_tool_results
        return self.show_tool_results

    def clear(self) -> None:
        """Clear visible transcript items without touching persisted session history."""
        self.items.clear()
        self._tool_items_by_call_id.clear()
        self.assistant_buffer = ""
        self.error = None

    def load_messages(self, messages: Iterable[AgentMessage]) -> None:
        """Populate display state from restored canonical session messages."""
        for message in messages:
            if isinstance(message, UserMessage):
                self.add_user_message(message.text)
            elif isinstance(message, AssistantMessage):
                if message.stop_reason in {"error", "aborted"}:
                    self.add_assistant_error(message)
                else:
                    self.add_assistant_message(message, include_tool_calls=True)
            elif isinstance(message, ToolResultMessage):
                self.record_tool_result(
                    message.tool_call_id,
                    message.tool_name,
                    AgentToolResult(content=message.content),
                    message.is_error,
                )


def format_elapsed(seconds: float) -> str:
    """Format an elapsed duration tersely: 3s, 1m 23s, 1h 2m."""
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def format_tool_call_block(tool_call: ToolCall) -> str:
    """Format a collapsed tool call invocation for the transcript."""
    invocation = format_tool_call_invocation(tool_call)
    if tool_call.name == "bash":
        return invocation
    return f"→ {invocation}"


def format_tool_call_invocation(tool_call: ToolCall) -> str:
    """Format a tool call as a concise human-readable line."""
    args = tool_call.arguments
    if tool_call.name == "read":
        path = _str_arg(args, "path")
        if path is None:
            return _fallback_invocation(tool_call)
        mode = _str_arg(args, "mode")
        symbol = _str_arg(args, "symbol")
        if mode == "outline":
            return f"read {path} (outline)"
        if symbol:
            return f"read {path} (symbol: {symbol})"
        return f"read {path}{_read_line_suffix(args)}"
    if tool_call.name == "edit":
        path = _str_arg(args, "path")
        return f"edit {path}" if path is not None else _fallback_invocation(tool_call)
    if tool_call.name == "write":
        path = _str_arg(args, "path")
        return f"write {path}" if path is not None else _fallback_invocation(tool_call)
    if tool_call.name == "bash":
        cmd = _str_arg(args, "command")
        if cmd is None:
            return _fallback_invocation(tool_call)
        timeout = _num_arg(args, "timeout")
        suffix = f" (timeout {timeout:g}s)" if timeout is not None else ""
        return f"$ {cmd}{suffix}"
    if tool_call.name == "glob":
        pattern = _str_arg(args, "pattern")
        return f"glob {pattern}" if pattern is not None else _fallback_invocation(tool_call)
    if tool_call.name == "grep":
        pattern = _str_arg(args, "pattern")
        path = _str_arg(args, "path")
        if pattern is None:
            return _fallback_invocation(tool_call)
        return f"grep {pattern!r} in {path}" if path else f"grep {pattern!r}"
    return _fallback_invocation(tool_call)


def format_tool_result_block(*, name: str, ok: bool, content: str) -> str:
    """Format a tool result preview for expanded transcript view."""
    status = "✓" if ok else "✗"
    lines = [f"{status} {name}"]
    if content:
        lines.append(_preview_text(content))
    return "\n".join(lines)


def _preview_text(text: str) -> str:
    lines = text.splitlines()
    if not lines:
        return text[:TOOL_RESULT_PREVIEW_CHARS]

    preview_lines = lines[:TOOL_RESULT_PREVIEW_LINES]
    preview = "\n".join(preview_lines)
    hidden_lines = max(0, len(lines) - len(preview_lines))

    truncated_chars = len(preview) > TOOL_RESULT_PREVIEW_CHARS
    if truncated_chars:
        preview = preview[:TOOL_RESULT_PREVIEW_CHARS].rstrip()

    if hidden_lines or truncated_chars:
        notes: list[str] = []
        if hidden_lines:
            notes.append(f"{hidden_lines} more line{'s' if hidden_lines != 1 else ''}")
        if truncated_chars:
            notes.append("additional text")
        preview = f"{preview}\n\n[Preview only: {', '.join(notes)} hidden · Ctrl+O to toggle]"
    return preview


def _read_line_suffix(args: dict[str, JSONValue]) -> str:
    offset = _int_arg(args, "offset")
    limit = _int_arg(args, "limit")
    if offset is None and limit is None:
        return ""
    start = 1 if offset is None else max(1, offset)
    if limit is None:
        return f":{start}-"
    return f":{start}-{start + max(1, limit) - 1}"


def _fallback_invocation(tool_call: ToolCall) -> str:
    if tool_call.arguments:
        rendered = str(tool_call.arguments)
        if len(rendered) > FALLBACK_INVOCATION_ARGS_CHARS:
            rendered = rendered[:FALLBACK_INVOCATION_ARGS_CHARS].rstrip() + "…"
        return f"{tool_call.name} {rendered}"
    return tool_call.name


def _str_arg(args: dict[str, JSONValue], key: str) -> str | None:
    value = args.get(key)
    return value if isinstance(value, str) else None


def _int_arg(args: dict[str, JSONValue], key: str) -> int | None:
    value = args.get(key)
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def _num_arg(args: dict[str, JSONValue], key: str) -> int | float | None:
    value = args.get(key)
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int | float) else None
