"""Coding tools: read/write/edit/bash/glob/grep for a local project."""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import math
import os
import signal  # 杀进程用（注意：与本文件内 None 参数无冲突）
import subprocess
import tempfile
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path, PureWindowsPath
from time import monotonic

from minitau_agent.async_iterators import closing_async_iterator
from minitau_agent.provider import CancellationToken
from minitau_agent.tool_registry import ToolRegistry
from minitau_agent.tools import AgentTool, AgentToolResult
from minitau_agent.types import JSONValue
from minitau_coding.ast_read import extract_python_symbol, format_python_outline
from minitau_coding.bash_distill import distill_bash_output


class ToolInputError(ValueError):
    """Raised when a tool receives invalid structured arguments."""

DEFAULT_MAX_OUTPUT_LINES = 2000
DEFAULT_MAX_OUTPUT_BYTES = 50 * 1024  # 50KB

# ─── 参数提取辅助函数 ────

def _str_arg(arguments: Mapping[str, JSONValue], name: str) -> str:
    """Extract a required string argument"""
    value = arguments.get(name)
    if not isinstance(value, str):
        raise ToolInputError(f"{name} must be a string, got {type(value).__name__}")
    return value

def _optional_int_arg(arguments: Mapping[str, JSONValue], name: str) -> int | None:
    """Extract an optional integer argument."""
    value = arguments.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolInputError(f"{name} must be a integer, got {type(value).__name__}")
    return value


def _optional_float_arg(arguments: Mapping[str, JSONValue], name: str) -> float | None:
    """Extract an optional float argument (e.g. bash timeout in seconds)."""
    value = arguments.get(name)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ToolInputError(f"{name} must be a number")
    if isinstance(value, int):
        return float(value)
    if not isinstance(value, float):
        raise ToolInputError(f"{name} must be a number, got {type(value).__name__}")
    if not math.isfinite(value):
        raise ToolInputError(f"{name} must be finite")
    return value

def _optional_bool_arg(arguments: Mapping[str, JSONValue], name: str) -> bool:
    """Extract an optional boolean argument (defaults to False)."""
    value = arguments.get(name)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ToolInputError(f"{name} must be a boolean, got {type(value).__name__}")
    return value


def _optional_str_arg(arguments: Mapping[str, JSONValue], name: str) -> str | None:
    """Extract an optional string argument."""
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolInputError(f"{name} must be a string, got {type(value).__name__}")
    return value


def _path_arg(arguments: Mapping[str, JSONValue], name: str, *, cwd: Path) -> Path:
    """Resolve a path argument relative to cwd, with boundary check."""
    raw = _str_arg(arguments, name)
    path = Path(raw)
    if not path.is_absolute():
        path = cwd / path
    resolved = path.resolve()
    if not resolved.is_relative_to(cwd.resolve()):
        raise ToolInputError(f"Path {raw!r} is outside the working directory {cwd}")
    return resolved


# ─── 截断函数 ─────
@dataclass(frozen=True, slots=True)
class TruncationResult:
    """截断结果：内容 + 元数据。continuation hint 全靠这些字段拼出来。"""

    content: str
    truncated: bool
    truncated_by: str | None      # "lines" / "bytes" / None（没截断）
    total_lines: int
    output_lines: int
    first_line_exceeds_limit: bool


def truncate_head(text: str, *, max_lines: int, max_bytes: int) -> TruncationResult:
    """从头部截断，保留前 N 行 / N 字节，带完整元数据。"""
    lines = text.split("\n")
    total_lines = len(lines)
    total_bytes = len(text.encode("utf-8"))

    # 没超任何限制：原样返回
    if total_lines <= max_lines and total_bytes <= max_bytes:
        return TruncationResult(text, False, None, total_lines, total_lines, False)

    # 首行自己就超字节上限（如 minified JS）：一行都放不下，显式标记
    # 而不是默默返回空串让模型不知所措
    if lines and len(lines[0].encode("utf-8")) > max_bytes:
        return TruncationResult("", True, "bytes", total_lines, 0, True)

    # 逐行装入，行数和字节双闸门
    result_lines: list[str] = []
    used_bytes = 0
    truncated_by = "lines"

    for index, line in enumerate(lines[:max_lines]):
        # 换行符只在非首行计数（首行前面没有换行）
        line_bytes = len(line.encode("utf-8")) + (1 if index > 0 else 0)
        if used_bytes + line_bytes > max_bytes:
            truncated_by = "bytes"
            break
        result_lines.append(line)
        used_bytes += line_bytes

    output = "\n".join(result_lines)
    return TruncationResult(output, True, truncated_by, total_lines, len(result_lines), False)

