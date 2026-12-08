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
    # The permissive parser happens to succeed here; it is not a fallback.
    assert not res.get("fallback_text_search")


def test_leading_operator_falls_back_with_flag(compiler):
    # Regression: a query starting with a boolean operator (e.g. after the
    # \bAND\b -> & rewrite of "And it's all") used to compile to invalid SQL
    # like '((None AND ...)'. It must now hit the warned text-search fallback.
    res = compiler.compile("And it's all")
    assert res["fallback_text_search"] is True
    assert res["sql"] == "i.content LIKE ?"
    assert "None" not in res["sql"]


def test_parse_garbage_falls_back_with_flag(compiler):
    # A dangling boolean operator cannot be parsed; the compiler keeps the
    # text-search fallback but marks it so cmd_ls can warn.
    res = compiler.compile("bogus&")
    assert res["sql"] == "i.content LIKE ?"
    assert res["params"] == ["%bogus&%"]
    assert res["fallback_text_search"] is True


def test_bare_keyword_is_content_search_not_fallback(compiler):
    res = compiler.compile("bogus")
    assert res["sql"] == "i.content LIKE ?"
    assert res["params"] == ["%bogus%"]
    assert not res.get("fallback_text_search")


def test_unknown_filter_key_raises(compiler):
    # An unrecognized key: filter must error, never silently match everything.
    # (assignee: is a recognized key with no compiler support -> hard error.)
    with pytest.raises(QueryError):
        compiler.compile("assignee:bob")
    # Direct check that the 1=1 match-everything fallback is gone.
    with pytest.raises(QueryError):
        compiler.generate_sql(
            {"type": "PREDICATE", "token": {"type": "KEY_VALUE", "key": "assignee", "value": "bob"}}
        )


def test_label_no_labels_key_value(compiler):
    res = compiler.compile("label: no labels")
    assert "count(*)" in res["sql"]
    assert res["params"] == []
    assert not res.get("fallback_text_search")
    # Parity with the @-token form
    res2 = compiler.compile("@no labels")
    assert res2["sql"] == res["sql"]


def test_label_key_value_unaffected(compiler):
    res = compiler.compile("label: urgent")
    assert "labels" in res["sql"]
    assert "urgent" in res["params"]
    assert "count(*)" not in res["sql"]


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