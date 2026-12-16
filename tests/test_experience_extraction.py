import asyncio
from collections import deque

import pytest

from minitau_agent.execution.auxiliary import request_json
from minitau_agent.execution.models import ExecutionStep, ExecutionTrace
from minitau_agent.experience.extractor import facts, stopped_record, validate
from minitau_agent.experience.models import ExperienceRecord
from minitau_agent.experience.storage import ExperienceStore
from minitau_agent.harness import SimpleCancellationToken


def trace(cmd="uv run pytest"):
    return ExecutionTrace(
        deque(
            [
                ExecutionStep(1, "bash", {}, {"command": "pytest"}, "", "failure", 0),
                ExecutionStep(2, "bash", {}, {"command": cmd}, "", "success", 0),
            ]
        )
    )


@pytest.mark.parametrize(
    "secret",
    [
        "sk-test",
        "ghp_test",
        "AKIA123",
        "Bearer x",
        "Authorization: x",
        "-----BEGIN RSA PRIVATE KEY-----",
        "https://a:b@host",
        "cat .env",
        "cat credentials.json",
        "api_key=xx",
        "password=xx",
        '{"password":"sensitive"}',
        "token=xx",
    ],
)
def test_m10_filter(tmp_path, secret):
    assert secret not in facts(trace(secret), "", 1)
    with pytest.raises(ValueError):
        ExperienceStore(tmp_path).upsert(
            ExperienceRecord(action=secret, kind="success", keywords=["key"], evidence_step=2)
        )


def test_m11_gate():
    assert not facts(ExecutionTrace(deque()), "hi", 0)
    assert facts(trace(), "", 0)
    assert facts(ExecutionTrace(deque()), "请改用 uv run pytest", 0)


def test_m12_evidence():
    raw = '[{"action":"uv run pytest","keywords":["test"],"evidence_step":2,"kind":"success"}]'
    assert len(validate(raw, trace(), "")) == 1
    assert not validate(raw, trace("other"), "")
    assert stopped_record(trace())[0].kind == "failure"


@pytest.mark.parametrize("cancel", [False, True])
async def test_m13_timeout_m14_cancel(cancel):
    closed = []
    signal = SimpleCancellationToken()

    class Slow:
        async def stream_response(self, **kwargs):
            assert kwargs["tools"] == []
            try:
                if cancel:
                    signal.cancel()
                await asyncio.sleep(3)
                yield None
            finally:
                closed.append(True)

    with pytest.raises(ValueError if cancel else TimeoutError):
        await request_json(Slow(), "m", "system", "x", 0.1, signal)
    assert closed