def _truncate_string_to_bytes_from_end(text: str, max_bytes: int) -> str:
    """单行超过字节预算时，从末尾裁出最后 max_bytes 个字节。
    可能切进多字节字符，用 errors='ignore' 丢残缺头。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[-max_bytes:].decode("utf-8", errors="ignore")

def truncate_tail(text: str, *, max_lines: int, max_bytes: int) -> TruncationResult:
    """从尾部截断，保留最后 N 行/字节——报错和结果通常在输出末尾。"""
    lines = text.split("\n")
    total_lines = len(lines)
    total_bytes = len(text.encode("utf-8"))

    if total_lines <= max_lines and total_bytes <= max_bytes:
        return TruncationResult(text, False, None, total_lines, total_lines, False)

    result_lines: list[str] = []
    used_bytes = 0
    truncated_by = "lines"
    for line in reversed(lines):
        if len(result_lines) >= max_lines:
            truncated_by = "lines"
            break
        line_bytes = len(line.encode("utf-8")) + (1 if result_lines else 0)
        #  为什么要 encode("utf-8") 再 len
        # len(line) 数的是字符数，len(line.encode("utf-8")) 数的是字节数
        # 循环里 result_lines 非空，说明"更靠后的行已经放进去了"，
        # 那么当前行和它们之间存在一个换行符；result_lines 为空说明这是第一条（最靠后那条），
        # 它后面没有任何东西，自然没有换行符
        if used_bytes + line_bytes > max_bytes:
            truncated_by = "bytes"
            if not result_lines:
                # 第一条（从尾数）就超预算：不是丢弃，从尾裁一段，标记不完整
                clipped = _truncate_string_to_bytes_from_end(line, max_bytes)
                result_lines.insert(0, clipped)
            break
        result_lines.insert(0, line)
        used_bytes += line_bytes

    output = "\n".join(result_lines)
    return TruncationResult(
        output, True, truncated_by, total_lines, len(result_lines), False
    )

# ─── read 工具 ───────
def create_read_tool(*, cwd: Path) -> AgentTool:
    """Create the read tool for reading files."""
    MAX_LINES = 2000
    MAX_BYTES = 50 * 1024  # 50KB

    async def execute(arguments: Mapping[str, JSONValue]) -> AgentToolResult:
        path = _path_arg(arguments, "path", cwd=cwd)
        offset = _optional_int_arg(arguments, "offset")
        limit = _optional_int_arg(arguments, "limit")
        outline = _optional_bool_arg(arguments, "outline")
        symbol = _optional_str_arg(arguments, "symbol")

        if offset is not None and offset < 0:
            raise ToolInputError("offset must be at least 0")
        if limit is not None and limit < 1:
            raise ToolInputError("limit must be at least 1")
        if outline and symbol is not None:
            raise ToolInputError("Cannot use outline=True and symbol together")
        if symbol is not None and not symbol.strip():
            raise ToolInputError("symbol must be a non-empty string")

        if not path.exists():
            raise ToolInputError(f"File not found: {path}")
        if path.is_dir():
            raise ToolInputError(f"Path is a directory: {path}")

        # CRLF/CR 统一归一化为 LF：
        # 不做这步，Windows 文件每行尾挂 \r，edit 的 oldText 匹配会悄悄失败
        text = path.read_text(encoding="utf-8")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        all_lines = text.split("\n")
        total_lines = len(all_lines)

        outline_note: str | None = None
        if outline:
            if path.suffix.lower() != ".py":
                outline_note = (
                    f"[outline is only supported for Python (.py) files, got {path.name}; "
                    "falling back to normal read.]"
                )
            else:
                try:
                    outline_text = format_python_outline(text, path=str(path))
                except ValueError as exc:
                    outline_note = f"[outline skipped: {exc}; falling back to normal read.]"
                else:
                    truncation = truncate_head(
                        outline_text, max_lines=MAX_LINES, max_bytes=MAX_BYTES
                    )
                    return AgentToolResult(
                        content=truncation.content,
                        details={
                            "path": str(path),
                            "total_lines": total_lines,
                            "output_lines": truncation.output_lines,
                            "truncated": truncation.truncated,
                            "truncated_by": truncation.truncated_by,
                            "outline": True,
                        },
                    )
        elif symbol is not None:
            if path.suffix.lower() != ".py":
                raise ToolInputError(
                    f"symbol extraction is only supported for Python (.py) files, got {path.name}"
                )
            try:
                sym_start, sym_end, sym_text = extract_python_symbol(text, symbol)
            except ValueError as exc:
                raise ToolInputError(str(exc)) from exc
            truncation = truncate_head(sym_text, max_lines=MAX_LINES, max_bytes=MAX_BYTES)
            return AgentToolResult(
                content=truncation.content,
                details={
                    "path": str(path),
                    "total_lines": total_lines,
                    "output_lines": truncation.output_lines,
                    "truncated": truncation.truncated,
                    "truncated_by": truncation.truncated_by,
                    "symbol": symbol.strip(),
                    "start_line": sym_start,
                    "end_line": sym_end,
                },
            )

        # 1-indexed 行号语义转内部 0-indexed
        start_line = 0 if offset is None or offset == 0 else offset - 1
        if start_line >= total_lines:
            # 越尾必须显式报错：空结果对模型没有信息量，会引发盲目重试
            raise ToolInputError(
                f"Offset {offset} is beyond end of file ({total_lines} lines total)"
            )

            # 按用户 limit 切片
        user_limited_lines: int | None = None
        if limit is not None:
            end_line = min(start_line + limit, total_lines)
            selected = "\n".join(all_lines[start_line:end_line])
            user_limited_lines = end_line - start_line
        else:
            selected = "\n".join(all_lines[start_line:])

        # 截断（行数/字节双闸门）
        truncation = truncate_head(selected, max_lines=MAX_LINES, max_bytes=MAX_BYTES)
        start_display = start_line + 1  # 给模型看的行号是 1-indexed

        # 拼 continuation hint：截断不是问题，模型不知道"怎么继续"才是问题
        if truncation.first_line_exceeds_limit:
            first_line_size = len(all_lines[start_line].encode("utf-8"))
            output = (
                f"[Line {start_display} is {first_line_size} bytes, exceeds "
                f"{MAX_BYTES} bytes limit. Use bash to read a slice of this line.]"
            )
        elif truncation.truncated:
            end_display = start_display + truncation.output_lines - 1
            next_offset = end_display + 1
            output = truncation.content
            if truncation.truncated_by == "lines":
                output += (
                    f"\n\n[Showing lines {start_display}-{end_display} of {total_lines}. "
                    f"Use offset={next_offset} to continue.]"
                )
            else:
                output += (
                    f"\n\n[Showing lines {start_display}-{end_display} of {total_lines} "
                    f"({MAX_BYTES} bytes limit). Use offset={next_offset} to continue.]"
                )
        elif user_limited_lines is not None and start_line + user_limited_lines < total_lines:
            # 用户给了 limit、没触发截断、但文件没读完：也要给导航
            remaining = total_lines - (start_line + user_limited_lines)
            next_offset = start_line + user_limited_lines + 1
            output = (
                f"{truncation.content}\n\n[{remaining} more lines in file. "
                f"Use offset={next_offset} to continue.]"
            )
        else:
            output = truncation.content

        if outline_note is not None:
            output = f"{outline_note}\n\n{output}"

        return AgentToolResult(
            content=output,
            details={
                "path": str(path),
                "total_lines": total_lines,
                "output_lines": truncation.output_lines,
                "truncated": truncation.truncated,
                "truncated_by": truncation.truncated_by,
            }
        )

    return AgentTool(
        name="read",
        description=(
            "Read the contents of a file. Output is truncated to "
            f"{MAX_LINES} lines or {MAX_BYTES // 1024}KB (whichever is hit first). "
            "Use offset/limit for large files; when you need the full file, "
            "continue with offset until complete."
        ),
        prompt_snippet="Read file contents",
        prompt_guidelines=("Use read to examine files instead of cat or sed.",),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the file (relative or absolute)",
                },
                "offset": {
                    "type": "integer",
                    "description": "Line number to start reading from (0 or 1 = start of file)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of lines to read",
                },
                "outline": {
                    "type": "boolean",
                    "description": (
                        "For Python files, return a compact AST skeleton of classes, methods, "
                        "and functions with line ranges instead of the full file."
                    ),
                },
                "symbol": {
                    "type": "string",
                    "description": (
                        "For Python files, extract a single top-level class/function or "
                        "dotted ClassName.method_name (cannot be combined with outline=true)."
                    ),
                },
            },
            "required": ["path"],
        },
        execute_fn=execute,
    )


# ─── 文件锁 ─────
class _FileLock:
    """Per-path coroutine-level write lock.

    设计意图：防止同一进程内多个协程并发写同一个文件。
    - 实现：全局 dict[Path, asyncio.Lock]，按路径取锁
    - 与 tau-main 的 _file_lock 一致：只做协程级互斥，不做进程级锁
    - 局限：两个独立进程同时写同一文件时此锁无效（单进程 agent 场景下够用）

    注：tau 原版同名实现也只做协程锁；此处如实说明，不虚标 msvcrt/fcntl 进程锁。
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> None:
        await self._lock.acquire()

    async def __aexit__(self, *arg: object) -> None:
        # 进程级锁在 release 前释放
        self._lock.release()


