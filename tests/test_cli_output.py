import json
import sys
from argparse import Namespace
from unittest.mock import patch
import pytest

import gsd


def _add_task(fake_cli, text):
    gsd.cmd_add(Namespace(text=[text]))
    return fake_cli.query("SELECT id FROM items ORDER BY rowid DESC LIMIT 1")[0]["id"]


def test_json_output_commands(fake_cli, capsys):
    # add --json
    gsd.cmd_add(Namespace(text=["Write spec #Work @urgent p1 due:2026-12-15"], json=True, dry_run=False))
    add_data = json.loads(capsys.readouterr().out)
    assert add_data["ok"] is True
    assert add_data["errors"] == []
    assert any(c["type"] == "item" and c["content"] == "Write spec" for c in add_data["created"])
    item_id = next(c["id"] for c in add_data["created"] if c["type"] == "item")

    # ls --json
    gsd.cmd_ls(Namespace(filter="#Work", flat=False, json=True))
    ls_data = json.loads(capsys.readouterr().out)
    assert "tasks" in ls_data and len(ls_data["tasks"]) == 1
    task = ls_data["tasks"][0]
    expected_keys = {"id", "short_id", "content", "priority", "due_date", "project", "labels", "checked", "rrule", "parent_id"}
    assert expected_keys.issubset(task.keys())
    assert task["id"] == item_id
    assert task["short_id"] == item_id[:8]
    assert task["project"] == "Work"
    assert task["labels"] == ["urgent"]
    assert task["priority"] == 1
    assert task["checked"] is False

    # mod --json
    gsd.cmd_mod(Namespace(id=item_id[:8], text=["p2", "+@calls"], json=True, dry_run=False))
    mod_data = json.loads(capsys.readouterr().out)
    assert mod_data["ok"] is True
    assert len(mod_data["changed"]) == 1
    assert mod_data["errors"] == []

    # do --json
    gsd.cmd_do(Namespace(id=item_id[:8], json=True))
    do_data = json.loads(capsys.readouterr().out)
    assert do_data["ok"] is True
    assert len(do_data["changed"]) == 1
    assert do_data["errors"] == []

    # undo --json
    gsd.cmd_undo(Namespace(id=item_id[:8], json=True))
    undo_data = json.loads(capsys.readouterr().out)
    assert undo_data["ok"] is True
    assert len(undo_data["changed"]) == 1

    # proj ls --json
    gsd.cmd_proj(Namespace(proj_cmd="ls", ids=False, json=True))
    proj_data = json.loads(capsys.readouterr().out)
    assert "projects" in proj_data
    assert any(p["name"] == "Work" and p["task_count"] == 1 for p in proj_data["projects"])

    # label ls --json
    gsd.cmd_label(Namespace(label_cmd="ls", json=True))
    lbl_data = json.loads(capsys.readouterr().out)
    assert "labels" in lbl_data
    assert any(l["name"] == "urgent" and l["task_count"] == 1 for l in lbl_data["labels"])

    # rm --json
    gsd.cmd_rm(Namespace(id=item_id[:8], json=True, dry_run=False))
    rm_data = json.loads(capsys.readouterr().out)
    assert rm_data["ok"] is True
    assert len(rm_data["changed"]) == 1


def test_show_task_details_and_json(fake_cli, capsys):
    parent_id = _add_task(fake_cli, "Epic parent #Work")
    task_id = _add_task(fake_cli, f"Weekly review #Work @urgent p2 every monday parent:{parent_id[:8]}")
    child_id = _add_task(fake_cli, f"Subtask item parent:{task_id[:8]}")
    capsys.readouterr()

    # Text mode
    gsd.cmd_show(Namespace(id=task_id[:8], json=False))
    text_out = capsys.readouterr().out
    assert "Weekly review" in text_out
    assert "#Work" in text_out
    assert "@urgent" in text_out
    assert "p2" in text_out
    assert parent_id[:8] in text_out
    assert child_id[:8] in text_out
    assert "FREQ=WEEKLY" in text_out

    # JSON mode
    gsd.cmd_show(Namespace(id=task_id[:8], json=True))
    data = json.loads(capsys.readouterr().out)
    assert data["id"] == task_id
    assert data["project"] == "Work"
    assert data["labels"] == ["urgent"]
    assert data["parent"]["id"] == parent_id
    assert len(data["children"]) == 1
    assert data["children"][0]["id"] == child_id
    assert data["rrule"] is not None
    assert data["recurrence"] == "Weekly"


def test_dry_run_sends_nothing(fake_cli, capsys):
    item_id = _add_task(fake_cli, "Existing task #Work")
    fake_cli.sent.clear()
    capsys.readouterr()

    # add --dry-run
    gsd.cmd_add(Namespace(text=["Should not persist #NewProj p1"], dry_run=True, json=False))
    assert fake_cli.sent == []
    assert "DRY RUN" in capsys.readouterr().out

    # mod --dry-run
    gsd.cmd_mod(Namespace(id=item_id[:8], text=["p1"], dry_run=True, json=False))
    assert fake_cli.sent == []
    assert "DRY RUN" in capsys.readouterr().out

    # rm --dry-run
    gsd.cmd_rm(Namespace(id=item_id[:8], dry_run=True, json=False))
    assert fake_cli.sent == []
    assert "DRY RUN" in capsys.readouterr().out

    # proj rm --dry-run
    gsd.cmd_proj(Namespace(proj_cmd="rm", name="Work", force=False, dry_run=True))
    assert fake_cli.sent == []
    assert "DRY RUN" in capsys.readouterr().out


