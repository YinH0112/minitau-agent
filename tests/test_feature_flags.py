from itertools import product

import pytest
from typer.testing import CliRunner

from minitau_agent.execution import SelfImprovementConfig
from minitau_coding import cli


@pytest.mark.parametrize("flags", [None, *product([True, False], repeat=3)])
def test_switches(flags, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "run_print_mode", lambda **kw: seen.update(kw))
    args = (
        []
        if flags is None
        else [
            ("--" if on else "--no-") + name
            for on, name in zip(flags, ("loop-guard", "memory", "verify"), strict=True)
        ]
    )
    result = CliRunner().invoke(cli.app, [*args, "-p", "hello"])
    assert result.exit_code == 0, result.output
    assert seen["prompt"] == "hello"
    assert seen["self_improvement"] == SelfImprovementConfig(*(flags or (True, False, False)))
