# MiniTau Self-Improving Coding Agent — AI 编码 Agent 实施计划书（执行规范）

> **文档定位**：本计划书是面向**执行编码任务的 AI Coding Agent** 的高确定性工程规范与交付剧本。  
> **目标**：在一周内（建议 6 个垂直里程碑 M0–M5）以最高效率、零架构返工、高工程深度完成 **MiniTau Self-Improving Coding Agent MVP**（`Execution Trace` + `Loop Guard` + `Experience Memory` + `Task Verification` + 离线消融评测 + 高水准叙事型技术文档）。
> **项目根目录**：`d:\Learn\deeplearn\Minitau`（Python 3.12+，包管理器 `uv`，Windows PowerShell 环境）。

---

## 0. 执行前硬性约束（不可违背）

1. **严禁破坏未提交的 P8 成果**
   - 仓库基于提交 `d9db464`，工作区包含未提交的 P8（`glob`/`grep` 与 `ToolRegistry`）改动：
     - `src/minitau_agent/tool_registry.py`、`src/minitau_agent/loop.py`、`src/minitau_coding/tools.py`
     - `tests/test_search_tools.py`、`tests/test_tool_registry.py`、`docs/p8-search-tools-implementation.md`
   - **禁止** `git reset --hard`、`git checkout -- .`、`git clean` 等清理操作。
2. **严禁掩盖历史基线失败**
   - 已知基线存在 2 个 Windows 下 `bash` 超时进程回收失败（`tests/test_coding_tools.py::test_bash_timeout_kills_process` 与 `tests/test_reliability_regressions.py::test_bash_timeout_returns_before_child_finishes`）和 1 个符号链接跳过。
   - **禁止**删除、跳过或放宽原有测试断言。必须先运行基线测试并记录前后对比；要求**所有新增测试 100% 通过，已有 372 项正常测试零回归**。
3. **分层与质量门禁**
   - `minitau_agent` **严禁反向导入** `minitau_coding`（项目路径、持久化目录、编码工具配置由上层装配注入）。
   - **零新增第三方依赖**：仅使用 Python 3.12 标准库 + `pyproject.toml` 已有依赖（`pydantic`、`typer`、`anyio`、`rich` 等）。
   - **不破坏现有 JSONL 会话格式**与所有已有功能（`/new`、`/resume`、`/branch`、`/tree`、`/compact`、`/model`、`/provider`、`/config`、`--print`、管道输入、Ctrl+C 取消）。
   - 每个里程碑结束必须全部通过：`uv run pytest -q ...`、`uv run mypy src`（strict 模式）、`uv run ruff check src tests benchmarks`。
4. **文档与“非平庸深度”同等重要**
   - 本次交付的**核心展示面是文档与可复现数据**（见第 7 节）。代码实现不得流于“简陋计数器 + 盲目文本拼接”，必须按第 3–4 节的深度标准实现，且文档必须讲清**痛点解剖 → 闭环控制论架构 → 反直觉工程取舍 → 消融实验数据与 Before/After 故事**。

---

## 1. 现有代码库精确接入点（Ground Truth）

不要凭猜测改接口。以下是已核实的现有核心签名与数据结构：

### 1.1 主循环与生命周期
- **`src/minitau_agent/loop.py` — `run_agent_loop(...)`**
  - 现有签名：接收 `provider`, `model`, `system`, `messages`, `tools`, `prompts=()`, `max_turns=None`, `signal=None`, `get_steering_messages=None`, `get_follow_up_messages=None`, `before_model_request=None`。
  - 工具执行在 `_execute_tool_call(call, tool_by_name, signal)` 中依次 yield `ToolExecutionStartEvent` → `ToolExecutionEndEvent` → `MessageStartEvent(ToolResultMessage)` → `MessageEndEvent(ToolResultMessage)`。
  - Provider 调用在 `_assistant_events(...)` 中调用 `provider.stream_response(model=..., system=..., messages=..., tools=..., signal=...)`。
- **`src/minitau_agent/harness.py` — `AgentHarness` / `AgentHarnessConfig`**
  - `AgentHarness._run()` 创建 `SimpleCancellationToken`，调用 `run_agent_loop(...)`，在 `async for event in loop_events` 中遇到 `MessageEndEvent` 时调用 `await self._record_message(event.message)` 写入 JSONL。
  - `AgentHarness._before_model_request()` 负责 `_try_auto_compact()` 并用 `estimate_context_usage(system=..., messages=..., tools=...)` 校验窗口上限（超限抛 `ContextWindowExceeded`）。
