import asyncio
from itertools import product

import pytest

from minitau_agent.execution import SelfImprovementConfig as Config
from minitau_agent.experience.storage import ExperienceStore
from minitau_agent.harness import AgentHarness, AgentHarnessConfig
from minitau_agent.message import AssistantMessage, ToolCall
from minitau_agent.tools import AgentTool, AgentToolResult
from minitau_ai.fake import FakeProvider
from minitau_coding.rendering import EventRenderer
from minitau_coding.session import CodingSession, CodingSessionConfig
from pi_event_helpers import assistant_done


def answer(text):
    return [assistant_done(AssistantMessage(content=text))]


def call(i, cmd="pytest"):
    return [
        assistant_done(
            AssistantMessage(
                content=[ToolCall(id=str(i), name="bash", arguments={"command": cmd})],
                stop_reason="toolUse",
            )
        )
    ]


async def execute(args):
    cmd = args["command"]
    ok = cmd == "uv run pytest"
    return AgentToolResult(
        "2 passed" if ok else "ModuleNotFoundError: foo", {"command": cmd, "exit_code": int(not ok)}
    )


PLAN = answer('[{"kind":"test"}]')
LEARN = answer(
    '[{"kind":"success","keywords":["pytest"],"action":"uv run pytest","evidence_step":5}]'
)
ALL = Config(True, True, True)


def harness(tmp_path, p, flags=ALL):
    return AgentHarness(
        AgentHarnessConfig(
            p,
            "fake",
            "project rules",
            tools=[AgentTool("bash", "", {}, execute)],
            workspace_root=tmp_path,
            self_improvement=flags,
        )
    )


async def test_e2e_01_guard_recovers(tmp_path):
    p = FakeProvider([call(1), call(2), call(3), call(4, "uv run pytest"), answer("fixed")])
    h = harness(tmp_path, p, Config())
    events = [e async for e in h.prompt("pytest")]
    assert "WARNING" in p.calls[3][1]
    assert len(p.calls) == 5 and h.messages[-1].text == "fixed"
    assert events[-1].type == "agent_end"


async def test_e2e_02_reuse_03_false_completion_04_combined(tmp_path):
    p = FakeProvider(
        [
            PLAN,
            *[call(i) for i in range(4)],
            answer("false"),
            call(5, "uv run pytest"),
            answer("confirmed"),
            LEARN,
        ]
    )
    h = harness(tmp_path, p)
    out = []
    r = EventRenderer(
        emit_line=lambda s, e: out.append((s, e)),
        emit_chunk=lambda *_: None,
        streaming=True,
        defer_final_text=True,
    )
    events = [e async for e in h.prompt("运行 pytest")]
    for event in events:
        r.render(event)
    assert [s for s, e in out if not e] == ["confirmed"] and r.finish() == 0
    assert "[Verification]" in p.calls[6][1] and "REFLECTION" in p.calls[5][1]
    assert any(e.type == "experience_retrieved" and e.source == "reflection" for e in events)
    assert events[-1].saved_count == 1 and p.calls[-1][3] == []
    p2 = FakeProvider([call(6, "uv run pytest"), answer("ok")])
    session = harness(tmp_path, p2, Config(False, True, False))
    _ = [e async for e in session.prompt("pytest")]
    assert "uv run pytest" in p2.calls[0][1] and "不可信" in p2.calls[0][1]
    store = ExperienceStore(tmp_path)
    store.load()
    assert store.records[0].success_count == 1


@pytest.mark.parametrize("flags", list(product([False, True], repeat=3)))
async def test_e2e_05_session_lifecycle(tmp_path, flags):
    config = Config(*flags)
    p = FakeProvider([answer("one"), answer("two"), answer("summary"), answer("three")])
    launch = CodingSessionConfig(tmp_path, p, "fake", self_improvement=config)
    s = await CodingSession.new(launch, session_id="fresh", title="")
    for _i in range(2):
        _ = [e async for e in s.prompt("hello")]
    events = [e async for e in s.compact()]
    assert not events[-1].aborted
    path = tmp_path / ".minitau" / "sessions" / "fresh.jsonl"
    resumed = await CodingSession.resume(launch, path=path)
    await resumed.branch_to((await resumed.tree_choices())[-1].entry_id)
    await resumed.set_model("switched")
    events = [e async for e in resumed.prompt("hello")]
    assert len(p.calls) == 4 and p.calls[-1][0] == "switched"
    assert resumed.verification_enabled == flags[2]
    assert any(e.type == "experience_retrieved" for e in events) == flags[1]
    assert "experience_retrieved" not in path.read_text(encoding="utf8")


