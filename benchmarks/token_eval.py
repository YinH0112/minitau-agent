"""Offline token-savings & asymmetric-billing ablation benchmark for MiniTau.

Models real provider pricing ratios (1 : 50 : 200, relative to 1.0x uncached input):
  - Cached prefix input:  0.02x
  - Uncached fresh input: 1.0x
  - Output tokens:        4.0x

Simulates a realistic 6-turn coding session on real MiniTau source files plus
a 40-line refactor edit and a follow-up compaction request, comparing 5 configs:

  A. Baseline              Full read + raw bash + unmasked + unsplit + echo edit + cold compact
  B. + AST & Distill       AST outline/symbol read + pytest output distillation
  C. + Sliding Mask + KV   B + sliding Observation Mask + _split_system_prompt
  D. + Ski-Rental Mask     B + generational Ski-Rental Mask + _split_system_prompt
  E. + Line-Anchor & Fork  D + zero-echo line-anchor edit + cache-forked compaction

Run:
    uv run python -m benchmarks.token_eval
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from minitau_agent.compaction import (
    CACHE_FORK_COMPACTION_PROMPT,
    COMPACTION_SYSTEM_PROMPT,
    build_compaction_prompt,
)
from minitau_agent.context_window import estimate_message_tokens, estimate_text_tokens
from minitau_agent.message import (
    AgentMessage,
    AssistantMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from minitau_agent.observation_mask import (
    GenerationalMaskState,
    ObservationMaskConfig,
    mask_observations,
    mask_observations_generational,
)
from minitau_ai.openai_compatible import _split_system_prompt
from minitau_coding.ast_read import extract_python_symbol, format_python_outline
from minitau_coding.bash_distill import distill_bash_output

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_PATH = REPO_ROOT / "src" / "minitau_coding" / "tools.py"
HARNESS_PATH = REPO_ROOT / "src" / "minitau_agent" / "harness.py"

CACHED_PRICE = 0.02
UNCACHED_PRICE = 1.0
OUTPUT_PRICE = 4.0

BASE_SYSTEM_PROMPT = (
    "You are MiniTau, a lightweight, observable Python coding agent.\n"
    "You have access to six tools: read, write, edit, bash, glob, grep.\n"
    "Rules:\n"
    "- Inspect files before editing; prefer AST outline/symbol read for large Python files.\n"
    "- Keep edits minimal and preserve existing types, docstrings, and invariants.\n"
    "- Always run relevant tests after modifying code and cite exact exit codes and summaries.\n"
    "- Never invent file contents or claim tests passed without fresh tool evidence.\n"
    "\n"
    "Project conventions (from AGENTS.md):\n"
    "- Strict top-down package boundaries: minitau_coding -> minitau_agent -> minitau_ai.\n"
    "- Python 3.12+ with mypy strict=true and ruff line length 100.\n"
    "- All tests must run offline using tmp_path and FakeProvider.\n"
    "- Never commit .minitau/ local state, secrets, or credentials.\n"
) * 3

_DYNAMIC_SUFFIXES: tuple[str, ...] = (
    "",
    "\n\n[Memory]\n- When running tests in this repo, prefer `uv run pytest -q`.",
    (
        "\n\n[Memory]\n- When running tests in this repo, prefer `uv run pytest -q`.\n\n"
        "[Loop Guard: WARN]\n- Previous pytest run failed on test_truncate_head; "
        "inspect the boundary condition before retrying."
    ),
    (
        "\n\n[Memory]\n- When running tests in this repo, prefer `uv run pytest -q`.\n\n"
        "[Verification]\n- Checklist: (1) Edit src/minitau_coding/tools.py; "
        "(2) Re-run pytest after the final edit."
    ),
    (
        "\n\n[Memory]\n- When running tests in this repo, prefer `uv run pytest -q`.\n\n"
        "[Verification]\n- Evidence stale after edit to src/minitau_coding/tools.py; "
        "re-run pytest to refresh."
    ),
    (
        "\n\n[Memory]\n- When running tests in this repo, prefer `uv run pytest -q`.\n\n"
        "[Verification]\n- All checklist items satisfied by exit_code=0 pytest run."
    ),
)


def _synthetic_failing_pytest() -> str:
    dots = "." * 72
    warnings = "\n".join(
        f"  .venv/Lib/site-packages/pkg/mod_{i}.py:{10 + i}: DeprecationWarning: "
        f"deprecated helper call_{i} will be removed in future release"
        for i in range(18)
    )
    framework_frames = "\n".join(
        f"  .venv/Lib/site-packages/_pytest/runner.py:{100 + i}: in pytest_runtest_call\n"
        "    return call_fixture_func(fixturefunc, request, kwargs)"
        for i in range(14)
    )
    return (
        "============================= test session starts =============================\n"
        "platform win32 -- Python 3.12.7, pytest-8.3.4, pluggy-1.5.0\n"
        "rootdir: D:\\Learn\\deeplearn\\Minitau\n"
        "configfile: pyproject.toml\n"
        "collected 142 items\n\n"
        f"tests\\test_coding_tools.py {dots}F\n"
        f"tests\\test_agent_loop.py {dots}\n\n"
        "================================== FAILURES ===================================\n"
        "_______________________ test_truncate_head_byte_budget ________________________\n"
        f"{framework_frames}\n"
        "tests\\test_coding_tools.py:118: in test_truncate_head_byte_budget\n"
        "    assert result.truncated_by == 'bytes'\n"
        "E   AssertionError: assert 'lines' == 'bytes'\n"
        "E     - bytes\n"
        "E     + lines\n\n"
        "============================== warnings summary ===============================\n"
        f"{warnings}\n"
        "=========================== short test summary info ===========================\n"
        "FAILED tests/test_coding_tools.py::test_truncate_head_byte_budget - "
        "AssertionError: assert 'lines' == 'bytes'\n"
        "======================== 1 failed, 141 passed in 3.42s ========================\n"
    )


def _synthetic_passing_pytest() -> str:
    dots = "." * 72
    warnings = "\n".join(
        f"  .venv/Lib/site-packages/pkg/mod_{i}.py:{10 + i}: DeprecationWarning: "
        f"deprecated helper call_{i} will be removed in future release"
        for i in range(22)
    )
    return (
        "============================= test session starts =============================\n"
        "platform win32 -- Python 3.12.7, pytest-8.3.4, pluggy-1.5.0\n"
        "rootdir: D:\\Learn\\deeplearn\\Minitau\n"
        "configfile: pyproject.toml\n"
        "collected 142 items\n\n"
        f"tests\\test_coding_tools.py {dots}\n"
        f"tests\\test_agent_loop.py {dots}\n\n"
        "============================== warnings summary ===============================\n"
        f"{warnings}\n"
        "======================= 142 passed, 22 warnings in 2.88s ======================\n"
    )


def _synthetic_grep_output() -> str:
    return "\n".join(
        f"src/minitau_coding/tools.py:{100 + i * 7}: "
        f"result = truncate_head(text, max_lines=limit_{i}, max_bytes=budget_{i})"
        for i in range(36)
    )


def _build_turn_history(
    *,
    use_ast_read: bool,
    use_bash_distill: bool,
    use_line_anchor_edit: bool,
) -> tuple[list[list[AgentMessage]], int]:
    """Build cumulative message histories for turns 1..6 and return total output tokens."""
    tools_source = TOOLS_PATH.read_text(encoding="utf-8")
    harness_source = HARNESS_PATH.read_text(encoding="utf-8")
    start_ln, end_ln, truncate_symbol = extract_python_symbol(tools_source, "truncate_head")

    if use_ast_read:
        tools_read = format_python_outline(tools_source, path="src/minitau_coding/tools.py")
        truncate_read = truncate_symbol
        harness_read = format_python_outline(harness_source, path="src/minitau_agent/harness.py")
    else:
        tools_read = tools_source
        truncate_read = tools_source
        harness_read = harness_source

    fail_raw = _synthetic_failing_pytest()
    pass_raw = _synthetic_passing_pytest()
    if use_bash_distill:
        fail_out, _ = distill_bash_output("uv run pytest -q", fail_raw, 1)
        pass_out, _ = distill_bash_output("uv run pytest -q", pass_raw, 0)
    else:
        fail_out = fail_raw
        pass_out = pass_raw

    grep_out = _synthetic_grep_output()

    # Build a realistic refactor replacement where echoing oldText costs ~450+ output tokens.
    old_fn_body = "\n".join(truncate_symbol.splitlines()[1:])
    new_fn_body = (
        "def truncate_head(text: str, *, max_lines: int, max_bytes: int) -> TruncationResult:\n"
        '    """Truncate from head with exact byte-budget tracking."""\n'
        '    lines = text.split("\\n")\n'
        "    return TruncationResult(text, False, 'bytes', len(lines), len(lines), False)\n"
    )
    edit_args: dict[str, object]
    if use_line_anchor_edit:
        edit_args = {
            "path": "src/minitau_coding/tools.py",
            "startLine": start_ln,
            "endLine": end_ln,
            "anchor": "def truncate_head(",
            "newText": new_fn_body,
        }
    else:
        edit_args = {
            "path": "src/minitau_coding/tools.py",
            "edits": [{"oldText": old_fn_body, "newText": new_fn_body}],
        }

    history: list[AgentMessage] = []
    snapshots: list[list[AgentMessage]] = []
    output_tokens = 0

    def push_assistant(msg: AssistantMessage) -> None:
        nonlocal output_tokens
        history.append(msg)
        output_tokens += estimate_message_tokens(msg)

    # Turn 1: user prompt
    history.append(
        UserMessage(
            content=(
                "Inspect src/minitau_coding/tools.py and fix the truncate_head byte-budget bug, "
                "then verify with pytest."
            )
        )
    )
    snapshots.append(list(history))

    # Turn 2: read tools.py + harness.py
    push_assistant(
        AssistantMessage(
            content=[
                TextContent(text="Let me inspect tools.py and harness.py."),
                ToolCall(
                    id="call_1",
                    name="read",
                    arguments=(
                        {"path": "src/minitau_coding/tools.py", "outline": True}
                        if use_ast_read
                        else {"path": "src/minitau_coding/tools.py"}
                    ),
                ),
                ToolCall(
                    id="call_2",
                    name="read",
                    arguments=(
                        {"path": "src/minitau_agent/harness.py", "outline": True}
                        if use_ast_read
                        else {"path": "src/minitau_agent/harness.py"}
                    ),
                ),
            ],
        )
    )
    history.append(ToolResultMessage(tool_call_id="call_1", tool_name="read", content=tools_read))
    history.append(ToolResultMessage(tool_call_id="call_2", tool_name="read", content=harness_read))
    snapshots.append(list(history))

    # Turn 3: read truncate_head + grep call sites
    push_assistant(
        AssistantMessage(
            content=[
                TextContent(text="Now reading truncate_head and searching its call sites."),
                ToolCall(
                    id="call_3",
                    name="read",
                    arguments=(
                        {"path": "src/minitau_coding/tools.py", "symbol": "truncate_head"}
                        if use_ast_read
                        else {"path": "src/minitau_coding/tools.py"}
                    ),
                ),
                ToolCall(
                    id="call_4",
                    name="grep",
                    arguments={"pattern": "truncate_head", "path": "src"},
                ),
            ],
        )
    )
    history.append(
        ToolResultMessage(tool_call_id="call_3", tool_name="read", content=truncate_read)
    )
    history.append(ToolResultMessage(tool_call_id="call_4", tool_name="grep", content=grep_out))
    snapshots.append(list(history))

    # Turn 4: run failing pytest
    push_assistant(
        AssistantMessage(
            content=[
                TextContent(text="Reproducing the failure with pytest."),
                ToolCall(id="call_5", name="bash", arguments={"command": "uv run pytest -q"}),
            ],
        )
    )
    history.append(
        ToolResultMessage(tool_call_id="call_5", tool_name="bash", content=fail_out, is_error=True)
    )
    snapshots.append(list(history))

    # Turn 5: edit tools.py (full echo vs line-anchor zero-echo)
    push_assistant(
        AssistantMessage(
            content=[
                TextContent(text="Applying the byte-budget boundary fix in tools.py."),
                ToolCall(
                    id="call_6",
                    name="edit",
                    arguments=edit_args,  # type: ignore[arg-type]
                ),
            ],
        )
    )
    history.append(
        ToolResultMessage(
            tool_call_id="call_6",
            tool_name="edit",
            content="Successfully replaced 1 block(s) in src/minitau_coding/tools.py.",
        )
    )
    snapshots.append(list(history))

    # Turn 6: re-run pytest after edit
    push_assistant(
        AssistantMessage(
            content=[
                TextContent(text="Re-running pytest after the fix."),
                ToolCall(id="call_7", name="bash", arguments={"command": "uv run pytest -q"}),
            ],
        )
    )
    history.append(ToolResultMessage(tool_call_id="call_7", tool_name="bash", content=pass_out))
    snapshots.append(list(history))

    return snapshots, output_tokens


def _serialize_wire_messages(
    system: str,
    messages: list[AgentMessage],
    *,
    split_system: bool,
) -> list[str]:
    wire: list[dict[str, object]] = []
    if split_system:
        base, suffix = _split_system_prompt(system)
        wire.append({"role": "system", "content": base})
    else:
        suffix = ""
        wire.append({"role": "system", "content": system})

    for msg in messages:
        if isinstance(msg, UserMessage):
            wire.append({"role": "user", "content": msg.content})
        elif isinstance(msg, AssistantMessage):
            wire.append(
                {
                    "role": "assistant",
                    "content": msg.text,
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in msg.tool_calls
                    ],
                }
            )
        elif isinstance(msg, ToolResultMessage):
            wire.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id,
                    "name": msg.tool_name,
                    "content": msg.content,
                }
            )

    if suffix:
        wire.append({"role": "system", "content": suffix})

    return [json.dumps(item, ensure_ascii=False, sort_keys=True) for item in wire]


def _common_prefix_tokens(prev: list[str], curr: list[str]) -> tuple[int, int]:
    total_chars = sum(len(item) for item in curr)
    matched_chars = 0
    for a, b in zip(prev, curr, strict=False):
        if a == b:
            matched_chars += len(b)
        else:
            break
    return matched_chars // 4, total_chars // 4


@dataclass(frozen=True, slots=True)
class EvalResult:
    name: str
    raw_input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    equivalent_bill: float
    avg_prefix_match_pct: float


def _evaluate_config(
    name: str,
    *,
    use_ast_read: bool,
    use_bash_distill: bool,
    mask_mode: str,
    use_kv_split: bool,
    use_line_anchor_edit: bool,
    use_cache_fork_compact: bool,
) -> EvalResult:
    snapshots, output_tokens = _build_turn_history(
        use_ast_read=use_ast_read,
        use_bash_distill=use_bash_distill,
        use_line_anchor_edit=use_line_anchor_edit,
    )
    mask_config = ObservationMaskConfig(enabled=mask_mode != "none")
    gen_state = GenerationalMaskState()

    raw_input_tokens = 0
    cached_tokens = 0
    wire_turns: list[list[str]] = []

    for turn_messages, suffix in zip(snapshots, _DYNAMIC_SUFFIXES, strict=True):
        system = f"{BASE_SYSTEM_PROMPT}{suffix}"
        if mask_mode == "sliding":
            effective_messages, _ = mask_observations(turn_messages, mask_config)
        elif mask_mode == "generational":
            effective_messages, _, _ = mask_observations_generational(
                turn_messages, gen_state, mask_config
            )
        else:
            effective_messages = turn_messages

        turn_in = estimate_text_tokens(system) + sum(
            estimate_message_tokens(msg) for msg in effective_messages
        )
        raw_input_tokens += turn_in
        wire = _serialize_wire_messages(system, effective_messages, split_system=use_kv_split)
        if wire_turns:
            hit_tok, total_tok = _common_prefix_tokens(wire_turns[-1], wire)
            if total_tok > 0:
                cached_tokens += min(turn_in, int(turn_in * (hit_tok / total_tok)))
        wire_turns.append(wire)

    # Append 1 follow-up compaction request at the end of turn 6.
    last_wire = wire_turns[-1]
    last_msgs = snapshots[-1]
    if mask_mode == "sliding":
        last_effective, _ = mask_observations(last_msgs, mask_config)
    elif mask_mode == "generational":
        last_effective, _, _ = mask_observations_generational(last_msgs, gen_state, mask_config)
    else:
        last_effective = last_msgs

    if use_cache_fork_compact:
        compact_sys = BASE_SYSTEM_PROMPT
        compact_msgs: list[AgentMessage] = [
            *last_effective,
            UserMessage(content=CACHE_FORK_COMPACTION_PROMPT),
        ]
        compact_wire = _serialize_wire_messages(
            compact_sys, compact_msgs, split_system=use_kv_split
        )
    else:
        compact_prompt = build_compaction_prompt(last_effective)
        compact_sys = COMPACTION_SYSTEM_PROMPT
        compact_msgs = [UserMessage(content=compact_prompt)]
        compact_wire = _serialize_wire_messages(compact_sys, compact_msgs, split_system=False)

    compact_in = estimate_text_tokens(compact_sys) + sum(
        estimate_message_tokens(msg) for msg in compact_msgs
    )
    raw_input_tokens += compact_in
    hit_tok, total_tok = _common_prefix_tokens(last_wire, compact_wire)
    if total_tok > 0:
        cached_tokens += min(compact_in, int(compact_in * (hit_tok / total_tok)))

    uncached_tokens = max(0, raw_input_tokens - cached_tokens)
    equivalent_bill = (
        cached_tokens * CACHED_PRICE
        + uncached_tokens * UNCACHED_PRICE
        + output_tokens * OUTPUT_PRICE
    )

    ratios: list[float] = []
    for prev, curr in zip(wire_turns, wire_turns[1:], strict=False):
        h, t = _common_prefix_tokens(prev, curr)
        ratios.append((h / t) * 100.0 if t > 0 else 0.0)
    avg_prefix_pct = sum(ratios) / len(ratios) if ratios else 0.0

    return EvalResult(
        name=name,
        raw_input_tokens=raw_input_tokens,
        cached_input_tokens=cached_tokens,
        output_tokens=output_tokens,
        equivalent_bill=equivalent_bill,
        avg_prefix_match_pct=avg_prefix_pct,
    )


def run_benchmark() -> list[EvalResult]:
    return [
        _evaluate_config(
            "A. Baseline",
            use_ast_read=False,
            use_bash_distill=False,
            mask_mode="none",
            use_kv_split=False,
            use_line_anchor_edit=False,
            use_cache_fork_compact=False,
        ),
        _evaluate_config(
            "B. + AST Read & Bash Distill",
            use_ast_read=True,
            use_bash_distill=True,
            mask_mode="none",
            use_kv_split=False,
            use_line_anchor_edit=False,
            use_cache_fork_compact=False,
        ),
        _evaluate_config(
            "C. + Sliding Mask + KV Split",
            use_ast_read=True,
            use_bash_distill=True,
            mask_mode="sliding",
            use_kv_split=True,
            use_line_anchor_edit=False,
            use_cache_fork_compact=False,
        ),
        _evaluate_config(
            "D. + Ski-Rental Mask",
            use_ast_read=True,
            use_bash_distill=True,
            mask_mode="generational",
            use_kv_split=True,
            use_line_anchor_edit=False,
            use_cache_fork_compact=False,
        ),
        _evaluate_config(
            "E. + Line-Anchor & Fork Compact",
            use_ast_read=True,
            use_bash_distill=True,
            mask_mode="generational",
            use_kv_split=True,
            use_line_anchor_edit=True,
            use_cache_fork_compact=True,
        ),
    ]


def format_markdown_table(results: list[EvalResult]) -> str:
    base_bill = results[0].equivalent_bill
    lines = [
        "| Config | Raw Input | Output (4x) | Cache Hit % | Equiv. Bill | Bill Reduction |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in results:
        hit_pct = (r.cached_input_tokens / r.raw_input_tokens) * 100.0 if r.raw_input_tokens else 0
        bill_red = (1.0 - r.equivalent_bill / base_bill) * 100.0 if base_bill else 0.0
        lines.append(
            f"| {r.name} | {r.raw_input_tokens:,} | {r.output_tokens:,} | "
            f"{hit_pct:.1f}% | {r.equivalent_bill:,.0f} | {bill_red:.1f}% |"
        )
    return "\n".join(lines)


def main() -> None:
    print(format_markdown_table(run_benchmark()))


if __name__ == "__main__":
    main()
