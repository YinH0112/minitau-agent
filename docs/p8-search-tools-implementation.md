# P8：glob、grep 与工具注册说明

实现日期：2026-10-09。这份文档记录改了哪些代码、为什么这么设计，以及你可以怎样验证和阅读它们。

## 1. 本次完成的功能

模型现在可调用六个工具：`read`、`write`、`edit`、`bash`、`glob`、`grep`。

- `glob` 根据文件路径模式寻找文件，返回相对会话工作目录的路径。
- `grep` 在 UTF-8 文本中搜索字面字符串，返回路径、一基行号、匹配行片段。
- 两个工具共享目录遍历、忽略规则、预算、取消检查和结果收集。
- 工具注册表保持声明顺序并拒绝同名工具；模型定义与执行索引来自同一份运行快照。
- 新工具沿用现有工具错误、事件、取消、结果回填和持久化链。

这是 P8 的标准库搜索实现与基础注册入口。通用 JSON Schema 校验器、第三方工具包装器和可配置的统一超时策略没有在本次扩展；内置工具仍负责自身参数校验与执行预算，loop 统一处理异常与事件。Hook/MCP 阶段可沿着这个入口增加适配层。

## 2. 与 tau 源码的关系

编码前检查了本机 `D:/Learn/deeplearn/tau-main/src/tau_coding/tools.py` 的 `create_coding_tools` 和 `D:/Learn/deeplearn/tau-main/src/tau_agent/tools.py` 的 `AgentTool`。

该 tau 快照的默认工具仍是 `read/write/edit/bash`，没有可直接复制的独立 `glob/grep`。本次沿用它的设计方式：工具工厂绑定 cwd，声明参数、说明与执行器，由已有 loop 调用并把结果放回上下文。

Minitau 的 `AgentToolResult.content` 是字符串，执行器接收参数映射及可选取消令牌。tau 的完整接口则使用内容块，还支持调用 ID、进度等参数，因此不能直接照搬其执行器签名。本次同时设置 `execute_fn` 和 `execute_with_signal`，使普通调用与带取消令牌的调用都能执行。

## 3. 修改的文件和理由

| 文件 | 改动 | 为什么 |
| --- | --- | --- |
| `src/minitau_coding/tools.py` | 搜索参数校验、模式匹配、遍历状态、结果收集、两个工具工厂、六工具装配 | 复用已有路径与参数辅助函数；让两个搜索工具具有相同边界 |
| `src/minitau_agent/tool_registry.py` | 新增只读名称索引、顺序保留、重名检查 | 普通字典会静默覆盖同名项，造成模型看到的定义与实际执行不一致 |
| `src/minitau_agent/loop.py` | 开始运行前创建注册表，并生成工具列表快照 | 在修改历史或调用 Provider 前发现配置错误；运行期间使用一致的工具集合 |
| `tests/test_search_tools.py` | 搜索边界、预算、取消、清理、真实 CodingSession 集成测试 | 不只检查函数返回值，还验证工具结果确实进入下一次模型请求 |
| `tests/test_tool_registry.py` | 顺序、副本、非法名称、重名及 loop 入口测试 | 验证不会静默覆盖，也不会在失败时先调用模型或改历史 |
| `README.md`、路线文档 | 更新当前能力、用法、测试和下一阶段 | 避免继续把已实现的搜索列为未来功能 |

没有增加 `glob/grep` 斜杠命令。它们是模型使用的 AgentTool；用户仍通过正常对话请求搜索。

## 4. 数据怎样流过代码

```text
CodingSession 创建
  → create_coding_tools(cwd)
  → ToolRegistry 检查六个工具名称
  → 同一组工具参与系统提示词和 Harness 装配

用户请求寻找入口函数
  → Provider 返回 ToolCall(name="glob", arguments={"pattern": "**/*.py"})
  → loop 根据注册表找到 glob
  → 校验参数 → 遍历目录 → 匹配文件 → 收集结果
  → AgentToolResult(content=可读文本, details=结构化信息)
  → ToolExecutionEndEvent：UI/调用方可获得完整结果
  → ToolResultMessage：content 写回会话和模型上下文
  → 下一次 Provider 请求可依据文件路径调用 grep
  → 根据 grep 的路径和行号调用 read
  → 模型阅读代码后回答
```

loop 当前只把 `result.content` 放入模型消息，不会把整个 `details` 自动发给模型。因此截断、取消和跳过文件的提示也必须写进 `content`。否则模型可能把一次未完成的搜索当成完整搜索。

## 5. 使用方式与搜索语义

模型调用参数示例：

```json
{"pattern": "**/*.py", "path": "src", "max_results": 100}
```

上面是 `glob`：模式相对 `src` 匹配，显示路径仍相对 cwd，比如 `src/minitau_agent/loop.py`。`*.py` 只匹配搜索根目录中的文件；`**/*.py` 包括根目录和子目录。`?` 和字符集合遵循 `fnmatchcase` 的单段匹配，大小写始终敏感。模式中的反斜杠统一成 `/`，绝对模式与 `..` 段被拒绝。

```json
{"pattern": "run_agent_loop", "path": "src", "include": "**/*.py", "ignore_case": false}
```

上面是 `grep`：`pattern` 是字面文本，`a.b` 只匹配 `a.b`，不会把点号理解成正则通配符；`include` 才是文件模式。每个匹配行只产生一条记录。`path` 可为文件或目录；单文件搜索的 `include` 相对该文件的父目录匹配。

文本示例：

