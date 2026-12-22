"""Tests for AST skeleton outline and symbol extraction in ast_read and read tool."""

from __future__ import annotations

from pathlib import Path

import pytest

from minitau_coding.ast_read import extract_python_symbol, format_python_outline
from minitau_coding.tools import ToolInputError, create_read_tool

SAMPLE_SOURCE = '''"""Module docstring."""

import os
from pathlib import Path


@staticmethod
def helper(x: int, y: str = "a") -> bool:
    """Check helper condition.

    More details here.
    """
    return bool(x and y)


async def fetch(url: str) -> str:
    return url


class Worker(Base):
    """Run background tasks."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def run(self, count: int) -> int:
        """Execute work items."""
        return count
'''


def test_format_python_outline_lists_imports_classes_methods_and_functions() -> None:
    outline = format_python_outline(SAMPLE_SOURCE, path="sample.py")

    assert "Outline of sample.py (" in outline
    assert "2 imports" in outline
    assert "def helper(x: int, y: str='a') -> bool:  # L7-L13" in outline
    assert '  """Check helper condition."""' in outline
    assert "async def fetch(url: str) -> str:  # L16-L17" in outline
    assert "class Worker(Base):  # L20-L28" in outline
    assert '  """Run background tasks."""' in outline
    assert "  def __init__(self, name: str) -> None:  # L23-L24" in outline
    assert "  async def run(self, count: int) -> int:  # L26-L28" in outline
    assert '    """Execute work items."""' in outline


def test_format_python_outline_handles_empty_module() -> None:
    outline = format_python_outline("import sys\nX = 1\n", path="empty.py")

    assert "1 import)" in outline
    assert "(no top-level classes or functions)" in outline


def test_format_python_outline_raises_on_syntax_error() -> None:
    with pytest.raises(ValueError, match="Invalid Python syntax"):
        format_python_outline("def broken(:\n", path="bad.py")


def test_extract_python_symbol_top_level_function_includes_decorator() -> None:
    start, end, text = extract_python_symbol(SAMPLE_SOURCE, "helper")

    assert (start, end) == (7, 13)
    assert text.startswith("# helper (L7-L13)\n@staticmethod\ndef helper(")
    assert "return bool(x and y)" in text


def test_extract_python_symbol_class_and_dotted_method() -> None:
    c_start, c_end, c_text = extract_python_symbol(SAMPLE_SOURCE, "Worker")
    assert (c_start, c_end) == (20, 28)
    assert "class Worker(Base):" in c_text

    m_start, m_end, m_text = extract_python_symbol(SAMPLE_SOURCE, "Worker.run")
    assert (m_start, m_end) == (26, 28)
    assert m_text.startswith("# Worker.run (L26-L28)\n    async def run(")


def test_extract_python_symbol_missing_lists_available_symbols() -> None:
    with pytest.raises(ValueError, match=r"helper.*fetch.*Worker"):
        extract_python_symbol(SAMPLE_SOURCE, "missing")

    with pytest.raises(ValueError, match=r"__init__.*run"):
        extract_python_symbol(SAMPLE_SOURCE, "Worker.nope")


def test_extract_python_symbol_invalid_syntax_and_dotted_format() -> None:
    with pytest.raises(ValueError, match="Invalid Python syntax"):
        extract_python_symbol("def (:\n", "foo")

    with pytest.raises(ValueError, match="Invalid symbol"):
        extract_python_symbol(SAMPLE_SOURCE, "a.b.c")


def test_extract_python_symbol_normalizes_crlf() -> None:
    crlf = SAMPLE_SOURCE.replace("\n", "\r\n")
    start, end, text = extract_python_symbol(crlf, "fetch")

    assert (start, end) == (16, 17)
    assert "\r" not in text
    assert "async def fetch(url: str) -> str:" in text


# ─── read tool integration ───────────────────────────────────────────────────


async def test_read_tool_outline_for_python_file(tmp_path: Path) -> None:
    file = tmp_path / "mod.py"
    file.write_text(SAMPLE_SOURCE, encoding="utf-8")
    tool = create_read_tool(cwd=tmp_path)

    result = await tool.execute({"path": "mod.py", "outline": True})

    assert result.details["outline"] is True
    assert "class Worker(Base):  # L20-L28" in result.content
    assert "return bool(x and y)" not in result.content


async def test_read_tool_symbol_extraction(tmp_path: Path) -> None:
    file = tmp_path / "mod.py"
    file.write_text(SAMPLE_SOURCE, encoding="utf-8")
    tool = create_read_tool(cwd=tmp_path)

    result = await tool.execute({"path": "mod.py", "symbol": "Worker.run"})

    assert result.details["symbol"] == "Worker.run"
    assert result.details["start_line"] == 26
    assert result.details["end_line"] == 28
    assert "async def run" in result.content


async def test_read_tool_rejects_outline_and_symbol_together(tmp_path: Path) -> None:
    file = tmp_path / "mod.py"
    file.write_text(SAMPLE_SOURCE, encoding="utf-8")
    tool = create_read_tool(cwd=tmp_path)

    with pytest.raises(ToolInputError, match="Cannot use outline=True and symbol together"):
        await tool.execute({"path": "mod.py", "outline": True, "symbol": "helper"})


async def test_read_tool_outline_falls_back_on_non_python_and_syntax_error(
    tmp_path: Path,
) -> None:
    txt = tmp_path / "notes.txt"
    txt.write_text("hello world", encoding="utf-8")
    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n", encoding="utf-8")
    tool = create_read_tool(cwd=tmp_path)

    txt_result = await tool.execute({"path": "notes.txt", "outline": True})
    assert "falling back to normal read" in txt_result.content
    assert "hello world" in txt_result.content

    bad_result = await tool.execute({"path": "bad.py", "outline": True})
    assert "outline skipped" in bad_result.content
    assert "def broken(:" in bad_result.content


async def test_read_tool_symbol_errors_on_non_python_and_missing(tmp_path: Path) -> None:
    txt = tmp_path / "notes.txt"
    txt.write_text("hello world", encoding="utf-8")
    py = tmp_path / "mod.py"
    py.write_text(SAMPLE_SOURCE, encoding="utf-8")
    tool = create_read_tool(cwd=tmp_path)

    with pytest.raises(ToolInputError, match="only supported for Python"):
        await tool.execute({"path": "notes.txt", "symbol": "foo"})

    with pytest.raises(ToolInputError, match="Available top-level symbols"):
        await tool.execute({"path": "mod.py", "symbol": "does_not_exist"})


async def test_read_tool_schema_exposes_outline_and_symbol(tmp_path: Path) -> None:
    tool = create_read_tool(cwd=tmp_path)
    props = tool.parameters["properties"]
    assert isinstance(props, dict)
    assert "outline" in props
    assert "symbol" in props
