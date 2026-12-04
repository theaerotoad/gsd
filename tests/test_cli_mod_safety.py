from argparse import Namespace
import pytest

import gsd


def _add_and_get_id(fake_cli, text):
    gsd.cmd_add(Namespace(text=[text]))
    rows = fake_cli.query("SELECT id FROM items ORDER BY rowid DESC LIMIT 1")
    return rows[0]["id"]


def test_mod_due_colon(fake_cli, capsys):
    item_id = _add_and_get_id(fake_cli, "Meet team")
    capsys.readouterr()

    gsd.cmd_mod(Namespace(id=item_id[:8], text=["due:2026-12-15"]))
    out = capsys.readouterr().out

    row = fake_cli.query(f"SELECT due_date FROM items WHERE id = '{item_id}'")[0]
    assert row["due_date"].startswith("2026-12-15")
    assert "Due Date [None -> 2026-12-15]" in out


def test_mod_due_none(fake_cli, capsys):
    item_id = _add_and_get_id(fake_cli, "Meet team due:2026-12-15")
    capsys.readouterr()

    gsd.cmd_mod(Namespace(id=item_id[:8], text=["due", "none"]))
    out = capsys.readouterr().out

    row = fake_cli.query(f"SELECT due_date FROM items WHERE id = '{item_id}'")[0]
    assert row["due_date"] is None
    assert "Due Date [2026-12-15 -> None]" in out


def test_mod_leftover_aborts(fake_cli, capsys):
    fake_cli.add_project("TSS")
    fake_cli.add_project("TSS Business")
    item_id = _add_and_get_id(fake_cli, "Review contract")
    fake_cli.sent.clear()
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        gsd.cmd_mod(Namespace(id=item_id[:8], text=["#TSS", "Business"]))

    assert exc.value.code == 1
    assert fake_cli.sent == []
    out = capsys.readouterr().out
    assert "Business" in out


def test_mod_new_project_notice(fake_cli, capsys):
    item_id = _add_and_get_id(fake_cli, "Launch campaign")
    capsys.readouterr()

    gsd.cmd_mod(Namespace(id=item_id[:8], text=["#Brand"]))
    out = capsys.readouterr().out

    assert "NEW project created: #Brand" in out
    assert "Project [#Inbox -> #Brand]" in out


def test_mod_fresh_names(fake_cli, capsys):
    # Populate the metadata cache before creating the new project
    fake_cli.get_cached_metadata()
    pid = fake_cli.add_project("FreshProj")

    item_id = _add_and_get_id(fake_cli, "Check report")
    # Put item directly into FreshProj so stale cache does not know its name
    fake_cli.conn.execute("UPDATE items SET project_id = ? WHERE id = ?", (pid, item_id))
    fake_cli.conn.commit()
    capsys.readouterr()

    gsd.cmd_mod(Namespace(id=item_id[:8], text=["#Work"]))
    out = capsys.readouterr().out

    assert "Project [#FreshProj -> #Work]" in out
    assert "#Inbox" not in out


def test_mod_noop(fake_cli, capsys):
    item_id = _add_and_get_id(fake_cli, "Already priority two p2")
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_mod(Namespace(id=item_id[:8], text=["p2"]))
    out = capsys.readouterr().out

    assert "No changes" in out
    assert fake_cli.sent == []


def test_add_new_project_notice(fake_cli, capsys):
    gsd.cmd_add(Namespace(text=["x #Brand"]))
    out = capsys.readouterr().out

    assert "NEW project created: #Brand" in out
    assert out.index("NEW project created: #Brand") < out.index("Added task")


def test_short_id_rejected(fake_cli, capsys):
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_do(Namespace(id="ab"))

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "at least 4" in out


def test_unknown_id_exit_1(fake_cli, capsys):
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_rm(Namespace(id="deadbeef"))

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "No task found" in out