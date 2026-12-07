import json
from argparse import Namespace
import pytest

import gsd


def _add_task(fake_cli, text):
    gsd.cmd_add(Namespace(text=[text]))
    return fake_cli.query("SELECT id FROM items ORDER BY rowid DESC LIMIT 1")[0]["id"]


# ---------------------------------------------------------------- R2


def test_label_mod_duplicate_refused(fake_cli, capsys):
    fake_cli.add_label("a", label_id="11111111-0000-0000-0000-000000000001")
    fake_cli.add_label("b", label_id="22222222-0000-0000-0000-000000000002")
    fake_cli.sent.clear()
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        gsd.cmd_label(Namespace(label_cmd="mod", name="b", text=["a"]))

    assert exc.value.code == 1
    assert fake_cli.sent == []
    out = capsys.readouterr().out
    assert "already exists" in out
    # Original name untouched
    row = fake_cli.query("SELECT name FROM labels WHERE id = '22222222-0000-0000-0000-000000000002'")[0]
    assert row["name"] == "b"


def test_label_mod_case_only_allowed(fake_cli, capsys):
    fake_cli.add_label("a", label_id="11111111-0000-0000-0000-000000000001")
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_label(Namespace(label_cmd="mod", name="a", text=["A"]))
    out = capsys.readouterr().out
    assert "updated" in out
    row = fake_cli.query("SELECT name FROM labels WHERE id = '11111111-0000-0000-0000-000000000001'")[0]
    assert row["name"] == "A"


def test_label_add_duplicate_refused_case_insensitive(fake_cli, capsys):
    fake_cli.add_label("groceries", label_id="11111111-0000-0000-0000-000000000001")
    fake_cli.sent.clear()
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        gsd.cmd_label(Namespace(label_cmd="add", name=["Groceries"]))

    assert exc.value.code == 1
    assert fake_cli.sent == []
    assert "already exists" in capsys.readouterr().out


# ---------------------------------------------------------------- R3


def test_label_rm_ambiguous(fake_cli, capsys):
    fake_cli.add_label("dup", label_id="aaaaaaaa-0000-0000-0000-000000000001")
    fake_cli.add_label("dup", label_id="bbbbbbbb-0000-0000-0000-000000000002")
    fake_cli.sent.clear()
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        gsd.cmd_label(Namespace(label_cmd="rm", name="dup"))

    assert exc.value.code == 1
    assert fake_cli.sent == []
    out = capsys.readouterr().out
    assert "ambiguous" in out
    assert "@id:aaaaaaaa" in out
    assert "@id:bbbbbbbb" in out


def test_label_rm_by_id(fake_cli, capsys):
    first = fake_cli.add_label("dup", label_id="aaaaaaaa-0000-0000-0000-000000000001")
    second = fake_cli.add_label("dup", label_id="bbbbbbbb-0000-0000-0000-000000000002")
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_label(Namespace(label_cmd="rm", name="id:aaaa"))
    out = capsys.readouterr().out
    assert "deleted" in out
    assert fake_cli.sent and fake_cli.sent[0][0]["args"]["id"] == first

    rows = fake_cli.query("SELECT id FROM labels WHERE is_deleted = 0 AND name = 'dup'")
    assert [r["id"] for r in rows] == [second]


def test_mod_add_ambiguous_label(fake_cli, capsys):
    item_id = _add_task(fake_cli, "Some task")
    fake_cli.add_label("dup", label_id="aaaaaaaa-0000-0000-0000-000000000001")
    fake_cli.add_label("dup", label_id="bbbbbbbb-0000-0000-0000-000000000002")
    fake_cli.sent.clear()
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        gsd.cmd_mod(Namespace(id=item_id[:8], text=["+@dup"], json=False, dry_run=False))

    assert exc.value.code == 1
    assert fake_cli.sent == []
    out = capsys.readouterr().out
    assert "ambiguous" in out
    assert "@id:aaaaaaaa" in out
    assert "@id:bbbbbbbb" in out


