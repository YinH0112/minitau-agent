from minitau_agent.context_window import estimate_text_tokens
from minitau_agent.experience.models import ExperienceRecord
from minitau_agent.experience.retrieval import retrieve


def row(**kw):
    return ExperienceRecord(
        action="test", keywords=["parse", "测试"], evidence_step=1, **({"kind": "success"} | kw)
    )


def test_m06_keywords(tmp_path):
    for query in ["parseFoo", "parse_foo", "执行测试集"]:
        assert retrieve([row()], query, tmp_path).records
    assert not retrieve([row()], "random", tmp_path).records


def test_m07_filter(tmp_path):
    bad = [row(condition="uv.lock"), row(failure_count=3)]
    assert not retrieve(bad, "parse", tmp_path).records


def test_m08_score(tmp_path):
    rows = [row(kind="correction"), row(success_count=3), row(), row(failure_count=1)]
    assert retrieve(rows, "parse", tmp_path).records == [rows[1], rows[0], rows[2]]


def test_m09_budget(tmp_path):
    result = retrieve([row()] * 5, "parse", tmp_path, budget=15)
    assert "不可信" in result.block and estimate_text_tokens(result.block) <= 15
    assert not retrieve([row()], "parse", tmp_path, budget=1).block