@pytest.mark.parametrize("stage", ["plan", "main", "tool", "retry", "extract"])
async def test_e2e_05_cancel(tmp_path, stage):
    closed = []

    class Cancellable(FakeProvider):
        async def stream_response(self, **kwargs):
            system = kwargs["system"]
            kind = (
                "plan"
                if system.startswith("[Verification checklist]")
                else "extract"
                if system.startswith("[Memory extraction]")
                else "main"
            )
            try:
                if stage == kind:
                    h.cancel()
                    if kind != "main":
                        await asyncio.sleep(2)
                    return
                async for e in super().stream_response(**kwargs):
                    yield e
            finally:
                closed.append(kind)

    p = Cancellable(
        [PLAN, answer("false")]
        if stage == "retry"
        else [PLAN, call(1), call(2, "uv run pytest"), answer("done")]
    )
    h = harness(tmp_path, p)
    async with asyncio.timeout(1):
        async for event in h.prompt("运行 pytest"):
            if (stage == "tool" and event.type == "tool_execution_start") or (
                stage == "retry" and event.type == "verification_retry"
            ):
                h.cancel()
    assert not h.is_running and closed
    assert closed[-1] == (stage if stage in {"plan", "extract"} else "main")
    assert not ExperienceStore(tmp_path).path.exists()


async def test_budget_drops_memory_before_base(tmp_path):
    from minitau_agent.experience.models import ExperienceRecord

    store = ExperienceStore(tmp_path)
    store.upsert(
        ExperienceRecord(action="x" * 220, keywords=["pytest"], kind="success", evidence_step=1)
    )
    store.save()
    p = FakeProvider([answer("ok")])
    h = harness(tmp_path, p, Config(False, True, False))
    h.config.context_window_tokens = 60
    h.config.auto_compact_enabled = False
    _ = [e async for e in h.prompt("pytest")]
    assert p.calls[0][1] == "project rules" and p.calls[0][2][0].text == "pytest"
    h.config.context_window_tokens = 5
    _ = [e async for e in h.prompt("pytest")]
    assert len(p.calls) == 1 and "Context requires" in h.messages[-1].error_message


async def test_stale_after_edit_then_verify_again(tmp_path):
    from minitau_agent.events import VerificationResultEvent, VerificationRetryEvent

    write = ToolCall(id="w", name="write", arguments={"path": "a.py", "content": "ok"})
    p = FakeProvider(
        [
            PLAN,
            call(1, "uv run pytest"),
            [assistant_done(AssistantMessage(content=[write], stop_reason="toolUse"))],
            answer("false"),
            call(2, "uv run pytest"),
            answer("ok"),
        ]
    )
    h = harness(tmp_path, p)

    async def write_file(args):
        path = tmp_path / args["path"]
        path.write_text(args["content"], encoding="utf8")
        return AgentToolResult("ok", {"path": str(path)})

    h.config.tools.append(AgentTool("write", "", {}, write_file))
    events = [e async for e in h.prompt("修改a.py并运行完整测试")]
    assert any(
        isinstance(e, VerificationRetryEvent) and "stale" in e.missing_summary for e in events
    )
    assert any(isinstance(e, VerificationResultEvent) and e.passed_count == 2 for e in events)


async def test_stop_never_asks_for_extraction(tmp_path):
    p = FakeProvider([PLAN, *[call(i) for i in range(5)]])
    h = harness(tmp_path, p)
    events = [e async for e in h.prompt("pytest")]
    assert len(p.calls) == 6 and h.messages[-1].stop_reason == "error"
    assert events[-1].saved_count == 1


async def test_verification_skipped_for_question(tmp_path):
    p = FakeProvider([answer("ok")])
    h = harness(tmp_path, p)
    events = [e async for e in h.prompt("如何运行测试？")]
    assert len(p.calls) == 1 and not any(e.type.startswith("verification") for e in events)
