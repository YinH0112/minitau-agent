from collections import Counter

from minitau_agent.events import AgentEvent, VerificationResultEvent, VerificationRetryEvent
from minitau_agent.execution.models import (
    ExecutionStep,
    SelfImprovementConfig,
    VerificationDecision,
)

from .evidence import matches
from .models import ChecklistItem, VerificationEvidence
from .models import VerificationKind as K
from .models import VerificationStatus as S

MAX_VERIFICATION_RETRIES = 2


class Verifier:
    def __init__(self, items: list[ChecklistItem], config: SelfImprovementConfig):
        self.items = items
        self.evidence: dict[ChecklistItem, VerificationEvidence] = {}
        self.attempt = 0
        self.requests = 0
        self.limit = min(MAX_VERIFICATION_RETRIES, config.max_verification_retries)
        self.request_limit = min(4, config.max_requests_per_retry)

    def observe(self, step: ExecutionStep) -> None:
        for item in self.items:
            if found := matches(item, step):
                self.evidence[item] = found

    def status(self, item: ChecklistItem, revision: int) -> S:
        if item.kind == K.SEMANTIC:
            return S.UNKNOWN
        e = self.evidence.get(item)
        if not e:
            return S.PENDING
        if (
            item.kind in {K.TEST, K.BUILD}
            and e.status == S.PASSED
            and e.workspace_revision < revision
        ):
            return S.STALE
        return e.status

    def decide(self, revision: int) -> tuple[VerificationDecision, list[AgentEvent]]:
        statuses = [self.status(item, revision) for item in self.items]
        counts = Counter(statuses)
        report = "[Verification] " + ", ".join(
            f"{i}. {item.kind} {status}"
            for i, (item, status) in enumerate(zip(self.items, statuses, strict=True), 1)
        )
        if counts[S.UNKNOWN]:
            report += " (unknown requires manual review)"
        missing = any(counts[s] for s in (S.PENDING, S.FAILED, S.STALE))
        if missing and self.attempt < self.limit and self.request_limit > 0:
            self.attempt += 1
            self.requests = 0
            return VerificationDecision(True, False, report), [
                VerificationRetryEvent(
                    attempt=self.attempt, max_attempts=self.limit, missing_summary=report
                )
            ]
        passed = counts[S.PASSED] == len(self.items)
        return VerificationDecision(False, passed, report), [
            VerificationResultEvent(
                passed=passed,
                passed_count=counts[S.PASSED],
                failed_count=counts[S.FAILED],
                pending_count=counts[S.PENDING],
                stale_count=counts[S.STALE],
                unknown_count=counts[S.UNKNOWN],
                report_text=report,
            )
        ]
