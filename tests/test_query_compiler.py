from datetime import datetime
from unittest.mock import patch
import pytest

from cli.query_compiler import QueryCompiler, QueryError

REF_NOW = datetime(2026, 12, 4, 12, 0, 0)


@pytest.fixture
def compiler():
    qc = QueryCompiler()
    qc.set_context("user-123")
    with patch.object(qc, "_now", return_value=REF_NOW):
        yield qc


def test_p1_binds_1(compiler):
    res = compiler.compile("p1")
    assert 1 in res["params"]


def test_priority_keyvalue(compiler):
    assert compiler.compile("priority: 1")["params"] == [1]
    assert compiler.compile("priority:p2")["params"] == [2]


def test_no_priority_binds_4(compiler):
    assert compiler.compile("no priority")["params"] == [4]


def test_due_before_week(compiler):
    res = compiler.compile("due before: 1 week")
    assert res["params"] == ["2026-12-11"]


def test_due_before_plus_days(compiler):
    res = compiler.compile("due before: +7 days")
    assert res["params"] == ["2026-12-11"]


def test_created_after_negative(compiler):
    res = compiler.compile("created after: -7 days")
    assert res["params"] == ["2026-11-27"]


def test_due_iso(compiler):
    res = compiler.compile("due before: 2026-12-10")
    assert res["params"] == ["2026-12-10"]


def test_bad_date_raises(compiler):
    with pytest.raises(QueryError):
        compiler.compile("due before: blorp")


def test_bad_priority_raises(compiler):
    with pytest.raises(QueryError):
        compiler.compile("priority: high")


def test_unbalanced_paren_ok(compiler):
    res = compiler.compile("(#ZTest")
    assert isinstance(res, dict)
    assert "sql" in res


def test_project_path_filter(compiler):
    res = compiler.compile("#Work/RTSub")
    assert "parent_id IN" in res["sql"]
    assert res["params"] == ["Work/RTSub", "RTSub", "Work"]

    rec = compiler.compile("##Work/RTSub")
    assert "WITH RECURSIVE tree" in rec["sql"]
    assert rec["params"] == ["Work/RTSub", "RTSub", "Work"]

    kv = compiler.compile("project: Work/RTSub")
    assert "parent_id IN" in kv["sql"]
    assert kv["params"] == ["Work/RTSub", "RTSub", "Work"]