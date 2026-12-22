"""Deterministic, zero-LLM observation masking for outbound provider requests.

Projects a message history into a compact `effective_messages` list without ever
mutating persisted messages or breaking `AssistantMessage.tool_calls` /
`ToolResultMessage.tool_call_id` pairing.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

from minitau_agent.message import (
    AgentMessage,
    AssistantMessage,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)

_FILE_MUTATION_OR_READ_TOOLS = frozenset({"read", "edit", "write"})
_FOLDABLE_OUTPUT_TOOLS = frozenset({"bash", "grep", "glob"})
_EXIT_CODE_RE = re.compile(
    r"(?:Command exited with code|exit(?:_| )code[:=]?)\s*(-?\d+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ObservationMaskConfig:
    """Configuration for deterministic observation masking."""

    enabled: bool = True
    keep_recent_results: int = 2
    min_fold_chars: int = 1200
    cache_hit_price: float = 0.02
    force_fold_chars: int = 12000


@dataclass
class GenerationalMaskState:
    """Tracks frozen stubs across turns for Ski-Rental generational folding.

    Instead of mutating the middle of history on every turn (which thrashes
    server-side KV prompt caches), we keep history append-only until the
    accumulated cached-price rent of carrying stale outputs reaches the
    one-time rebuild penalty of re-prefilling the warm tail.
    """

    frozen_stubs: dict[int, str] | None = None
    accrued_rent: float = 0.0
    generation: int = 0

    def __post_init__(self) -> None:
        if self.frozen_stubs is None:
            self.frozen_stubs = {}

    @property
    def stubs(self) -> dict[int, str]:
        assert self.frozen_stubs is not None
        return self.frozen_stubs


def _normalize_path(raw: str) -> str:
    """Normalize a file path across slash styles and relative segments."""
    return posixpath.normpath(raw.strip().replace("\\", "/"))


def _extract_path_arg(call: ToolCall | None) -> str | None:
    if call is None:
        return None
    raw = call.arguments.get("path")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _compact_detail(value: str, max_len: int = 60) -> str:
    compact = " ".join(value.split())
    if len(compact) <= max_len:
        return compact
    return f"{compact[: max_len - 3]}..."


def _extract_exit_code(content: str) -> int | None:
    matches = _EXIT_CODE_RE.findall(content)
    if not matches:
        return None
    try:
        return int(matches[-1])
    except ValueError:
        return None


def _build_fold_stub(msg: ToolResultMessage, call: ToolCall | None) -> str:
    parts: list[str] = []
    if call is not None:
        if msg.tool_name == "bash":
            command = call.arguments.get("command")
            if isinstance(command, str) and command.strip():
                parts.append(f"cmd: {_compact_detail(command)}")
        else:
            pattern = call.arguments.get("pattern")
            if isinstance(pattern, str) and pattern.strip():
                parts.append(f"pattern: {_compact_detail(pattern)}")

    line_count = len(msg.content.splitlines()) or 1
    parts.append(f"{line_count} lines")

    exit_code = _extract_exit_code(msg.content)
    if exit_code is not None:
        parts.append(f"exit {exit_code}")

    detail = ", ".join(parts)
    return f"[Folded {msg.tool_name} output ({detail}) — re-run if needed]"


def mask_observations(
    messages: list[AgentMessage],
    config: ObservationMaskConfig | None = None,
) -> tuple[list[AgentMessage], int]:
    """Return `(projected_messages, saved_chars)` using deterministic masking rules.

    Rules:
    1. Superseded file reads: an earlier successful `read` of path `P` is replaced
       by a concise stub when a later successful `edit`, `write`, or `read` touches
       the same normalized path `P`.
    2. Sliding-window folding: `bash`, `grep`, and `glob` tool results older than
       the last `keep_recent_results` tool results whose length is at least
       `min_fold_chars` are replaced with a compact summary stub.
    """
    cfg = config if config is not None else ObservationMaskConfig()
    if not cfg.enabled or not messages:
        return list(messages), 0

    tool_calls_by_id: dict[str, ToolCall] = {}
    tool_result_indices: list[int] = []
    last_touch_by_path: dict[str, tuple[int, str]] = {}

    for idx, message in enumerate(messages):
        if isinstance(message, AssistantMessage):
            for call in message.tool_calls:
                tool_calls_by_id[call.id] = call
            continue
        if not isinstance(message, ToolResultMessage):
            continue

        tool_result_indices.append(idx)
        if not message.is_error and message.tool_name in _FILE_MUTATION_OR_READ_TOOLS:
            raw_path = _extract_path_arg(tool_calls_by_id.get(message.tool_call_id))
            if raw_path is not None:
                last_touch_by_path[_normalize_path(raw_path)] = (idx, message.tool_name)

    if cfg.keep_recent_results <= 0:
        protected_indices: set[int] = set()
    else:
        protected_indices = set(tool_result_indices[-cfg.keep_recent_results :])

    projected: list[AgentMessage] = []
    saved_chars = 0

    for idx, message in enumerate(messages):
        if not isinstance(message, ToolResultMessage):
            projected.append(message)
            continue

        matched_call = tool_calls_by_id.get(message.tool_call_id)
        replacement_stub: str | None = None

        if message.tool_name == "read" and not message.is_error:
            raw_path = _extract_path_arg(matched_call)
            if raw_path is not None:
                normalized = _normalize_path(raw_path)
                later = last_touch_by_path.get(normalized)
                if later is not None and later[0] > idx:
                    later_op = later[1]
                    replacement_stub = (
                        f"[Stale read of {raw_path} — superseded by later {later_op} tool call]"
                    )

        if (
            replacement_stub is None
            and idx not in protected_indices
            and message.tool_name in _FOLDABLE_OUTPUT_TOOLS
            and len(message.content) >= cfg.min_fold_chars
        ):
            replacement_stub = _build_fold_stub(message, matched_call)

        if replacement_stub is not None and len(message.content) > len(replacement_stub):
            saved_chars += len(message.content) - len(replacement_stub)
            projected.append(message.model_copy(update={"content": replacement_stub}))
        else:
            projected.append(message)

    return projected, saved_chars


def mask_observations_generational(
    messages: list[AgentMessage],
    state: GenerationalMaskState,
    config: ObservationMaskConfig | None = None,
) -> tuple[list[AgentMessage], int, bool]:
    """Ski-Rental generational observation masking.

    Returns `(projected_messages, saved_chars, did_flush_generation)`.
    """
    cfg = config if config is not None else ObservationMaskConfig()
    if not cfg.enabled or not messages:
        return list(messages), 0, False

    sliding, _ = mask_observations(messages, cfg)
    stubs = state.stubs

    pending_stubs: dict[int, str] = {}
    stale_savings = 0
    earliest_idx: int | None = None

    for idx, (orig, masked) in enumerate(zip(messages, sliding, strict=True)):
        if idx in stubs:
            continue
        if (
            isinstance(orig, ToolResultMessage)
            and isinstance(masked, ToolResultMessage)
            and masked.content != orig.content
        ):
            pending_stubs[idx] = masked.content
            stale_savings += len(orig.content) - len(masked.content)
            if earliest_idx is None:
                earliest_idx = idx

    did_flush = False
    if pending_stubs and earliest_idx is not None:
        tail_chars = sum(
            len(msg.content) if isinstance(msg, (UserMessage, ToolResultMessage)) else len(msg.text)
            for msg in messages[earliest_idx:]
        )
        rebuild_cost = (1.0 - cfg.cache_hit_price) * tail_chars
        state.accrued_rent += cfg.cache_hit_price * stale_savings
        if state.accrued_rent >= rebuild_cost or stale_savings >= cfg.force_fold_chars:
            stubs.update(pending_stubs)
            state.accrued_rent = 0.0
            state.generation += 1
            did_flush = True

    projected: list[AgentMessage] = []
    saved_chars = 0
    for idx, message in enumerate(messages):
        stub = stubs.get(idx)
        if (
            stub is not None
            and isinstance(message, ToolResultMessage)
            and len(message.content) > len(stub)
        ):
            saved_chars += len(message.content) - len(stub)
            projected.append(message.model_copy(update={"content": stub}))
        else:
            projected.append(message)

    return projected, saved_chars, did_flush
