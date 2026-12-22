from collections.abc import AsyncIterator
from pathlib import Path
from time import time
from typing import Literal, Protocol

from minitau_agent.cancellation import CancellationToken
from minitau_agent.context_window import estimate_text_tokens
from minitau_agent.events import (
    AgentEvent,
    ExperienceRetrievedEvent,
    ExperienceSavedEvent,
    GuardTriggeredEvent,
    PolicyWarningEvent,
    VerificationStartedEvent,
)
from minitau_agent.experience import extractor
from minitau_agent.experience.retrieval import retrieve
from minitau_agent.experience.storage import ExperienceStore
from minitau_agent.guard.detector import Hit, LoopDetector
from minitau_agent.message import AssistantMessage
from minitau_agent.provider import ModelProvider
from minitau_agent.verification import checklist
from minitau_agent.verification.verifier import Verifier

from .auxiliary import request_json
from .models import (
    FinalStatus,
    GuardDecision,
    RuntimeContext,
    SelfImprovementConfig,
    VerificationDecision,
)
from .trace import ExecutionTraceRecorder


class ExecutionPolicy(Protocol):
    def start_task(
        self, user_input: str, *, signal: CancellationToken | None
    ) -> AsyncIterator[AgentEvent]: ...
    def observe_event(self, event: AgentEvent) -> None: ...
    def before_model_request(
        self, *, base_system: str, available_tokens: int | None
    ) -> RuntimeContext: ...
    async def after_tool_batch(
        self, *, signal: CancellationToken | None
    ) -> tuple[GuardDecision, list[AgentEvent]]: ...
    def before_finish(
        self, assistant: AssistantMessage
    ) -> tuple[VerificationDecision, list[AgentEvent]]: ...
    def finish_task(
        self, *, final_status: FinalStatus, signal: CancellationToken | None
    ) -> AsyncIterator[AgentEvent]: ...