- **`src/minitau_agent/events.py`**
  - 所有事件继承 `WireModel`，带 `type: Literal["..."] = "..."`，汇总到 `type AgentEvent = Annotated[..., Field(discriminator="type")]`。

### 1.2 编码工具结构化返回字段（`src/minitau_coding/tools.py`）
`ExecutionTrace` 与 `VerificationEvidence` 必须直接读取以下真实 `AgentToolResult.details` 键：
- `read`: `{"path": str, "total_lines": int, "output_lines": int, "truncated": bool, "truncated_by": ...}`
- `write`: `{"path": str, "characters": int, "lines": int, "line_ending": str}`
- `edit`: `{"path": str, "edits": int, "diff": str, "patch": str, "first_changed_line": int}`
- `bash`: `{"command": str, "exit_code": int | None, "timed_out": bool, "cancelled": bool, "duration_seconds": float, "truncated": bool, "full_output_path": str | None}`
- `glob` / `grep`: 返回路径与匹配统计（只读，不修改工作区）。

### 1.3 CLI、命令与渲染
- **`src/minitau_coding/cli.py`**：Typer `@app.callback(invoke_without_command=True) def main(...)`，经 `_open_session(...)` 构造 `CodingSessionConfig`。
- **`src/minitau_coding/session.py`**：`CodingSessionConfig` → `CodingSession` → `AgentHarnessConfig`。
- **`src/minitau_coding/commands.py`**：`COMMANDS: dict[str, CommandSpec]` 注册斜杠命令。
- **`src/minitau_coding/rendering.py`**：`EventRenderer(emit_line=..., emit_chunk=..., streaming=...)`，通过 `self.exit_code`（`0` / `1` / `130`）控制 `--print` 模式退出码。

---

## 2. 锁定的架构决策（消除歧义，避免返工）

### 决策 A：临时上下文统一通过 Per-Turn `effective_system` 注入
- **机制**：`ExecutionPolicy.before_model_request()` 返回 `RuntimeContext(experience_block, guard_block, verification_block)`。
- **注入方式**：
  - 将非空 block 拼接为 `runtime_suffix`，每轮仅传给当轮的 `effective_system = base_system + "\n\n" + runtime_suffix` 给 `provider.stream_response(...)`。
  - 在 `AgentHarness._before_model_request(runtime_system=effective_system)` 中，使用 `effective_system` 计算 `estimate_context_usage(...)`。
  - **预算裁剪优先级**：若 `effective_system` 导致超预算，先截断/丢弃 `experience_block`（上限约 800 tokens），再压缩辅助说明；**绝不裁剪** `base_system`（项目规则 `AGENTS.md`）与用户原始需求；仍超限则沿用 `ContextWindowExceeded`。
- **为什么这样设计**：
  1. 绝不向 `self._messages` 插入伪造的 `UserMessage` 或 `ToolResultMessage`，JSONL 历史 100% 纯净；
  2. 不会破坏 `AssistantMessage.tool_calls` 与 `ToolResultMessage` 的严格配对；
  3. Provider 无关（`FakeProvider`、`DemoProvider`、`OpenAICompatibleProvider` 均在 `system` 参数可见，便于测试断言）。

### 决策 B：统一运行策略协议与控制优先级
在 `src/minitau_agent/execution/` 中定义：

```python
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
```

