import pytest

from minitau_agent.experience.models import ExperienceRecord
from minitau_agent.experience.storage import ExperienceStore
from minitau_coding.commands import COMMANDS, CommandContext
from minitau_coding.session_manager import SessionManager


def row():
    return ExperienceRecord(
        action="uv run pytest", keywords=["pytest"], kind="success", evidence_step=1
    )


def test_m01_isolation_and_m02_dedup(tmp_path):
    store = ExperienceStore(tmp_path)
    assert store.upsert(row()) and not store.upsert(row())
    store.save()
    store.load()
    assert len(store.records) == 1
    other = ExperienceStore(tmp_path / "b")
    other.load()
    assert not other.records


def test_m03_bad_line(tmp_path):
    store = ExperienceStore(tmp_path)
    store.upsert(row())
    store.save()
    with store.path.open("ab") as f:
        f.write(b"bad\n")
    store.load()
    assert len(store.records) == len(store.warnings) == 1


def test_m04_atomic(tmp_path, monkeypatch):
    store = ExperienceStore(tmp_path)
    store.upsert(row())
    store.save()
    store.records.clear()

    def fail(*_):
        raise OSError

    monkeypatch.setattr("os.replace", fail)
    with pytest.raises(OSError):
        store.save()
    store.load()
    assert store.records and list(store.path.parent.iterdir()) == [store.path]


async def test_m05_commands(tmp_path):
    store = ExperienceStore(tmp_path)
    item = row()
    store.upsert(item)
    store.save()
    ctx = CommandContext(None, SessionManager(tmp_path), None)
    for op in ["", "stats", "search pytest", "show " + item.id, "forget " + item.id]:
        result = await COMMANDS["memory"].handler(ctx, op)
        assert (item.id if op != "stats" else "Total 1") in result.message
    store.load()
    assert not store.records
