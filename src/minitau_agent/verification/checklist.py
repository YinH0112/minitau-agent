import re

from pydantic import TypeAdapter

from .models import ChecklistItem
from .models import VerificationKind as K

PROMPT = """[Verification checklist] Extract requested checks as a JSON array, at most 8.
Each item has kind (file, test, build, command, semantic), optional target (literal
file path or exact command from user), full_suite (boolean for tests). No prose."""


def rules(text: str) -> list[ChecklistItem]:
    text = text.strip()
    if re.match(r"^(?:how|why|what|explain|如何|怎么|为什么|什么是|解释|请问)", text, re.I):
        return []
    items = []
    change = re.search(
        r"修改|创建|新建|编辑|修复|实现|重构|新增|写入|\b(?:fix|edit|change|create|write|implement|update|refactor)\b",
        text,
        re.I,
    )
    files = re.findall(
        r"[a-z0-9_./-]+\.(?:py|md|js|ts|txt|json|toml|html|css|yaml)(?![a-z0-9_])", text, re.I
    )
    test_paths = re.findall(r"pytest\s+([\w./-]+\.py)", text)
    if change:
        for path in [p for p in files if p not in test_paths and len(p) <= 240] or [""]:
            items.append(ChecklistItem(kind=K.FILE, target=path))
    if not change and re.search(r"(?:是什么|怎么用|什么意思|如何使用|原理)[？?]?$", text):
        return []
    if re.search(r"pytest|测试|\btests?\b", text, re.I):
        full = bool(re.search(r"完整|全部|所有|全量|全套|\b(?:full|all|entire)\b", text, re.I))
        items.append(
            ChecklistItem(
                kind=K.TEST,
                full_suite=full,
                target=test_paths[0][:240] if test_paths and not full else "",
            )
        )
    if re.search(r"构建|打包|\bbuild\b", text, re.I):
        items.append(ChecklistItem(kind=K.BUILD))
    for cmd in re.findall(r"(?:执行|运行|\brun)\s*[\x60'\"]([^\x60'\"]+)[\x60'\"]", text, re.I):
        if "pytest" not in cmd and "build" not in cmd and len(cmd) <= 240:
            items.append(ChecklistItem(kind=K.COMMAND, target=cmd))
    if not items and (
        cmd_match := re.search(
            r"(?:执行|运行|\brun)\s*(?:命令\s*)?([a-zA-Z][\w./ -]{1,239})", text, re.I
        )
    ):
        items.append(ChecklistItem(kind=K.COMMAND, target=cmd_match[1].strip()))
    return items[:8]


def merge(raw: str, required: list[ChecklistItem], user: str) -> list[ChecklistItem]:
    proposed = TypeAdapter(list[ChecklistItem]).validate_json(raw)
    if not proposed or len(proposed) > 8:
        raise ValueError("Invalid checklist size")
    result = required.copy()
    for item in proposed:
        if item.target not in user or (item.kind == K.COMMAND and not item.target):
            continue
        if item not in result and not any(
            r.kind == item.kind and (not item.target or r.target == item.target) for r in required
        ):
            result.append(item)
    return result[:8]
