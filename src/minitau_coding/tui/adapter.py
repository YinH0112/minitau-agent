"""Translate MiniTau AgentEvent streams into Textual TUI display state."""

from __future__ import annotations

from minitau_agent.events import (
    AgentEndEvent,
    AgentEvent,
    AgentStartEvent,
    CompactionEndEvent,
    CompactionStartEvent,
    ExperienceRetrievedEvent,
    ExperienceSavedEvent,
    GuardTriggeredEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    PolicyWarningEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    ToolExecutionUpdateEvent,
    VerificationResultEvent,
    VerificationRetryEvent,
    VerificationStartedEvent,
)
from minitau_agent.message import AssistantMessage, ToolCall, UserMessage
from minitau_agent.provider_events import TextDeltaEvent
from minitau_coding.tui.state import TuiState


class TuiEventAdapter:
    """Projects live MiniTau events into a mutable :class:`TuiState`."""

    def __init__(self, state: TuiState, *, defer_final_text: bool = False) -> None:
        self.state = state
        self._defer_final_text = defer_final_text
        self._buffered_final_text = ""
        self._checking = False
        self._failed_verification = False
        self._assistant_start_index: int | None = None

    def set_defer_final_text(self, defer: bool) -> None:
        """Update whether final assistant text must await verification."""
        self._defer_final_text = defer

    def apply(self, event: AgentEvent) -> None:
        """Apply a single agent event to display state."""
        if isinstance(event, AgentStartEvent):
            self.state.running = True
            self.state.error = None
            self.state.activity_label = "Thinking"
            self._buffered_final_text = ""
            self._checking = False
            self._failed_verification = False
            return

        if isinstance(event, AgentEndEvent):
            if self._defer_final_text:
                if (
                    self._buffered_final_text
                    and not self._checking
                    and not self._failed_verification
                ):
                    self.state.add_item("assistant", self._buffered_final_text)
                self._buffered_final_text = ""
                self._checking = False
            else:
                self._flush_assistant_buffer()
            self.state.running = False
            self.state.activity_label = "Idle"
            return

        if isinstance(event, MessageStartEvent):
            if isinstance(event.message, AssistantMessage):
                if not self._defer_final_text:
                    self.state.assistant_buffer = event.message.text
                    self._assistant_start_index = len(self.state.items)
                self.state.activity_label = "Writing"
            return

        if isinstance(event, MessageUpdateEvent):
            if self._defer_final_text:
                return
            nested = event.assistant_message_event
            if isinstance(nested, TextDeltaEvent) and nested.delta:
                self.state.assistant_buffer += nested.delta
                self.state.activity_label = "Streaming"
            return

        if isinstance(event, MessageEndEvent):
            message = event.message
            if isinstance(message, UserMessage):
                self.state.add_user_message(message.text)
                return
            if isinstance(message, AssistantMessage):
                if self._defer_final_text:
                    self._buffered_final_text = ""
                    if message.stop_reason == "stop" and not message.tool_calls:
                        self._buffered_final_text = message.text
                        return
                    if message.stop_reason == "length" and self._checking:
                        self._failed_verification = True
                        self.state.add_item(
                            "error",
                            "Response truncated before verification.",
                            badge="VERIFY",
                        )
                        return
                    if message.tool_calls or message.stop_reason == "toolUse":
                        return
                start = self._assistant_start_index
                if start is not None and not self._defer_final_text:
                    del self.state.items[start:]
                if message.stop_reason in {"error", "aborted"}:
                    self.state.add_assistant_error(message)
                    self.state.running = False
                else:
                    self.state.add_assistant_message(message, include_tool_calls=False)
                self.state.assistant_buffer = ""
                self._assistant_start_index = None
            return

        if isinstance(event, ToolExecutionStartEvent):
            if not self._defer_final_text:
                self._flush_assistant_buffer()
            self._assistant_start_index = None
            self.state.activity_label = f"Running {event.tool_name}"
            self.state.add_tool_call(
                ToolCall(id=event.tool_call_id, name=event.tool_name, arguments=event.args)
            )
            return

        if isinstance(event, ToolExecutionUpdateEvent):
            self.state.record_tool_update(event.tool_call_id, event.partial_result.content)
            return

        if isinstance(event, ToolExecutionEndEvent):
            self.state.record_tool_result(
                event.tool_call_id,
                event.tool_name,
                event.result,
                event.is_error,
            )
            self.state.activity_label = "Thinking"
            return

        if isinstance(event, CompactionStartEvent):
            self.state.activity_label = "Compacting context"
            self.state.add_item(
                "compaction",
                f"Compacting context ({event.reason})…",
                badge="COMPACT",
            )
            return

        if isinstance(event, CompactionEndEvent):
            if event.aborted:
                self.state.add_item(
                    "error",
                    f"Compaction failed: {event.error_message or 'unknown error'}",
                    badge="COMPACT",
                )
            elif event.skipped:
                self.state.add_item("status", "No history to compact.", badge="COMPACT")
            else:
                self.state.add_item("compaction", "Context compacted.", badge="COMPACT")
            return

        if isinstance(event, GuardTriggeredEvent):
            self._flush_assistant_buffer()
            badge = "STOP" if event.stopped else f"GUARD ×{event.repeat_count}"
            self.state.add_item(
                "guard",
                f"{event.detector}: {event.summary}",
                badge=badge,
            )
            return

        if isinstance(event, ExperienceRetrievedEvent):
            self.state.add_item(
                "memory",
                f"Retrieved {event.count} experience(s) ({event.source})",
                badge="MEMORY",
            )
            return

        if isinstance(event, ExperienceSavedEvent):
            if event.saved_count or event.updated_count:
                self.state.add_item(
                    "memory",
                    f"Saved {event.saved_count}, updated {event.updated_count} experience(s)",
                    badge="MEMORY",
                )
            return

        if isinstance(event, VerificationStartedEvent):
            self._checking = True
            self.state.activity_label = "Verifying"
            self.state.add_item(
                "verification",
                f"Checking {event.item_count} item(s) ({event.source})…",
                badge="VERIFY",
            )
            return

        if isinstance(event, VerificationRetryEvent):
            self._buffered_final_text = ""
            self.state.activity_label = f"Retrying ({event.attempt}/{event.max_attempts})"
            self.state.add_item(
                "verification",
                f"Retry {event.attempt}/{event.max_attempts}: {event.missing_summary}",
                badge="RETRY",
            )
            return

        if isinstance(event, VerificationResultEvent):
            has_unmet = bool(event.failed_count + event.pending_count + event.stale_count)
            if has_unmet:
                self._failed_verification = True
                self._buffered_final_text = ""
                badge = "FAIL"
            else:
                if self._buffered_final_text:
                    self.state.add_item("assistant", self._buffered_final_text)
                self._buffered_final_text = ""
                badge = "PASS"
            self.state.add_item("verification", event.report_text, badge=badge)
            return

        if isinstance(event, PolicyWarningEvent):
            self.state.add_item("guard", f"{event.module}: {event.message}", badge="WARN")

    def _flush_assistant_buffer(self) -> None:
        if self.state.assistant_buffer:
            self.state.add_item("assistant", self.state.assistant_buffer)
            self.state.assistant_buffer = ""
