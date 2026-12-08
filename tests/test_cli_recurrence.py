import datetime
import json
import os
from argparse import Namespace
import pytest

import gsd
from cli.recurrence import next_occurrence, spawned_item_id

VECTORS_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "docs", "handoff", "recurrence_vectors.json")
)
with open(VECTORS_PATH, "r") as _f:
    RECURRENCE_VECTORS = json.load(_f)


@pytest.mark.parametrize("vec", RECURRENCE_VECTORS, ids=lambda v: v["name"])
def test_vectors_match(vec):
    actual = next_occurrence(
        vec["rrule"],
        vec["due_string"],
        vec["current_due"],
        now=vec["now"],
    )
    assert actual == vec["expected_local_date"]


def _seed_recurring_item(fake_cli, item_id="11111111-1111-1111-1111-111111111111", label_ids=None):
    fake_cli.sync_commands([{
        "type": "item_add",
        "args": {
            "id": item_id,
            "content": "Weekly standup",
            "project_id": "00000000-0000-0000-0000-000000000002",
            "priority": 2,
            "child_order": 3,
            "due_date": "2026-12-07T12:00:00",
            "due_string": "every monday",
            "rrule": "FREQ=WEEKLY;INTERVAL=1",
            "label_ids": label_ids or [],
        },
    }])
    fake_cli.sent.clear()
    return item_id


def test_do_one_batch(fake_cli, capsys):
    lbl_id = fake_cli.add_label("team")
    item_id = _seed_recurring_item(fake_cli, label_ids=[lbl_id])

    gsd.cmd_do(Namespace(id=item_id[:8]))
    out = capsys.readouterr().out

    assert len(fake_cli.sent) == 1
    batch = fake_cli.sent[0]
    assert [c["type"] for c in batch] == ["item_complete", "item_add"]

    spawn_cmd = batch[1]
    assert spawn_cmd["args"]["due_date"] == "2026-12-14T12:00:00"
    assert spawn_cmd["args"]["rrule"] == "FREQ=WEEKLY;INTERVAL=1"
    assert spawn_cmd["args"]["due_string"] == "every monday"
    assert spawn_cmd["args"]["label_ids"] == [lbl_id]
    assert spawn_cmd["args"]["priority"] == 2
    assert "Next occurrence due 2026-12-14." in out

    # Verify spawned row and its labels exist in SQLite
    spawn_id = spawn_cmd["args"]["id"]
    rows = fake_cli.query(f"SELECT * FROM items WHERE id = '{spawn_id}' AND is_deleted = 0")
    assert len(rows) == 1
    assert rows[0]["checked"] == 0
    lbl_rows = fake_cli.query(f"SELECT label_id FROM item_labels WHERE item_id = '{spawn_id}'")
    assert [r["label_id"] for r in lbl_rows] == [lbl_id]


def test_do_deterministic_id(fake_cli, capsys):
    item_id = _seed_recurring_item(fake_cli)

    gsd.cmd_do(Namespace(id=item_id[:8]))
    first_spawn_id = fake_cli.sent[-1][1]["args"]["id"]

    gsd.cmd_do(Namespace(id=item_id[:8]))
    second_spawn_id = fake_cli.sent[-1][1]["args"]["id"]

    assert first_spawn_id == second_spawn_id
    assert first_spawn_id == spawned_item_id(item_id, "2026-12-14")

    active = fake_cli.query("SELECT id FROM items WHERE content = 'Weekly standup' AND checked = 0 AND is_deleted = 0")
    assert len(active) == 1


def test_do_nonrecurring_only_complete(fake_cli, capsys):
    gsd.cmd_add(Namespace(text=["Buy milk"]))
    item_id = fake_cli.query("SELECT id FROM items ORDER BY rowid DESC LIMIT 1")[0]["id"]
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_do(Namespace(id=item_id[:8]))
    out = capsys.readouterr().out

    assert len(fake_cli.sent) == 1
    assert [c["type"] for c in fake_cli.sent[0]] == ["item_complete"]
    assert "Next occurrence" not in out


