"""Tests for asymmetric-billing token optimizations (1 : 10 : 40).

Covers:
1. Ski-Rental generational observation masking (`mask_observations_generational`)
2. Cache-forked compaction (`run_compaction(..., cache_fork_system=...)`)
3. Line-anchored zero-echo `edit` (`startLine`, `endLine`, `anchor`, `newText`)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from minitau_agent.compaction import (
    CACHE_FORK_COMPACTION_PROMPT,
    run_compaction,
)
from minitau_agent.message import (
    AgentMessage,
    AssistantMessage,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from minitau_agent.observation_mask import (
    GenerationalMaskState,
    ObservationMaskConfig,
    mask_observations_generational,
)
from minitau_ai.fake import FakeProvider
from minitau_coding.tools import ToolInputError, create_edit_tool
from pi_event_helpers import assistant_done, assistant_start


def _pair(call: ToolCall, content: str) -> list[AgentMessage]:
    return [
        AssistantMessage(content=[call], stop_reason="toolUse"),
        ToolResultMessage(
            tool_call_id=call.id,
            tool_name=call.name,
            content=content,
        ),
    ]


def test_generational_mask_defers_folding_until_break_even() -> None:
    cfg = ObservationMaskConfig(
        enabled=True,
        keep_recent_results=1,
        min_fold_chars=200,
        cache_hit_price=0.1,
        force_fold_chars=50_000,
    )
    state = GenerationalMaskState()

    messages: list[AgentMessage] = [
        UserMessage(content="go"),
        *_pair(ToolCall(id="c1", name="bash", arguments={"command": "pytest"}), "A" * 500),
        *_pair(ToolCall(id="c2", name="read", arguments={"path": "a.py"}), "B" * 2000),
    ]

    # Turn 1: cached rent of 500 chars * 0.1 = 50 << rebuild penalty (~2250).
    proj, saved, flushed = mask_observations_generational(messages, state, cfg)
    assert flushed is False
    assert saved == 0
    assert proj[2] == messages[2]

    # Subsequent turns accumulate rent until break-even triggers a batch flush.
    flushed_any = False
    for _ in range(80):
        proj, saved, flushed = mask_observations_generational(messages, state, cfg)
        if flushed:
            flushed_any = True
            assert saved > 0
            assert isinstance(proj[2], ToolResultMessage)
            assert proj[2].content.startswith("[Folded bash output")
            break
    assert flushed_any is True
    assert state.generation == 1

    # Next turn stays append-only with the frozen stub intact.
    messages.extend(_pair(ToolCall(id="c3", name="read", arguments={"path": "b.py"}), "ok"))
    proj_next, saved_next, flushed_next = mask_observations_generational(messages, state, cfg)
    assert flushed_next is False
    assert saved_next > 0
    assert isinstance(proj_next[2], ToolResultMessage)
    assert proj_next[2].content.startswith("[Folded bash output")


async def test_cache_forked_compaction_reuses_warm_prefix() -> None:
    provider = FakeProvider(
        [[assistant_start(), assistant_done(AssistantMessage(content="Goal: done"))]]
    )
    history: list[AgentMessage] = [
        UserMessage(content="fix the bug"),
        AssistantMessage(content="working on it"),
    ]
    summary = await run_compaction(
        provider=provider,
        model="fake",
        messages=history,
        cache_fork_system="INVARIANT BASE SYSTEM",
        cache_fork_tools=[],
    )
    assert summary == "Goal: done"
    assert len(provider.calls) == 1
    _model, system, messages, _tools = provider.calls[0]
    assert system == "INVARIANT BASE SYSTEM"
    assert messages[:2] == history
    assert isinstance(messages[-1], UserMessage)
    assert messages[-1].content == CACHE_FORK_COMPACTION_PROMPT


async def test_line_anchor_edit_replaces_range_without_echoing_old_text(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    original = (
        "def old_fn(x: int) -> int:\n"
        "    a = x + 1\n"
        "    b = a * 2\n"
        "    return b\n"
        "\n"
        "KEEP = True\n"
    )
    target.write_text(original, encoding="utf-8")
    tool = create_edit_tool(cwd=tmp_path)

    result = await tool.execute(
        {
            "path": "sample.py",
            "startLine": 1,
            "endLine": 4,
            "anchor": "def old_fn",
            "newText": "def new_fn(x: int) -> int:\n    return (x + 1) * 2\n",
        }
    )
    assert "Successfully replaced 1 block(s)" in result.content
    assert target.read_text(encoding="utf-8") == (
        "def new_fn(x: int) -> int:\n"
        "    return (x + 1) * 2\n"
        "\n"
        "KEEP = True\n"
    )


async def test_line_anchor_edit_rejects_mismatched_anchor(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    target.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    tool = create_edit_tool(cwd=tmp_path)

    with pytest.raises(ToolInputError, match="Anchor mismatch"):
        await tool.execute(
            {
                "path": "sample.py",
                "startLine": 2,
                "endLine": 2,
                "anchor": "wrong_anchor",
                "newText": "BETA",
            }
        )
    assert target.read_text(encoding="utf-8") == "alpha\nbeta\ngamma\n"
