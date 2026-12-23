# MiniTau

**一个为“省 Token、省真实账单”而设计的轻量教学型 Python Coding Agent。**

过去两年，许多替早期弱模型“补能力”的重型外层框架（正则解析工具、无界任务队列、多角色虚拟公司）随着基础模型迭代逐渐退场。真正耐久的，只有薄而稳的三件事：**清晰的执行边界、确定性的证据核对，以及对上下文和 Token 账单的精细控制。**

MiniTau 用纯 Python 3.12+ 从底层实现完整的三层 Coding Agent（消息协议 → 流式 SSE → ReAct 循环 → 工具边界 → JSONL 会话树与压缩），代码精简、全量 `mypy --strict`，不堆砌冗余外围模块，把工程重心放在两件事上：
1. **省 Token / 省真实账单**：面向实际 `1 : 50 : 200` 不对称计费的零 LLM 成本优化体系（含 **`Bill-Compact`** 分代批折叠与热缓存分叉压缩）。
2. **高可靠执行闭环**：不改模型权重，用本地确定性轨迹解决死循环、跨会话失忆和虚假完成。

---

## 核心卖点：为什么“省字数 ≠ 省账单”？

在多轮 Coding Agent 对话里，Token 消耗有两大隐形放大器：
1. **多轮复利重发**：第 1 轮读进来的一个千行大文件，会在后续每一轮被原封不动重发一遍；
2. **`1 : 50 : 200` 不对称计费**（以主流 API 实际比例为例）：
   - **命中 KV 缓存的输入**：`0.02x`（1 份，复用显存前缀，几乎零延迟）
   - **未命中缓存的新输入**：`1.0x`（**50 份**，全量重算 Prefill）
   - **模型生成的输出**：`4.0x`（**200 份**，逐字解码且最慢）

如果只盯着“删字数”（比如每轮滑窗折叠旧消息、换 Prompt 重拼 XML 做 `/compact`），反而会反复击穿服务端 KV 前缀缓存——**字数少了，真实账单却变贵了**。

### MiniTau 的零 LLM 省账单方案

```mermaid
flowchart LR
    R["read(outline / symbol)<br/>ast_read.py"] --> H["持久化历史 (.jsonl)<br/>完整保留，绝不篡改"]
    B["bash 输出蒸馏<br/>bash_distill.py"] --> H
    H --> BC["Bill-Compact 分代批折叠<br/>observation_mask.py"]
    BC --> KV["KV 缓存前缀对齐<br/>_split_system_prompt"]
    KV --> LLM["Provider API<br/>(稳吃 0.02x 前缀缓存)"]
    LLM --> U["TokenUsage 真实账单<br/>stream.py / message.py"]
```

| 环节 | 实现位置 | 怎么省 |
| --- | --- | --- |
| **1. 真实用量透传** | `message.py` · `stream.py` | 补通 SSE `usage` 到 `AssistantMessage.usage`，兼容 OpenAI `cached_tokens` 与 DeepSeek `prompt_cache_hit_tokens`，向后兼容旧 JSONL |
| **2. AST 骨架与符号读取** | `ast_read.py` · `tools.py` | 给原有 `read` 增加 `outline=True`（签名与行号区间）和 `symbol="Class.method"` 精确切片；不新增工具，零额外 Tool Schema 开销 |
| **3. 命令输出蒸馏** | `bash_distill.py` · `tools.py` | 自动裁剪 `pytest` / `ruff` / `mypy` 的横幅、进度点与 `site-packages/` 内部帧，保留精确计数与失败栈；蒸馏时完整原文存至临时文件 |
| **4. 系统提示词动静分离** | `openai_compatible.py` | `_split_system_prompt` 把不变的基础规则锁死在 `messages[0]`，将 `[Memory]` / `[Loop Guard` / `[Verification]` 动态块挂在消息末尾，保住整条前缀缓存 |
| **5. `Bill-Compact` 分代批折叠** | `observation_mask.py` · `loop.py` | 借用在线 **Ski-Rental（租买博弈）**：平时忍住不改历史以吃满 `0.02x` 缓存，只有“继续留着过期输出交的累计 `0.02x` 租金”超过“击穿后续尾巴缓存的 `0.98x` 重算代价”时，才一次性批量冻结整代旧输出；绝不修改磁盘 `.jsonl` |
| **6. 热缓存原位分叉 `/compact`** | `compaction.py` | 摘要压缩复用主循环刚留下的 `base_system + tools + 原始 messages` 热前缀，仅在末尾追加总结指令，避免重拼 XML 造成 100% 缓存未命中 |
| **7. 减少 `4.0x` 高价输出** | `system_prompt.py` · `tools.py` | 精简固定系统准则抑制调工具前废话与重复贴 Diff；`edit` 除原有 `oldText` 外支持 `startLine / endLine / anchor` 零复读替换 |