def test_undo_removes_spawn(fake_cli, capsys):
    item_id = _seed_recurring_item(fake_cli)
    gsd.cmd_do(Namespace(id=item_id[:8]))
    spawn_id = fake_cli.sent[-1][1]["args"]["id"]
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_undo(Namespace(id=item_id[:8]))

    assert len(fake_cli.sent) == 1
    batch = fake_cli.sent[0]
    assert [c["type"] for c in batch] == ["item_uncomplete", "item_delete"]
    assert batch[1]["args"]["id"] == spawn_id

    orig = fake_cli.query(f"SELECT checked FROM items WHERE id = '{item_id}'")[0]
    assert orig["checked"] == 0
    spawned = fake_cli.query(f"SELECT is_deleted FROM items WHERE id = '{spawn_id}'")[0]
    assert spawned["is_deleted"] == 1


def test_add_relative_recurrence_persists_bang(fake_cli, capsys):
    gsd.cmd_add(Namespace(text=["water plants every! 3 days"], json=False, dry_run=False))
    row = fake_cli.query("SELECT content, due_string, rrule FROM items ORDER BY rowid DESC LIMIT 1")[0]
    assert row["content"] == "water plants"
    assert "!" in row["due_string"]
    assert row["rrule"] == "FREQ=DAILY;INTERVAL=3"


def test_do_relative_spawns_from_completion(fake_cli, capsys):
    fake_cli.sync_commands([{
        "type": "item_add",
        "args": {
            "id": "22222222-2222-2222-2222-222222222222",
            "content": "water plants",
            "project_id": "00000000-0000-0000-0000-000000000002",
            "priority": 4,
            "child_order": 0,
            "due_date": "2026-12-07T12:00:00",
            "due_string": "every! 3 days",
            "rrule": "FREQ=DAILY;INTERVAL=3",
            "label_ids": [],
        },
    }])
    fake_cli.sent.clear()

    gsd.cmd_do(Namespace(id="22222222", json=False))
    spawn = fake_cli.sent[-1][1]["args"]
    # Relative ('every!') recurrence spawns from now (completion time),
    # not from the stored due date.
    expected = (datetime.date.today() + datetime.timedelta(days=3)).strftime("%Y-%m-%d")
    assert spawn["due_date"] == f"{expected}T12:00:00"
    assert spawn["due_string"] == "every! 3 days"
    assert spawn["rrule"] == "FREQ=DAILY;INTERVAL=3"


def test_undo_relative_removes_spawn(fake_cli, capsys):
    item_id = "22222222-2222-2222-2222-222222222222"
    fake_cli.sync_commands([{
        "type": "item_add",
        "args": {
            "id": item_id,
            "content": "water plants",
            "project_id": "00000000-0000-0000-0000-000000000002",
            "priority": 4,
            "child_order": 0,
            "due_date": "2026-12-07T12:00:00",
            "due_string": "every! 3 days",
            "rrule": "FREQ=DAILY;INTERVAL=3",
            "label_ids": [],
        },
    }])
    gsd.cmd_do(Namespace(id=item_id[:8], json=False))
    spawn_id = fake_cli.sent[-1][1]["args"]["id"]
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_undo(Namespace(id=item_id[:8], json=False))

    batch = fake_cli.sent[0]
    assert batch[0]["type"] == "item_uncomplete"
    deletes = [c for c in batch if c["type"] == "item_delete"]
    assert len(deletes) == 1
    assert deletes[0]["args"]["id"] == spawn_id
    spawned = fake_cli.query(f"SELECT is_deleted FROM items WHERE id = '{spawn_id}'")[0]
    assert spawned["is_deleted"] == 1
    orig = fake_cli.query(f"SELECT checked FROM items WHERE id = '{item_id}'")[0]
    assert orig["checked"] == 0