class CompositeExecutionPolicy:
    """One instance per prompt, independent of durable/compacted message history."""

    def __init__(
        self,
        config: SelfImprovementConfig,
        provider: ModelProvider,
        model: str,
        root: Path | None,
        *,
        verification_rules_only: bool = False,
    ):
        self.provider = provider
        self.model = model
        self.store = ExperienceStore(root) if root and config.memory_enabled else None
        self.selected: set[str] = set()
        self.used: dict[str, int] = {}
        self.intervened = 0
        self.user = ""
        self.config = config
        self.verification_rules_only = verification_rules_only
        self.recorder = ExecutionTraceRecorder(config.max_trace_steps)
        self.detector = LoopDetector(config.repeat_threshold)
        self.hit: Hit | None = None
        self.stopped = False
        self.guard = ""
        self.memory = ""
        self.feedback = ""
        self.verifier: Verifier | None = None

    async def start_task(
        self, user_input: str, *, signal: CancellationToken | None
    ) -> AsyncIterator[AgentEvent]:
        self.recorder.signal = signal
        self.user = user_input
        if self.store:
            try:
                self.store.load()
                for warning in self.store.warnings:
                    yield warning
                yield self._retrieve(user_input, "task_start")
            except OSError:
                self.store = None
                yield PolicyWarningEvent(module="memory", message="Memory unavailable.")

        if signal and signal.is_cancelled():
            return
        if self.config.verification_enabled and (items := checklist.rules(user_input)):
            source: Literal["llm", "rules"] = "rules"
            if not self.verification_rules_only and type(self.provider).__name__ != "DemoProvider":
                try:
                    raw = await request_json(
                        self.provider,
                        self.model,
                        checklist.PROMPT,
                        user_input,
                        self.config.auxiliary_request_timeout,
                        signal,
                    )
                    items = checklist.merge(raw, items, user_input)
                    source = "llm"
                except Exception:
                    if signal and signal.is_cancelled():
                        return
                    yield PolicyWarningEvent(module="verification", message="Using local rules.")
            self.verifier = Verifier(items, self.config)
            yield VerificationStartedEvent(item_count=len(items), source=source)

    def _retrieve(
        self, query: str, source: Literal["task_start", "reflection"]
    ) -> ExperienceRetrievedEvent:
        assert self.store
        result = retrieve(
            self.store.records,
            query,
            self.store.root,
            self.config.memory_top_k,
            self.config.memory_token_budget,
        )
        if result.records:
            self.memory = result.block
            self.selected = {r.id for r in result.records}
        return ExperienceRetrievedEvent(
            count=len(result.records), experience_ids=[r.id for r in result.records], source=source
        )

    def observe_event(self, event: AgentEvent) -> None:
        step = self.recorder.observe_event(event)
        if step and self.verifier:
            self.verifier.observe(step)
        if step and self.config.loop_guard_enabled:
            hit = self.detector.observe(step)
            if hit and (not self.hit or hit.level > self.hit.level):
                self.hit = hit

    def before_model_request(
        self, *, base_system: str, available_tokens: int | None
    ) -> RuntimeContext:
        if self.verifier and self.verifier.attempt:
            self.verifier.requests += 1
        memory, guard, feedback = self.memory, self.guard, self.feedback
        self.guard = ""

        def suffix() -> str:
            return "".join("\n\n" + block for block in (memory, guard, feedback) if block)

        if available_tokens is not None and estimate_text_tokens(suffix()) > available_tokens:
            memory = ""
            if estimate_text_tokens(suffix()) > available_tokens:
                guard = guard.split("]")[0] + "]" if guard else ""
                feedback = feedback[:80]
        if memory:
            for record_id in self.selected:
                self.used.setdefault(record_id, self.recorder.trace.total_steps)
        return RuntimeContext(base_system + suffix(), memory, guard, feedback)

    async def after_tool_batch(
        self, *, signal: CancellationToken | None
    ) -> tuple[GuardDecision, list[AgentEvent]]:
        hit, self.hit = self.hit, None
        if not hit or (signal and signal.is_cancelled()):
            return GuardDecision(), []
        self.guard = hit.level.prompt
        self.stopped = hit.level == 3
        events: list[AgentEvent] = [
            GuardTriggeredEvent(
                detector=hit.detector,
                level=hit.level,
                repeat_count=hit.count,
                summary=self.guard,
                stopped=self.stopped,
            )
        ]
        self.intervened = self.recorder.trace.total_steps
        if hit.level == 2 and self.store:
            events.append(self._retrieve(hit.signature, "reflection"))
        return GuardDecision(hit.level, self.stopped, self.guard, hit.detector), events

    def before_finish(
        self, assistant: AssistantMessage
    ) -> tuple[VerificationDecision, list[AgentEvent]]:
        if self.verifier:
            return self._verify()
        return VerificationDecision(), []

    def _verify(self) -> tuple[VerificationDecision, list[AgentEvent]]:
        assert self.verifier
        decision, events = self.verifier.decide(self.recorder.trace.workspace_revision)
        if decision.should_continue:
            self.feedback = (
                decision.report_text + " Obtain missing evidence with tools. Rerun stale checks."
            )
        return decision, events

    def retry_boundary(self) -> tuple[VerificationDecision, list[AgentEvent]] | None:
        v = self.verifier
        if v and v.attempt and v.requests >= v.request_limit:
            return self._verify()
        return None

    async def finish_task(
        self, *, final_status: FinalStatus, signal: CancellationToken | None
    ) -> AsyncIterator[AgentEvent]:
        store = self.store
        if not store or final_status in {"failed", "aborted"} or (signal and signal.is_cancelled()):
            return
        trace = self.recorder.trace
        candidates = extractor.stopped_record(trace) if final_status == "stopped" else []
        prompt = extractor.facts(trace, self.user, self.intervened)
        if prompt and final_status == "completed":
            try:
                raw = await request_json(
                    self.provider,
                    self.model,
                    extractor.PROMPT,
                    prompt,
                    self.config.auxiliary_request_timeout,
                    signal,
                )
                candidates = extractor.validate(raw, trace, self.user)
            except Exception:
                if not (signal and signal.is_cancelled()):
                    yield PolicyWarningEvent(module="memory", message="Extraction skipped.")
        if signal and signal.is_cancelled():
            return
        saved = updated = 0
        try:
            for record in store.records:
                if record.id not in self.used:
                    continue
                for s in reversed(trace.steps):
                    if s.number <= self.used[record.id]:
                        break
                    if extractor.command(s) == record.action and s.status in {"success", "failure"}:
                        record.success_count += int(s.status == "success")
                        record.failure_count += int(s.status == "failure")
                        record.updated_at = time()
                        updated += 1
                        break
            for candidate in candidates:
                if store.upsert(candidate):
                    saved += 1
                else:
                    updated += 1
            if saved or updated:
                store.save()
                yield ExperienceSavedEvent(saved_count=saved, updated_count=updated)
        except (OSError, ValueError):
            yield PolicyWarningEvent(module="memory", message="Could not save experience.")