`ExecutionPolicy` 协议核心方法（`run_agent_loop` 接收可选 `policy: ExecutionPolicy | None = None`，默认 `None` 保持 100% 向后兼容）：
1. `async def start_task(self, user_input: str, *, signal: CancellationToken | None) -> AsyncIterator[AgentEvent]`（由 `AgentHarness._run()` 在进入主循环前调用，执行经验检索与验收清单生成，yield 相关事件）。
2. `def observe_event(self, event: AgentEvent) -> None`（在 `run_agent_loop` 每次 yield 事件时同步记录 `ExecutionTrace` 与 `VerificationEvidence`，单次工具调用仅在 `ToolExecutionEndEvent` 记一次，禁止在 `MessageEndEvent` 重复计数）。
3. `def before_model_request(self, *, base_system: str, available_tokens: int | None) -> RuntimeContext`（返回当轮临时注入块及预算内裁剪后的 `effective_system`）。
4. `async def after_tool_batch(self, *, signal: CancellationToken | None) -> tuple[GuardDecision, list[AgentEvent]]`（在整批 `tool_calls` 全部执行并回填 `ToolResultMessage` 后触发；若进入 `REFLECTION` 且开启 Memory，按 `error_signature` 追加一次经验检索；返回 `GuardDecision(level, should_stop, stop_summary, reason)` 与待 yield 事件）。
5. `def before_finish(self, assistant: AssistantMessage) -> tuple[VerificationDecision, list[AgentEvent]]`（模型返回无工具调用的正常回复、且无 pending steering 时触发；返回 `VerificationDecision(should_continue, passed, report_text, ...) ` 与事件）。
6. `async def finish_task(self, *, final_status: Literal["completed", "stopped", "failed", "aborted"], signal: CancellationToken | None) -> AsyncIterator[AgentEvent]`（由 `AgentHarness._run()` 正常收尾时调用，执行经验提取并 yield `ExperienceSavedEvent` / `PolicyWarningEvent`；若取消/异常则立即跳过辅助请求）。

**严格控制优先级（自上而下，任何低优先级不得绕过高优先级）**：
`1. 用户取消 / 资源清理` > `2. Provider 异常 / ContextWindowExceeded` > `3. max_turns` > `4. Loop Guard STOP` > `5. 用户 steering / follow-up` > `6. Task Verification 补充验证` > `7. 正常结束与经验提取`。

### 决策 C：7 个新增 `AgentEvent`（`src/minitau_agent/events.py`）
全部继承 `WireModel`，仅含展示与诊断所需最小字段（**严禁携带 API Key、敏感参数或完整源码**）：
- `GuardTriggeredEvent(type="guard_triggered", detector, level, repeat_count, summary, stopped=False)`
- `ExperienceRetrievedEvent(type="experience_retrieved", count, experience_ids, source="task_start" | "reflection")`
- `ExperienceSavedEvent(type="experience_saved", saved_count, updated_count, skipped_reason=None)`
- `VerificationStartedEvent(type="verification_started", item_count, source="llm" | "rules")`
- `VerificationResultEvent(type="verification_result", passed, passed_count, failed_count, pending_count, stale_count, unknown_count, report_text)`
- `VerificationRetryEvent(type="verification_retry", attempt, max_attempts, missing_summary)`
- `PolicyWarningEvent(type="policy_warning", module, message)`

### 决策 D：`EventRenderer` 候选回复暂存（`--verify` 专用）
- `EventRenderer.__init__` 增加可选参数 `defer_final_text: bool = False`（默认 `False`，关闭验证时零变化）。
- 当 `defer_final_text=True` 时：
  - `ToolExecutionStartEvent` / `ToolExecutionEndEvent` / 新策略事件照常实时写入 `stderr`。
  - `MessageUpdateEvent` 的 `TextDeltaEvent` **不直接写 `stdout`**；`MessageEndEvent(AssistantMessage)` 若无 `tool_calls` 且 `stop_reason == "stop"`，将 `message.text` 暂存到 `self._buffered_final_text`。
  - 若收到 `VerificationRetryEvent`：清空 `self._buffered_final_text`（被退回的假完成结论绝不打印）。
  - 若收到 `VerificationResultEvent`：
    - 若 `event.passed`（或仅剩 `unknown` 人工确认项且不再重试）：先输出 `self._buffered_final_text`（到 `stdout`），再将 `event.report_text` 输出到 `stderr`。
    - 若最终仍存在明确失败/缺失/过期项（`failed_count + pending_count + stale_count > 0`）：**不输出矛盾的成功声明**，仅输出 `event.report_text` 并将 `self.exit_code = 1`。
- `GuardTriggeredEvent(stopped=True)` 渲染受控停止说明到 `stderr`，并在最终错误消息路径设 `exit_code = 1`（用户 Ctrl+C 仍为 `130`）。