def test_undo_relative_fallback_deletes_stray_spawn(fake_cli, capsys):
    """If the recomputed deterministic spawn id differs from the real spawn
    (clock drift across a day boundary), a content-based fallback lookup
    finds and deletes the real spawn."""
    item_id = "33333333-3333-3333-3333-333333333333"
    fake_cli.sync_commands([{
        "type": "item_add",
        "args": {
            "id": item_id,
            "content": "water ferns",
            "project_id": "00000000-0000-0000-0000-000000000002",
            "priority": 4,
            "child_order": 0,
            "due_date": "2026-12-07T12:00:00",
            "due_string": "every! 3 days",
            "rrule": "FREQ=DAILY;INTERVAL=3",
            "label_ids": [],
        },
    }])
    fake_cli.sent.clear()

    # Complete the item with an explicit completion time just before midnight;
    # the recomputed spawn id (from the server-stamped completed_at) will then
    # differ from the id the client-side 'do' would have used.
    fake_cli.sync_commands([
        {"type": "item_complete", "args": {"id": item_id}},
    ])
    fake_cli.conn.execute(
        "UPDATE items SET completed_at = '2026-12-07T23:59:00+00:00' WHERE id = ?",
        (item_id,),
    )
    fake_cli.conn.commit()

    # Seed the "real" spawn with a manual id (simulating the client-side do)
    stray_id = "44444444-4444-4444-4444-444444444444"
    fake_cli.sync_commands([{
        "type": "item_add",
        "args": {
            "id": stray_id,
            "content": "water ferns",
            "project_id": "00000000-0000-0000-0000-000000000002",
            "priority": 4,
            "child_order": 0,
            "due_date": "2026-12-10T12:00:00",
            "due_string": "every! 3 days",
            "rrule": "FREQ=DAILY;INTERVAL=3",
            "label_ids": [],
        },
    }])
    fake_cli.sent.clear()
    capsys.readouterr()

    gsd.cmd_undo(Namespace(id=item_id[:8], json=False))

    batch = fake_cli.sent[0]
    assert batch[0]["type"] == "item_uncomplete"
    deleted_ids = {c["args"]["id"] for c in batch if c["type"] == "item_delete"}
    # Primary deterministic-id delete is always sent (harmless on a missing id):
    # completed_at 2026-12-07 + 3 days = 2026-12-10.
    deterministic = spawned_item_id(item_id, "2026-12-10")
    assert deterministic in deleted_ids
    assert deterministic != stray_id
    # The fallback found and deleted the real spawn
    assert stray_id in deleted_ids
    assert fake_cli.query(f"SELECT is_deleted FROM items WHERE id = '{stray_id}'")[0]["is_deleted"] == 1


def test_ls_relative_rrule_shows_from_completion(fake_cli, capsys):
    from cli.commands.common import _format_rrule
    assert _format_rrule("FREQ=DAILY;INTERVAL=3", "every! 3 days") == "Every 3d (from completion)"
    assert _format_rrule("FREQ=DAILY;INTERVAL=3", "every 3 days") == "Every 3d"
    assert _format_rrule("FREQ=WEEKLY;INTERVAL=1", "every monday") == "Weekly"

    fake_cli.sync_commands([{
        "type": "item_add",
        "args": {
            "id": "55555555-5555-5555-5555-555555555555",
            "content": "water cactus",
            "project_id": "00000000-0000-0000-0000-000000000002",
            "priority": 4,
            "child_order": 0,
            "due_date": "2099-01-01T12:00:00",
            "due_string": "every! 3 days",
            "rrule": "FREQ=DAILY;INTERVAL=3",
            "label_ids": [],
        },
    }])
    capsys.readouterr()
    gsd.cmd_ls(Namespace(filter="water cactus", flat=True, json=False))
    out = capsys.readouterr().out
    assert "recurs every 3d (from completion)" in out


def test_undo_without_spawn_safe(fake_cli, capsys):
    item_id = _seed_recurring_item(fake_cli)
    # Mark completed directly without spawning a copy
    fake_cli.sync_commands([{"type": "item_complete", "args": {"id": item_id}}])
    fake_cli.sent.clear()

    gsd.cmd_undo(Namespace(id=item_id[:8]))

    assert len(fake_cli.sent) == 1
    assert [c["type"] for c in fake_cli.sent[0]] == ["item_uncomplete", "item_delete"]
    orig = fake_cli.query(f"SELECT checked FROM items WHERE id = '{item_id}'")[0]
    assert orig["checked"] == 0