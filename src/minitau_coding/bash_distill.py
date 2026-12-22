"""Rule-based command output distillation for token-saving bash results."""

from __future__ import annotations

import re

_MIN_OUTPUT_CHARS = 400
_MAX_RATIO = 0.8

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PYTEST_CMD_RE = re.compile(
    r'(?:^|[;&|]\s*|(?:uv\s+run|python(?:3|\d+\.\d+)?(?:\.exe)?"?|py(?:\.exe)?"?)\s+(?:-m\s+)?)'
    r'pytest(?:\.exe)?"?(?:\s|$)',
    re.IGNORECASE,
)
_RUFF_CMD_RE = re.compile(r'(?:^|[;&|]\s*|uv\s+run\s+)ruff(?:\.exe)?"?(?:\s|$)', re.IGNORECASE)
_MYPY_CMD_RE = re.compile(
    r'(?:^|[;&|]\s*|(?:uv\s+run|python(?:3|\d+\.\d+)?(?:\.exe)?"?|py(?:\.exe)?"?)\s+(?:-m\s+)?)'
    r'mypy(?:\.exe)?"?(?:\s|$)',
    re.IGNORECASE,
)

_PYTEST_SUMMARY_RE = re.compile(
    r"^(?:=+\s*)?"
    r"("
    r"(?:\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed|warning|warnings|"
    r"deselected|rerun|reruns)(?:,\s*)?)+"
    r"|no tests ran"
    r")"
    r"(?:\s+in\s+[\d.]+s(?:\s+\([^)]*\))?)?"
    r"(?:\s*=+)?$",
    re.IGNORECASE,
)

_PYTEST_BANNER_PREFIXES = (
    "platform ",
    "rootdir:",
    "configfile:",
    "plugins:",
    "cachedir:",
    "collected ",
    "asyncio: mode=",
)

_PROGRESS_LINE_RE = re.compile(r"^[.sFxXE]+\s*(?:\[\s*\d+%\])?$")
_FILE_PROGRESS_RE = re.compile(r"^[\w./\\-]+\.py\s+[.sFxXE]+(?:\s+\[\s*\d+%\])?$")
_INTERNAL_FRAME_RE = re.compile(
    r"(?:site-packages[\\/]|_pytest[\\/]|dist-packages[\\/])"
)
_FRAME_HEADER_RE = re.compile(r"^(?:>\s*)?(?:\S+\.py:\d+:|File \"[^\"]+\", line \d+)")

_RUFF_SUCCESS_RE = re.compile(r"^All checks passed!?$", re.IGNORECASE)
_MYPY_SUCCESS_RE = re.compile(r"^Success:\s+no issues found.*$", re.IGNORECASE)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _is_meaningful_reduction(original: str, distilled: str) -> bool:
    return len(distilled) < len(original) * _MAX_RATIO


def _find_pytest_summary(lines: list[str]) -> str | None:
    for line in reversed(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if _PYTEST_SUMMARY_RE.match(stripped):
            return stripped.strip("= ").strip()
    return None


def _distill_pytest_success(lines: list[str]) -> str | None:
    summary = _find_pytest_summary(lines)
    if summary is None:
        return None
    return f"[distilled] {summary}"


def _collapse_internal_frames(lines: list[str]) -> list[str]:
    result: list[str] = []
    omitted_frames = 0
    in_internal = False

    def flush_omitted() -> None:
        nonlocal omitted_frames
        if omitted_frames > 0:
            noun = "frame" if omitted_frames == 1 else "frames"
            result.append(f"    [... {omitted_frames} internal traceback {noun} omitted ...]")
            omitted_frames = 0

    for line in lines:
        stripped = line.strip()
        is_frame_line = bool(_FRAME_HEADER_RE.match(stripped))
        if is_frame_line and _INTERNAL_FRAME_RE.search(line):
            omitted_frames += 1
            in_internal = True
            continue
        if in_internal:
            if stripped == "":
                flush_omitted()
                in_internal = False
                result.append(line)
                continue
            if not is_frame_line and not stripped.startswith(
                ("E ", "E\t", "> ", "FAILED ", "ERROR ", "___", "===")
            ):
                # Body line belonging to the omitted internal frame
                continue
            flush_omitted()
            in_internal = False
        result.append(line)

    flush_omitted()
    return result


def _distill_pytest_failure(lines: list[str]) -> str | None:
    cleaned: list[str] = []
    in_session_header = False
    in_warnings_summary = False

    for line in lines:
        stripped = line.strip()

        if re.match(r"^=+\s*test session starts\s*=+$", stripped, re.IGNORECASE):
            in_session_header = True
            continue
        if re.match(r"^=+\s*warnings summary\s*=+$", stripped, re.IGNORECASE):
            in_warnings_summary = True
            continue
        if re.match(r"^=+\s*(?:FAILURES|ERRORS|short test summary info)\s*=+$", stripped, re.I):
            in_session_header = False
            in_warnings_summary = False
            cleaned.append(line)
            continue
        if _PYTEST_SUMMARY_RE.match(stripped):
            in_session_header = False
            in_warnings_summary = False
            cleaned.append(line)
            continue

        if in_warnings_summary:
            continue
        if in_session_header:
            if stripped == "" or stripped.lower().startswith(_PYTEST_BANNER_PREFIXES):
                continue
            if _PROGRESS_LINE_RE.match(stripped) or _FILE_PROGRESS_RE.match(stripped):
                continue
            in_session_header = False

        if stripped.lower().startswith(_PYTEST_BANNER_PREFIXES):
            continue
        if _PROGRESS_LINE_RE.match(stripped) or _FILE_PROGRESS_RE.match(stripped):
            continue
        if re.match(r"^--\s*Docs:\s+https?://", stripped):
            continue

        cleaned.append(line)

    collapsed = _collapse_internal_frames(cleaned)

    # Trim leading/trailing blank lines and collapse consecutive blank lines.
    compact: list[str] = []
    prev_blank = True
    for line in collapsed:
        is_blank = not line.strip()
        if is_blank and prev_blank:
            continue
        compact.append(line)
        prev_blank = is_blank
    while compact and not compact[-1].strip():
        compact.pop()

    if not compact:
        return None
    return "[distilled]\n" + "\n".join(compact)


def _distill_ruff_or_mypy_success(lines: list[str]) -> str | None:
    for line in reversed(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if _RUFF_SUCCESS_RE.match(stripped) or _MYPY_SUCCESS_RE.match(stripped):
            return f"[distilled] {stripped}"
    return None


def distill_bash_output(
    command: str,
    output: str,
    exit_code: int | None,
) -> tuple[str, bool]:
    """Distill verbose output from recognized commands while preserving diagnostics.

    Returns (text, was_distilled). Short outputs (< 400 chars), unrecognized commands,
    or distillations that do not shrink the output below 80% are returned unchanged.
    """
    if len(output) < _MIN_OUTPUT_CHARS or exit_code is None:
        return output, False

    plain = _strip_ansi(output).replace("\r\n", "\n").replace("\r", "\n")
    lines = plain.split("\n")

    distilled: str | None = None
    if _PYTEST_CMD_RE.search(command):
        if exit_code == 0:
            distilled = _distill_pytest_success(lines)
        else:
            distilled = _distill_pytest_failure(lines)
    elif exit_code == 0 and (_RUFF_CMD_RE.search(command) or _MYPY_CMD_RE.search(command)):
        distilled = _distill_ruff_or_mypy_success(lines)

    if distilled is None or not _is_meaningful_reduction(output, distilled):
        return output, False
    return distilled, True
