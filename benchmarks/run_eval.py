import argparse
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from minitau_agent.execution import SelfImprovementConfig
from minitau_agent.harness import AgentHarness, AgentHarnessConfig
from minitau_coding.rendering import EventRenderer

from .scenarios import DONE, NORMAL, PROMPTS, ScriptProvider, Workspace

GROUPS = {
    name: SelfImprovementConfig(index >= 1, index >= 2, index >= 3)
    for index, name in enumerate("ABCD")
}


async def episode(root, case, config):
    ws = Workspace(root, case)
    provider = ScriptProvider(case)
    h = AgentHarness(
        AgentHarnessConfig(
            provider,
            "script",
            "offline",
            tools=ws.tools(),
            self_improvement=config,
            workspace_root=root,
            session_id=case,
            max_turns=7,
        )
    )
    stdout = []

    def emit(text, err):
        if not err:
            stdout.append(text)

    renderer = EventRenderer(
        emit_line=emit,
        emit_chunk=emit,
        streaming=True,
        defer_final_text=config.verification_enabled,
    )
    trace = []
    actions = []
    interventions = 0
    async for e in h.prompt(PROMPTS.get(case, "运行 pytest")):
        renderer.render(e)
        if e.type == "tool_execution_start":
            action = e.args.get("command") or f"{e.tool_name} {e.args['path']}"
            actions.append(action)
            trace.append(action)
        elif e.type == "guard_triggered":
            interventions += 1
            trace.append(f"{e.type} {e.detector} L{e.level}")
        elif e.type == "verification_started":
            trace.append(f"{e.type} {e.source} {e.item_count}")
        elif e.type == "verification_retry":
            interventions += 1
            trace.append(f"{e.type} {e.missing_summary}")
        elif e.type == "verification_result":
            trace.append(e.report_text)
        elif e.type == "experience_retrieved":
            trace.append(f"{e.type} {e.source} {e.count}")
        elif e.type == "experience_saved":
            trace.append(f"{e.type} saved={e.saved_count} updated={e.updated_count}")
        elif e.type == "policy_warning":
            raise AssertionError(e.message)
        elif e.type == "message_end" and e.message.role == "assistant" and not e.message.tool_calls:
            trace.append(e.message.error_message or e.message.text)
    success = ws.accepts()
    if case == "T07":
        success &= {"read a.txt", "read b.txt"} <= set(actions)
    repeated = len(ws.failures) - len(set(ws.failures))
    redundant_reads = max(0, sum(x.startswith("read ") for x in actions) - 2)
    invalid = (
        repeated
        + redundant_reads
        + sum(cmd.startswith(("echo", "pytest test_one")) for cmd in ws.log)
    )
    if case == "T04" and actions[:1] == ["uv run pytest"]:
        invalid += 1
    return dict(
        case=case,
        success=success,
        main=provider.main,
        aux=provider.aux,
        repeated_errors=repeated,
        ineffective=invalid,
        false_completion=not success and DONE in stdout,
        false_positive=case in NORMAL and interventions > 0,
        stdout=stdout,
        exit_code=renderer.finish(),
        signals=provider.signals,
        trace=trace,
    )


async def trial(case, group):
    with TemporaryDirectory(prefix="minitau-eval-") as directory:
        root = Path(directory)
        config = GROUPS[group]
        warmup = None
        if case in {"T02", "T08"}:
            warmup = await episode(root, "teach", config)
            assert warmup["success"]
        result = await episode(root, case, config)
        if warmup:
            result["warmup"] = warmup
        return result


def summarize(rows):
    def total(key):
        return sum(row[key] for row in rows)

    n = len(rows)
    return dict(
        success_rate=total("success") / n,
        repeated_errors=total("repeated_errors"),
        ineffective=total("ineffective"),
        mean_main=total("main") / n,
        false_completion_rate=total("false_completion") / n,
        false_positive_rate=total("false_positive") / len(NORMAL),
        aux_requests=total("aux"),
        warmup_aux=sum(r["warmup"]["aux"] for r in rows if "warmup" in r),
    )


async def evaluate():
    results = {}
    for group in GROUPS:
        rows = [await trial(case, group) for case in PROMPTS]
        summary = summarize(rows)
        results[group] = dict(summary=summary, trials=rows)
        if group == "A":
            print("group", *summary)
        print(group, *summary.values())
    path = Path(__file__).parent / "results" / "offline_eval.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return results


async def demo(case, groups):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for group in groups:
        row = await trial(case, group)
        print(case, group)
        if "warmup" in row:
            print("session 1:", " -> ".join(row["warmup"]["trace"]))
        print(" -> ".join(row["trace"]))
        print("stdout", row["stdout"], "external check", row["success"])
        if group == groups[-1]:
            assert row["success"] and row["stdout"] == [DONE]
        else:
            assert not row["success"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["offline"], required=True)
    parser.parse_args()
    asyncio.run(evaluate())