### 决策 E：CLI 开关（默认与独立性）
在 `src/minitau_coding/cli.py` 新增三个独立布尔开关（Typer `--flag/--no-flag` 语法）：
- `--loop-guard / --no-loop-guard`（默认 `True`）
- `--memory / --no-memory`（默认 `False`）
- `--verify / --no-verify`（默认 `False`）
透传路径：`cli.py` → `CodingSessionConfig.self_improvement` → `AgentHarnessConfig.self_improvement` + `workspace_root=cwd` + `session_id`。三者必须完全独立可组合（支持 8 种开关组合）；会话恢复、`/model`、`/branch` 沿用当前进程开关，但必须重置任务级运行时状态。

---

## 3. 核心模块精确规范（防平庸深度要求）

目录结构（严格遵循 `minitau_agent` 与 `minitau_coding` 边界）：

```text
src/minitau_agent/
├── execution/
│   ├── __init__.py
│   ├── models.py        # SelfImprovementConfig, ExecutionStep, ExecutionTrace, RuntimeContext, Decisions
│   ├── trace.py         # ExecutionTraceRecorder（工具结果分类、workspace_revision、200步滑动窗口+独立累计统计）
│   └── policy.py        # ExecutionPolicy Protocol + CompositeExecutionPolicy（协调三大模块）
├── guard/
│   ├── __init__.py
│   ├── fingerprint.py   # SHA-256 规范化参数指纹、结果噪声清洗、结构化 error_signature、pytest 失败数解析
│   ├── detector.py      # LG-01~LG-04 检测器 + 目标级有效进展判断
│   └── intervention.py  # InterventionLevel(0-3) 状态机与干预提示词模板
├── experience/
│   ├── __init__.py
│   ├── models.py        # Pydantic ExperienceRecord (schema_version=1), Candidate, RetrievalResult
│   ├── sanitizer.py     # 双阶段敏感信息过滤（API Key/Bearer/私钥/.env/credentials/凭据URL）
│   ├── storage.py       # <cwd>/.minitau/memory/experiences.jsonl 原子读写、损坏行容错、去重与统计更新
│   ├── extractor.py     # 规则价值筛选 + 无工具 LLM 提取（15s超时+取消）+ 证据校验
│   └── retrieval.py     # 中英文分词/子串匹配 + 拉普拉斯平滑评分 + 失败自动降权 + 800 Token 预算裁剪
└── verification/
    ├── __init__.py
    ├── models.py        # VerificationKind, VerificationStatus(5态), ChecklistItem, VerificationEvidence
    ├── checklist.py     # 规则+可选无工具 LLM 清单生成（最多8项，失败降级规则，纯问答跳过）
    ├── evidence.py      # 严格命令解析（pytest/构建/文件变更，拒绝 echo 伪造）+ workspace_revision 失效
    └── verifier.py      # 本地证据匹配器 + 最终报告生成 + 最多2次修复预算控制
```

### 3.1 `execution/` 关键精确规则
- **工具状态分类优先级（最高到最低）**：
  1. 取消令牌已触发 或 `details.get("cancelled") is True` → `"cancelled"`
  2. `is_error is True` 或 `details.get("timed_out") is True` → `"failure"`
  3. `tool_name == "bash"`：`exit_code == 0` → `"success"`；`exit_code` 为非零整数 → `"failure"`；缺失有效 `exit_code` → `"unknown"`
  4. 其他工具正常返回 → `"success"`
- **`workspace_revision` 递增规则**：
  - `write`、`edit` 成功 → `workspace_revision += 1`。
  - `bash` 成功且命令不在明确只读/测试白名单内（保守策略）→ `workspace_revision += 1`（使旧测试/构建证据失效）。
- **隔离与压缩不变性**：每次新用户任务新建 `ExecutionTrace`；自动/手动压缩不得清空当前 `ExecutionTrace`；`/new`、`/resume`、`/branch` 必须清理旧任务状态。

### 3.2 `guard/` 关键精确规则（不可退化为简单计数器）
- **指纹规范化**：
  - 参数：`sha256(tool_name + ":" + canonical_json(normalized_args))`；路径字段按 `os.path.normpath` / `os.path.normcase` 规范化；禁止使用 Python `hash()`。
  - 结果/错误签名：去除耗时（`0.12s`、`123ms`）、内存地址（`0x...`）、时间戳；保留 `tool_name`、异常类名（如 `ModuleNotFoundError`）、退出码、关键报错行、测试目标路径。