# 全局锁表：每个路径一个锁
_file_locks: dict[Path, _FileLock] = {}

def _get_file_lock(path: Path) -> _FileLock:
    resolved = path.resolve()
    lock = _file_locks.get(resolved)
    if lock is None:
        lock = _FileLock(resolved)
        _file_locks.setdefault(resolved, lock)
    return lock

# ─── 行尾检测 ─────

def detect_line_ending(text: str) -> str:
    """Detect the line ending style of the text.

    设计意图：保留原文件的行尾风格。
    - 如果文件用 CRLF（Windows），写入时也用 CRLF
    - 如果文件用 LF（Unix），写入时也用 LF
    - 新文件默认 LF

    实现细节：
    - 统计 \r\n 和 \n 的数量
    - 哪种多就用哪种
    - 都没有就用 \n
    """
    crlf_count = text.count("\r\n")
    lf_count = text.count("\n") - crlf_count
    if crlf_count > lf_count:
        return "\r\n"
    return "\n"


def normalize_to_lf(text: str) -> str:
    """CRLF/CR 全部归一为 LF——模型世界只有 LF。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def restore_line_endings(text: str, ending: str) -> str:
    """写盘前把 LF 还原成文件原风格。与 detect_line_ending 配对成闭环。"""
    return text.replace("\n", "\r\n") if ending == "\r\n" else text



# ─── write 工具 ─────

def create_write_tool(*, cwd: Path) -> AgentTool:
    """Create the write tool for writing files."""
    MAX_BYTES = 10 * 1024 * 1024  # 10MB

    async def execute(arguments: Mapping[str, JSONValue]) -> AgentToolResult:
        path = _path_arg(arguments, "path", cwd=cwd)
        content = _str_arg(arguments, "content")

        # 1.校验大小
        content_bytes = len(content.encode("utf-8"))
        if content_bytes > MAX_BYTES:
            raise ToolInputError(
                f"Content too large: {content_bytes} bytes (max {MAX_BYTES})"
            )

        # 2. 检测行尾 + 建目录 + 写入，全部放进同一临界区
        #    （原先行尾检测在锁外：写入前另一协程若先改了文件，检测结果就过期了）
        lock = _get_file_lock(path)
        async with lock:
            line_ending = "\n"
            if path.exists():
                try:
                    # 用 read_bytes + decode：Windows 文本模式的 read_text 会把
                    # \r\n 翻成 \n，导致检测不出原有 CRLF 风格。二进制读保留原貌。
                    existing_text = path.read_bytes().decode("utf-8")
                    line_ending = detect_line_ending(existing_text)
                except (OSError, UnicodeDecodeError):
                    pass  # 读不了（二进制/无权限）就用默认 LF

            #  标准化行尾（统一转成目标风格）
            normalized_content = content.replace("\r\n", "\n").replace("\r", "\n")
            if line_ending == "\r\n":
                normalized_content = normalized_content.replace("\n", "\r\n")

            # 建目录挪进锁内，与 tau 对齐：目录和文件是同一个临界区
            # 用 write_bytes 精确落盘：文本模式的 write_text 在 Windows 会把 \n
            # 翻成 \r\n，导致计算出的 line_ending 被 OS 翻译二次改写（"默认 LF"
            # 反而落盘成 CRLF）。二进制写入让 restore 算出的行尾 100% 落盘。
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(normalized_content.encode("utf-8"))

        # 3. 返回：字段名与值必须说同一种话
        lines = normalized_content.split(line_ending)
        return AgentToolResult(
            content=f"Successfully wrote {len(normalized_content)} characters to {path}",
            details={
                "path": str(path),
                "characters": len(normalized_content),
                "lines": len(lines),
                "line_ending": line_ending,
            },
        )

    return AgentTool(
        name="write",
        prompt_snippet="Create or overwrite files",
        prompt_guidelines=("Use write only for new files or complete rewrites.",),
        description="Write content to a file. Creates parent directories if needed.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the file (relative or absolute)",
                },
                "content": {
                    "type": "string",
                    "description": "Content to write to the file",
                },
            },
            "required": ["path", "content"],
        },
        execute_fn=execute,
    )


# ─── edit 工具 ─────

UTF8_BOM = "\ufeff"  # Windows 记事本遗产：剥掉匹配、写回复原
# 读进来的文本开头有可能有 1 个不可见字符 U+FEFF
# 如果有，先切下来存着，在干净文本上做匹配和替换，写文件时再原样拼回开头

def _count_occurrences(content: str, text: str) -> int:
    """
    数 text 在 content 里出现了几次，非重叠计数，返回次数
    等价于 content.count(text)，tau 手写循环语义相同。
    """
    if not text:
        # 空串在 find 里"处处命中"且 start 永不前进——必死循环。
        # 空旧文本在 apply_edits 的第一道闸门已被拒，这里是纵深防御：
        # 合约违例属于程序错误，抛 ValueError 而不是返回误导性的 0。
        raise ValueError("text must not be empty")
    count = 0
    start = 0
    while True:
        index = content.find(text, start)
        if index == -1:
            return count
        count += 1
        start = index + len(text)


def _validate_non_overlapping(spans: list[tuple[int, int, str]]) -> None:
    """
    span 按起点排序后，相邻两个只要有交叠就报错。
    校验多个编辑区间互不重叠。有重叠就抛 ToolInputError，不重叠则静默返回 None
    """
    previous_end = -1
    for start, end, _new_text in sorted(spans):
        if start < previous_end:
            raise ToolInputError("Edits must not overlap")
        previous_end = end


def _strip_bom(content: str) -> tuple[str, str]:
    """返回 (bom, 去掉 BOM 后的内容)。BOM 必须剥掉否则文件头的 oldText 匹配不上。"""
    return (UTF8_BOM, content[1:]) if content.startswith(UTF8_BOM) else ("", content)


def _prepare_edit_arguments(arguments: Mapping[str, JSONValue]) -> dict[str, JSONValue]:
    """容错层：把模型的两种'方言'归一成规范的 edits 列表。

    ① edits 传成 JSON 字符串 → 解开
    ② 顶层 oldText/newText（单编辑便捷写法）→ 收编进列表
    """
    prepared = dict(arguments)
    # 复制成可变 dict
    edits_value = prepared.get("edits")
    # 取出来，可能是 list / str / None / 不存在
    if isinstance(edits_value, str):
        try:
            parsed = json.loads(edits_value) # 文本 → Python 对象
        except json.JSONDecodeError:
            parsed = None # 解析失败，不抛错，标记成 None
        if isinstance(parsed, list):
            prepared["edits"] = parsed

    old_text = prepared.get("oldText")
    new_text = prepared.get("newText")
    if isinstance(old_text, str) and isinstance(new_text, str):
        # 一次编辑要同时知道"改什么"和"改成什么"
        edits = prepared.get("edits")
        edit_list = edits if isinstance(edits, list) else []
        prepared["edits"] = [*edit_list, {"oldText": old_text, "newText": new_text}]
        prepared.pop("oldText", None)
        prepared.pop("newText", None)
        # 游（apply_edits_to_normalized_content）只认 edits 列表。
        # 留着顶层 oldText/newText 会造成两处表达同一件事，语义重复且容易被重复处理。
    return prepared


def _edits_arg(arguments: Mapping[str, JSONValue]) -> list[dict[str, str]]:
    """严格层：归一之后只认一种形状，不合格直接拒。"""
    value = arguments.get("edits")
    if not isinstance(value, list) or not value:
        raise ToolInputError("edits must contain at least one replacement.")
    edits: list[dict[str, str]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ToolInputError(f"edits[{index}] must be an object")
        old_text = item.get("oldText")
        new_text = item.get("newText")
        if not isinstance(old_text, str) or not isinstance(new_text, str):
            raise ToolInputError(f"edits[{index}].oldText and .newText must be strings")
        edits.append({"oldText": old_text, "newText": new_text})
    return edits


def _not_found_error(path: str, edit_index: int, total_edits: int) -> str:
    """
    错误信息必须'可执行'：提示最常见的失败原因。
    你给的 oldText 在文件里找不到
    """
    if total_edits == 1:
        return (
            f"Could not find the exact text in {path}. The old text must match exactly "
            "including all whitespace and newlines."
        )
    return (
        f"Could not find edits[{edit_index}] in {path}. The oldText must match exactly "
        "including all whitespace and newlines."
    )


def _duplicate_error(path: str, edit_index: int, total_edits: int, occurrences: int) -> str:
    """找到了 N 处，无法确定改哪一处"""
    if total_edits == 1:
        return (
            f"Found {occurrences} occurrences of the text in {path}. The text must be unique. "
            "Please provide more context to make it unique."
        )
    return (
        f"Found {occurrences} occurrences of edits[{edit_index}] in {path}. "
        "Each oldText must be unique. Please provide more context to make it unique."
    )


def _empty_old_text_error(path: str, edit_index: int, total_edits: int) -> str:
    # 空 oldText 必须拒收
    if total_edits == 1:
        return f"oldText must not be empty in {path}."
    return f"edits[{edit_index}].oldText must not be empty in {path}."


def _no_change_error(path: str, total_edits: int) -> str:
    # 替换全部做完后，比较结果和原文。一样就报错
    if total_edits == 1:
        return (
            f"No changes made to {path}. The replacement produced identical content. "
            "This might indicate an issue with special characters or the text not existing "
            "as expected."
        )
    return f"No changes made to {path}. The replacements produced identical content."


def apply_edits_to_normalized_content(
    normalized_content: str,
    edits: list[dict[str, str]],
    path: str,
) -> tuple[str, str]:
    """核心算法（纯函数）：全验 → 倒序换 → no-change 报错。

    原子性的来源：校验阶段零写入，任何失败在写入前就抛出；
    替换阶段只是字符串拼接，不可能失败。
    """
    # edits 也归一化：模型给的 oldText 混了 CRLF 也能匹配
    normalized_edits = [
        {"oldText": normalize_to_lf(edit["oldText"]), "newText": normalize_to_lf(edit["newText"])}
        for edit in edits
    ]

    # 第一道：空 oldText 拒收
    for index, edit in enumerate(normalized_edits):
        if not edit["oldText"]:
            raise ToolInputError(_empty_old_text_error(path, index, len(normalized_edits)))

    # 第二道：每个 oldText 恰好命中一次（唯一性是防模型手滑，不是限制）
    matches: list[tuple[int, int, str]] = []
    for index, edit in enumerate(normalized_edits):
        occurrences = _count_occurrences(normalized_content, edit["oldText"])
        if occurrences == 0:
            raise ToolInputError(_not_found_error(path, index, len(normalized_edits)))
        if occurrences > 1:
            raise ToolInputError(
                _duplicate_error(path, index, len(normalized_edits), occurrences)
            )
        start = normalized_content.index(edit["oldText"])
        matches.append((start, start + len(edit["oldText"]), edit["newText"]))

    # 第三道：span 交叠拒收（两个 edit 都声称拥有同一片原文，意图不可判定）
    _validate_non_overlapping(matches)

    # 倒序替换：所有 span 坐标基于原文，从后往前换不影响未处理的坐标
    new_content = normalized_content
    for start, end, new_text in sorted(matches, reverse=True):
        new_content = f"{new_content[:start]}{new_text}{new_content[end:]}"

    # 第四道：no-change 也是错——假成功比失败更糟
    if new_content == normalized_content:
        raise ToolInputError(_no_change_error(path, len(normalized_edits)))
    return normalized_content, new_content


def generate_diff_string(old: str, new: str) -> tuple[str, int | None]:
    """ndiff 风格 diff + 首个变更行号（给 UI 跳转用）。"""
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    # splitlines() 按行边界切且不保留换行符
    diff = "\n".join(difflib.ndiff(old_lines, new_lines))
    first_changed_line: int | None = None
    new_line_number = 0
    for line in difflib.ndiff(old_lines, new_lines):
        if line.startswith("  "):
            new_line_number += 1
        elif line.startswith("+"):
            new_line_number += 1
            if first_changed_line is None:
                first_changed_line = new_line_number
        elif line.startswith("-") and first_changed_line is None:
            first_changed_line = max(new_line_number + 1, 1)
    return diff, first_changed_line


def generate_unified_patch(path: str, old: str, new: str) -> str:
    """标准 unified diff，可直接喂给 git apply。"""
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=path,
            tofile=path,
        )
    )

def _apply_line_anchor_edit(
    normalized_content: str,
    arguments: Mapping[str, JSONValue],
    path: str,
) -> tuple[str, str] | None:
    """Optional zero-echo edit mode: replace 1-based inclusive [startLine, endLine].

    Validates `anchor` (if provided) against `startLine` to prevent stale line drift
    without forcing the model to echo the entire replaced `oldText` (which is billed
    at high output-token rates).
    Returns `None` when line-anchor arguments are not supplied.
    """
    start_raw = arguments.get("startLine")
    end_raw = arguments.get("endLine")
    if start_raw is None and end_raw is None:
        return None
    if (
        isinstance(start_raw, bool)
        or not isinstance(start_raw, int)
        or isinstance(end_raw, bool)
        or not isinstance(end_raw, int)
    ):
        raise ToolInputError("startLine and endLine must both be integers.")
    new_text = arguments.get("newText")
    if not isinstance(new_text, str):
        raise ToolInputError("newText must be a string when using startLine/endLine.")
    anchor = arguments.get("anchor")
    if anchor is not None and not isinstance(anchor, str):
        raise ToolInputError("anchor must be a string when provided.")

    lines = normalized_content.splitlines(keepends=True)
    if start_raw < 1 or end_raw < start_raw or end_raw > len(lines):
        raise ToolInputError(
            f"Invalid line range {start_raw}-{end_raw} for {path} ({len(lines)} lines)."
        )
    if anchor and anchor not in lines[start_raw - 1]:
        raise ToolInputError(
            f"Anchor mismatch at line {start_raw} in {path}: "
            f"expected substring {anchor!r}, got {lines[start_raw - 1].rstrip()!r}."
        )
    replacement = normalize_to_lf(new_text)
    if replacement and not replacement.endswith("\n") and lines[end_raw - 1].endswith("\n"):
        replacement += "\n"
    updated = "".join(lines[: start_raw - 1]) + replacement + "".join(lines[end_raw:])
    if updated == normalized_content:
        raise ToolInputError(_no_change_error(path, 1))
    return normalized_content, updated


def create_edit_tool(*, cwd: Path) -> AgentTool:
    """Create the edit tool for exact, validated text replacement in one file."""
    async def execute(arguments: Mapping[str, JSONValue]) -> AgentToolResult:
        prepared = _prepare_edit_arguments(arguments)
        path = _path_arg(prepared, "path", cwd=cwd)
        has_line_anchor = (
            prepared.get("startLine") is not None or prepared.get("endLine") is not None
        )
        edits: list[dict[str, str]] = [] if has_line_anchor else _edits_arg(prepared)

        # ④ 存在性检查放在加锁前：能早失败就别占着锁
        if not path.exists():
            raise ToolInputError(f"Could not edit file: {path}. File not found.")
        if path.is_dir():
            raise ToolInputError(f"Could not edit file: {path}. Path is a directory.")

        lock = _get_file_lock(path)
        # 异步上下文管理器：进入时 __aenter__ 取锁，退出时 __aexit__ 释放（异常也会释放）
        async with lock:
            # 读 → 剥 BOM → 记行尾风格 → 统一成 LF
            # 顺序不能变：所有匹配都在 LF 归一化后的文本上做。
            # 不归一化，Windows 文件每行尾挂 \r，oldText 会静默匹配失败
            raw_content = path.read_bytes().decode("utf-8")
            bom, content = _strip_bom(raw_content)
            original_ending = detect_line_ending(content)
            normalized = normalize_to_lf(content)

            if has_line_anchor:
                anchor_result = _apply_line_anchor_edit(normalized, prepared, str(path))
                assert anchor_result is not None
                base_content, new_content = anchor_result
                edit_count = 1
            else:
                base_content, new_content = apply_edits_to_normalized_content(
                    normalized, edits, str(path)
                )
                edit_count = len(edits)
            final_content = bom + restore_line_endings(new_content, original_ending)
            path.write_bytes(final_content.encode("utf-8"))

        diff_text, first_changed_line = generate_diff_string(base_content, new_content)
        patch = generate_unified_patch(str(path), base_content, new_content)
        return AgentToolResult(
            content=f"Successfully replaced {edit_count} block(s) in {path}.",
            details={
                "path": str(path),
                "edits": edit_count,
                "diff": diff_text,                            # ndiff 风格，给人看
                "patch": patch,                               # unified diff，可直接 git apply
                "first_changed_line": first_changed_line,     # UI 跳转到首个变更行
            },
        )

    # 下面是"工具说明书"，由 provider 转成厂商格式交给模型；不是给人看的注释
    return AgentTool(
        name="edit",
        prompt_snippet=(
            "Make precise file edits with exact text replacement, including multiple "
            "disjoint edits in one call"
        ),
        prompt_guidelines=(
            "Use edit for precise changes (edits[].oldText must match exactly)",
            "When changing multiple separate locations in one file, use one edit call "
            "with multiple entries in edits[] instead of multiple edit calls",
            "Each edits[].oldText is matched against the original file, not after "
            "earlier edits are applied. Do not emit overlapping or nested edits. "
            "Merge nearby changes into one edit.",
            "Keep edits[].oldText as small as possible while still being unique in "
            "the file. Do not include large unchanged regions just to connect "
            "distant changes.",
        ),
        # description 是写给模型的行为规范
        description=(
            "Edit a single file using exact text replacement. Every edits[].oldText must match "
            "a unique, non-overlapping region of the original file. If two changes affect "
            "nearby lines, merge them into one edit. Each oldText is matched against the "
            "original file, not after earlier edits are applied."
        ),
        # parameters 是 JSON Schema：声明参数形状，模型照着填
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to edit"},
                "edits": {
                    "type": "array",
                    "description": "One or more targeted replacements.",
                    "items": {                                # 数组每个元素的 schema
                        "type": "object",
                        "properties": {
                            "oldText": {"type": "string"},
                            "newText": {"type": "string"},
                        },
                        "required": ["oldText", "newText"],
                    },
                },
                "startLine": {
                    "type": "integer",
                    "description": "1-based start line for zero-echo range replacement.",
                },
                "endLine": {
                    "type": "integer",
                    "description": "1-based inclusive end line for zero-echo range replacement.",
                },
                "anchor": {
                    "type": "string",
                    "description": "Expected substring on startLine to guard against drift.",
                },
                "newText": {
                    "type": "string",
                    "description": "Replacement text for startLine..endLine mode.",
                },
            },
            "required": ["path"],
        },
        execute_fn=execute,    # 真正的执行体，签名必须匹配 ToolExecutor
    )

# ─── bash 工具 ─────

def format_size(bytes_count: int) -> str:
    if bytes_count < 1024:
        return f"{bytes_count}B"
    if bytes_count < 1024 ** 2:
        return f"{bytes_count / 1024:.1f} KB"
    return f"{bytes_count / 1024 ** 2:.1f} MB"

def append_status_block(text: str, status: str) -> str:
    """状态块跟在输出后，空输出时独占。"""
    return f"{text}\n\n{status}" if text else status

async def _wait_for_cancel(token: CancellationToken) -> None:
    """50ms 轮询取消令牌。轮询够用，且不依赖 token 的具体实现类。"""
    while not token.is_cancelled():
        await asyncio.sleep(0.05)


def _kill_process_tree(process: asyncio.subprocess.Process) -> None:
    """
    终止一个子进程及其衍生的后代进程
    POSIX：杀整个进程组（需要 start_new_session=True 配合）。
    Windows：通过 taskkill /T /F 清理 cmd 及其子进程。"""
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)  # type: ignore[attr-defined]  # POSIX-only 常量，运行时由 os.name 分支保护
        except ProcessLookupError:
            return
    else:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, check=False,
            )
        try:
            if process.returncode is None:
                process.kill()
        except ProcessLookupError:
            return

def _write_temp_output(output: str) -> str:
    """
    把一段文本写进系统临时目录的新文件，返回该文件的完整路径
    截断掉的全文落临时文件——截断是降级不是销毁。
    """
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix="minitau-bash-", suffix=".log", delete=False,
    ) as handle:
        handle.write(output)
        return handle.name
    # with ... as handle 保证文件一定被关闭
    # NamedTemporaryFile 默认 delete=True——close() 时文件立刻被删。那样 with 一退出文件就没了
    # 这里要让调用方之后还能读到完整输出，所以必须 delete=False
    # handle.name 是系统在临时目录下生成的完整路径

async def _communicate_with_cancellation(
    process: asyncio.subprocess.Process,
    *,
    timeout: float | None,
    token: CancellationToken | None,
) -> tuple[bytes, bool, bool]:
    """一个 asyncio.wait 统一三种结局：完成 / 超时 / 取消。

        返回 (输出字节, 是否超时, 是否取消)。
        """
    communicate = asyncio.create_task(process.communicate())
    cancel_watch: asyncio.Task[None] | None = None
    try:
        wait_for: set[asyncio.Task[object]] = {communicate}
        if token is not None:
            watch = asyncio.create_task(_wait_for_cancel(token))  # 局部：类型是干净的 Task[None]
            cancel_watch = watch  # 给 finally 用（保持 Optional）
            wait_for.add(watch)  # 给 wait 用（非 Optional）

        done, _pending = await asyncio.wait(
            wait_for,
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if communicate in done:
            output_bytes, _stderr = communicate.result()
            return output_bytes, False, False

        cancelled = cancel_watch is not None and cancel_watch in done
        _kill_process_tree(process)          # 先杀
        try:
            output_bytes, _stderr = await asyncio.wait_for(communicate, timeout=5)
        except TimeoutError as exc:
            communicate.cancel()
            raise RuntimeError("Command process tree did not stop after termination") from exc
        except asyncio.CancelledError:
            output_bytes = b""
        return output_bytes, not cancelled, cancelled
    except asyncio.CancelledError:
        # 工具自身被外层取消：杀进程后继续向上传播，不吞
        _kill_process_tree(process)
        if not communicate.done():
            communicate.cancel()
        await asyncio.gather(communicate, return_exceptions=True)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), timeout=5)
        raise
    finally:
        if cancel_watch is not None:
            cancel_watch.cancel()
            await asyncio.gather(cancel_watch, return_exceptions=True)


def create_bash_tool(*, cwd: Path) -> AgentTool:
    """Create the bash tool for executing shell commands with captured output."""
    async def execute(
        arguments: Mapping[str, JSONValue], token: CancellationToken | None = None
    ) -> AgentToolResult:
        command = _str_arg(arguments, "command")
        timeout = _optional_float_arg(arguments, "timeout")
        if timeout is None:
            timeout = 120.0
        if timeout is not None and timeout <= 0:
            raise ToolInputError("timeout must be greater than 0")

        start = monotonic()
        if os.name == "posix":
            # start_new_session：脱离父进程组，超时时 killpg 才能团灭管道子进程
            process = await asyncio.create_subprocess_shell(
                command, cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        else:
            # Windows：start_new_session 是 POSIX-only 参数，传了会 ValueError
            process = await asyncio.create_subprocess_shell(
                command, cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
            )
        output_bytes, timed_out, cancelled = await _communicate_with_cancellation(
            process, timeout=timeout, token=token
        )

        output = output_bytes.decode(errors="replace")
        exit_code = process.returncode
        was_distilled = False
        full_output_path: str | None = None
        if not timed_out and not cancelled:
            distilled_output, was_distilled = distill_bash_output(command, output, exit_code)
            if was_distilled:
                full_output_path = _write_temp_output(output)
                truncation = truncate_tail(
                    distilled_output,
                    max_lines=DEFAULT_MAX_OUTPUT_LINES,
                    max_bytes=DEFAULT_MAX_OUTPUT_BYTES,
                )
                output_text = f"{truncation.content}\n\n[Full output: {full_output_path}]"
        if not was_distilled:
            truncation = truncate_tail(
                output, max_lines=DEFAULT_MAX_OUTPUT_LINES, max_bytes=DEFAULT_MAX_OUTPUT_BYTES
            )
            output_text = truncation.content or "(no output)"
            if truncation.truncated:
                full_output_path = _write_temp_output(output)
                start_line = truncation.total_lines - truncation.output_lines + 1
                end_line = truncation.total_lines
                output_text += (
                    f"\n\n[Showing lines {start_line}-{end_line} of {truncation.total_lines}. "
                    f"Full output: {full_output_path}]"
                )
        status: str | None = None
        if timed_out:
            status = (
                f"Command timed out after {timeout:g} seconds"
                if timeout
                else "Command timed out"
            )
        elif cancelled:
            status = "Command cancelled"
        elif exit_code not in (0, None):
            status = f"Command exited with code {exit_code}"
        if status:
            output_text = append_status_block(output_text, status)

        return AgentToolResult(
            content=output_text,
            details={
                "command": command,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "cancelled": cancelled,
                "duration_seconds": round(monotonic() - start, 3),
                "truncated": truncation.truncated,
                "distilled": was_distilled,
                "full_output_path": full_output_path,
            },
        )

    return AgentTool(
        name="bash",
        prompt_snippet="Execute bash commands (ls, grep, find, etc.)",
        prompt_guidelines=(),  # 纪律已写入 description，prompt 层不重复
        description=(
            "Execute a shell command in the current working directory. Returns combined "
            "stdout and stderr. Output is truncated to the last "
            f"{DEFAULT_MAX_OUTPUT_LINES} lines or {DEFAULT_MAX_OUTPUT_BYTES // 1024}KB; "
            "if truncated, full output is saved to a temp file. Optionally provide a "
            "timeout in seconds (defaults to 120)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute"},
                "timeout": {
                    "type": "number",
                    "description": "Timeout in seconds (defaults to 120)",
                },
            },
            "required": ["command"],
        },
        execute_fn=execute,
        execute_with_signal=execute,
    )


# 搜索只读，但也必须限制扫描量、文件大小与输出，避免占满一轮上下文。
SEARCH_DEFAULT_RESULTS = 100
SEARCH_MAX_RESULTS = 1000
SEARCH_MAX_OUTPUT_BYTES = 50 * 1024
SEARCH_MAX_FILE_BYTES = 1024 * 1024
SEARCH_MAX_LINE_BYTES = 1000
SEARCH_MAX_ENTRIES = 20_000
SEARCH_MAX_DEPTH = 64
SEARCH_SECONDS = 10.0
SEARCH_IGNORED_NAMES = frozenset({
    ".git", ".minitau", ".venv", "venv", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache",
})


def _search_root(arguments: Mapping[str, JSONValue], cwd: Path) -> Path:
    """复用现有 cwd 边界；显式指定私有/生成目录也不能绕过搜索忽略规则。"""
    raw = arguments.get("path", ".")
    if not isinstance(raw, str) or not raw:
        raise ToolInputError("path must be a non-empty string")
    root = _path_arg({"path": raw}, "path", cwd=cwd)
    if not root.exists():
        raise ToolInputError(f"Search path does not exist: {raw}")
    if any(part in SEARCH_IGNORED_NAMES for part in root.relative_to(cwd).parts):
        raise ToolInputError("Search path belongs to an ignored directory")
    return root


def _search_limit(arguments: Mapping[str, JSONValue]) -> int:
    value = _optional_int_arg(arguments, "max_results")
    value = SEARCH_DEFAULT_RESULTS if value is None else value
    if not 1 <= value <= SEARCH_MAX_RESULTS:
        raise ToolInputError(f"max_results must be between 1 and {SEARCH_MAX_RESULTS}")
    return value


def _glob_parts(pattern: str) -> tuple[str, ...]:
    """把文件模式拆成路径段；兼容 Windows 分隔符，禁止模式跨越搜索根目录。"""
    if not pattern or len(pattern) > 512:
        raise ToolInputError("File pattern must contain 1 to 512 characters")
    normalized = pattern.replace("\\", "/")
    if normalized.startswith("/") or PureWindowsPath(normalized).drive:
        raise ToolInputError("File pattern must be relative")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    parts = tuple(normalized.split("/"))
    if len(parts) > 64 or any(part in {"", ".", ".."} for part in parts):
        raise ToolInputError("File pattern contains an invalid path component")
    return parts


def _glob_matches(relative: str, patterns: tuple[str, ...]) -> bool:
    """逐段匹配：* 不跨目录，独立的 ** 段可以消费零段或多段路径。"""
    parts = tuple(relative.split("/"))

    @cache
    def match(pattern_index: int, path_index: int) -> bool:
        # 缓存两个下标的结果，避免多个 ** 分支反复计算相同的匹配状态。
        if pattern_index == len(patterns):
            return path_index == len(parts)
        token = patterns[pattern_index]
        if token == "**":
            # 左分支让 ** 匹配零段；右分支消费一段后继续使用当前 **。
            return match(pattern_index + 1, path_index) or (
                path_index < len(parts) and match(pattern_index, path_index + 1)
            )
        return (
            path_index < len(parts)
            and fnmatchcase(parts[path_index], token)
            and match(pattern_index + 1, path_index + 1)
        )

    return match(0, 0)


@dataclass(slots=True)
class _SearchState:
    """一次搜索的共享状态；遍历文件与扫描行共用预算和取消检查。"""
    signal: CancellationToken | None
    started_at: float = field(default_factory=monotonic)
    steps: int = 0
    visited_entries: int = 0
    scanned_files: int = 0
    stop_reason: str | None = None
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    async def checkpoint(self) -> bool:
        # 首次及每 64 次检查让出事件循环，允许取消任务和其他协程运行。
        if self.steps % 64 == 0:
            await asyncio.sleep(0)
        self.steps += 1
        if self.signal is not None and self.signal.is_cancelled():
            # 协作取消返回部分结果；不主动抛 CancelledError 中断 loop 的结果回填。
            self.stop_reason = "cancelled"
            return False
        if monotonic() - self.started_at >= SEARCH_SECONDS:
            self.stop_reason = "time_limit"
            return False
        return self.stop_reason is None


async def _search_files(root: Path, cwd: Path, state: _SearchState) -> AsyncIterator[Path]:
    """有界、稳定顺序的深度优先遍历；发现的链接和 junction 不继续访问。

    目录先收集再排序；超过扫描预算时可能尚未产出当前目录中的文件。
    文件系统调用仍是同步的，检查点提供协作取消，不能强行中断单次磁盘操作。
    """
    stack = [(root, 0)]
    while stack:
        if not await state.checkpoint():
            return
        current, depth = stack.pop()
        if depth > SEARCH_MAX_DEPTH:
            state.skip("depth_limit")
            continue
        try:
            if current.is_symlink() or current.is_junction():
                continue
            if not current.resolve().is_relative_to(cwd):
                continue
            if current.is_file():
                yield current
                continue
            children: list[tuple[str, Path]] = []
            # scandir 的 with 在正常结束、取消或异常时都会关闭目录句柄。
            with os.scandir(current) as entries:
                for entry in entries:
                    if not await state.checkpoint():
                        return
                    if state.visited_entries >= SEARCH_MAX_ENTRIES:
                        state.stop_reason = "scan_limit"
                        return
                    state.visited_entries += 1
                    if entry.name in SEARCH_IGNORED_NAMES:
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        path = Path(entry.path)
                        if path.is_junction() or not path.resolve().is_relative_to(cwd):
                            continue
                        is_directory = entry.is_dir(follow_symlinks=False)
                        if is_directory or entry.is_file(follow_symlinks=False):
                            key = entry.name + ("/" if is_directory else "")
                            children.append((key, path))
                    except (OSError, RuntimeError):
                        state.skip("unreadable")
            # 栈是后进先出，逆序入栈才能按稳定的路径顺序访问。
            children.sort(key=lambda item: item[0])
            stack.extend((path, depth + 1) for _key, path in reversed(children))
        except (OSError, RuntimeError):
            state.skip("unreadable")


class _SearchOutput:
    """同时收集给模型的文本和给 UI/测试的结构化记录，两者共享数量限制。"""
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.lines: list[str] = []
        self.records: list[JSONValue] = []
        self.used_bytes = 0

    def add(self, line: str, record: JSONValue, state: _SearchState) -> bool:
        # 在发现第 N+1 个匹配时才判定超量；恰好 N 个匹配仍是完整结果。
        if len(self.records) >= self.limit:
            state.stop_reason = "result_limit"
            return False
        size = len(line.encode("utf-8")) + (1 if self.lines else 0)
        # 给统计和继续搜索提示预留空间，正文不能独占全部预算。
        if self.used_bytes + size > SEARCH_MAX_OUTPUT_BYTES - 2048:
            state.stop_reason = "output_limit"
            return False
        self.lines.append(line)
        self.records.append(record)
        self.used_bytes += size
        return True

    def finish(self, state: _SearchState) -> AgentToolResult:
        # loop 仅将 content 写回模型；限制和跳过原因必须也写进文本，不能只放 details。
        notes = [f"Returned {len(self.records)} matches."]
        if state.stop_reason is not None:
            notes.append(
                f"Search incomplete: {state.stop_reason}. Narrow path/pattern or include."
            )
        if state.skipped:
            skipped = ", ".join(f"{name}={count}" for name, count in sorted(state.skipped.items()))
            notes.append(f"Skipped: {skipped}.")
        return AgentToolResult(
            content=("\n".join(self.lines) or "(no matches)") + "\n\n" + "\n".join(notes),
            details={
                "matches": self.records,
                "count": len(self.records),
                "truncated": state.stop_reason is not None,
                "cancelled": state.stop_reason == "cancelled",
                "stop_reason": state.stop_reason,
                "visited_entries": state.visited_entries,
                "scanned_files": state.scanned_files,
                "skipped": {name: count for name, count in state.skipped.items()},
            },
        )


def create_glob_tool(*, cwd: Path) -> AgentTool:
    """绑定会话目录，构造文件名搜索工具；结果路径统一相对 cwd。"""
    cwd = cwd.resolve()

    async def execute(
        arguments: Mapping[str, JSONValue], signal: CancellationToken | None = None
    ) -> AgentToolResult:
        patterns = _glob_parts(_str_arg(arguments, "pattern"))
        root = _search_root(arguments, cwd)
        if not root.is_dir():
            raise ToolInputError("glob path must be a directory")
        output = _SearchOutput(_search_limit(arguments))
        state = _SearchState(signal)
        source = _search_files(root, cwd, state)
        # break 不保证自动关闭子异步生成器；上下文管理器确保提前结束也释放资源。
        async with closing_async_iterator(source):
            async for path in source:
                if _glob_matches(path.relative_to(root).as_posix(), patterns):
                    relative = path.relative_to(cwd).as_posix()
                    if not output.add(relative, relative, state):
                        break
        return output.finish(state)

    return AgentTool(
        name="glob",
        description=(
            "Find files by a case-sensitive glob pattern relative to path. "
            "* matches one component; ** matches zero or more directories. "
            "Common generated/private directories and symlinks are skipped. "
            "Results are bounded; narrow the pattern if incomplete."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Example: **/*.py"},
                "path": {"type": "string", "description": "Directory under cwd; default ."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": SEARCH_MAX_RESULTS},
            },
            "required": ["pattern"],
        },
        execute_fn=execute,
        execute_with_signal=execute,
        prompt_snippet="Find project files by name or glob pattern.",
        prompt_guidelines=("Use glob to discover file paths before reading unfamiliar files.",),
    )


def create_grep_tool(*, cwd: Path) -> AgentTool:
    """绑定会话目录，构造 UTF-8 字面搜索工具；每个匹配行产生一条记录。"""
    cwd = cwd.resolve()

    async def execute(
        arguments: Mapping[str, JSONValue], signal: CancellationToken | None = None
    ) -> AgentToolResult:
        pattern = _str_arg(arguments, "pattern")
        if not pattern or len(pattern) > 1024 or "\n" in pattern or "\r" in pattern:
            raise ToolInputError("grep pattern must be a non-empty, single-line literal (max 1024)")
        ignore_case = arguments.get("ignore_case", False)
        if not isinstance(ignore_case, bool):
            raise ToolInputError("ignore_case must be a boolean")
        include = arguments.get("include", "**/*")
        if not isinstance(include, str):
            raise ToolInputError("include must be a string")
        patterns = _glob_parts(include)
        root = _search_root(arguments, cwd)
        if not root.is_file() and not root.is_dir():
            raise ToolInputError("grep path must be a file or directory")
        base = root.parent if root.is_file() else root
        # include 相对搜索目录匹配；单文件搜索时则相对其父目录匹配。
        needle = pattern.casefold() if ignore_case else pattern
        output = _SearchOutput(_search_limit(arguments))
        state = _SearchState(signal)
        source = _search_files(root, cwd, state)
        async with closing_async_iterator(source):
            async for path in source:
                if not _glob_matches(path.relative_to(base).as_posix(), patterns):
                    continue
                state.scanned_files += 1
                try:
                    # 读上限 + 1 字节即可识别超限，不需要把大文件全读入内存。
                    with path.open("rb") as handle:
                        data = handle.read(SEARCH_MAX_FILE_BYTES + 1)
                    if len(data) > SEARCH_MAX_FILE_BYTES:
                        state.skip("large_file")
                        continue
                    if b"\x00" in data:
                        state.skip("binary")
                        continue
                    # 去掉 UTF-8 BOM 并统一换行；与 read 的一基行号保持一致。
                    text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                except UnicodeDecodeError:
                    state.skip("non_utf8")
                    continue
                except OSError:
                    state.skip("unreadable")
                    continue
                relative = path.relative_to(cwd).as_posix()
                for line_number, line in enumerate(text.split("\n"), start=1):
                    # 不用 splitlines()：它还会拆 Unicode 分隔符，造成 grep/read 行号不一致。
                    if not await state.checkpoint():
                        break
                    haystack = line.casefold() if ignore_case else line
                    if needle not in haystack:
                        continue
                    encoded = line.encode("utf-8")
                    # 按字节截断后丢弃不完整 UTF-8 尾部，避免半个汉字变成替换字符。
                    clipped = len(encoded) > SEARCH_MAX_LINE_BYTES
                    excerpt = encoded[:SEARCH_MAX_LINE_BYTES].decode("utf-8", errors="ignore")
                    suffix = " [line truncated; use read with this line number]" if clipped else ""
                    record: dict[str, JSONValue] = {
                        "path": relative, "line": line_number,
                        "text": excerpt, "text_truncated": clipped,
                    }
                    if not output.add(f"{relative}:{line_number}:{excerpt}{suffix}", record, state):
                        break
                if state.stop_reason is not None:
                    break
        return output.finish(state)

    return AgentTool(
        name="grep",
        description=(
            "Search UTF-8 text for a literal string, one result per matching line. "
            "This tool does not interpret regular expressions. include is a file glob. "
            "Files above 1 MiB, binary/non-UTF-8 files and symlinks are skipped. "
            "Results contain cwd-relative paths and 1-based line numbers."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Literal text to find"},
                "path": {"type": "string", "description": "File or directory under cwd; default ."},
                "include": {"type": "string", "description": "File glob; default **/*"},
                "ignore_case": {"type": "boolean", "description": "Default false"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": SEARCH_MAX_RESULTS},
            },
            "required": ["pattern"],
        },
        execute_fn=execute,
        execute_with_signal=execute,
        prompt_snippet="Find literal text in project files with file paths and line numbers.",
        prompt_guidelines=("Use grep to locate relevant code, then read the surrounding lines.",),
    )


def create_coding_tools(*, cwd: str | Path | None = None) -> list[AgentTool]:
    """会话级工具集：cwd 只在工厂时刻解析一次。

    - 工具不是全局单例，每次会话/new 一组——路径边界跟着会话走
    - CodingSession 同时把这组工具交给系统提示词和 Harness，避免展示与执行不一致
    - 注册表拒绝重名；测试也可以直接构造 AgentTool 列表交给 Harness
    """
    root = Path.cwd() if cwd is None else Path(cwd)
    return ToolRegistry([
        create_read_tool(cwd=root),
        create_write_tool(cwd=root),
        create_edit_tool(cwd=root),
        create_bash_tool(cwd=root),
        create_glob_tool(cwd=root),
        create_grep_tool(cwd=root),
    ]).as_list()
