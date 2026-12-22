"""Tests for deterministic observation masking (`mask_observations`)."""

from __future__ import annotations

from collections.abc import Mapping

from minitau_agent.loop import run_agent_loop
from minitau_agent.message import (
    AgentMessage,
    AssistantMessage,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from minitau_agent.observation_mask import ObservationMaskConfig, mask_observations
from minitau_agent.tools import AgentTool, AgentToolResult
from minitau_agent.types import JSONValue
from minitau_ai.fake import FakeProvider
from pi_event_helpers import assistant_done, assistant_start, tool_call_end


def _pair(call: ToolCall, content: str, *, is_error: bool = False) -> list[AgentMessage]:
    return [
        AssistantMessage(content=[call], stop_reason="toolUse"),
        ToolResultMessage(
            tool_call_id=call.id,
            tool_name=call.name,
            content=content,
            is_error=is_error,
        ),
    ]


def test_immutability_and_disabled_mode() -> None:
    large = "x" * 2000
    original: list[AgentMessage] = [
        UserMessage(content="go"),
        *_pair(ToolCall(id="c1", name="bash", arguments={"command": "ls"}), large),
        *_pair(ToolCall(id="c2", name="read", arguments={"path": "a.py"}), "1"),
        *_pair(ToolCall(id="c3", name="read", arguments={"path": "b.py"}), "2"),
    ]
    before_contents = [m.content if isinstance(m, ToolResultMessage) else None for m in original]

    projected, saved = mask_observations(original, ObservationMaskConfig(enabled=False))
    assert saved == 0
    assert projected == original
    assert projected is not original

    projected_on, saved_on = mask_observations(original)
    assert saved_on > 0
    assert [m.content if isinstance(m, ToolResultMessage) else None for m in original] == (
        before_contents
    )
    assert isinstance(projected_on[2], ToolResultMessage)
    assert projected_on[2].content.startswith("[Folded bash output")


def test_preserves_tool_call_pairing_and_order() -> None:
    messages: list[AgentMessage] = [
        UserMessage(content="start"),
        *_pair(ToolCall(id="r1", name="read", arguments={"path": "./src/app.py"}), "A" * 500),
        *_pair(ToolCall(id="b1", name="bash", arguments={"command": "pytest"}), "line\n" * 400),
        *_pair(ToolCall(id="e1", name="edit", arguments={"path": "src/app.py"}), "edited"),
        *_pair(ToolCall(id="g1", name="grep", arguments={"pattern": "def "}), "hit\n" * 500),
        *_pair(ToolCall(id="r2", name="read", arguments={"path": "src/other.py"}), "other"),
    ]

    projected, saved = mask_observations(messages, ObservationMaskConfig(keep_recent_results=1))
    assert saved > 0
    assert len(projected) == len(messages)

    expected_call_ids: list[str] = []
    actual_result_ids: list[str] = []
    for orig, proj in zip(messages, projected, strict=True):
        assert type(orig) is type(proj)
        if isinstance(proj, AssistantMessage):
            expected_call_ids.extend(call.id for call in proj.tool_calls)
            assert orig is proj
        elif isinstance(proj, ToolResultMessage):
            actual_result_ids.append(proj.tool_call_id)

    assert expected_call_ids == actual_result_ids


def test_superseded_read_by_edit_write_and_read() -> None:
    content = "line\n" * 40
    messages: list[AgentMessage] = [
        UserMessage(content="edit files"),
        *_pair(ToolCall(id="r1", name="read", arguments={"path": "./src\\a.py"}), content),
        *_pair(ToolCall(id="e1", name="edit", arguments={"path": "src/a.py"}), "ok"),
        *_pair(ToolCall(id="r2", name="read", arguments={"path": "src/b.py"}), content),
        *_pair(ToolCall(id="w1", name="write", arguments={"path": "src/b.py"}), "ok"),
        *_pair(ToolCall(id="r3", name="read", arguments={"path": "src/c.py"}), content),
        *_pair(ToolCall(id="r4", name="read", arguments={"path": "src/c.py"}), "latest"),
    ]

    projected, saved = mask_observations(messages)
    r1 = projected[2]
    r2 = projected[6]
    r3 = projected[10]
    r4 = projected[12]

    assert isinstance(r1, ToolResultMessage)
    assert isinstance(r2, ToolResultMessage)
    assert isinstance(r3, ToolResultMessage)
    assert isinstance(r4, ToolResultMessage)

    assert "[Stale read of ./src\\a.py" in r1.content
    assert "edit" in r1.content
    assert "[Stale read of src/b.py" in r2.content
    assert "write" in r2.content
    assert "[Stale read of src/c.py" in r3.content
    assert "read" in r3.content
    assert r4.content == "latest"

    expected_saved = (
        (len(content) - len(r1.content))
        + (len(content) - len(r2.content))
        + (len(content) - len(r3.content))
    )
    assert saved == expected_saved


def test_failed_later_edit_does_not_supersede_read() -> None:
    content = "line\n" * 40
    messages: list[AgentMessage] = [
        *_pair(ToolCall(id="r1", name="read", arguments={"path": "a.py"}), content),
        *_pair(ToolCall(id="e1", name="edit", arguments={"path": "a.py"}), "boom", is_error=True),
    ]

    projected, saved = mask_observations(messages)
    assert saved == 0
    assert projected[1] == messages[1]


def test_short_read_not_replaced_with_longer_stub() -> None:
    messages: list[AgentMessage] = [
        *_pair(ToolCall(id="r1", name="read", arguments={"path": "a.py"}), "ok"),
        *_pair(ToolCall(id="e1", name="edit", arguments={"path": "a.py"}), "edited"),
    ]

    projected, saved = mask_observations(messages)
    assert saved == 0
    assert projected[1] == messages[1]


def test_sliding_window_folding_and_recent_kept_intact() -> None:
    bash_out = "\n".join(f"row {i}" for i in range(250)) + "\nCommand exited with code 1"
    grep_out = "\n".join(f"match {i}: foo" for i in range(250))
    glob_out = "\n".join(f"src/file_{i}.py" for i in range(250))
    recent_bash = "\n".join(f"recent {i}" for i in range(250))

    messages: list[AgentMessage] = [
        *_pair(ToolCall(id="b1", name="bash", arguments={"command": "pytest -q"}), bash_out),
        *_pair(ToolCall(id="g1", name="grep", arguments={"pattern": "foo"}), grep_out),
        *_pair(ToolCall(id="gl1", name="glob", arguments={"pattern": "**/*.py"}), glob_out),
        *_pair(ToolCall(id="b2", name="bash", arguments={"command": "ls -la"}), recent_bash),
    ]

    projected, saved = mask_observations(
        messages,
        ObservationMaskConfig(keep_recent_results=2, min_fold_chars=1200),
    )

    folded_bash = projected[1]
    folded_grep = projected[3]
    kept_glob = projected[5]
    kept_bash = projected[7]

    assert isinstance(folded_bash, ToolResultMessage)
    assert isinstance(folded_grep, ToolResultMessage)
    assert isinstance(kept_glob, ToolResultMessage)
    assert isinstance(kept_bash, ToolResultMessage)

    assert "Folded bash output" in folded_bash.content
    assert "cmd: pytest -q" in folded_bash.content
    assert "251 lines" in folded_bash.content
    assert "exit 1" in folded_bash.content

    assert "Folded grep output" in folded_grep.content
    assert "pattern: foo" in folded_grep.content
    assert "250 lines" in folded_grep.content

    assert kept_glob.content == glob_out
    assert kept_bash.content == recent_bash

    expected_saved = (len(bash_out) - len(folded_bash.content)) + (
        len(grep_out) - len(folded_grep.content)
    )
    assert saved == expected_saved


def test_small_outputs_under_threshold_untouched() -> None:
    small = "x" * 1199
    messages: list[AgentMessage] = [
        *_pair(ToolCall(id="b1", name="bash", arguments={"command": "echo hi"}), small),
        *_pair(ToolCall(id="r1", name="read", arguments={"path": "a.py"}), "1"),
        *_pair(ToolCall(id="r2", name="read", arguments={"path": "b.py"}), "2"),
    ]

    projected, saved = mask_observations(
        messages,
        ObservationMaskConfig(keep_recent_results=1, min_fold_chars=1200),
    )
    assert saved == 0
    assert projected[1] == messages[1]


async def test_loop_masks_outbound_request_without_mutating_history() -> None:
    big_output = "output line\n" * 200
    call1 = ToolCall(id="b1", name="bash", arguments={"command": "pytest"})
    call2 = ToolCall(id="r1", name="read", arguments={"path": "a.py"})
    call3 = ToolCall(id="e1", name="edit", arguments={"path": "a.py"})

    async def bash_exec(_args: Mapping[str, JSONValue]) -> AgentToolResult:
        return AgentToolResult(content=big_output)

    async def read_exec(_args: Mapping[str, JSONValue]) -> AgentToolResult:
        return AgentToolResult(content="file body\n" * 30)

    async def edit_exec(_args: Mapping[str, JSONValue]) -> AgentToolResult:
        return AgentToolResult(content="ok")

    tools = [
        AgentTool(name="bash", description="bash", parameters={}, execute_fn=bash_exec),
        AgentTool(name="read", description="read", parameters={}, execute_fn=read_exec),
        AgentTool(name="edit", description="edit", parameters={}, execute_fn=edit_exec),
    ]
    provider = FakeProvider(
        [
            [
                assistant_start(),
                tool_call_end(call1),
                assistant_done(AssistantMessage(content=[call1])),
            ],
            [
                assistant_start(),
                tool_call_end(call2),
                assistant_done(AssistantMessage(content=[call2])),
            ],
            [
                assistant_start(),
                tool_call_end(call3),
                assistant_done(AssistantMessage(content=[call3])),
            ],
            [assistant_start(), assistant_done(AssistantMessage(content="done"))],
        ]
    )
    messages: list[AgentMessage] = []

    events = [
        event
        async for event in run_agent_loop(
            provider=provider,
            model="m",
            system="s",
            messages=messages,
            tools=tools,
            prompts=[UserMessage(content="go")],
        )
    ]

    # Persisted history retains full unmasked tool outputs.
    persisted_bash = messages[2]
    persisted_read = messages[4]
    assert isinstance(persisted_bash, ToolResultMessage)
    assert isinstance(persisted_read, ToolResultMessage)
    assert persisted_bash.content == big_output
    assert persisted_read.content == "file body\n" * 30

    # Tool execution events also retain full content.
    bash_end = next(
        e for e in events if e.type == "tool_execution_end" and e.tool_call_id == "b1"
    )
    assert bash_end.result.content == big_output

    # Outbound request on the 4th provider call has both masking rules applied.
    fourth_request_msgs = provider.calls[3][2]
    outbound_bash = fourth_request_msgs[2]
    outbound_read = fourth_request_msgs[4]
    assert isinstance(outbound_bash, ToolResultMessage)
    assert isinstance(outbound_read, ToolResultMessage)
    assert outbound_bash.content.startswith("[Folded bash output")
    assert outbound_read.content.startswith("[Stale read of a.py")