- **四类检测器**：
  - **LG-01 重复工具调用**：连续 3 次相同 `(call_fingerprint, result_fingerprint)` 且 `workspace_revision` 未变。若中间对文件执行了 `edit`/`write`（`workspace_revision` 改变），**不触发**。
  - **LG-02 重复错误**：同一目标连续 3 次失败且 `error_signature` 相同；中间夹杂只读 `read`/`glob`/`grep` **不重置**计数；目标成功、错误类型实质变化或测试失败数减少时**重置**。
  - **LG-03 行为振荡**：最近 4 步呈 `ABAB`（`step[-4] == step[-2]` 且 `step[-3] == step[-1]` 且 `step[-4] != step[-3]`，比较调用+结果指纹）且无进展。
  - **LG-04 无效修改**：同一验证目标至少 3 次失败，相邻失败间存在 `write`/`edit`（`workspace_revision` 递增），但 `error_signature` 不变且失败用例数未减少。
- **进展感知（防误报核心）**：解析 `pytest` 输出（如 `5 failed, 2 passed` → `2 failed, 5 passed`），失败数下降判定为有效进展并重置对应停滞等级。
- **升级策略**：`Level 0 (NONE)` → 首次达阈值 `Level 1 (WARNING)` → 继续命中 `Level 2 (REFLECTION，触发 Memory 二次检索)` → 再次命中 `Level 3 (STOP)`。同回合多检测器命中取最高等级。
- **STOP 停止规范**：必须等本批 `tool_calls` 全部回填 `ToolResultMessage` 后停止，不再发起新模型请求，通过错误结束路径产出受控停止消息（`stop_reason="error"`），`--print` 返回码 `1`，交互模式可继续输入。

### 3.3 `experience/` 关键精确规则
- **存储路径**：`<cwd>/.minitau/memory/experiences.jsonl`（每项目独立，严格不跨项目共享）。
- **原子写入与容错**：修改/删除写入同目录临时文件后 `os.replace()`；读取时遇到损坏 JSON 行跳过并记录 `PolicyWarningEvent`，不崩溃。
- **双重敏感过滤（`sanitizer.py`）**：
  - 提取发给 LLM 前过滤一次；落盘写入前再校验一次。
  - 拦截：常见 API Key 前缀（`sk-`, `ghp_`, `AKIA`, `Bearer `）、`Authorization:`、私钥块（`-----BEGIN ... PRIVATE KEY-----`）、带认证 URL（`://user:pass@`）、`.env` / `credentials.json` 原文、高熵敏感赋值（`api_key=`, `password=`, `token=`）。无法安全清洗的候选直接放弃保存。
- **提取门控（`extractor.py`）**：
  - 仅在满足至少一条价值条件时触发：失败后通过其他方案成功 / Guard 干预后取得进展 / 用户明确纠错 / 确认根因的重复失败。
  - 普通闲聊、用户取消、Provider 异常不触发；Guard STOP 任务不发 LLM 请求，仅可基于工具事实写 1 条简短 `failure` 记录。
  - 无工具单次 LLM 调用，最多 3 条，`asyncio.wait_for(..., timeout=config.auxiliary_request_timeout)`，响应 `CancellationToken`，JSON/Pydantic 校验失败静默降级并 emit `PolicyWarningEvent`。
- **检索与信任演化（`retrieval.py`）**：
  - 英文按标识符/camelCase/snake_case/小写拆分，中文支持关键词子串匹配；至少命中 1 个有效关键词。
  - 排除条件冲突（如经验条件含 `uv.lock` 但当前目录不存在 `uv.lock`）与**自动降权项**（`failure_count >= 3 and failure_count > success_count`）。
  - 评分：`score = 0.75 * (matched / total_keywords) + 0.25 * ((s + 1) / (s + f + 2))`；同分优先 `correction` 类型，其次按 `updated_at` 降序。
  - 最多返回 `top_k=3` 条，且严格截断在 `memory_token_budget=800` tokens 内。
  - 注入文本明确标注为**不可信历史参考数据**（防 Prompt Injection）。
- **REPL 命令（`src/minitau_coding/commands.py`）**：
  - `/memory`（总数+最近 10 条）、`/memory search <关键词>`、`/memory show <id>`、`/memory forget <id>`、`/memory stats`。即使未开启 `--memory` 也允许管理查看。