def test_mod_dry_run_wording(fake_cli, capsys):
    item_id = _add_task(fake_cli, "Priority task")
    fake_cli.sent.clear()
    capsys.readouterr()

    # Dry-run priority change: no plain "updated:" success line
    gsd.cmd_mod(Namespace(id=item_id[:8], text=["p1"], dry_run=True, json=False))
    assert fake_cli.sent == []
    out = capsys.readouterr().out
    assert "would be updated" in out
    for line in out.splitlines():
        if " updated: " in line:
            assert "would be updated" in line

    # Nothing actually changed
    row = fake_cli.query(f"SELECT priority FROM items WHERE id = '{item_id}'")[0]
    assert row["priority"] == 4

    # Dry-run that would create a project announces it, without creating it
    fake_cli.sent.clear()
    gsd.cmd_mod(Namespace(id=item_id[:8], text=["#BrandNew"], dry_run=True, json=False))
    assert fake_cli.sent == []
    out = capsys.readouterr().out
    assert "Would create project: #BrandNew" in out
    projs = fake_cli.query("SELECT name FROM projects WHERE name = 'BrandNew'")
    assert projs == []


def test_multi_id_do_undo_rm_and_atomic_failure(fake_cli, capsys):
    id1 = _add_task(fake_cli, "First task")
    id2 = _add_task(fake_cli, "Second task")
    fake_cli.sent.clear()
    capsys.readouterr()

    # Atomic failure: one valid ID + one missing ID sends nothing
    with pytest.raises(SystemExit) as exc:
        gsd.cmd_do(Namespace(id=f"{id1[:8]},deadbeef", json=False))
    assert exc.value.code == 1
    assert fake_cli.sent == []
    capsys.readouterr()

    # Multi-ID do succeeds in a single batch
    gsd.cmd_do(Namespace(id=f"{id1[:8]},{id2[:8]}", json=False))
    assert len(fake_cli.sent) == 1
    assert len(fake_cli.sent[0]) == 2
    rows = fake_cli.query(f"SELECT checked FROM items WHERE id IN ('{id1}', '{id2}')")
    assert all(r["checked"] == 1 for r in rows)

    # Multi-ID undo
    fake_cli.sent.clear()
    gsd.cmd_undo(Namespace(id=f"{id1[:8]},{id2[:8]}", json=False))
    assert len(fake_cli.sent) == 1
    rows = fake_cli.query(f"SELECT checked FROM items WHERE id IN ('{id1}', '{id2}')")
    assert all(r["checked"] == 0 for r in rows)

    # Multi-ID rm
    fake_cli.sent.clear()
    gsd.cmd_rm(Namespace(id=f"{id1[:8]},{id2[:8]}", json=False, dry_run=False))
    assert len(fake_cli.sent) == 1
    rows = fake_cli.query(f"SELECT is_deleted FROM items WHERE id IN ('{id1}', '{id2}')")
    assert all(r["is_deleted"] == 1 for r in rows)


def test_help_subcommand(capsys):
    with patch.object(sys, "argv", ["gsd", "help"]):
        with pytest.raises(SystemExit) as exc:
            gsd.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "usage: gsd" in out

    with patch.object(sys, "argv", ["gsd", "help", "mod"]):
        with pytest.raises(SystemExit) as exc:
            gsd.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "usage: gsd mod" in out


def test_proj_rm_requires_force_when_non_empty(fake_cli, capsys):
    pid = fake_cli.add_project("NonEmpty")
    fake_cli.add_project("ChildSub", parent_id=pid)
    _add_task(fake_cli, "Task 1 #NonEmpty")
    _add_task(fake_cli, "Task 2 #NonEmpty")
    fake_cli.sent.clear()
    capsys.readouterr()

    # Enforce server's /api/query user_id security check during proj rm
    fake_cli.enforce_user_id = True
    try:
        # Without --force: prints counts, exits 1, sends nothing
        with pytest.raises(SystemExit) as exc:
            gsd.cmd_proj(Namespace(proj_cmd="rm", name="NonEmpty", force=False, dry_run=False))
        assert exc.value.code == 1
        assert fake_cli.sent == []
        out = capsys.readouterr().out
        assert "Project 'NonEmpty' has 2 tasks and 1 sub-project. Use --force to delete." in out

        # With --force: deletes project
        gsd.cmd_proj(Namespace(proj_cmd="rm", name="NonEmpty", force=True, dry_run=False))
        assert len(fake_cli.sent) == 1
        assert fake_cli.sent[0][0]["type"] == "project_delete"
        out = capsys.readouterr().out
        assert "Project 'NonEmpty' deleted" in out
    finally:
        fake_cli.enforce_user_id = False