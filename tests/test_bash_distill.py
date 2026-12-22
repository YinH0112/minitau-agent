"""Tests for rule-based bash output distillation and bash tool integration."""

from __future__ import annotations

import sys
from pathlib import Path

from minitau_coding.bash_distill import distill_bash_output
from minitau_coding.tools import create_bash_tool


def _verbose_pytest_pass_output() -> str:
    return (
        "============================= test session starts =============================\n"
        "platform win32 -- Python 3.12.7, pytest-8.3.4, pluggy-1.5.0\n"
        "rootdir: D:\\project\n"
        "configfile: pyproject.toml\n"
        "plugins: asyncio-0.25.0\n"
        "collected 120 items\n\n"
        + ("tests/test_sample.py " + "." * 60 + " [ 50%]\n") * 2
        + "\n============================== warnings summary ===============================\n"
        + ("  some verbose deprecation warning line here for padding purposes\n" * 6)
        + "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n"
        + "======================= 119 passed, 1 skipped in 3.10s ========================\n"
    )


def _verbose_pytest_fail_output() -> str:
    return (
        "============================= test session starts =============================\n"
        "platform win32 -- Python 3.12.7, pytest-8.3.4, pluggy-1.5.0\n"
        "rootdir: D:\\project\n"
        "configfile: pyproject.toml\n"
        "plugins: asyncio-0.25.0\n"
        "collected 50 items\n\n"
        "tests/test_math.py ........................F......................... [100%]\n\n"
        "================================== FAILURES ===================================\n"
        "________________________________ test_addition ________________________________\n"
        "tests/test_math.py:12: in test_addition\n"
        "    assert add(2, 2) == 5\n"
        ".venv/Lib/site-packages/_pytest/runner.py:341: in from_call\n"
        "    result: TResult | None = func()\n"
        ".venv/Lib/site-packages/_pytest/python.py:194: in pytest_pyfunc_call\n"
        "    result = testfunction(**testargs)\n"
        ".venv/Lib/site-packages/pluggy/_callers.py:103: in _multicall\n"
        "    res = hook_impl.function(*args)\n"
        "E   AssertionError: assert 4 == 5\n"
        "E    +  where 4 = add(2, 2)\n\n"
        "============================== warnings summary ===============================\n"
        + ("tests/test_math.py: DeprecationWarning: noisy warning message repeated\n" * 8)
        + "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n"
        "=========================== short test summary info ===========================\n"
        "FAILED tests/test_math.py::test_addition - AssertionError: assert 4 == 5\n"
        "======================== 1 failed, 49 passed in 1.25s =========================\n"
    )


def test_distill_pytest_success_keeps_summary_receipt() -> None:
    raw = _verbose_pytest_pass_output()
    distilled, was_distilled = distill_bash_output("uv run pytest -q", raw, 0)

    assert was_distilled is True
    assert distilled == "[distilled] 119 passed, 1 skipped in 3.10s"
    assert len(distilled) < len(raw) * 0.8


def test_distill_pytest_failure_keeps_diagnostics_and_collapses_internal_frames() -> None:
    raw = _verbose_pytest_fail_output()
    distilled, was_distilled = distill_bash_output("pytest", raw, 1)

    assert was_distilled is True
    assert "[distilled]" in distilled
    assert "FAILED tests/test_math.py::test_addition - AssertionError: assert 4 == 5" in distilled
    assert "E   AssertionError: assert 4 == 5" in distilled
    assert "tests/test_math.py:12: in test_addition" in distilled
    assert "1 failed, 49 passed in 1.25s" in distilled
    assert "internal traceback frames omitted" in distilled
    assert "DeprecationWarning: noisy warning" not in distilled
    assert "platform win32" not in distilled


def test_distill_skips_short_outputs_and_unrecognized_commands() -> None:
    short = "12 passed in 0.4s"
    out, changed = distill_bash_output("pytest", short, 0)
    assert changed is False
    assert out == short

    long_echo = "hello world\n" * 80
    out2, changed2 = distill_bash_output("echo something", long_echo, 0)
    assert changed2 is False
    assert out2 == long_echo


def test_distill_ruff_and_mypy_verbose_success() -> None:
    ruff_out = ("Checking file.py\n" * 30) + "All checks passed!\n"
    distilled_ruff, changed_ruff = distill_bash_output("uv run ruff check src", ruff_out, 0)
    assert changed_ruff is True
    assert distilled_ruff == "[distilled] All checks passed!"

    mypy_out = ("Checking module.py\n" * 30) + "Success: no issues found in 42 source files\n"
    distilled_mypy, changed_mypy = distill_bash_output("uv run mypy src", mypy_out, 0)
    assert changed_mypy is True
    assert distilled_mypy == "[distilled] Success: no issues found in 42 source files"


def test_distill_does_not_replace_when_ratio_not_meaningful() -> None:
    # Unmatched pytest success output stays untouched.
    raw = "some custom output line\n" * 30
    out, changed = distill_bash_output("pytest", raw, 0)
    assert changed is False
    assert out == raw

    # None exit code stays untouched.
    out_none, changed_none = distill_bash_output("pytest", _verbose_pytest_pass_output(), None)
    assert changed_none is False
    assert out_none == _verbose_pytest_pass_output()


async def test_bash_tool_distills_pytest_output_and_saves_full_raw_output(
    tmp_path: Path,
) -> None:
    tool = create_bash_tool(cwd=tmp_path)
    quoted = str(sys.executable).replace("\\", "/")
    test_file = tmp_path / "test_emit_warnings.py"
    test_file.write_text(
        "import warnings\n\n"
        "def test_ok() -> None:\n"
        "    for idx in range(5):\n"
        "        warnings.warn(f'verbose warning message number {idx}', UserWarning)\n"
        "    assert True\n",
        encoding="utf-8",
    )
    cmd = f'"{quoted}" -m pytest -v "{test_file.as_posix()}"'

    result = await tool.execute({"command": cmd})

    assert result.details["exit_code"] == 0
    assert result.details["distilled"] is True
    assert result.content.startswith("[distilled] 1 passed")
    full_path = result.details["full_output_path"]
    assert isinstance(full_path, str)
    assert f"[Full output: {full_path}]" in result.content
    raw_saved = Path(full_path).read_text(encoding="utf-8")
    assert "test session starts" in raw_saved
    assert "warnings summary" in raw_saved
    assert "1 passed" in raw_saved
