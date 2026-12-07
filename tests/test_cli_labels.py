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