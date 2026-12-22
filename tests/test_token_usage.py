from __future__ import annotations

import json

from pydantic import ValidationError

from minitau_agent.events import PolicyWarningEvent, VerificationStartedEvent
from minitau_agent.execution.models import SelfImprovementConfig
from minitau_agent.execution.policy import CompositeExecutionPolicy
from minitau_agent.message import AssistantMessage, TokenUsage, UserMessage
from minitau_agent.provider_events import AssistantDoneEvent
from minitau_ai._provider_events import RawStreamEnd, RawTextDelta
from minitau_ai.fake import FakeProvider
from minitau_ai.openai_compatible import _build_chat_payload, _split_system_prompt
from minitau_ai.stream import canonicalize_provider_stream


async def _collect_stream(events: list[object]) -> list[object]:
    async def source():
        for event in events:
            yield event

    return [
        event
        async for event in canonicalize_provider_stream(
            source(),
            provider="openai-compatible",
            model="test-model",
        )
    ]


def test_token_usage_wire_model_and_backward_compat() -> None:
    usage = TokenUsage(
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        cached_tokens=64,
    )
    dumped = usage.model_dump(by_alias=True)
    assert dumped == {
        "promptTokens": 100,
        "completionTokens": 20,
        "totalTokens": 120,
        "cachedTokens": 64,
    }
    assert TokenUsage.model_validate(dumped) == usage

    try:
        TokenUsage.model_validate({"unknownField": 1})
    except ValidationError:
        pass
    else:
        raise AssertionError("Expected ValidationError for unknown field")

    # Legacy JSONL AssistantMessage without usage field must still validate
    legacy_line = json.dumps(
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "hello"}],
            "provider": "openai-compatible",
            "model": "m",
            "stopReason": "stop",
            "timestamp": 123456,
        }
    )
    legacy = AssistantMessage.model_validate_json(legacy_line)
    assert legacy.usage is None
    assert legacy.text == "hello"

    with_usage = AssistantMessage(content="hi", usage=usage)
    roundtrip = AssistantMessage.model_validate_json(with_usage.model_dump_json(by_alias=True))
    assert roundtrip.usage == usage


async def test_stream_parses_openai_and_deepseek_cached_tokens() -> None:
    openai_events = await _collect_stream(
        [
            RawTextDelta(delta="ok"),
            RawStreamEnd(
                finish_reason="stop",
                usage={
                    "prompt_tokens": 200,
                    "completion_tokens": 50,
                    "total_tokens": 250,
                    "prompt_tokens_details": {"cached_tokens": 128},
                },
            ),
        ]
    )
    openai_done = openai_events[-1]
    assert isinstance(openai_done, AssistantDoneEvent)
    assert openai_done.message.usage == TokenUsage(
        prompt_tokens=200,
        completion_tokens=50,
        total_tokens=250,
        cached_tokens=128,
    )

    deepseek_events = await _collect_stream(
        [
            RawTextDelta(delta="ok"),
            RawStreamEnd(
                finish_reason="stop",
                usage={
                    "prompt_tokens": 300,
                    "completion_tokens": 40,
                    "total_tokens": 340,
                    "prompt_cache_hit_tokens": 256,
                },
            ),
        ]
    )
    deepseek_done = deepseek_events[-1]
    assert isinstance(deepseek_done, AssistantDoneEvent)
    assert deepseek_done.message.usage == TokenUsage(
        prompt_tokens=300,
        completion_tokens=40,
        total_tokens=340,
        cached_tokens=256,
    )

    no_usage_events = await _collect_stream(
        [RawTextDelta(delta="ok"), RawStreamEnd(finish_reason="stop", usage=None)]
    )
    no_usage_done = no_usage_events[-1]
    assert isinstance(no_usage_done, AssistantDoneEvent)
    assert no_usage_done.message.usage is None

    empty_usage_events = await _collect_stream(
        [RawTextDelta(delta="ok"), RawStreamEnd(finish_reason="stop", usage={})]
    )
    empty_usage_done = empty_usage_events[-1]
    assert isinstance(empty_usage_done, AssistantDoneEvent)
    assert empty_usage_done.message.usage is None


def test_split_system_prompt_and_cache_aligned_payload() -> None:
    base = "You are MiniTau."
    msgs = [UserMessage(content="run pytest"), AssistantMessage(content="working")]

    # Without dynamic context: payload matches original layout exactly
    assert _split_system_prompt(base) == (base, "")
    plain_payload = _build_chat_payload(model="m", system=base, messages=msgs, tools=[])
    assert plain_payload["messages"] == [
        {"role": "system", "content": base},
        {"role": "user", "content": "run pytest"},
        {"role": "assistant", "content": "working"},
    ]

    # With dynamic context markers: invariant base stays at [0], history stays at [1:-1],
    # dynamic suffix moves to trailing system message at [-1]
    for marker_block in (
        "[Memory] 不可信历史参考数据。",
        "[Loop Guard WARNING] repeat detected",
        "[Verification] 1. test pending",
    ):
        combined = f"{base}\n\n{marker_block}"
        split_base, split_suffix = _split_system_prompt(combined)
        assert split_base == base
        assert split_suffix == marker_block

        aligned = _build_chat_payload(model="m", system=combined, messages=msgs, tools=[])
        wire = aligned["messages"]
        assert isinstance(wire, list)
        assert wire[0] == {"role": "system", "content": base}
        assert wire[1:-1] == plain_payload["messages"][1:]
        assert wire[-1] == {"role": "system", "content": marker_block}

    # Multiple dynamic blocks split at the earliest marker
    multi = f"{base}\n\n[Memory] hint\n\n[Loop Guard WARNING] stop"
    assert _split_system_prompt(multi) == (base, "[Memory] hint\n\n[Loop Guard WARNING] stop")


async def test_policy_verification_rules_only_skips_aux_llm() -> None:
    config = SelfImprovementConfig(
        loop_guard_enabled=False,
        memory_enabled=False,
        verification_enabled=True,
    )
    provider = FakeProvider([])
    policy = CompositeExecutionPolicy(
        config,
        provider,
        "fake",
        None,
        verification_rules_only=True,
    )
    events = [event async for event in policy.start_task("运行完整测试", signal=None)]
    assert provider.calls == []
    assert not any(isinstance(e, PolicyWarningEvent) for e in events)
    started = [e for e in events if isinstance(e, VerificationStartedEvent)]
    assert len(started) == 1
    assert started[0].source == "rules"
    assert started[0].item_count == 1
