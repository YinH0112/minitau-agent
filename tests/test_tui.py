from __future__ import annotations

from pathlib import Path

import pytest

from minitau_agent.events import (
    AgentEndEvent,
    AgentStartEvent,
    ExperienceRetrievedEvent,
    GuardTriggeredEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    VerificationResultEvent,
    VerificationRetryEvent,
    VerificationStartedEvent,
)
from minitau_agent.message import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from minitau_agent.provider_events import AssistantDoneEvent, TextDeltaEvent
from minitau_agent.tools import AgentToolResult
from minitau_ai.fake import FakeProvider
from minitau_coding.session import CodingSession, CodingSessionConfig
from minitau_coding.session_manager import SessionManager
from minitau_coding.tui.adapter import TuiEventAdapter
from minitau_coding.tui.app import MiniTauTuiApp
from minitau_coding.tui.autocomplete import build_completion_state
from minitau_coding.tui.state import TuiState, format_tool_call_invocation
from minitau_coding.tui.themes import (
    BUILTIN_TUI_THEME_NAMES,
    TuiThemeError,
    get_tui_theme,
    next_tui_theme_name,
    parse_tui_theme_json,
)


def test_builtin_themes_load_and_cycle() -> None:
    assert BUILTIN_TUI_THEME_NAMES == ("minitau-dark", "minitau-light", "high-contrast")
    dark = get_tui_theme("minitau-dark")
    light = get_tui_theme("minitau-light")
    assert dark.dark is True
    assert light.dark is False
    assert next_tui_theme_name("minitau-dark") == "minitau-light"
    assert next_tui_theme_name("minitau-light") == "high-contrast"
    assert next_tui_theme_name("high-contrast") == "minitau-dark"
    with pytest.raises(TuiThemeError):
        parse_tui_theme_json({"name": "broken"})


def test_tool_call_invocation_formatting() -> None:
    assert format_tool_call_invocation(
        ToolCall(id="1", name="read", arguments={"path": "a.py", "mode": "outline"})
    ) == "read a.py (outline)"
    assert format_tool_call_invocation(
        ToolCall(id="2", name="read", arguments={"path": "a.py", "symbol": "main"})
    ) == "read a.py (symbol: main)"
    assert format_tool_call_invocation(
        ToolCall(id="3", name="bash", arguments={"command": "pytest", "timeout": 30})
    ) == "$ pytest (timeout 30s)"
    assert format_tool_call_invocation(
        ToolCall(id="4", name="grep", arguments={"pattern": "TODO", "path": "src"})
    ) == "grep 'TODO' in src"


def test_adapter_streaming_and_self_improvement_events() -> None:
    state = TuiState()
    adapter = TuiEventAdapter(state)

    adapter.apply(AgentStartEvent())
    assert state.running is True

    adapter.apply(
        ExperienceRetrievedEvent(count=2, experience_ids=["e1", "e2"], source="task_start")
    )
    adapter.apply(MessageStartEvent(message=AssistantMessage(content="")))
    adapter.apply(
        MessageUpdateEvent(
            message=AssistantMessage(content=""),
            assistant_message_event=TextDeltaEvent(
                content_index=0, delta="Hel", partial=AssistantMessage(content="Hel")
            ),
        )
    )
    assert state.assistant_buffer == "Hel"
    adapter.apply(MessageEndEvent(message=AssistantMessage(content="Hello world")))
    assert state.assistant_buffer == ""
    assert any(item.role == "assistant" and item.text == "Hello world" for item in state.items)

    adapter.apply(
        ToolExecutionStartEvent(tool_call_id="t1", tool_name="read", args={"path": "x.py"})
    )
    adapter.apply(
        ToolExecutionEndEvent(
            tool_call_id="t1",
            tool_name="read",
            result=AgentToolResult(content="print(1)"),
            is_error=False,
        )
    )
    tool_item = state.find_tool_item("t1")
    assert tool_item is not None
    assert tool_item.tool_result_text is not None
    assert not tool_item.tool_is_error

    adapter.apply(
        GuardTriggeredEvent(
            detector="repeat_tool",
            level=1,
            repeat_count=3,
            summary="Repeated read",
            stopped=False,
        )
    )
    assert any(item.role == "guard" and item.badge == "GUARD ×3" for item in state.items)
    adapter.apply(AgentEndEvent())
    assert state.running is False