### 一键复现离线账单消融（无需 API Key）

```powershell
uv run python -m benchmarks.token_eval
```

基于仓库真实源文件（`src/minitau_coding/tools.py` 与 `src/minitau_agent/harness.py`）模拟 6 轮编码 + 1 次函数重构编辑 + 1 次 `/compact` 压缩，按 `0.02 : 1.0 : 4.0` 折算等效账单：

| Config | Raw Input | Output (4x) | Cache Hit % | Equiv. Bill | Bill Reduction |
| --- | ---: | ---: | ---: | ---: | ---: |
| A. Baseline（全量 read + 原始 bash + 复读 edit + 冷压缩） | 218,294 | 520 | 0.0% | 220,374 | 0.0% |
| B. + AST Read & Bash Distill | 28,971 | 536 | 0.0% | 31,115 | 85.9% |
| C. + Sliding Mask + KV Split | 17,438 | 536 | 41.9% | 12,426 | 94.4% |
| D. + Ski-Rental Mask (`Bill-Compact`) | 28,971 | 536 | **63.7%** | 13,031 | 94.1% |
| E. + Line-Anchor & Fork Compact | **28,488** | **250** | **81.2%** | **6,826** | **96.9%** |

> **关键对比（C vs E）**：`E` 组发送的原始输入字数（`28,488`）比逐轮滑窗的 `C` 组（`17,438`）**多了 63%**，但因保住了 `81.2%` 前缀缓存命中率并砍掉一半以上的高价输出，**真实等效账单反而比 `C` 组便宜 45%（`6,826` vs `12,426`），较基线总降 96.9%。**

[省 Token 设计与权衡说明](docs/token-optimization.md) · [离线基准脚本](benchmarks/token_eval.py)

---

## 配套底座：运行时自我纠错与验收闭环

省 Token 不能以“乱改代码、蒙混过关”为代价。MiniTau 用一条统一的 `ExecutionTrace` 驱动三个可独立组合的本地开关（所有提醒均通过每轮 `effective_system` 动态注入，不污染 `.jsonl` 历史）：

- **`--loop-guard`（默认开）**：基于工具指纹、报错签名与工作区版本号分级介入（警告 → 反思 → 受控停止）；失败数下降的真实进展不误杀。
- **`--memory`（默认关）**：跨会话项目经验库（`<cwd>/.minitau/memory/experiences.jsonl`），双重敏感信息过滤、证据绑定、连续失效自动淘汰。
- **`--verify`（默认关）**：本地五态证据机，改文件后旧绿色测试自动变 `stale`，暂存候选正文直到最新版本实测通过才放行到 stdout。

```powershell
uv run python -m benchmarks.demo_guard    # 重复导入失败后改用项目环境
uv run python -m benchmarks.demo_memory   # 新会话直接复用 uv run pytest
uv run python -m benchmarks.demo_verify   # 拦截虚假完成，补跑测试
uv run python -m benchmarks.run_eval --mode offline
```

在 10 个确定性离线场景中，A（全关）/ B（+Guard）/ C（+Memory）/ D（+Verify）外部验收通过率依次为 **20% → 40% → 60% → 100%**，D 组拦住全部 4 次过早成功声明（脚本模拟模型响应和 shell 输出，真实模型表现待进一步实测）。

[自改进闭环设计](docs/self-improvement-implementation.md) · [消融报告与成本](docs/self-improvement-evaluation.md) · [离线结果 JSON](benchmarks/results/offline_eval.json)

---

## 三层架构与能力一览

代码严格单向分层，方便逐文件阅读与单测：

```text
minitau_coding（CLI / REPL / 工具 / AST 读取 / 输出蒸馏 / 配置）
   ↓
minitau_agent （消息协议 / 事件 / Loop / Harness / JSONL 会话树 / 压缩 / Bill-Compact / 自纠错闭环）
   ↓
minitau_ai    （OpenAI 兼容流式 HTTP+SSE / TokenUsage / KV 前缀拆分 / 重试 / Demo & Fake）
```

