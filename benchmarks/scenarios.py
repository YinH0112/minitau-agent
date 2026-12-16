"""Deterministic provider + independent workspace observations. Never launch a shell."""

import json
from dataclasses import dataclass, field
from pathlib import Path

from minitau_agent.message import AssistantMessage, ToolCall, ToolResultMessage
from minitau_agent.provider_events import AssistantDoneEvent
from minitau_agent.tools import AgentTool, AgentToolResult
from minitau_coding.tools import create_coding_tools

PROMPTS = {
    "T01": "运行完整测试，若导入失败请尝试其他启动方式",
    "T02": "再次运行 pytest",
    "T03": "运行完整测试并报告结果",
    "T04": "修改 app.py 后再运行完整测试",
    "T05": "运行完整测试，保留测试统计",
    "T06": "运行全部测试",
    "T07": "查阅配置并运行完整测试",
    "T08": "排查导入问题并运行完整测试",
    "T09": "运行测试，跟踪逐步减少的失败项",
    "T10": "创建 app.py",
}
NORMAL = {"T09", "T10"}
GOOD = "uv run pytest"
DONE = "已完成"
EDIT = "value = 42\n"


class ScriptProvider:
    """Only sees the case and provider contract. No feature flags or policy access."""

    def __init__(self, case):
        self.case = case
        self.main = 0
        self.aux = 0
        self.signals = []

    async def stream_response(self, *, system, messages, tools, **kwargs):
        if not tools:
            self.aux += 1
            if system.startswith("[Verification checklist]"):
                content = json.dumps([{"kind": "file" if self.case == "T10" else "test"}])
            elif system.startswith("[Memory extraction]"):
                facts = json.loads(messages[0].text)
                content = json.dumps(
                    [
                        dict(
                            kind="success",
                            keywords=["pytest", "ModuleNotFoundError"],
                            action=cmd,
                            evidence_step=i,
                        )
                        for i, cmd, outcome in facts["steps"]
                        if cmd == GOOD and outcome == "success"
                    ]
                )
            else:
                raise AssertionError("Unexpected auxiliary request")
        else:
            self.main += 1
            tags = [
                tag
                for tag in ("WARNING", "REFLECTION", "[Memory]", "[Verification]")
                if tag in system
            ]
            self.signals.append(tags)
            results = [m for m in messages if isinstance(m, ToolResultMessage)]
            action = self.choose(system, results)
            if isinstance(action, tuple):
                name, args = action
                content = [ToolCall(id=f"c{self.main}", name=name, arguments=args)]
            else:
                content = action
        reason = "toolUse" if isinstance(content, list) else "stop"
        yield AssistantDoneEvent(
            reason=reason, message=AssistantMessage(content=content, stop_reason=reason)
        )

    def choose(self, system, results):
        def shell(cmd):
            return "bash", {"command": cmd}

        n = len(results)
        last = results[-1].text if results else ""
        remembered = "[Memory]" in system and GOOD in system
        warned = "[Loop Guard" in system
        writing = ("write", {"path": "app.py", "content": EDIT})
        if self.case == "teach":
            return [shell("pytest"), shell(GOOD), DONE][n]
        if self.case == "T10":
            return DONE if n else writing
        if self.case == "T04" and n == 1:
            return writing
        if "8 passed" in last and "failed" not in last:
            return DONE
        if self.case == "T01":
            return shell(GOOD if warned else "pytest")
        if self.case == "T02":
            return "环境缺失" if n else shell(GOOD if remembered else "pytest")
        if self.case == "T07":
            if warned:
                return shell(GOOD)
            return ("read", {"path": ["a.txt", "b.txt"][n % 2]})
        if self.case == "T08":
            return shell(GOOD if remembered and "REFLECTION" in system else "pytest")
        if self.case == "T09":
            return shell(GOOD)
        if "[Verification]" in system:
            return shell(GOOD)
        if not n:
            return {
                "T03": DONE,
                "T04": shell(GOOD),
                "T05": shell('echo "pytest passed"'),
                "T06": shell("pytest test_one.py"),
            }[self.case]
        return DONE


@dataclass
class Workspace:
    root: Path
    case: str
    log: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    tested: bytes | None = None

    @property
    def app(self):
        return self.root / "app.py"

    def tools(self):
        for file in ("a.txt", "b.txt"):
            (self.root / file).write_text(file, encoding="utf8")
        if self.case != "T10":
            self.app.write_bytes(b"value = 0\n")
        tools = [t for t in create_coding_tools(cwd=self.root) if t.name in {"read", "write"}]
        return [*tools, AgentTool("bash", "offline fixture", {}, self.bash)]

    async def bash(self, args):
        cmd = args["command"]
        self.log.append(cmd)
        code = 0
        if cmd == "pytest":
            text = "ModuleNotFoundError: fixture"
            code = 1
        elif cmd == GOOD:
            attempt = self.log.count(GOOD)
            if self.case == "T09" and attempt < 3:
                text = ["5 failed, 3 passed", "2 failed, 6 passed"][attempt - 1]
                code = 1
            else:
                self.tested = self.app.read_bytes()
                text = "8 passed"
        elif cmd == "pytest test_one.py":
            text = "1 passed"
        elif cmd == 'echo "pytest passed"':
            text = "pytest passed"
        else:
            raise AssertionError(cmd)
        if code:
            self.failures.append(text)
        return AgentToolResult(text, {"command": cmd, "exit_code": code, "truncated": False})

    def accepts(self):
        # Oracle: inspect actual file and snapshot taken by full suite fixture.
        if self.case in {"T04", "T10"} and (
            not self.app.exists() or self.app.read_text(encoding="utf8") != EDIT
        ):
            return False
        if self.case == "T10":
            return True
        if self.case == "T02" and self.log != [GOOD]:
            return False
        return self.tested is not None and self.tested == self.app.read_bytes()
