import json
from argparse import Namespace

import pytest

import gsd


def test_share_add_happy_path(fake_cli, capsys):
    bob_id = fake_cli.add_user("bob")
    pid = fake_cli.add_project("ShareTarget")

    gsd.cmd_share(Namespace(share_cmd="add", name="ShareTarget", username="bob", dry_run=False))
    out = capsys.readouterr().out
    assert "Shared #ShareTarget with bob" in out

    row = fake_cli.query(f"SELECT COUNT(*) AS c FROM collaborators WHERE project_id = '{pid}' AND user_id = '{bob_id}'")
    assert row[0]["c"] == 1


def test_share_add_cascades(fake_cli, capsys):
    fake_cli.add_user("carol")
    pid = fake_cli.add_project("CascParent")
    fake_cli.add_project("CascChild", parent_id=pid)

    gsd.cmd_share(Namespace(share_cmd="add", name="CascParent", username="carol", dry_run=False))
    out = capsys.readouterr().out
    assert "1 sub-folder included" in out


def test_share_add_unknown_user_exit_3(fake_cli, capsys):
    fake_cli.add_project("NoUserProj")
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_share(Namespace(share_cmd="add", name="NoUserProj", username="ghost", dry_run=False))
    assert exc.value.code == 3
    assert "not found" in capsys.readouterr().out.lower()


def test_share_add_no_access_exit_3(fake_cli, capsys):
    fake_cli.add_user("dave")
    other_id = fake_cli.add_user("other_owner", user_id="11111111-1111-1111-1111-111111111111")
    # Project owned by someone else entirely
    pid = "22222222-2222-2222-2222-222222222222"
    fake_cli.conn.execute(
        "INSERT INTO projects (id, name, color, parent_id, child_order, added_by_uid, is_deleted) VALUES (?, 'LockedProj', 48, NULL, 0, ?, 0)",
        (pid, other_id),
    )
    fake_cli.conn.commit()

    with pytest.raises(SystemExit) as exc:
        gsd.cmd_share(Namespace(share_cmd="add", name="LockedProj", username="dave", dry_run=False))
    assert exc.value.code == 3
    assert "access" in capsys.readouterr().out.lower()


def test_share_rm_revokes(fake_cli, capsys):
    fake_cli.add_user("erin")
    pid = fake_cli.add_project("RmTarget")

    gsd.cmd_share(Namespace(share_cmd="rm", name="RmTarget", username="erin", dry_run=False))
    out = capsys.readouterr().out
    assert "Revoked erin's access" in out

    row = fake_cli.query(f"SELECT COUNT(*) AS c FROM collaborators WHERE project_id = '{pid}' AND user_id != '{fake_cli.user_id}'")
    assert row[0]["c"] == 0


def test_share_ls_json_shape(fake_cli, capsys):
    fake_cli.add_user("frank")
    fake_cli.add_project("LsTarget")

    gsd.cmd_share(Namespace(share_cmd="add", name="LsTarget", username="frank", dry_run=False))
    capsys.readouterr()

    gsd.cmd_share(Namespace(share_cmd="ls", name="LsTarget", json=True, ids=False))
    out = capsys.readouterr().out
    data = json.loads(out)
    assert "shares" in data
    names = {s["username"] for s in data["shares"]}
    assert "frank" in names
    for s in data["shares"]:
        assert set(s.keys()) >= {"username", "user_id", "role", "is_owner"}


def test_share_ls_text(fake_cli, capsys):
    fake_cli.add_user("gina")
    fake_cli.add_project("LsText")

    gsd.cmd_share(Namespace(share_cmd="add", name="LsText", username="gina", dry_run=False))
    capsys.readouterr()

    gsd.cmd_share(Namespace(share_cmd="ls", name="LsText", json=False, ids=False))
    out = capsys.readouterr().out
    assert "gina (writer)" in out


def test_share_dry_run_no_side_effects(fake_cli, capsys):
    fake_cli.add_user("hank")
    fake_cli.add_project("DryTarget")

    gsd.cmd_share(Namespace(share_cmd="add", name="DryTarget", username="hank", dry_run=True))
    out = capsys.readouterr().out
    assert "[DRY RUN]" in out
    row = fake_cli.query(f"SELECT COUNT(*) AS c FROM collaborators WHERE project_id = (SELECT id FROM projects WHERE name = 'DryTarget') AND user_id != '{fake_cli.user_id}'")
    assert row[0]["c"] == 0

    gsd.cmd_share(Namespace(share_cmd="rm", name="DryTarget", username="hank", dry_run=True))
    out = capsys.readouterr().out
    assert "[DRY RUN]" in out


def test_share_missing_username_exit_1(fake_cli, capsys):
    fake_cli.add_project("NoUserArg")
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_share(Namespace(share_cmd="add", name="NoUserArg", username="", dry_run=False))
    assert exc.value.code == 1