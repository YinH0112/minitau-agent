from collections import deque
from dataclasses import dataclass

from minitau_agent.execution.models import ExecutionStep

from .fingerprint import (
    call_fingerprint,
    error_signature,
    failure_count,
    result_fingerprint,
    target,
)
from .intervention import InterventionLevel as Level


@dataclass
class Failure:
    signature: str
    count: int
    failed: int | None
    last_edit: int
    ineffective: int


@dataclass(frozen=True)
class Hit:
    detector: str
    level: Level
    count: int
    signature: str


class LoopDetector:
    def __init__(self, threshold: int = 3):
        self.threshold = threshold
        self.failures: dict[str, Failure] = {}
        self.levels: dict[str, Level] = {}
        self.recent: deque[tuple[str, str, int]] = deque(maxlen=4)
        self.repeats = 0
        self.last_edit = 0
        self.progress = False

    def observe(self, s: ExecutionStep) -> Hit | None:
        key = target(s)
        pair = (call_fingerprint(s.tool_name, s.args), result_fingerprint(s), s.workspace_revision)
        same = bool(self.recent and self.recent[-1] == pair)
        self.repeats = self.repeats + 1 if same else 1
        self.recent.append(pair)
        hits: list[tuple[str, int]] = []
        self.progress = False
        previous = self.failures.get(key)
        signature = ""
        if s.status == "failure":
            signature = error_signature(s)
            failed = failure_count(s.content)
            if (
                previous
                and previous.signature == signature
                and not (
                    failed is not None and previous.failed is not None and failed < previous.failed
                )
            ):
                changed = self.last_edit > previous.last_edit
                item = Failure(
                    signature,
                    previous.count + 1,
                    failed,
                    self.last_edit,
                    previous.ineffective + 1 if changed else 1,
                )
            else:
                self.progress = previous is not None
                item = Failure(signature, 1, failed, self.last_edit, 1)
            self.failures[key] = item
            if item.ineffective >= self.threshold and s.tool_name == "bash":
                hits.append(("LG-04", item.ineffective))
            if item.count >= self.threshold:
                hits.append(("LG-02", item.count))
        elif s.status == "success":
            if s.tool_name in {"edit", "write"}:
                self.last_edit = s.number
            self.progress = self.failures.pop(key, None) is not None
        else:
            return None

        if self.progress:
            self.levels.pop("ABAB", None)
            self.levels.pop(key, None)
            self.recent.clear()
            self.recent.append(pair)
            self.repeats = 1
            return None
        if self.repeats >= self.threshold:
            hits.append(("LG-01", self.repeats))
        oscillating = False
        if len(self.recent) == 4:
            a, b, c, d = self.recent
            oscillating = a == c and b == d and a != b and a[2] == b[2]
            if oscillating:
                hits.append(("LG-03", 4))
        if not oscillating:
            self.levels.pop("ABAB", None)
        if not hits:
            if not previous and not same:
                self.levels.pop(key, None)
            return None
        # Share one escalation per target per step even when LG-01/02 overlap.
        scopes = {"ABAB" if name == "LG-03" else key for name, _ in hits}
        for scope in scopes:
            self.levels[scope] = self.levels.get(scope, Level.NONE).advance()
        choices = [
            Hit(name, self.levels["ABAB" if name == "LG-03" else key], count, signature or key)
            for name, count in hits
        ]
        return max(choices, key=lambda h: h.level)