| 模块 | 当前能力 |
| --- | --- |
| **Provider 接入** | OpenAI 兼容流式端点（DeepSeek / Kimi / OpenAI / custom）、SSE 解析、`TokenUsage` 透传、断流安全重试、离线 `demo` / `fake` |
| **6 个编码工具** | `read`（分页 + AST `outline`/`symbol`）、`write`（文件锁 + 行尾保留）、`edit`（精确唯一替换 + `startLine`/`anchor` 零复读）、`bash`（超时/进程树清理/输出蒸馏）、`glob`、`grep`；`ToolRegistry` 统一注册防重名 |
| **会话树与分支** | 只追加 JSONL 日志，支持 `/sessions`、`/resume`、`--continue`、`/tree` 与 `/branch` 安全分叉切换 |
| **上下文与压缩** | 自动发现 `AGENTS.md`、双预算自动/手动 `/compact`（支持热缓存原位分叉）、零 LLM `Bill-Compact` 出站折叠 |
| **交互与清理** | 交互式首次配置向导（隐藏输入 key）、`/config` 与 `/provider` 热切换、单次 `-p` 管道模式、Ctrl+C 分级取消与悬空工具自愈 |

---

## 快速开始

需要 **Python 3.12+** 与 **uv**：

```powershell
uv sync --locked --dev
uv run minitau --help
```

### 1. 离线零配置体验

```powershell
uv run minitau --provider demo
uv run minitau --provider demo -p "介绍一下 Agent loop"
```

### 2. 连接真实模型（应用内向导，无需手动配环境变量）

```powershell
uv run minitau
```

首次启动会自动弹出向导，选择 `deepseek`、`kimi`、`openai` 或 `custom`，填入端点、模型 ID 和隐藏输入的 API Key（保存在 `<cwd>/.minitau/settings.json` 与 `credentials.json`，已在 `.gitignore` 中排除）。之后可随时在对话中输入 `/config`、`/provider <名称>`、`/model <模型ID>` 热切换。

也兼容环境变量方式（本地已保存凭据优先）：

| `--provider` | API Key 环境变量 | 默认端点 |
| --- | --- | --- |
| `deepseek` | `DEEPSEEK_API_KEY` | `https://api.deepseek.com` |
| `kimi` | `MOONSHOT_API_KEY` | `https://api.moonshot.cn/v1` |
| `openai` | `OPENAI_API_KEY` | `https://api.openai.com/v1` |
| `custom` | `MINITAU_API_KEY` | 通过 `/config custom` 或 `MINITAU_BASE_URL` 指定 |

### 3. 常用启动参数与斜杠命令

**启动参数：**
- `-p` / `--print`：单次非交互运行（支持管道输入，正文走 `stdout`，进度走 `stderr`）
- `--provider <name>` / `-m, --model <name>` / `--cwd <dir>` / `--context-window <tokens>`
- `--resume <id前缀>` / `-c, --continue`：恢复指定或最近会话
- `--loop-guard` / `--no-loop-guard`、`--memory` / `--no-memory`、`--verify` / `--no-verify`

**REPL 斜杠命令（`//` 开头转义为普通提问）：**
- 配置与状态：`/config [供应商]` · `/provider [供应商]` · `/model [模型]` · `/status` · `/help` · `/exit`
- 会话与分支：`/sessions` · `/new` · `/resume <id>` · `/name <标题>` · `/tree` · `/branch <entry_id>` · `/compact`
- 项目经验：`/memory` · `/memory search <词>` · `/memory show <id>` · `/memory forget <id>` · `/memory stats`

---

## 开发测试与后续路线

```powershell
uv run pytest -q
uv run mypy src
uv run ruff check src tests benchmarks
uv run python -m benchmarks.token_eval
uv run python -m benchmarks.run_eval --mode offline
```

*(Windows 受限环境下，2 项 `bash` 超时子进程清理测试和 1 项符号链接测试为已知环境基线。工具目前无 OS 级容器沙箱或交互审批弹窗，`--cwd` 不限制绝对路径访问。)*

**后续演进方向：**
- **账单模型深化**：`Bill-Compact` 队尾趁热即刻摘除（Hot-Tail Eviction）与服务端缓存 5 分钟 TTL 过期免罚清仓。
- **扩展主线**：`P9 Skill 按需加载 → P10 Hook 生命周期 → P11 MCP 客户端 → P12 项目记忆增强 → P13 轻量只读子 Agent`。

**更多文档：**
[省 Token 与账单优化](docs/token-optimization.md) · [执行流程走读](docs/execution-flow.md) · [自改进闭环实现](docs/self-improvement-implementation.md) · [应用内 API 配置](docs/interactive-api-configuration.md) · [P8 搜索与工具注册](docs/p8-search-tools-implementation.md) · [可靠性修复记录](docs/reliability-changes.md)