def test_label_id_too_short(fake_cli, capsys):
    fake_cli.add_label("some", label_id="aaaaaaaa-0000-0000-0000-000000000001")
    fake_cli.sent.clear()
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        gsd.cmd_label(Namespace(label_cmd="rm", name="id:ab"))

    assert exc.value.code == 1
    assert fake_cli.sent == []
    assert "at least 4 characters" in capsys.readouterr().out


def test_nlp_parses_label_id_reference():
    from cli.nlp_processor import parse

    parsed = parse("mod x +@id:abcd")
    assert parsed.get("label_add") == ["id:abcd"]
    assert ":" not in parsed["title"]
    assert "abcd" not in parsed["title"]


# ---------------------------------------------------------------- R4


def test_label_ls_ids_collision(fake_cli, capsys):
    fake_cli.add_label("rnd", label_id="7d5d1234-0000-0000-0000-0000000000ff")
    capsys.readouterr()

    gsd.cmd_label(Namespace(label_cmd="ls", json=False, ids=True))
    out = capsys.readouterr().out
    # Default system labels collide on the 8-char prefix "00000000"
    assert "00000000-0000-0000-0000-000000000010" in out
    assert "@calls [id:00000000-0000-0000-0000-000000000010]" in out
    # Random label shows only the 8-char prefix
    assert "@rnd [id:7d5d1234]" in out
    # Count suffix is preserved
    assert "@rnd [id:7d5d1234] (0 tasks)" in out


def test_label_ls_json_short_ids_unique(fake_cli, capsys):
    fake_cli.add_label("rnd", label_id="7d5d1234-0000-0000-0000-0000000000ff")
    capsys.readouterr()

    gsd.cmd_label(Namespace(label_cmd="ls", json=True, ids=False))
    data = json.loads(capsys.readouterr().out)
    short_ids = [l["short_id"] for l in data["labels"]]
    assert len(short_ids) == len(set(short_ids))


# ---------------------------------------------------------------- Per-user scoping


@pytest.fixture
def two_cli_users(tmp_path):
    """Two CLI identities (A and B) sharing one in-memory backend.

    The metadata cache is isolated per user (like the real Config.CACHE_FILE),
    so both identities can run in the same process without cross-contamination.
    """
    from unittest.mock import patch
    from tests.cli_fakes import FakeClient

    a = FakeClient(username="alice", user_id="11111111-0000-0000-0000-0000000000aa")
    b = FakeClient(username="bob", user_id="22222222-0000-0000-0000-0000000000bb", seed_defaults=False)
    b.conn.close()
    b.conn = a.conn
    a.conn.execute(
        "INSERT OR IGNORE INTO users (id, username) VALUES (?, ?)",
        ("22222222-0000-0000-0000-0000000000bb", "bob"),
    )
    a.conn.commit()

    cache_a = str(tmp_path / "cache_a.json")
    cache_b = str(tmp_path / "cache_b.json")
    a._test_cache = cache_a
    b._test_cache = cache_b
    state = {"client": a, "cache": cache_a}

    class _Switchable:
        def __new__(cls):
            return state["client"]

    # gsd.py re-exports ApiClient at import time; create_client() reads
    # sys.modules['gsd'].ApiClient, so patch there (not cli.api_client).
    from cli.config import Config
    original_cache = Config.CACHE_FILE
    Config.CACHE_FILE = cache_a
    with patch("gsd.ApiClient", _Switchable):
        yield a, b, state
    Config.CACHE_FILE = original_cache
    a.close()


def _run_as(state, client, fn, *args, **kwargs):
    """Run a CLI command as the given user, with that user's isolated cache."""
    from cli.config import Config
    state["client"] = client
    state["cache"] = getattr(client, "_test_cache", state["cache"])
    Config.CACHE_FILE = state["cache"]
    from cli.api_client import invalidate_metadata
    invalidate_metadata()
    return fn(*args, **kwargs)


