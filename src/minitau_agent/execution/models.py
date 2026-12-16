from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Literal

from minitau_agent.types import JSONValue


@dataclass(frozen=True, slots=True)
class SelfImprovementConfig:
    loop_guard_enabled: bool = True
    memory_enabled: bool = False
    verification_enabled: bool = False
    repeat_threshold: int = 3
    max_trace_steps: int = 200
    memory_top_k: int = 3
    memory_token_budget: int = 800
    max_verification_retries: int = 2
    max_requests_per_retry: int = 4
    auxiliary_request_timeout: float = 15.0


type Outcome = Literal["success", "failure", "unknown", "cancelled"]
type FinalStatus = Literal["completed", "stopped", "failed", "aborted"]


@dataclass(frozen=True, slots=True)
class ExecutionStep:
    number: int
    tool_name: str
    args: dict[str, JSONValue]
    details: dict[str, JSONValue]
    content: str
    status: Outcome
    workspace_revision: int


@dataclass(slots=True)
class ExecutionTrace:
    steps: deque[ExecutionStep]
    workspace_revision: int = 0
    counts: Counter[Outcome] = field(default_factory=Counter)

    @property
    def total_steps(self) -> int:
        return self.counts.total()


@dataclass(frozen=True, slots=True)
class RuntimeContext:
    effective_system: str
    experience_block: str = ""
    guard_block: str = ""
    verification_block: str = ""


@dataclass(frozen=True, slots=True)
class GuardDecision:
    level: int = 0
    should_stop: bool = False
    stop_summary: str = ""
    reason: str = ""


@dataclass(frozen=True, slots=True)
class VerificationDecision:
    should_continue: bool = False
    passed: bool = True
    report_text: str = ""
