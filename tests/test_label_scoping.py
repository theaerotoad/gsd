"""Per-user label/context scoping — server-side contract tests.

Ownership model:
- labels.added_by_uid TEXT (NULL for legacy rows).
- Visible to U iff added_by_uid IS NULL/'' OR == U.
- Mutable/deletable by U iff added_by_uid is NULL/'' OR == U, or it is a
  system seed (id starts with '00000000-0000-0000-0000-').
"""
import datetime
import sqlite3
import uuid

import pytest

from tests.cli_fakes import FakeClient


USER_A = "11111111-0000-0000-0000-00000000000a"
USER_B = "22222222-0000-0000-0000-00000000000b"


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _sync(client, commands):
    for c in commands:
        c.setdefault("uuid", str(uuid.uuid4()))
        c.setdefault("created_at", _now())
    client.sent.append([dict(c) for c in commands])
    import server
    return server.process_commands(client.conn, commands, client.user_id)


# ---------------------------------------------------------------- fixtures


@pytest.fixture
def two_users():
    """Two FakeClients sharing one in-memory DB (simulating one server)."""
    a = FakeClient(username="alice", user_id=USER_A)
    # B reuses A's connection so both act on the same database
    b = FakeClient(username="bob", user_id=USER_B, seed_defaults=False)
    b.conn.close()
    b.conn = a.conn
    a.conn.execute("INSERT OR IGNORE INTO users (id, username) VALUES (?, ?)", (USER_B, "bob"))
    a.conn.commit()
    return a, b


# ---------------------------------------------------------------- tests


def test_label_add_stamps_owner_and_excludes_other_user(two_users):
    a, b = two_users
    lid = str(uuid.uuid4())
    _sync(a, [{"type": "label_add", "args": {"id": lid, "name": "zqown"}}])

    row = a.query(f"SELECT added_by_uid FROM labels WHERE id = '{lid}'")[0]
    assert row["added_by_uid"] == USER_A

    # A's full sync includes it; B's does not.
    import server
    delta_a = server.get_delta(a.conn, 0, USER_A)
    labels_a = [u for u in delta_a["updates"] if u.get("type") == "label"]
    assert any(l["id"] == lid for l in labels_a)

    delta_b = server.get_delta(a.conn, 0, USER_B)
    labels_b = [u for u in delta_b["updates"] if u.get("type") == "label"]
    assert not any(l["id"] == lid for l in labels_b)


def test_label_update_not_owner_skipped(two_users):
    a, b = two_users
    lid = str(uuid.uuid4())
    _sync(a, [{"type": "label_add", "args": {"id": lid, "name": "zqown"}}])

    # B tries to rename A's label; must be skipped.
    _sync(b, [{"type": "label_update", "args": {"id": lid, "name": "hacked"}}])

    row = a.query(f"SELECT name FROM labels WHERE id = '{lid}'")[0]
    assert row["name"] == "zqown"

    log = a.query(f"SELECT operation FROM transaction_log WHERE table_affected = 'labels' AND row_id = '{lid}'")
    assert any(r["operation"] == "SKIP_NOT_OWNER" for r in log)


def test_label_delete_not_owner_skipped(two_users):
    a, b = two_users
    lid = str(uuid.uuid4())
    _sync(a, [{"type": "label_add", "args": {"id": lid, "name": "zqown"}}])

    _sync(b, [{"type": "label_delete", "args": {"id": lid}}])

    row = a.query(f"SELECT is_deleted FROM labels WHERE id = '{lid}'")[0]
    assert row["is_deleted"] == 0


def test_batch_continues_after_not_owner_skip(two_users):
    a, b = two_users
    lid = str(uuid.uuid4())
    _sync(a, [{"type": "label_add", "args": {"id": lid, "name": "zqown"}}])

    b_other = str(uuid.uuid4())
    _sync(b, [
        {"type": "label_update", "args": {"id": lid, "name": "hacked"}},
        {"type": "label_add", "args": {"id": b_other, "name": "bonly"}},
    ])

    # B's own label was still created despite the skipped command before it.
    row = b.query(f"SELECT added_by_uid FROM labels WHERE id = '{b_other}'")[0]
    assert row["added_by_uid"] == USER_B


def test_system_seed_mutable_by_any_user(two_users):
    a, b = two_users
    seed = "00000000-0000-0000-0000-000000000012"  # 'urgent'
    _sync(b, [{"type": "label_update", "args": {"id": seed, "name": "URGENT"}}])
    row = a.query(f"SELECT name FROM labels WHERE id = '{seed}'")[0]
    assert row["name"] == "URGENT"