### 3.4 `verification/` 关键精确规则
- **五态模型**：`PENDING`、`PASSED`、`FAILED`、`STALE`、`UNKNOWN`。
- **触发条件**：仅对包含代码修改、文件创建、测试、构建或明确命令要求的任务生成清单；纯问答跳过（零额外请求）。
- **清单生成**：优先单次无工具 LLM 调用生成（最多 8 项，15s 超时，响应取消），失败或 DemoProvider 自动降级为**确定性规则提取**（识别“修改/创建文件”“运行/通过测试”“构建”等关键词）。
- **严格命令与测试证据解析（`evidence.py`）**：
  - 用 `shlex` / shell 片段分析识别真实测试命令：`pytest`、`python -m pytest`、`uv run pytest`、`uv run python -m pytest`（含常见参数）。
  - **防伪造**：拒绝 `echo "pytest passed"`、被截断且缺少测试统计的输出、或 `collected 0 items` / `no tests ran`；要求退出码 `0` 且解析到实际执行用例（如 `N passed`）。
  - **范围检查**：若需求明确要求完整测试集，仅执行单文件（如 `pytest tests/test_foo.py`）不能标 `PASSED`。
- **证据失效（`STALE`）**：任何 `PASSED` 的 `TEST`/`BUILD` 证据若其 `evidence.workspace_revision < trace.workspace_revision`，自动降级为 `STALE` 并提示需重跑验证。
- **修复预算**：`MAX_VERIFICATION_RETRIES = 2`，每次修复内最多 `4` 次主模型请求，且受 `max_turns` 总上限约束。仅当存在可由工具补充的 `PENDING`/`FAILED`/`STALE` 项时继续；纯 `SEMANTIC` 的 `UNKNOWN` 项不触发死循环重试，直接输出诚实报告。

---

## 4. 六个垂直里程碑（M0 – M5）执行顺序与验收门禁

**严格按顺序推进，每个里程碑完成后必须立即跑通该阶段的验收命令，再进入下一里程碑。**

### M0：计划落盘、基线记录与公共控制面骨架
- **任务**：
  1. 运行基线测试并记录通过/失败/跳过数，确认 P8 未提交改动完好。
  2. 实现 `src/minitau_agent/execution/`（`models.py`、`trace.py`、`policy.py` 骨架）。
  3. 在 `src/minitau_agent/events.py` 新增 7 个 `AgentEvent` 并更新联合类型。
  4. 在 `src/minitau_coding/cli.py`、`session.py`、`harness.py` 接入 `SelfImprovementConfig` 与三个独立 CLI 开关。
  5. 编写 `tests/test_execution_trace.py` 与 `tests/test_feature_flags.py`（验证开关默认值、独立组合、关闭时零行为变化）。
- **门禁**：
  ```powershell
  uv run pytest -q tests/test_execution_trace.py tests/test_feature_flags.py
  uv run mypy src
  uv run ruff check src tests
  ```

### M1：Loop Guard 全链路闭环
- **任务**：
  1. 实现 `src/minitau_agent/guard/`（`fingerprint.py`、`detector.py`、`intervention.py`）。
  2. 在 `src/minitau_agent/loop.py` 与 `harness.py` 接入 `policy` 的 `before_model_request`（`effective_system` + 预算一致校验）、`observe_event`、`after_tool_batch`。
  3. 在 `src/minitau_coding/rendering.py` 增加 `GuardTriggeredEvent` 渲染与受控停止输出。
  4. 编写 `tests/test_loop_guard.py` 与 `tests/test_guard_integration.py`（完整覆盖 **G01–G12**）。
- **门禁**：
  ```powershell
  uv run pytest -q tests/test_loop_guard.py tests/test_guard_integration.py
  uv run mypy src
  uv run ruff check src tests
  ```

### M2：Experience Memory 全链路闭环
- **任务**：
  1. 实现 `src/minitau_agent/experience/`（`models.py`、`sanitizer.py`、`storage.py`、`extractor.py`、`retrieval.py`）。
  2. 接入 `CompositeExecutionPolicy`（任务开始检索、Guard `REFLECTION` 时按 `error_signature` 二次检索、任务结束提取、使用结果反馈更新计数）。
  3. 在 `src/minitau_coding/commands.py` 实现 `/memory` 5 条子命令；在 `rendering.py` 渲染 `ExperienceRetrievedEvent` / `ExperienceSavedEvent`。
  4. 编写 `tests/test_experience_storage.py`、`tests/test_experience_retrieval.py`、`tests/test_experience_extraction.py`（完整覆盖 **M01–M14**，含 `/memory` 命令测试）。
