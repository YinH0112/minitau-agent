# AGENTS.md

MiniTau is a lightweight, Python 3.12+ teaching and self-improving Coding Agent managed with `uv`.

## Architecture & Strict Layer Boundaries

Code under `src/` is split into three packages. Keep dependency direction strictly top-down:

```text
minitau_coding  →  minitau_agent  →  minitau_ai
```

- `src/minitau_ai/`: Provider layer. OpenAI-compatible streaming HTTP/SSE client, retry/error handling, `fake`/`demo` providers, factory & env config. Knows nothing about tools, sessions, or coding.
- `src/minitau_agent/`: General agent runtime. Messages (including `TokenUsage` telemetry), `AgentEvent` (`WireModel`), `ToolRegistry`, `run_agent_loop`, `AgentHarness`, compaction, `observation_mask.py` (deterministic read/output masking projection), JSONL session tree/replay (`session/`), and the self-improvement control plane (`execution/`, `guard/`, `experience/`, `verification/`). **Must never import `minitau_coding`.**
- `src/minitau_coding/`: Coding application layer. Built-in tools (`read`, `write`, `edit`, `bash`, `glob`, `grep`), token-saving helpers (`ast_read.py`, `bash_distill.py`), `AGENTS.md` discovery & system prompt, CLI (`minitau`), REPL, slash commands, rendering, and local API configuration.

## Key Engineering Invariants

1. **Preserve session & tool-call integrity**
   - Inject transient runtime context (Loop Guard warnings, retrieved experiences, Verification feedback) via per-turn `effective_system` only. Do **not** insert fake messages into `messages` or pollute `<cwd>/.minitau/sessions/*.jsonl`.
   - Always keep `AssistantMessage.tool_calls` and `ToolResultMessage` strictly paired. Loop Guard `STOP` must wait until the current tool batch finishes recording results.
   - Maintain control priority: `cancellation / cleanup` > `provider / context window errors` > `max_turns` > `Loop Guard STOP` > `steering / follow-up` > `Task Verification retry` > `normal finish / experience extraction`.
2. **Self-improvement modules (`execution/`, `guard/`, `experience/`, `verification/`)**
   - `ExecutionTrace` records each tool call once on `ToolExecutionEndEvent` (not `MessageEndEvent`). Classify `bash` success by integer `exit_code == 0`, not `is_error` alone.
   - Feature flags (`--loop-guard`, `--memory`, `--verify` and `--no-*`) must remain independent and combinable.
   - Experience storage (`<cwd>/.minitau/memory/experiences.jsonl`) is project-isolated, atomic-write, and must pass `sanitizer.py` checks before extraction and before persistence. Never store secrets, API keys, `.env`, or `credentials.json`.
   - `EventRenderer` defers final assistant stdout text only when `--verify` is enabled; rejected candidates must never be printed as completed output.
3. **Token Optimization & KV Prompt Cache Invariants**
   - `observation_mask.py` returns a projected `effective_messages` copy for outbound provider requests only; never mutate persisted `messages` or `<cwd>/.minitau/sessions/*.jsonl`, and preserve all `AssistantMessage.tool_calls` / `ToolResultMessage.tool_call_id` pairings.
   - `_split_system_prompt` in `minitau_ai/openai_compatible.py` keeps the invariant base system prompt in `messages[0]` and appends dynamic runtime context (`[Memory]`, `[Loop Guard`, `[Verification]`) as a trailing system message to preserve KV prompt cache prefixes.
   - `bash_distill.py` preserves exact summary counts and failure diagnostics for `ExecutionTrace` / `Verification`; whenever `bash` output is distilled, keep the full raw output saved in a temp file and mention its path.
   - `ast_read.py` provides opt-in `outline` and `symbol` reading on `read` and must fall back cleanly or return a clear hint on syntax errors or non-Python files.
   - `TokenUsage` on `AssistantMessage` is optional (`default=None`) to maintain full backward compatibility with existing JSONL sessions.
4. **Do not commit secrets or local artifacts**
   - Never commit `.minitau/` (settings, credentials, sessions, memory) or unrelated scratch files.

## Development & Verification Commands

Environment: Windows PowerShell + `uv` + Python 3.12+.

```powershell
# Install / sync dependencies
uv sync --locked --dev

# Quality gates
uv run ruff check src tests benchmarks
uv run mypy src

# Tests
uv run pytest -q
uv run pytest -q -k "execution_trace or feature_flags or guard or experience or verification or self_improvement"

# Offline ablation evaluation & demos
uv run python -m benchmarks.run_eval --mode offline
uv run python -m benchmarks.token_eval
uv run python -m benchmarks.demo_guard
uv run python -m benchmarks.demo_memory
uv run python -m benchmarks.demo_verify
```

## Coding & Testing Conventions

- **Python 3.12+ & strict typing**: `mypy` runs in `strict = true` mode for `minitau_ai`, `minitau_agent`, and `minitau_coding`. Add full type annotations to all new code.
- **Formatting & lint**: `ruff` line length `100`, double quotes, rules `E, F, I, UP, B, SIM`.
- **No unnecessary dependencies**: Prefer Python standard library and existing `pyproject.toml` dependencies.
- **Tests**: Use `tmp_path`, `FakeProvider`, and offline fixtures. Do not depend on real API keys or local `.minitau/` state.
- **Known Windows baseline**: Two pre-existing `bash` timeout subprocess cleanup tests (`test_bash_timeout_kills_process` and `test_bash_timeout_returns_before_child_finishes`) and one symlink creation test may fail/skip on restricted Windows environments. Do not delete, skip, or weaken assertions to hide failures.
- **Git safety**: Never run destructive git commands (`git reset --hard`, `git checkout -- .`, `git clean`) unless explicitly requested. Keep changes focused and minimal.
