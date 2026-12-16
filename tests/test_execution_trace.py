import pytest

from minitau_agent.events import ToolExecutionEndEvent
from minitau_agent.execution.trace import ExecutionTraceRecorder
from minitau_agent.tools import AgentToolResult


def end(name="bash", error=False, **details):
    return ToolExecutionEndEvent(
        tool_name=name, tool_call_id="x", result=AgentToolResult("", details), is_error=error
    )


@pytest.mark.parametrize(
    ("event", "status"),
    [
        (end(cancelled=True, error=True), "cancelled"),
        (end(timed_out=True, exit_code=0), "failure"),
        (end(exit_code=1), "failure"),
        (end(exit_code=True), "unknown"),
        (end(), "unknown"),
        (end(exit_code=0), "success"),
        (end("read"), "success"),
    ],
)
def test_priority(event, status):
    assert ExecutionTraceRecorder().observe_event(event).status == status


def test_revision_and_window():
    recorder = ExecutionTraceRecorder(2)
    for event in (
        end("write"),
        end("edit"),
        end("write", True),
        end(command="uv run pytest -q", exit_code=0),
        end(command="custom", exit_code=0),
    ):
        recorder.observe_event(event)
    assert [s.workspace_revision for s in recorder.trace.steps] == [2, 3]
    assert recorder.trace.total_steps == 5
    assert recorder.trace.counts == {"success": 4, "failure": 1}
    assert ExecutionTraceRecorder().trace.total_steps == 0