def test_adapter_defers_and_drops_rejected_candidate_when_verify_enabled() -> None:
    state = TuiState()
    adapter = TuiEventAdapter(state, defer_final_text=True)

    adapter.apply(AgentStartEvent())
    adapter.apply(MessageEndEvent(message=AssistantMessage(content="Bad candidate")))
    assert not any(item.role == "assistant" for item in state.items)

    adapter.apply(VerificationStartedEvent(item_count=1, source="rules"))
    adapter.apply(
        VerificationResultEvent(
            passed=False,
            passed_count=0,
            failed_count=1,
            pending_count=0,
            stale_count=0,
            unknown_count=0,
            report_text="tests failed",
        )
    )
    adapter.apply(VerificationRetryEvent(attempt=1, max_attempts=2, missing_summary="run pytest"))
    adapter.apply(AgentEndEvent())

    assert not any(
        item.role == "assistant" and item.text == "Bad candidate" for item in state.items
    )
    assert any(item.role == "verification" and item.badge == "FAIL" for item in state.items)


def test_state_load_messages() -> None:
    state = TuiState()
    state.load_messages(
        [
            UserMessage(content="hi"),
            AssistantMessage(
                content=[ToolCall(id="c1", name="read", arguments={"path": "README.md"})]
            ),
            ToolResultMessage(tool_call_id="c1", tool_name="read", content="# Title"),
            AssistantMessage(content="Done"),
        ]
    )
    assert [item.role for item in state.items] == ["user", "tool", "assistant"]
    assert state.items[1].tool_result_text is not None


def test_autocomplete_slash_and_theme() -> None:
    all_state = build_completion_state("/")
    assert all_state is not None
    assert any(item.value == "/help" for item in all_state.items)
    assert any(item.value == "/theme" for item in all_state.items)

    theme_state = build_completion_state("/theme min")
    assert theme_state is not None
    assert [item.value for item in theme_state.items] == [
        "/theme minitau-dark",
        "/theme minitau-light",
    ]
    assert build_completion_state("//not-a-command") is None
    assert build_completion_state("plain text") is None


async def test_tui_app_mounts_and_handles_bindings(tmp_path: Path) -> None:
    manager = SessionManager(tmp_path)
    provider = FakeProvider(
        streams=[
            [
                AssistantDoneEvent(
                    reason="stop",
                    message=AssistantMessage(content="Hello from **MiniTau** TUI!"),
                )
            ]
        ]
    )
    config = CodingSessionConfig(cwd=tmp_path, provider=provider, model="fake-model")
    session = await CodingSession.new(config, session_id=manager.create(), title="TUI test")

    app = MiniTauTuiApp(session, manager)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        assert app.theme == "minitau-dark"
        assert not app.has_class("-hide-sidebar")

        # Toggle theme via Ctrl+T
        await pilot.press("ctrl+t")
        assert app.theme == "minitau-light"

        # Toggle sidebar via Ctrl+B
        await pilot.press("ctrl+b")
        assert app.has_class("-hide-sidebar")
        await pilot.press("ctrl+b")
        assert not app.has_class("-hide-sidebar")

        # Toggle tool output via Ctrl+O
        assert app.state.show_tool_results is False
        await pilot.press("ctrl+o")
        assert app.state.show_tool_results is True

        # Submit prompt and wait for FakeProvider response
        prompt = app.query_one("#prompt")
        prompt.focus()
        await pilot.press("h", "i", "enter")
        await pilot.pause(0.2)
        assert any(
            item.role == "assistant" and "MiniTau" in item.text for item in app.state.items
        )

        # Clear visible view (history stays intact)
        await pilot.press("ctrl+l")
        assert app.state.items == []
        assert len(session.messages) >= 2

        # Click sidebar CONTROLS toggles
        assert session.self_improvement.memory_enabled is False
        await pilot.click("#control-memory")
        await pilot.pause()
        assert session.self_improvement.memory_enabled is True

        assert session.self_improvement.verification_enabled is False
        await pilot.click("#control-verify")
        await pilot.pause()
        assert session.self_improvement.verification_enabled is True
        assert app.adapter._defer_final_text is True

        assert session.self_improvement.loop_guard_enabled is True
        await pilot.click("#control-guard")
        await pilot.pause()
        assert session.self_improvement.loop_guard_enabled is False
