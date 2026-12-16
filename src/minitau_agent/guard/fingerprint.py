import hashlib
import json
import os
import re

from minitau_agent.execution.models import ExecutionStep
from minitau_agent.types import JSONValue

NOISE = re.compile(
    r"\b\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d+)?Z?|"
    r"\b\d\d:\d\d:\d\d(?:\.\d+)?|\b0x[\da-f]+|\b\d+(?:\.\d+)?\s*(?:ms|s|seconds?)\b",
    re.I,
)


def normalize(value: JSONValue, key: str = "") -> JSONValue:
    if isinstance(value, dict):
        return {k: normalize(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(item, key) for item in value]
    if isinstance(value, str) and key in {"path", "file", "cwd", "paths", "directory"}:
        return os.path.normcase(os.path.normpath(value))
    return value


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf8", "replace")).hexdigest()


def call_fingerprint(name: str, args: dict[str, JSONValue]) -> str:
    return digest(name + ":" + json.dumps(normalize(args), sort_keys=True, separators=(",", ":")))


def result_fingerprint(step: ExecutionStep) -> str:
    return digest(f"{step.status}:{step.details.get('exit_code')}:" + NOISE.sub("", step.content))


def failure_count(text: str) -> int | None:
    counts = re.findall(r"\b(\d+) failed\b", text)
    return int(counts[-1]) if counts else None


def target(step: ExecutionStep) -> str:
    if step.tool_name == "bash":
        command = str(step.details.get("command", step.args.get("command", "")))
        if re.match(r"^(?:uv run )?(?:python -m )?pytest\b", command):
            return "pytest " + " ".join(
                x for x in command.split()[1:] if "/" in x or ".py" in x or x == "tests"
            )
        return command
    return (
        step.tool_name
        + ":"
        + str(normalize(step.args.get("path", step.details.get("path")), "path"))
    )


def error_signature(step: ExecutionStep) -> str:
    text = NOISE.sub("", step.content).strip()
    lines = [
        line
        for line in text.splitlines()
        if re.search(r"\b(?:\w*Error|Exception|FAILED|ERROR|fatal)\b", line)
    ]
    key = lines[0] if lines else re.sub(r"\d+ (failed|passed)", r"# \1", text[-180:])
    return f"{step.tool_name}:{target(step)}:{step.details.get('exit_code')}:{key[:200]}"
