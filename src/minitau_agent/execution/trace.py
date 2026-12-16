import re
from collections import deque

from minitau_agent.cancellation import CancellationToken
from minitau_agent.events import AgentEvent, ToolExecutionEndEvent, ToolExecutionStartEvent
from minitau_agent.types import JSONValue

from .models import ExecutionStep, ExecutionTrace, Outcome


def classify(
    event: ToolExecutionEndEvent, details: dict[str, JSONValue], signal: CancellationToken | None
) -> Outcome:
    if (signal and signal.is_cancelled()) or details.get("cancelled") is True:
        return "cancelled"
    if event.is_error or details.get("timed_out") is True:
        return "failure"
    if event.tool_name == "bash":
        code = details.get("exit_code")
        if type(code) is not int:
            return "unknown"
        return "success" if code == 0 else "failure"
    return "success"


def read_only(command: str) -> bool:
    if command.strip().startswith(("make ", "npm run build ", "cargo build ", "uv build ")):
        return False
    return bool(
        re.fullmatch(
            r"(?:pwd|ls|cat|git (?:status|diff|log)|(?:uv run )?(?:python -m )?pytest"
            r"|python -m build|npm run build|cargo build|"
            r"make|uv build|uv run python -m build)(?: [\w./:\\=-]+)*",
            command.strip(),
        )
    ) and not re.search(r"--(?:output|junit|log-file|cache-clear|clean|exec)", command)


class ExecutionTraceRecorder:
    def __init__(self, max_steps: int = 200, signal: CancellationToken | None = None):
        self.trace = ExecutionTrace(deque(maxlen=max_steps))
        self.signal = signal
        self.pending: dict[str, dict[str, JSONValue]] = {}

    def observe_event(self, event: AgentEvent) -> ExecutionStep | None:
        if isinstance(event, ToolExecutionStartEvent):
            self.pending[event.tool_call_id] = event.args
        if not isinstance(event, ToolExecutionEndEvent):
            return None
        args = self.pending.pop(event.tool_call_id, {})
        data = event.result.details
        details = data if isinstance(data, dict) else {}
        status = classify(event, details, self.signal)
        name = event.tool_name
        trace = self.trace
        if status == "success" and (
            name in {"write", "edit"}
            or (name == "bash" and not read_only(str(details.get("command", ""))))
        ):
            trace.workspace_revision += 1
        trace.counts[status] += 1
        step = ExecutionStep(
            trace.total_steps,
            name,
            args,
            details,
            event.result.content,
            status,
            trace.workspace_revision,
        )
        trace.steps.append(step)
        return step
