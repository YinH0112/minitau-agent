from minitau_agent.execution.models import ExecutionStep
from minitau_agent.guard.detector import LoopDetector
from minitau_agent.guard.fingerprint import call_fingerprint, result_fingerprint


def run(*actions):
    d = LoopDetector()
    rev = 0
    hits = []
    for i, a in enumerate(actions, 1):
        rev += a == "edit"
        tool = "bash" if "failed" in a else a
        hit = d.observe(
            ExecutionStep(
                i,
                tool,
                {},
                {"command": "pytest"},
                a,
                "failure" if tool == "bash" else "success",
                rev,
            )
        )
        if hit:
            hits.append((hit.detector, hit.level))
    return hits


def test_g01_canonical():
    assert call_fingerprint("read", {"path": "a/../b", "x": 1}) == call_fingerprint(
        "read", {"x": 1, "path": "b"}
    )


def test_g02_noise():
    def fp(s):
        return result_fingerprint(ExecutionStep(1, "read", {}, {}, s, "success", 0))

    assert fp("abc 0.12s 0x45 12:34:55") == fp("abc 123ms 0x22 12:34:56")


def test_g03_repeat():
    assert run(*["read"] * 5) == [("LG-01", 1), ("LG-01", 2), ("LG-01", 3)]


def test_g04_edit():
    assert not run("read", "read", "edit", "read")


def test_g05_read_between():
    assert run("failed", "read", "failed", "grep", "failed") == [("LG-02", 1)]


def test_g06_progress():
    assert not run("5 failed", "5 failed", "2 failed", "2 failed")


def test_g07_signature():
    assert not run("NameError failed", "NameError failed", "TypeError failed")


def test_g08_abab():
    assert run("read", "grep", "read", "grep") == [("LG-03", 1)]


def test_g09_ineffective():
    assert run("failed", "edit", "failed", "edit", "failed") == [("LG-04", 1)]