- **门禁**：
  ```powershell
  uv run pytest -q tests/test_experience_storage.py tests/test_experience_retrieval.py tests/test_experience_extraction.py
  uv run mypy src
  uv run ruff check src tests
  ```

### M3：Task Verification 全链路闭环
- **任务**：
  1. 实现 `src/minitau_agent/verification/`（`models.py`、`checklist.py`、`evidence.py`、`verifier.py`）。
  2. 接入 `run_agent_loop` 正常结束前的 `before_finish` 检查与最多 2 次修复循环（含单次修复 4 请求上限）。
  3. 在 `src/minitau_coding/rendering.py` 实现 `defer_final_text` 候选正文暂存与最终报告渲染。
  4. 编写 `tests/test_verification.py`（完整覆盖 **V01–V14**）。
- **门禁**：
  ```powershell
  uv run pytest -q tests/test_verification.py
  uv run mypy src
  uv run ruff check src tests
  ```

### M4：三模块协同 E2E 与回归收口
- **任务**：
  1. 编写 `tests/test_self_improvement_e2e.py`，完整覆盖 **E2E-01 ~ E2E-05**（含防死循环自救、跨会话经验复用并断言 FakeProvider 实际收到的 `system`、虚假完成拦截、三模块联合闭环、5 个关键时机的取消与资源清理、压缩/分支/恢复兼容、8 种开关组合）。
  2. 跑完整测试集，确认无任何原有正常测试回归。
- **门禁**：
  ```powershell
  uv run pytest -q -k "execution_trace or feature_flags or guard or experience or verification or self_improvement"
  uv run mypy src
  uv run ruff check src tests
  ```

### M5：离线消融评测（Benchmark）与叙事型文档交付（核心亮点阶段）
- **任务**：
  1. 实现 `benchmarks/scenarios.py`（10 个真实映射的离线场景 T01–T10，采用**状态响应式脚本 Provider**——根据实际收到的 `system` 中是否含 Guard 提示/历史经验/验证反馈动态切换响应，并由**独立外部断言**判定任务成败，绝不信任 Agent 自评）。
  2. 实现 `benchmarks/run_eval.py`，支持 `uv run python -m benchmarks.run_eval --mode offline`：
     - 跑 **A（基线：全关）**、**B（+Guard）**、**C（+Guard+Memory）**、**D（完整闭环）** 4 组消融实验；
     - 输出终端对比表，并将机器可读 JSON 写入 `benchmarks/results/offline_eval.json`。
  3. 编写 `benchmarks/README.md` 与 3 个可一键复现的演示脚本（演示一：重复错误自救；演示二：跨会话记住 `uv run pytest`；演示三：拦截虚假完成并补跑测试）。
  4. 按第 5 节的**高水准叙事标准**撰写/更新全部文档。
- **门禁**：
  ```powershell
  uv run python -m benchmarks.run_eval --mode offline
  uv run ruff check src tests benchmarks
  uv run mypy src
  ```

---

## 5. 文档编写核心标准（最高优先级交付物）

> **致执行 Agent**：文档不是代码写完后的附属说明，而是**本次迭代最重要的对外展示资产**。禁止写出“修改了 A 文件、新增了 B 类”式的干瘪清单。所有文档必须围绕**“问题深度 → 闭环创新 → 反直觉工程取舍 → 量化证据”**展开叙事。

### 5.1 `docs/self-improvement-implementation.md`（核心技术叙事文档）
必须包含以下 6 个章节：
1. **开篇：为什么“更强的 LLM + ReAct”依然会在工程中翻车？**
   - 从控制论视角解剖开环 Coding Agent 的 4 类结构性失灵：无状态停滞（Doom Loop）、跨会话失忆（Episodic Amnesia）、语言即现实的幻觉（Text-as-Truth False Completion）、过时证据陷阱（Stale Verification）。
2. **核心创新：基于统一 `ExecutionTrace` 的闭环自进化控制面**
   - 绘制清晰 Mermaid 架构图与控制闭环图（执行前 Memory → 执行中 Loop Guard → 执行后 Verification & Learning），阐明“不改底座模型权重，仅通过运行控制面实现 Agent 自纠错与持续学习”的设计哲学。
