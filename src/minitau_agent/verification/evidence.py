import re
import shlex
from pathlib import Path

from minitau_agent.execution.models import ExecutionStep

from .models import ChecklistItem, VerificationEvidence
from .models import VerificationKind as K
from .models import VerificationStatus as S


def parts(command: str) -> list[str]:
    if re.search(r"[;&|<>$\x60\r\n]", command):
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return []


def pytest_args(argv: list[str]) -> list[str] | None:
    if argv[:2] == ["uv", "run"]:
        argv = argv[2:]
    if argv[:2] == ["python", "-m"]:
        argv = argv[2:]
    return argv[1:] if argv[:1] == ["pytest"] else None


def matches(item: ChecklistItem, step: ExecutionStep) -> VerificationEvidence | None:
    status = S.PASSED if step.status == "success" else S.FAILED
    details = step.details
    if item.kind == K.FILE:
        if step.tool_name not in {"edit", "write"} or not details.get("path"):
            return None
        if item.target:
            path = Path(str(details["path"]))
            if path.parts[-len(Path(item.target).parts) :] != Path(item.target).parts:
                return None
    elif step.tool_name == "bash":
        argv = parts(str(details.get("command", "")))
        if not argv or argv[0] in {"echo", "printf"}:
            return None
        if item.kind == K.TEST:
            args = pytest_args(argv)
            if args is None:
                return None
            if item.full_suite and any(
                not re.fullmatch(r"-(?:[qvsx]+|ra)|--(?:disable-warnings|tb=\w+|maxfail=\d+)", a)
                for a in args
            ):
                return None
            if (
                item.target.endswith(".py")
                and args
                and item.target not in args
                and any(not a.startswith("-") for a in args)
            ):
                return None
            if (
                details.get("exit_code") != 0
                or not re.search(r"\b[1-9]\d* passed\b", step.content)
                or re.search(
                    r"collected 0 items|no tests ran|\b[1-9]\d* (?:failed|errors?)\b",
                    step.content,
                    re.I,
                )
                or "--collect-only" in args
            ):
                status = S.FAILED
        elif item.kind == K.BUILD:
            if argv not in (
                ["npm", "run", "build"],
                ["python", "-m", "build"],
                ["uv", "build"],
                ["cargo", "build"],
                ["make"],
                ["uv", "run", "python", "-m", "build"],
            ):
                return None
        elif item.kind != K.COMMAND or argv != parts(item.target):
            return None
    else:
        return None
    return VerificationEvidence(status, step.workspace_revision, step.number)
