# 轻量重构与 Token 经济性优化

MiniTau 定位为轻量、可教学、可观测、具备自我纠错闭环的 Python Coding Agent。本轮重构移除了与核心推理和编码循环无关的重型扩展（`jobs` / `watch` / `arena` / `mobile` / `control_cli`），把工程重心收敛到**可观测的 Token 成本**与**可复现的多轮上下文压缩**上。

## 1. 为什么移除 `jobs / watch / arena / mobile`

- **降低理解与维护成本**：后台任务守护进程、文件监听、多副本竞技场与移动端网关引入了额外依赖（如 `aiohttp`、`segno`）和大量控制面代码，分散了“单机轻量 Coding Agent”的核心主线。
- **聚焦核心瓶颈**：真实编码会话的成本和延迟主要来自**多轮重复回填的大文件读取、冗长命令输出，以及被动态提示词击穿的 KV Prompt Cache**。把精力放在这四项零 LLM、确定性优化上，收益更直接且完全可离线回归。

## 2. 真实 Token 用量透传（`TokenUsage`）

在 [`src/minitau_agent/message.py`](../src/minitau_agent/message.py) 中新增 `TokenUsage(WireModel)`（包含可选字段 `prompt_tokens`、`completion_tokens`、`total_tokens`、`cached_tokens`），并在 `AssistantMessage` 上增加默认值为 `None` 的 `usage` 字段，完全兼容历史 JSONL 会话。

在 [`src/minitau_ai/stream.py`](../src/minitau_ai/stream.py) 的 `RawStreamEnd` 分支中解析服务端返回的 `usage`，同时兼容：

- **OpenAI**：`prompt_tokens_details.cached_tokens`
- **DeepSeek**：`prompt_cache_hit_tokens`
- 标准字段：`prompt_tokens`、`completion_tokens`、`total_tokens`

## 3. 四项零 LLM Token 优化机制

```mermaid
flowchart LR
    U["用户指令"] --> T["编码工具层<br/>ast_read / bash_distill"]
    T --> H["持久化历史<br/>messages & JSONL<br/>（保持完整无损）"]
    H --> M["出站投影层<br/>mask_observations"]
    M --> P["请求装配层<br/>_split_system_prompt"]
    P --> LLM["Provider API<br/>(KV Prompt Cache 友好)"]
    LLM --> S["SSE usage 解析<br/>TokenUsage"]
```

| 机制 | 实现文件 | 核心策略 | 权衡与安全边界 |
| --- | --- | --- | --- |
| **1. AST 骨架与符号读取** | [`ast_read.py`](../src/minitau_coding/ast_read.py) + [`tools.py`](../src/minitau_coding/tools.py) | `read` 支持可选 `outline=True`（导入计数、类/方法/函数签名、首行 docstring、精确行号 `Lstart-Lend`）和 `symbol="Class.method"` 精确切片（含装饰器）。 | 仅适用于合法 Python 文件；语法错误或非 Python 文件会回退到常规读取或返回明确提示，不猜测内容。 |
| **2. 命令输出蒸馏** | [`bash_distill.py`](../src/minitau_coding/bash_distill.py) + [`tools.py`](../src/minitau_coding/tools.py) | `distill_bash_output` 在保留精确汇总行（如 `142 passed, 22 warnings in 2.88s`）、`FAILED`/`ERROR` 节点、断言信息和用户代码栈帧的前提下，裁剪进度点、横幅、warnings 与 `site-packages/` / `_pytest/` 内部帧。 | 仅在输出 ≥ 400 字符且至少缩短 20% 时启用；蒸馏时将完整原始输出写入临时文件并附 `[Full output: <path>]`，不破坏 `ExecutionTrace` / `Verification` 对退出码与汇总的判定。 |
| **3. Observation Masking（出站投影）** | [`observation_mask.py`](../src/minitau_agent/observation_mask.py) + [`loop.py`](../src/minitau_agent/loop.py) | 在构造发往 Provider 的 `effective_messages` 时应用两条确定性规则：<br/>① **过期读取折叠**：同路径后续有成功的 `edit`/`write`/`read` 时，将较早的 `read` 替换为单行 stub；<br/>② **滑动窗口折叠**：早于最近 `keep_recent_results=2` 个工具结果且长度 ≥ `1200` 字符的 `bash`/`grep`/`glob` 输出折叠为保留命令/模式、行数与退出码的摘要。 | **永不原地修改**持久化 `messages` 或 `.minitau/sessions/*.jsonl`；严格保留所有 `AssistantMessage.tool_calls` 与 `ToolResultMessage.tool_call_id` 配对及顺序。 |
| **4. KV Cache 对齐的系统提示词拆分** | [`openai_compatible.py`](../src/minitau_ai/openai_compatible.py) | `_split_system_prompt` 将 `CompositeExecutionPolicy` 注入的动态运行上下文（`\n\n[Memory]`、`\n\n[Loop Guard`、`\n\n[Verification]`）从基础系统提示词拆分出去：基础提示词固定留在 `messages[0]`，动态后缀作为末尾 `{"role": "system", "content": suffix}` 消息追加。 | 保证每轮 `messages[0]` 字节级不变，避免动态记忆/警告击穿整个请求的 KV 前缀缓存；无动态后缀时请求体与原实现完全一致。 |

