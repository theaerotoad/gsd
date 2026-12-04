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