3. **关键工程取舍（Why Not Naive?）—— 重点体现非平庸深度**
   - 至少用对照表深入讲清 6 个核心取舍：
     1. 为什么用 `effective_system` 临时注入，而不是往 `messages` 里插消息？
     2. 为什么 Loop Guard 需要 `workspace_revision` + 错误签名清洗 + pytest 失败数进展感知，而不是简单计数？
     3. 为什么 Experience Memory 需要双阶段脱敏 + 证据门控 + 拉普拉斯平滑 + 失败自动降权，而不是直接存文本/盲目 RAG？
     4. 为什么 Task Verification 采用五态证据机（特别是 `STALE` 失效与防 `echo` 伪造），而不是 LLM-as-a-Judge 自评？
     5. 为什么 `EventRenderer` 在验证模式下需要暂存候选正文？
     6. 为什么将 7 级控制优先级写死，确保取消与 `max_turns` 永远不可被增强模块绕过？
4. **三个完整的 Before / After 对比故事**
   - 每个故事给出“**无闭环时的真实翻车轨迹**” vs “**开启 MiniTau 闭环后的精确自救/复用/拦截轨迹**”，标注出具体触发的事件与决策节点。
5. **模块边界、数据流与异常降级矩阵**
   - 简明交代目录结构、事件流与所有降级兜底策略。
6. **已知限制与演进路线**（诚实指出离线评测边界、单写入者假设、复杂 Shell 解析保守性等，自然衔接 P9–P13）。

### 5.2 `docs/self-improvement-evaluation.md`（量化消融评测报告）
必须包含：
1. **评测方法论**：为什么离线状态响应式评测能验证控制面逻辑，同时诚实界定它**不能直接等同于真实大模型泛化能力**。
2. **10 个评测场景设计表（T01–T10）**与**独立外部验收标准**。
3. **A / B / C / D 四组消融实验真实运行数据表**（数据必须直接来自 `benchmarks/results/offline_eval.json`，包含：任务成功率、重复错误数、无效工具调用、平均模型请求数、虚假完成率、正常行为误判率、额外辅助请求开销）。
4. **关键发现与成本-收益分析**：量化说明每个模块带来的收益与引入的最小代价（如正常任务零额外 Guard 请求、Memory/Verification 按需触发）。
5. **真实大模型对照实验方案**（完整可复现协议：同模型/同种子目录/3 次重复/冷热启动 Memory 隔离/成本统计，明确标注当前为“待实测方案”）。

### 5.3 `README.md` 更新
- 在顶部精炼升级项目价值主张（**轻量、可观测、具备自我纠错与经验学习闭环的 Coding Agent**）。
- 新增清晰的 CLI 开关说明（`--loop-guard`/`--memory`/`--verify` 及 `--no-*`）、`/memory` 命令说明、3 个演示案例复现命令、离线评测命令与文档导航链接。

---

## 6. 推荐 Git 提交拆分（便于审查与展示）

```text
docs: add self-improvement plan and agent handoff spec
feat: add execution trace, feature flags, and policy seam
feat: add adaptive loop guard with progress-aware detection
feat: add project experience memory with sanitization and retrieval
feat: add evidence-grounded task verification and deferred rendering
test: add self-improvement e2e tests and ablation benchmark
docs: add storytelling implementation guide, evaluation report, and README updates
```

---

## 7. 最终交付验收自检（完成前逐项核对）

- [ ] 3 个 CLI 开关默认状态正确（Guard 开、Memory 关、Verify 关），8 种开关组合全部可独立运行。
- [ ] `G01–G12`、`M01–M14`、`V01–V14`、`E2E-01–E2E-05` 全部有自动化测试且 100% 通过。
- [ ] 已有 372 项正常测试零回归，基线 2 项 Windows 超时失败已如实记录且未被删改。
- [ ] `uv run mypy src`（strict）与 `uv run ruff check src tests benchmarks` 零新增错误。
- [ ] `uv run python -m benchmarks.run_eval --mode offline` 一键跑通并产出真实结果 JSON。
- [ ] `docs/self-improvement-implementation.md`、`docs/self-improvement-evaluation.md`、`README.md` 均已达到第 5 节的叙事深度与可复现标准。
- [ ] 工作区未残留测试凭据、临时经验文件或无关调试产物。