> 附带优化：[`src/minitau_agent/execution/policy.py`](../src/minitau_agent/execution/policy.py) 提供 `verification_rules_only=True` 快速路径，当只需本地规则清单时可跳过一次无工具的辅助 LLM 验收清单生成请求（默认 `False` 以兼容现有测试与离线评测基线）。

## 4. 离线消融评测结果

复现命令（零 API key、零外部子进程）：

```powershell
uv run python -m benchmarks.token_eval
```

评测脚本 [`benchmarks/token_eval.py`](../benchmarks/token_eval.py) 基于真实源文件（`src/minitau_coding/tools.py` 与 `src/minitau_agent/harness.py`）模拟一个典型的 6 轮编码会话：阅读文件 → 定位 `truncate_head` 与 `grep` 调用点 → 跑失败的 `pytest` → `edit` 修复 → 重跑通过的 `pytest`。所有 token 均通过 `estimate_text_tokens` / `estimate_message_tokens` 估算。

| Config | Raw Input | Output (4x) | Cache Hit % | Equiv. Bill | Bill Reduction |
| --- | ---: | ---: | ---: | ---: | ---: |
| A. Baseline | 218,294 | 520 | 0.0% | 220,374 | 0.0% |
| B. + AST Read & Bash Distill | 28,971 | 536 | 0.0% | 31,115 | 85.9% |
| C. + Sliding Mask + KV Split | 17,438 | 536 | 41.9% | 12,426 | 94.4% |
| D. + Ski-Rental Mask | 28,971 | 536 | 63.7% | 13,031 | 94.1% |
| E. + Line-Anchor & Fork Compact | **28,488** | **250** | **81.2%** | **6,826** | **96.9%** |

结果解读（**“省 Token ≠ 省账单”**，按实际 `1 : 50 : 200` / `0.02 : 1.0 : 4.0` 不对称计费折算）：

- **A → B（账单 -85.9%）**：AST 骨架/符号读取与 `bash` 蒸馏大幅压低单轮输入体量。
- **B → C（逐轮滑窗的缓存颠簸）**：`mask_observations` 把原始输入压到 `17,438`，但因为每轮改写历史中段，KV 缓存命中率只有 `41.9%`。
- **C → D（Ski-Rental 分代批折叠）**：`mask_observations_generational` 在缓存租金未达到重建代价前保持只追加，缓存命中率升至 `63.7%`。
- **D → E（累计账单 -96.9%）**：叠加 **行锚点零复读 `edit`**（高价 `4.0x` 输出 Token 从 `536` 降至 `250`）和 **热缓存原位分叉压缩 `run_compaction(..., cache_fork_system=...)`**（缓存命中率升至 `81.2%`）后，**E 组虽然原始输入（`28,488`）比 C 组（`17,438`）多出 63%，但真实等效账单反而便宜 45%（`6,826` vs `12,426`）**。

## 5. 新增三项不对称计费优化

- **Ski-Rental 分代批折叠**：[`src/minitau_agent/observation_mask.py`](../src/minitau_agent/observation_mask.py) 新增 `GenerationalMaskState` 与 `mask_observations_generational()`。累计缓存租金 `cache_hit_price * stale_savings` 超过重建代价 `(1 - cache_hit_price) * tail_chars`（或达到强制上限）时才一次性冻结整代过期输出。
- **热缓存原位分叉 `/compact`**：[`src/minitau_agent/compaction.py`](../src/minitau_agent/compaction.py) 的 `run_compaction()` 新增可选 `cache_fork_system` 与 `cache_fork_tools`，复用主循环刚留下的 `system + tools + messages` 热前缀，仅在末尾追加摘要指令 `CACHE_FORK_COMPACTION_PROMPT`。
- **行锚点零复读 `edit`**：[`src/minitau_coding/tools.py`](../src/minitau_coding/tools.py) 新增可选 `startLine` / `endLine` / `anchor` / `newText` 模式（兼容原有 `oldText` / `newText`），校验首行 `anchor` 防漂移，免去大段旧代码的高价输出复读。