def test_label_ls_hides_other_users_label(two_cli_users, capsys):
    a, b, state = two_cli_users
    a.add_label("asecret", label_id="aaaaaaaa-0000-0000-0000-0000000000a1")
    capsys.readouterr()

    _run_as(state, a, gsd.cmd_label, Namespace(label_cmd="ls", json=False, ids=False))
    out_a = capsys.readouterr().out
    assert "@asecret" in out_a

    _run_as(state, b, gsd.cmd_label, Namespace(label_cmd="ls", json=False, ids=False))
    out_b = capsys.readouterr().out
    assert "@asecret" not in out_b


def test_label_rm_other_users_label_not_found(two_cli_users, capsys):
    a, b, state = two_cli_users
    lid = a.add_label("zqown", label_id="aaaaaaaa-0000-0000-0000-0000000000a2")
    b.sent.clear()
    capsys.readouterr()

    # Must exit 1, send nothing, and the label must survive for A.
    with pytest.raises(SystemExit) as exc:
        _run_as(state, b, gsd.cmd_label, Namespace(label_cmd="rm", name="zqown"))
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "not found" in out
    assert b.sent == []
    row = a.query(f"SELECT is_deleted FROM labels WHERE id = '{lid}'")[0]
    assert row["is_deleted"] == 0


def test_same_label_name_owned_by_two_users(two_cli_users, capsys):
    a, b, state = two_cli_users
    capsys.readouterr()

    # A adds via CLI (goes through the real command path)
    _run_as(state, a, gsd.cmd_label, Namespace(label_cmd="add", name=["shared"]))
    out_a = capsys.readouterr().out
    assert "created" in out_a

    # B adds the same name via CLI — allowed (per-user names)
    _run_as(state, b, gsd.cmd_label, Namespace(label_cmd="add", name=["shared"]))
    out_b = capsys.readouterr().out
    assert "created" in out_b

    # Each ls shows exactly one 'shared' (their own). Legacy seeds are visible
    # to all, so count only labels named 'shared'.
    _run_as(state, b, gsd.cmd_label, Namespace(label_cmd="ls", json=True, ids=False))
    ls_b = json.loads(capsys.readouterr().out)
    shared_b = [l for l in ls_b["labels"] if l["name"] == "shared"]
    assert len(shared_b) == 1

    _run_as(state, a, gsd.cmd_label, Namespace(label_cmd="ls", json=True, ids=False))
    ls_a = json.loads(capsys.readouterr().out)
    shared_a = [l for l in ls_a["labels"] if l["name"] == "shared"]
    assert len(shared_a) == 1
    assert shared_a[0]["id"] != shared_b[0]["id"]


def test_label_mod_onto_other_users_hidden_name_allowed(two_cli_users, capsys):
    a, b, state = two_cli_users
    a.add_label("blocked", label_id="aaaaaaaa-0000-0000-0000-0000000000a3")
    mine = b.add_label("mine", label_id="bbbbbbbb-0000-0000-0000-0000000000b3")
    b.sent.clear()
    capsys.readouterr()

    # B renames own label onto 'blocked' — A's label is invisible to B,
    # so this is not a duplicate for B and must succeed.
    _run_as(state, b, gsd.cmd_label, Namespace(label_cmd="mod", name="mine", text=["blocked"]))
    out = capsys.readouterr().out
    assert "updated" in out

    row = b.query(f"SELECT name FROM labels WHERE id = '{mine}'")[0]
    assert row["name"] == "blocked"


def test_get_label_id_hidden_label_returns_not_found(two_cli_users, capsys):
    """get_label_id for a name owned by another user resolves to None (not their id)."""
    from cli.commands.common import get_label_id
    a, b, state = two_cli_users
    a.add_label("hiddenname", label_id="aaaaaaaa-0000-0000-0000-0000000000a4")

    _run_as(state, b, lambda: None)  # switch client + cache to B
    assert get_label_id(b, "hiddenname") is None