```text
src/minitau_agent/loop.py:41:async def run_agent_loop(

Returned 1 matches.
```

行号从 1 开始，可以直接交给 `read` 的 `offset`。UTF-8 BOM 被移除，CRLF/CR 统一成换行符。这里使用 `split("\n")` 而不是 `splitlines()`：后者还会把某些 Unicode 字符拆成新行，导致 grep 和 read 的行号不同。

## 6. 为什么共享这些辅助类

`_glob_parts` 负责把模式转换为路径段，`_glob_matches` 负责实际匹配。不能简单对整条路径调用 `fnmatchcase`，因为那样的 `*` 会跨越路径分隔符。独立的 `**` 段有两个选择：匹配零段继续下一个模式，或消费一段继续当前模式。嵌套函数上的 `@cache` 缓存两个下标对应的结果，避免重复递归。

`_SearchState` 保存一次搜索的计数、跳过原因和停止原因。`field(default_factory=dict)` 为每次搜索创建独立字典，避免多次调用共享状态；`default_factory=monotonic` 在创建状态时记录开始时间。单调时钟用于算耗时，不受系统时间调整影响。

`_search_files` 是异步生成器，通过栈遍历目录。目录项先排序再逆序压栈，使后进先出的栈按稳定路径顺序产出文件。遍历时跳过发现的符号链接和 Windows junction，并检查解析后的 cwd 边界。

`_SearchOutput` 同时收集文本和结构化记录，统一数量与字节预算。发现第 N+1 个结果时才标记数量超限，恰好 N 个结果可以保持 `truncated=false`。`count` 是实际返回数量，不能解释成所有匹配的总数。

`closing_async_iterator` 保证调用方提前 `break` 也会关闭子生成器。`with os.scandir(...)` 和 `with path.open(...)` 则负责关闭目录与文件句柄，包括取消和异常路径。

## 7. 预算、忽略和取消

| 项目 | 当前规则 |
| --- | --- |
| 默认/最大结果数 | 100 / 1000 |
| 总文本预算 | 50 KiB，其中 2 KiB 预留给统计和停止原因 |
| 单个 grep 文件 | 最多 1 MiB，读取上限加一个字节判断是否超限 |
| 单条 grep 文本片段 | 最多 1000 UTF-8 字节；不完整的编码尾部丢弃，并提示用 read |
| 遍历预算 | 最多 20000 个目录项，深度最多 64 |
| 搜索时间预算 | 10 秒，在检查点判断 |
| 忽略名字 | `.git`、`.minitau`、`.venv`、`venv`、`node_modules`、`__pycache__`、三种测试/分析缓存目录 |
| 内容处理 | 跳过含 NUL 的文件、非 UTF-8、过大或不可读文件，并在结果中统计 |

这是固定忽略规则，没有实现完整 `.gitignore` 解析。显式搜索忽略目录会报参数错误。遍历中发现的链接不跟随；显式根路径仍沿用已有 `_path_arg` 的解析规则，解析后必须在 cwd 内。文件系统可在检查与打开之间变化，这不是操作系统沙箱；bash 的权限也不由这里控制。

首次检查及每 64 次检查调用 `await asyncio.sleep(0)`，让事件循环可以运行取消和 UI 任务。协作取消设置 `stop_reason="cancelled"` 并返回已有结果，已有 loop 会将本次工具调用标为错误并结束当前运行。外层 `task.cancel()` 的 `CancelledError` 则继续传播，资源由 finally/上下文管理器释放。

时间限制和取消都是协作检查，不能强行打断单次同步磁盘操作。若扫描预算在目录收集期间耗尽，该目录尚未排序的文件可能都未产出；结果会明确标记 `scan_limit`，不会假装搜索完整。

## 8. 验证与阅读顺序

```powershell
uv run pytest -q tests/test_search_tools.py tests/test_tool_registry.py
uv run pytest -q
uv run mypy src
uv run ruff check src tests
```

测试包括目录模式、Windows 模式分隔符、路径越界、非法参数、精确数量与超量、字面搜索与大小写、BOM/换行、二进制/编码/文件大小、片段和总输出、扫描/时间限制、忽略/权限/深度、中途取消及目录清理。符号链接测试会在系统没有创建权限时跳过。

本次实际结果：P8 专项 **27 passed, 1 skipped**；全项目 **374 passed, 1 skipped**；mypy 检查 46 个源文件无错误；Ruff 对 `src/tests` 检查通过；`git diff --check` 通过。跳过的是当前 Windows 环境无法创建符号链接的测试。没有调用真实模型 API。

完整会话测试驱动真实 `CodingSession` 和原有 loop，完成 `glob → grep → read → 最终回答`，检查四次 Provider 请求、六个工具定义、系统提示词和模型收到的工具结果。它使用 FakeProvider，不调用真实 API。

建议先读 `create_glob_tool`，追到 `_search_files` 和 `_SearchOutput`；再读 `create_grep_tool` 的文件解码与逐行匹配；最后读集成测试，对照每一次请求中的消息变化。

重启应用后可以对真实模型输入：“先用 glob 找到 src 下的 Python 文件，再用 grep 搜索 run_agent_loop，最后用 read 读取相关代码并解释调用流程。”真实模型是否按此选择工具，需要实际对话验证；离线测试验证的是调度和数据流。

下一阶段是 P9 Skill：参考 tau 的发现和按需加载逻辑，让模型先看到 Skill 索引，再通过 read 阅读需要的 SKILL.md。