def test_legacy_null_owner_visible_and_mutable(two_users):
    a, b = two_users
    legacy_id = str(uuid.uuid4())
    a.conn.execute(
        "INSERT INTO labels (id, name, color, is_deleted) VALUES (?, 'legacy', 30, 0)",
        (legacy_id,),
    )
    a.conn.commit()

    import server
    for uid in (USER_A, USER_B):
        delta = server.get_delta(a.conn, 0, uid)
        labels = [u for u in delta["updates"] if u.get("type") == "label"]
        assert any(l["id"] == legacy_id for l in labels), f"legacy label not visible to {uid}"

    # Mutable by B (grandfathered)
    _sync(b, [{"type": "label_update", "args": {"id": legacy_id, "name": "legacy2"}}])
    row = a.query(f"SELECT name FROM labels WHERE id = '{legacy_id}'")[0]
    assert row["name"] == "legacy2"


def test_delta_sync_hides_other_users_label_change(two_users):
    a, b = two_users
    lid = str(uuid.uuid4())
    _sync(a, [{"type": "label_add", "args": {"id": lid, "name": "zqown"}}])

    import server
    token_b = server.get_delta(a.conn, 0, USER_B)["sync_token"]

    _sync(a, [{"type": "label_update", "args": {"id": lid, "name": "zqown2"}}])

    delta_b = server.get_delta(a.conn, token_b, USER_B)
    assert not any(u.get("type") == "label" and u.get("id") == lid for u in delta_b["updates"])
    assert not any(d.get("id") == lid for d in delta_b["deletes"])


def test_fresh_db_has_added_by_uid_column(tmp_path):
    import os
    from server import CONFIG, init_db

    db_path = str(tmp_path / "fresh.db")
    schema_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "schema.sql"))
    orig = dict(DB_PATH=CONFIG['DB_PATH'], DATA_DIR=CONFIG['DATA_DIR'], SCHEMA_PATH=CONFIG['SCHEMA_PATH'])
    CONFIG['DB_PATH'] = db_path
    CONFIG['DATA_DIR'] = str(tmp_path)
    CONFIG['SCHEMA_PATH'] = schema_path
    try:
        init_db()
        conn = sqlite3.connect(db_path)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(labels)")]
        conn.close()
        assert "added_by_uid" in cols
    finally:
        CONFIG.update(orig)


def test_old_shape_db_gains_added_by_uid_via_migration(tmp_path):
    import os
    import sqlite3
    from server import CONFIG, init_db

    db_path = str(tmp_path / "old.db")
    schema_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "schema.sql"))
    # Pre-create an old-shape database WITHOUT added_by_uid on labels.
    # Uses the full current schema (minus the column) so unrelated migration
    # statements don't abort the migration block before it reaches labels.
    with open(schema_path) as f:
        schema = f.read().replace("    is_deleted INTEGER DEFAULT 0,\n    added_by_uid TEXT\n);",
                                  "    is_deleted INTEGER DEFAULT 0\n);")
    conn = sqlite3.connect(db_path)
    conn.executescript(schema)
    conn.execute("INSERT INTO labels (id, name) VALUES ('legacy-1', 'oldlabel')")
    conn.commit()
    conn.close()

    orig = dict(DB_PATH=CONFIG['DB_PATH'], DATA_DIR=CONFIG['DATA_DIR'], SCHEMA_PATH=CONFIG['SCHEMA_PATH'])
    CONFIG['DB_PATH'] = db_path
    CONFIG['DATA_DIR'] = str(tmp_path)
    CONFIG['SCHEMA_PATH'] = schema_path
    try:
        init_db()
        conn = sqlite3.connect(db_path)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(labels)")]
        row = conn.execute("SELECT added_by_uid FROM labels WHERE id = 'legacy-1'").fetchone()
        conn.close()
        assert "added_by_uid" in cols
        # Legacy row stays NULL (grandfathered, not backfilled)
        assert row[0] is None
    finally:
        CONFIG.update(orig)


def test_same_name_allowed_for_two_users(two_users):
    a, b = two_users
    lid_a = str(uuid.uuid4())
    lid_b = str(uuid.uuid4())
    _sync(a, [{"type": "label_add", "args": {"id": lid_a, "name": "urgent"}}])
    _sync(b, [{"type": "label_add", "args": {"id": lid_b, "name": "urgent"}}])

    import server
    labels_a = [u for u in server.get_delta(a.conn, 0, USER_A)["updates"] if u.get("type") == "label"]
    labels_b = [u for u in server.get_delta(a.conn, 0, USER_B)["updates"] if u.get("type") == "label"]
    # A sees own 'urgent' + legacy seeds, but not B's
    assert lid_a in [l["id"] for l in labels_a]
    assert lid_b not in [l["id"] for l in labels_a]
    assert lid_b in [l["id"] for l in labels_b]
    assert lid_a not in [l["id"] for l in labels_b]