"""
provider 词汇表 → agent 词汇表
Agent 循环向外界广播的事件
**上层 Agent 业务粒度事件**，
在底层流之上，封装了 Agent 的会话生命周期、推理回合、消息、工具执行
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from minitau_agent.message import AgentMessage, ToolResultMessage, WireModel
from minitau_agent.provider_events import AssistantMessageEvent
from minitau_agent.tools import AgentToolResult
from minitau_agent.types import JSONValue


# 生命周期事件
class AgentStartEvent(WireModel):
    type: Literal["agent_start"] = "agent_start"


# Agent 任务会话正式启动
class AgentEndEvent(WireModel):
    type: Literal["agent_end"] = "agent_end"
    messages: list[AgentMessage] = Field(default_factory=list)


class TurnStartEvent(WireModel):
    type: Literal["turn_start"] = "turn_start"


# `turn_start` → 模型生成消息（流式）→ 调用工具 → 工具返回结果 → `turn_end`
class TurnEndEvent(WireModel):
    type: Literal["turn_end"] = "turn_end"
    message: AgentMessage
    tool_results: list[ToolResultMessage] = Field(default_factory=list)


# 消息事件
class MessageStartEvent(WireModel):
    type: Literal["message_start"] = "message_start"
    message: AgentMessage


# 一条 Agent 消息开始生成
class MessageUpdateEvent(WireModel):
    type: Literal["message_update"] = "message_update"
    message: AgentMessage
    assistant_message_event: AssistantMessageEvent


# `assistant_message_event`：
# **直接嵌入一条底层模型流式事件**（可以是 `text_delta` / `toolcall_delta` / `text_end`…
class MessageEndEvent(WireModel):
    type: Literal["message_end"] = "message_end"
    message: AgentMessage


# 工具执行阶段
# 区分两个概念：
# 1. ToolCall（模型侧）：模型输出一段 JSON，想要调用工具；
# 属于 `provider_events` 里的 `toolcall_start / delta / end`。只是 “打算调用”。
# 2. ToolExecution（执行侧）：后端收到工具调用请求，
# 真正开始运行函数、等待返回结果；就是下面这一组事件。
class ToolExecutionStartEvent(WireModel):
    type: Literal["tool_execution_start"] = "tool_execution_start"
    tool_call_id: str
    tool_name: str
    args: dict[str, JSONValue] = Field(default_factory=dict)


class ToolExecutionUpdateEvent(WireModel):
    type: Literal["tool_execution_update"] = "tool_execution_update"
    tool_call_id: str
    tool_name: str
    args: dict[str, JSONValue] = Field(default_factory=dict)
    partial_result: AgentToolResult


class ToolExecutionEndEvent(WireModel):
    type: Literal["tool_execution_end"] = "tool_execution_end"
    tool_call_id: str
    tool_name: str
    result: AgentToolResult
    is_error: bool


# 上下文压缩阶段
type CompactionReason = Literal["auto", "manual"]


class CompactionStartEvent(WireModel):
    type: Literal["compaction_start"] = "compaction_start"
    reason: CompactionReason


class CompactionEndEvent(WireModel):
    type: Literal["compaction_end"] = "compaction_end"
    reason: CompactionReason
    aborted: bool = False
    skipped: bool = False  # skipped=True 表示根本没有可压缩的历史
    error_message: str | None = None


class GuardTriggeredEvent(WireModel):
    type: Literal["guard_triggered"] = "guard_triggered"
    detector: str
    level: int
    repeat_count: int
    summary: str
    stopped: bool = False


class ExperienceRetrievedEvent(WireModel):
    type: Literal["experience_retrieved"] = "experience_retrieved"
    count: int
    experience_ids: list[str]
    source: Literal["task_start", "reflection"]


class ExperienceSavedEvent(WireModel):
    type: Literal["experience_saved"] = "experience_saved"
    saved_count: int
    updated_count: int
    skipped_reason: str | None = None


class VerificationStartedEvent(WireModel):
    type: Literal["verification_started"] = "verification_started"
    item_count: int
    source: Literal["llm", "rules"]


class VerificationResultEvent(WireModel):
    type: Literal["verification_result"] = "verification_result"
    passed: bool
    passed_count: int
    failed_count: int
    pending_count: int
    stale_count: int
    unknown_count: int
    report_text: str


class VerificationRetryEvent(WireModel):
    type: Literal["verification_retry"] = "verification_retry"
    attempt: int
    max_attempts: int
    missing_summary: str


class PolicyWarningEvent(WireModel):
    type: Literal["policy_warning"] = "policy_warning"
    module: str
    message: str


# type AgentEvent = Annotated[
#     AgentStartEvent
#     | AgentEndEvent
#     | TurnStartEvent
#     | TurnEndEvent
#     | MessageStartEvent
#     | MessageUpdateEvent
#     | MessageEndEvent
#     | ToolExecutionStartEvent
#     | ToolExecutionUpdateEvent
#     | ToolExecutionEndEvent
#     | CompactionEndEvent
#     | CompactionStartEvent
#     | GuardTriggeredEvent
#     | ExperienceRetrievedEvent
#     | ExperienceSavedEvent
#     | VerificationStartedEvent
#     | VerificationResultEvent
#     | VerificationRetryEvent
#     | PolicyWarningEvent,
#     Field(discriminator="type"),
# ]
#
# #
type AgentEvent = Annotated[
    # ===== 一、生命周期事件（run_agent_loop 发出）=====
    AgentStartEvent               # 一次 run_agent_loop 刚进入时（第 1 个事件，每次 prompt/continue 发 1 次）
    | AgentEndEvent               # 整次循环收尾退出前（正常结束 / 出错 / 取消 / max_turns / Guard L3 停止 都会发）
    | TurnStartEvent              # 每个推理回合开始时（第 1 轮在入口段发；第 2 轮起在内层循环开头发）
    | TurnEndEvent                # 每个推理回合结束时（助手消息产完 + 本轮工具执行完后；或出错/超限时）

    # ===== 二、消息流事件（run_agent_loop 发出，Harness 只在 MessageEnd 写盘）=====
    | MessageStartEvent           # 一条消息刚进入视野时：UserMessage / 助手流开始 / 错误占位消息 / ToolResultMessage
    | MessageUpdateEvent          # 助手流式生成过程中（每收到一个增量 chunk，如 text_delta / toolcall_delta，仅用于 UI 实时展示，不落盘）
    | MessageEndEvent             # 一条消息完整定稿时（此时 Harness 才追加 MessageEntry 落盘，推进链尾 _last_entry_id）

    # ===== 三、工具执行事件（run_agent_loop._execute_tool_call 发出）=====
    | ToolExecutionStartEvent     # 本地真正开始调用某个工具前（带 tool_call_id / tool_name / args）
    | ToolExecutionUpdateEvent    # 【协议预留】工具执行中的增量进度；当前 src/ 中尚未实际发出
    | ToolExecutionEndEvent       # 本地工具执行完毕/报错/取消后（带完整 AgentToolResult 和 details；ExecutionTrace 只在此处记一步）

    # ===== 四、上下文压缩事件（AgentHarness 发出）=====
    | CompactionStartEvent        # 手动 /compact 或自动压缩真正开始请求摘要模型前
    | CompactionEndEvent          # 压缩结束时（成功 / aborted=True 失败 / 手动无历史可压时 skipped=True；后两者可能不配对 Start）

    # ===== 五、自我纠错闭环事件（CompositeExecutionPolicy / Verifier 发出）=====
    | GuardTriggeredEvent         # 工具批执行后，LoopDetector 命中 LG-01..LG-04（L1 警告 / L2 反思 / L3 stopped=True 停止）
    | ExperienceRetrievedEvent    # 检索项目经验完成时：source="task_start"（任务开场）或 "reflection"（Guard L2 触发反思检索）
    | ExperienceSavedEvent        # finish_task 收尾，更新经验成败计数或提取新经验并成功写入 experiences.jsonl 后
    | VerificationStartedEvent    # 开启 --verify 且规则命中需要验收时，在 start_task 建好验收清单后（source="rules" 或 "llm"）
    | VerificationResultEvent     # 无 follow-up 收口时（或 retry_boundary 耗尽时），Verifier 跑完本地五态证据检查后
    | VerificationRetryEvent      # Verification 发现 failed/pending/stale 且重试预算未耗尽，准备打回再修一轮时
    | PolicyWarningEvent,         # 策略层软降级提示（如记忆文件不可用、跳过经验提取、辅助 LLM 失败改用本地规则等，不打断主流程）
    Field(discriminator="type"),  # 按 JSON 里的 "type" 字段自动反序列化成上面 19 个具体类之一
]