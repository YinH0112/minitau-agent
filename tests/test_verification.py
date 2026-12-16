import pytest

from minitau_agent.events import VerificationRetryEvent
from minitau_agent.execution.models import ExecutionStep, SelfImprovementConfig
from minitau_agent.harness import AgentHarness, AgentHarnessConfig
from minitau_agent.message import AssistantMessage, ToolCall
from minitau_agent.provider_events import AssistantDoneEvent
from minitau_agent.verification.checklist import merge, rules
from minitau_agent.verification.models import ChecklistItem
from minitau_agent.verification.models import VerificationStatus as S
from minitau_agent.verification.verifier import Verifier
from minitau_ai.fake import FakeProvider
from minitau_coding.rendering import EventRenderer

CONFIG = SelfImprovementConfig(False, False, True)


def check(cmd="pytest", text="1 passed", rev=0, code=0, kind="test"):
    item = ChecklistItem(kind=kind, full_suite=True)
    v = Verifier([item], CONFIG)
    v.observe(
        ExecutionStep(
            1,
            "bash",
            {},
            {"command": cmd, "exit_code": code, "truncated": True},
            text,
            "failure" if code else "success",
            0,
        )
    )
    return v.status(item, rev)


def test_v01_rules():
    assert not rules("如何运行测试？")
    assert [x.kind for x in rules("修改 a.py 并运行完整测试和构建")] == ["file", "test", "build"]
    assert rules("执行命令 git status")[0].target == "git status"


def test_v02_llm_cannot_drop_requirements():
    assert merge('[{"kind":"semantic"}]', rules("测试"), "测试")[0].kind == "test"


@pytest.mark.parametrize(
    "cmd", ["pytest -q", "python -m pytest", "uv run pytest", "uv run python -m pytest -v"]
)
def test_v03_real(cmd):
    assert check(cmd) == S.PASSED


@pytest.mark.parametrize(
    "cmd", ['echo "pytest passed"', "pytest && echo 1 passed", "printf pytest"]
)
def test_v04_echo(cmd):
    assert check(cmd) == S.PENDING


@pytest.mark.parametrize("text", ["collected 0 items", "no tests ran", "...", "0 passed"])
def test_v05_no_evidence(text):
    assert check(text=text) == S.FAILED


def test_v06_nonzero():
    assert check(code=1) == S.FAILED


def test_v07_scope():
    assert check("pytest tests/test_a.py") == S.PENDING


def test_v08_revision():
    assert check(rev=1) == S.STALE


def test_v09_build():
    assert check("npm run build", kind="build", rev=1) == S.STALE


def test_v10_unknown():
    d, events = Verifier([ChecklistItem(kind="semantic")], CONFIG).decide(0)
    assert not d.should_continue and events[0].unknown_count == 1


def response(text):
    m = AssistantMessage(content=text)
    return [AssistantDoneEvent(reason="stop", message=m)]


async def render(streams, limit=None):
    p = FakeProvider([response("invalid"), *streams])
    h = AgentHarness(AgentHarnessConfig(p, "m", "base", self_improvement=CONFIG, max_turns=limit))
    output = []
    r = EventRenderer(
        emit_line=lambda s, e: output.append((s, e)),
        emit_chunk=lambda *_: None,
        streaming=True,
        defer_final_text=True,
    )
    events = [e async for e in h.prompt("运行完整测试")]
    for event in events:
        r.render(event)
    return p, events, [s for s, e in output if not e], r.finish()


async def test_v11_fallback_and_v12_no_false_success():
    p, events, text, code = await render([response("all passed")] * 3)
    assert events[1].source == "rules" and p.calls[0][3] == []
    assert len([e for e in events if isinstance(e, VerificationRetryEvent)]) == 2
    assert "pending" in p.calls[-1][1] and not text and code == 1


async def test_v13_request_cap():
    streams = [
        [
            AssistantDoneEvent(
                reason="toolUse",
                message=AssistantMessage(
                    stop_reason="toolUse", content=[ToolCall(id=str(i), name="read")]
                ),
            )
        ]
        for i in range(10)
    ]
    p, _, text, code = await render([response("done"), *streams])
    assert len(p.calls) == 1 + 1 + 2 * 4 and not text and code == 1


async def test_v14_max_turns():
    p, _, text, code = await render([response("done")] * 3, 1)
    assert len(p.calls) == 2 and not text and code == 1


def test_no_delta_or_truncated_success_leaks():
    from minitau_agent.events import MessageEndEvent, MessageUpdateEvent, VerificationStartedEvent
    from pi_event_helpers import text_delta

    stdout = []

    def emit(text, error):
        if not error:
            stdout.append(text)

    r = EventRenderer(emit_line=emit, emit_chunk=emit, streaming=True, defer_final_text=True)
    r.render(VerificationStartedEvent(item_count=1, source="rules"))
    delta = text_delta("done")
    r.render(MessageUpdateEvent(message=delta.partial, assistant_message_event=delta))
    r.render(MessageEndEvent(message=AssistantMessage(content="done", stop_reason="length")))
    assert not stdout and r.finish() == 1
