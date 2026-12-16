from minitau_agent.events import GuardTriggeredEvent
from minitau_agent.execution import SelfImprovementConfig
from minitau_agent.harness import AgentHarness, AgentHarnessConfig
from minitau_agent.message import AssistantMessage, ToolCall, ToolResultMessage
from minitau_agent.provider_events import AssistantDoneEvent
from minitau_ai.fake import FakeProvider
from minitau_coding.rendering import EventRenderer


async def task(limit=None, enabled=True):
    streams = [
        [
            AssistantDoneEvent(
                reason="toolUse",
                message=AssistantMessage(
                    stop_reason="toolUse",
                    content=[ToolCall(id=str(i), name="missing") for i in batch],
                ),
            )
        ]
        for batch in [[1], [2], [3], [4], [5, 6]]
    ]
    p = FakeProvider(streams)
    h = AgentHarness(
        AgentHarnessConfig(
            p, "test", "base", max_turns=limit, self_improvement=SelfImprovementConfig(enabled)
        )
    )
    events = [e async for e in h.prompt("go")]
    return p, h, events


async def test_g10_system_only():
    p, h, events = await task()
    assert [e.level for e in events if isinstance(e, GuardTriggeredEvent)] == [1, 2, 3]
    assert "WARNING" in p.calls[3][1] and "REFLECTION" in p.calls[4][1]
    assert all("WARNING" not in m.text for m in h.messages)


async def test_g11_stop():
    p, h, events = await task()
    assert len(p.calls) == 5
    assert len([m for m in h.messages if isinstance(m, ToolResultMessage)]) == 6
    assert h.messages[-1].stop_reason == "error"
    renderer = EventRenderer(emit_line=lambda *_: None, emit_chunk=lambda *_: None, streaming=False)
    for e in events:
        renderer.render(e)
    assert renderer.finish() == 1


async def test_g12_priority_and_disabled():
    _, h, _ = await task(limit=5)
    assert "max_turns" in h.messages[-1].error_message
    p, _, events = await task(enabled=False)
    assert len(p.calls) == 6 and all(c[1] == "base" for c in p.calls)
    assert not any(isinstance(e, GuardTriggeredEvent) for e in events)


async def test_turn_limit_does_not_call_compaction_hook():
    from minitau_agent.loop import run_agent_loop

    calls = []

    async def hook():
        calls.append(True)
        if len(calls) > 1:
            raise AssertionError("would start another model request")
        for event in ():
            yield event

    message = AssistantMessage(stop_reason="toolUse", content=[ToolCall(id="1", name="missing")])
    p = FakeProvider([[AssistantDoneEvent(reason="toolUse", message=message)]])
    events = [
        e
        async for e in run_agent_loop(
            provider=p,
            model="m",
            system="",
            messages=[],
            tools=[],
            before_model_request=hook,
            max_turns=1,
        )
    ]
    assert len(calls) == len(p.calls) == 1
    assert "max_turns" in events[-1].messages[-1].error_message
