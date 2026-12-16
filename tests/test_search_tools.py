"""P8：搜索语义、预算、取消以及真实 CodingSession 的 ReAct 闭环。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import minitau_coding.tools as sample
from minitau_agent.message import AssistantMessage, TextContent, ToolCall, ToolResultMessage
from minitau_agent.provider_events import AssistantDoneEvent, AssistantStartEvent
from minitau_ai.fake import FakeProvider
from minitau_coding.session import CodingSession, CodingSessionConfig
from minitau_coding.tools import ToolInputError, create_glob_tool, create_grep_tool


async def test_glob_patterns_are_segment_based_and_sorted(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/z.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg/a.txt").write_text("", encoding="utf-8")
    tool = create_glob_tool(cwd=tmp_path)
    result = await tool.execute({"pattern": "*.py"})
    assert result.details["matches"] == ["a.py"]
    result = await tool.execute({"pattern": "**/*.py"})
    assert result.details["matches"] == ["a.py", "pkg/z.py"]
    result = await tool.execute({"pattern": r"pkg\*.py"})
    assert result.details["matches"] == ["pkg/z.py"]
    result = await tool.execute({"pattern": "**/*.py", "path": "pkg"})
    assert result.details["matches"] == ["pkg/z.py"]


async def test_ignored_subtrees_are_pruned(tmp_path: Path) -> None:
    for directory in (".git", ".minitau", ".venv", "node_modules"):
        (tmp_path / directory).mkdir()
        (tmp_path / directory / "private.py").write_text("secret", encoding="utf-8")
    (tmp_path / "public.py").write_text("visible", encoding="utf-8")
    glob = await create_glob_tool(cwd=tmp_path).execute({"pattern": "**/*.py"})
    grep = await create_grep_tool(cwd=tmp_path).execute({"pattern": "secret"})
    assert glob.details["matches"] == ["public.py"]
    assert grep.details["count"] == 0
    with pytest.raises(ToolInputError, match="ignored"):
        await create_grep_tool(cwd=tmp_path).execute({"pattern": "secret", "path": ".minitau"})


@pytest.mark.parametrize("pattern", ["", "../*.py", "/etc/*", "C:/outside/*"])
async def test_invalid_glob_patterns_are_rejected(tmp_path: Path, pattern: str) -> None:
    with pytest.raises(ToolInputError):
        await create_glob_tool(cwd=tmp_path).execute({"pattern": pattern})


async def test_outside_path_and_invalid_argument_types_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ToolInputError, match="outside"):
        await create_glob_tool(cwd=tmp_path).execute({"pattern": "*", "path": ".."})
    with pytest.raises(ToolInputError):
        await create_glob_tool(cwd=tmp_path).execute({"pattern": "*", "max_results": True})
    with pytest.raises(ToolInputError):
        await create_grep_tool(cwd=tmp_path).execute({"pattern": "x", "ignore_case": "false"})


async def test_result_limit_is_distinct_from_exact_count(tmp_path: Path) -> None:
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("match\n", encoding="utf-8")
    tool = create_glob_tool(cwd=tmp_path)
    result = await tool.execute({"pattern": "*.py", "max_results": 2})
    assert result.details["matches"] == ["a.py", "b.py"]
    assert result.details["stop_reason"] == "result_limit"
    result = await tool.execute({"pattern": "*.py", "max_results": 3})
    assert result.details["count"] == 3
    assert result.details["truncated"] is False


async def test_grep_returns_literal_matches_case_option_and_readable_line_numbers(tmp_path: Path):
    (tmp_path / "a.py").write_bytes(b"first\r\nA.B\r\naXb\r\na.b\r\n")
    (tmp_path / "b.txt").write_text("a.b", encoding="utf-8")
    tool = create_grep_tool(cwd=tmp_path)
    result = await tool.execute({"pattern": "a.b", "include": "**/*.py"})
    assert [(row["path"], row["line"]) for row in result.details["matches"]] == [("a.py", 4)]
    result = await tool.execute({"pattern": "a.b", "path": "a.py", "ignore_case": True})
    assert [row["line"] for row in result.details["matches"]] == [2, 4]
    assert "aXb" not in result.content


async def test_unicode_bom_and_non_newline_separator_preserve_line_numbers(tmp_path: Path):
    (tmp_path / "bom.txt").write_text("第一行\n前缀\u2028目标\n", encoding="utf-8-sig")
    result = await create_grep_tool(cwd=tmp_path).execute({"pattern": "目标"})
    assert result.details["matches"][0]["line"] == 2


async def test_binary_non_utf8_and_oversized_files_are_reported(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sample, "SEARCH_MAX_FILE_BYTES", 100)
    (tmp_path / "binary.dat").write_bytes(b"target\x00")
    (tmp_path / "invalid.dat").write_bytes(b"target\xff")
    (tmp_path / "large.txt").write_text("target" * 100, encoding="utf-8")
    result = await create_grep_tool(cwd=tmp_path).execute({"pattern": "target"})
    assert result.details["count"] == 0
    assert result.details["skipped"] == {"binary": 1, "large_file": 1, "non_utf8": 1}


async def test_long_lines_and_total_output_are_bounded(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sample, "SEARCH_MAX_LINE_BYTES", 11)
    (tmp_path / "wide.txt").write_text("目标" * 100, encoding="utf-8")
    result = await create_grep_tool(cwd=tmp_path).execute({"pattern": "目标"})
    record = result.details["matches"][0]
    assert record["text_truncated"] is True
    assert len(record["text"].encode("utf-8")) <= 11
    assert "\ufffd" not in record["text"]
    monkeypatch.setattr(sample, "SEARCH_MAX_OUTPUT_BYTES", 2100)
    result = await create_grep_tool(cwd=tmp_path).execute({"pattern": "目标"})
    assert result.details["stop_reason"] == "output_limit"
    assert len(result.content.encode("utf-8")) <= 2100


async def test_scan_and_time_budgets_report_incomplete_results(tmp_path: Path, monkeypatch):
    for index in range(6):
        (tmp_path / f"{index}.py").write_text("x", encoding="utf-8")
    monkeypatch.setattr(sample, "SEARCH_MAX_ENTRIES", 2)
    result = await create_glob_tool(cwd=tmp_path).execute({"pattern": "**/*.py"})
    assert result.details["stop_reason"] == "scan_limit"
    monkeypatch.setattr(sample, "SEARCH_SECONDS", 0)
    result = await create_glob_tool(cwd=tmp_path).execute({"pattern": "**/*.py"})
    assert result.details["stop_reason"] == "time_limit"


async def test_cancellation_is_cooperative_and_returns_partial_status(tmp_path: Path):
    (tmp_path / "a.py").write_text("match\n" * 10_000, encoding="utf-8")

    class Token:
        cancelled = False

        def is_cancelled(self) -> bool:
            return self.cancelled

    token = Token()
    task = asyncio.create_task(
        create_grep_tool(cwd=tmp_path).execute({"pattern": "absent"}, signal=token)
    )
    await asyncio.sleep(0)
    token.cancelled = True
    result = await task
    assert result.details["cancelled"] is True
    assert result.details["truncated"] is True


async def test_symlink_targets_are_skipped(tmp_path: Path):
    (tmp_path / "real.py").write_text("target", encoding="utf-8")
    try:
        (tmp_path / "alias.py").symlink_to(tmp_path / "real.py")
    except OSError:
        pytest.skip("Symlink creation is unavailable in this environment")
    result = await create_glob_tool(cwd=tmp_path).execute({"pattern": "*.py"})
    assert result.details["matches"] == ["real.py"]


async def test_cancel_after_matching_lines_preserves_partial_results(tmp_path, monkeypatch):
    """确保真正开始扫描文件后才取消，避免测试只覆盖入口处取消。"""
    (tmp_path / "a.py").write_text("match\n" * 10_000, encoding="utf-8")
    scanning = asyncio.Event()
    original = sample._SearchState.checkpoint

    async def checkpoint(state):
        if state.scanned_files and state.steps >= 128 and not scanning.is_set():
            scanning.set()
            await asyncio.sleep(0)
        return await original(state)

    monkeypatch.setattr(sample._SearchState, "checkpoint", checkpoint)

    class Token:
        cancelled = False

        def is_cancelled(self):
            return self.cancelled

    token = Token()
    task = asyncio.create_task(
        create_grep_tool(cwd=tmp_path).execute(
            {"pattern": "match", "max_results": 1000},
            signal=token,
        )
    )
    await asyncio.wait_for(scanning.wait(), timeout=2)
    token.cancelled = True
    result = await task
    assert result.details["cancelled"] is True
    assert 0 < result.details["count"] < 1000
    assert "Search incomplete: cancelled" in result.content


async def test_task_cancellation_closes_open_directory_handle(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x", encoding="utf-8")
    scanning = asyncio.Event()
    closed = []
    original_scandir = sample.os.scandir
    original_checkpoint = sample._SearchState.checkpoint

    class TrackingDirectory:
        def __init__(self, path):
            self.source = original_scandir(path)

        def __enter__(self):
            return self.source.__enter__()

        def __exit__(self, *args):
            closed.append(True)
            return self.source.__exit__(*args)

    async def checkpoint(state):
        if state.visited_entries:
            scanning.set()
            # 故意挂在目录遍历的 await 处，以验证 task.cancel() 后 with 能清理。
            await asyncio.Event().wait()
        return await original_checkpoint(state)

    monkeypatch.setattr(sample.os, "scandir", TrackingDirectory)
    monkeypatch.setattr(sample._SearchState, "checkpoint", checkpoint)
    task = asyncio.create_task(create_glob_tool(cwd=tmp_path).execute({"pattern": "*"}))
    # 一个文件的目录会关闭后才有 visited_entries；第二个文件让检查点停在 with 内。
    (tmp_path / "b.py").write_text("x", encoding="utf-8")
    await asyncio.wait_for(scanning.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == [True]


async def test_unreadable_and_depth_limited_subtrees_are_reported(tmp_path, monkeypatch):
    (tmp_path / "blocked").mkdir()
    (tmp_path / "deep").mkdir()
    (tmp_path / "deep/a.py").write_text("target", encoding="utf-8")
    original = sample.os.scandir

    def scandir(path):
        if Path(path).name == "blocked":
            raise PermissionError("test unreadable directory")
        return original(path)

    monkeypatch.setattr(sample.os, "scandir", scandir)
    result = await create_grep_tool(cwd=tmp_path).execute({"pattern": "target"})
    assert result.details["count"] == 1
    assert result.details["skipped"] == {"unreadable": 1}
    assert "Skipped: unreadable=1" in result.content
    monkeypatch.setattr(sample, "SEARCH_MAX_DEPTH", 0)
    result = await create_glob_tool(cwd=tmp_path).execute({"pattern": "**/*.py"})
    assert result.details["count"] == 0
    assert result.details["skipped"] == {"depth_limit": 2}


@pytest.mark.parametrize("tool", [create_glob_tool, create_grep_tool])
async def test_missing_search_path_is_a_clear_input_error(tmp_path, tool):
    with pytest.raises(ToolInputError, match="does not exist"):
        await tool(cwd=tmp_path).execute({"pattern": "x", "path": "missing"})


async def test_glob_rejects_file_root_but_grep_accepts_it(tmp_path):
    (tmp_path / "one.txt").write_text("target", encoding="utf-8")
    with pytest.raises(ToolInputError, match="directory"):
        await create_glob_tool(cwd=tmp_path).execute({"pattern": "*", "path": "one.txt"})
    result = await create_grep_tool(cwd=tmp_path).execute(
        {
            "pattern": "target",
            "path": "one.txt",
            "include": "*.py",
        }
    )
    assert result.details["count"] == 0


async def test_search_tools_use_the_existing_agent_loop_and_feed_results_back(tmp_path: Path):
    (tmp_path / "entry.py").write_text("def run_agent_loop():\n    pass\n", encoding="utf-8")

    def turn(content, reason):
        message = AssistantMessage(content=content, stop_reason=reason)
        return [
            AssistantStartEvent(partial=AssistantMessage()),
            AssistantDoneEvent(reason=reason, message=message),
        ]

    provider = FakeProvider(
        [
            turn([ToolCall(id="g1", name="glob", arguments={"pattern": "**/*.py"})], "toolUse"),
            turn(
                [
                    ToolCall(
                        id="g2",
                        name="grep",
                        arguments={"pattern": "run_agent_loop", "include": "**/*.py"},
                    )
                ],
                "toolUse",
            ),
            turn(
                [
                    ToolCall(
                        id="r1",
                        name="read",
                        arguments={"path": "entry.py", "offset": 1, "limit": 2},
                    )
                ],
                "toolUse",
            ),
            turn([TextContent(text="Found the entry function.")], "stop"),
        ]
    )
    session = await CodingSession.new(
        CodingSessionConfig(cwd=tmp_path, provider=provider, model="fake"),
        session_id="p8-search",
        title="P8 search integration",
    )
    events = [event async for event in session.prompt("Find and read the entry function")]
    assert events[-1].type == "agent_end"
    assert [tool.name for tool in provider.calls[0][3]] == [
        "read",
        "write",
        "edit",
        "bash",
        "glob",
        "grep",
    ]
    assert "Find project files" in provider.calls[0][1]
    assert "Find literal text" in provider.calls[0][1]
    assert len(provider.calls) == 4
    results = [
        message for message in provider.calls[-1][2] if isinstance(message, ToolResultMessage)
    ]
    assert [message.tool_name for message in results] == ["glob", "grep", "read"]
    assert "entry.py:1:def run_agent_loop" in results[1].content
    assert all(not message.is_error for message in results)
