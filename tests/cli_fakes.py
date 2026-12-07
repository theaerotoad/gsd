import datetime
import json
import os
import sqlite3
import time
import uuid

import server
from cli.config import Config

FALLBACK_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT
);
CREATE TABLE IF NOT EXISTS transaction_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cmd_uuid TEXT,
    table_affected TEXT,
    row_id TEXT,
    operation TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    content TEXT,
    description TEXT,
    project_id TEXT,
    section_id TEXT,
    parent_id TEXT,
    child_order INTEGER DEFAULT 0,
    priority INTEGER DEFAULT 4,
    due_date TEXT,
    due_string TEXT,
    rrule TEXT,
    checked INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0,
    is_archived INTEGER DEFAULT 0,
    added_by_uid TEXT,
    created_at TEXT,
    updated_at TEXT,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT,
    color INTEGER DEFAULT 48,
    parent_id TEXT,
    child_order INTEGER DEFAULT 0,
    added_by_uid TEXT,
    is_deleted INTEGER DEFAULT 0,
    is_shared INTEGER DEFAULT 0,
    is_favorite INTEGER DEFAULT 0,
    inbox_project INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS collaborators (
    user_id TEXT,
    project_id TEXT,
    role TEXT,
    UNIQUE(user_id, project_id)
);
CREATE TABLE IF NOT EXISTS labels (
    id TEXT PRIMARY KEY,
    name TEXT,
    color INTEGER DEFAULT 30,
    is_deleted INTEGER DEFAULT 0,
    item_order INTEGER DEFAULT 0,
    added_by_uid TEXT
);
CREATE TABLE IF NOT EXISTS item_labels (
    item_id TEXT,
    label_id TEXT,
    UNIQUE(item_id, label_id)
);
CREATE TABLE IF NOT EXISTS saved_filters (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    query TEXT NOT NULL,
    color INTEGER DEFAULT 48,
    item_order INTEGER DEFAULT 0,
    is_favorite INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0
);
"""


class FakeClient:
    """In-memory SQLite backend executing real SQL and server.process_commands."""

    def __init__(
        self,
        username="testuser",
        user_id="00000000-0000-0000-0000-000000000099",
        seed_defaults=True,
    ):
        self.username = username
        self.user_id = user_id
        self.sent = []
        self.queries = []
        self.enforce_user_id = False
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self._init_schema(seed_defaults=seed_defaults)

    def _init_schema(self, seed_defaults=True):
        cur = self.conn.cursor()
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        schema_path = os.path.join(repo_root, "schema.sql")

        if os.path.exists(schema_path):
            with open(schema_path, "r") as f:
                cur.executescript(f.read())
        else:
            cur.executescript(FALLBACK_SCHEMA)

        self._ensure_migrations(cur)

        cur.execute(
            "INSERT OR IGNORE INTO users (id, username) VALUES (?, ?)",
            (self.user_id, self.username),
        )

        if seed_defaults:
            sys_projects = [
                ("00000000-0000-0000-0000-000000000000", "Inbox", 48, 1),
                ("00000000-0000-0000-0000-000000000001", "Personal", 48, 0),
                ("00000000-0000-0000-0000-000000000002", "Work", 49, 0),
            ]
            for p_id, p_name, p_color, is_inbox in sys_projects:
                cur.execute(
                    "INSERT OR IGNORE INTO projects (id, name, color, inbox_project, is_deleted) VALUES (?, ?, ?, ?, 0)",
                    (p_id, p_name, p_color, is_inbox),
                )
                cur.execute(
                    "UPDATE projects SET inbox_project = ? WHERE id = ?",
                    (is_inbox, p_id),
                )

            sys_labels = [
                ("00000000-0000-0000-0000-000000000010", "calls", 30),
                ("00000000-0000-0000-0000-000000000011", "errands", 31),
                ("00000000-0000-0000-0000-000000000012", "urgent", 32),
            ]
            for l_id, l_name, l_color in sys_labels:
                cur.execute(
                    "INSERT OR IGNORE INTO labels (id, name, color, is_deleted) VALUES (?, ?, ?, 0)",
                    (l_id, l_name, l_color),
                )

        self.conn.commit()

    def _ensure_migrations(self, cur):
        def has_col(table, col):
            cur.execute(f"PRAGMA table_info('{table}')")
            return any(row[1] == col for row in cur.fetchall())

        if not has_col("projects", "parent_id"):
            cur.execute("ALTER TABLE projects ADD COLUMN parent_id TEXT")
        if not has_col("projects", "child_order"):
            cur.execute("ALTER TABLE projects ADD COLUMN child_order INTEGER DEFAULT 0")
        if not has_col("projects", "added_by_uid"):
            cur.execute("ALTER TABLE projects ADD COLUMN added_by_uid TEXT")
        if not has_col("projects", "inbox_project"):
            cur.execute("ALTER TABLE projects ADD COLUMN inbox_project INTEGER DEFAULT 0")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS saved_filters (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                query TEXT NOT NULL,
                color INTEGER DEFAULT 48,
                item_order INTEGER DEFAULT 0,
                is_favorite INTEGER DEFAULT 0,
                is_deleted INTEGER DEFAULT 0
            )
            """
        )

        if not has_col("items", "completed_at"):
            cur.execute("ALTER TABLE items ADD COLUMN completed_at TEXT")
        if not has_col("items", "is_archived"):
            cur.execute("ALTER TABLE items ADD COLUMN is_archived INTEGER DEFAULT 0")
        if not has_col("items", "updated_at"):
            cur.execute("ALTER TABLE items ADD COLUMN updated_at TEXT")
            cur.execute("UPDATE items SET updated_at = created_at")
        if not has_col("items", "description"):
            cur.execute("ALTER TABLE items ADD COLUMN description TEXT")

        if not has_col("labels", "item_order"):
            cur.execute("ALTER TABLE labels ADD COLUMN item_order INTEGER DEFAULT 0")

        if not has_col("labels", "added_by_uid"):
            cur.execute("ALTER TABLE labels ADD COLUMN added_by_uid TEXT")

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None

    def login(self):
        return self.user_id

    def query(self, sql_query):
        self.queries.append(sql_query)
        if self.enforce_user_id and self.user_id not in sql_query:
            raise RuntimeError(f"403 Security violation: query missing user_id '{self.user_id}'")
        cur = self.conn.cursor()
        cur.execute(sql_query)
        return [dict(row) for row in cur.fetchall()]

    def fetch_metadata(self):
        delta = server.get_delta(self.conn, 0, self.user_id)
        projects = [u for u in delta["updates"] if u.get("type") == "project"]
        labels = [u for u in delta["updates"] if u.get("type") == "label"]
        metadata = {"projects": projects, "labels": labels}

        cache_file = Config.CACHE_FILE
        cache_dir = os.path.dirname(cache_file)
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
        with open(cache_file, "w") as f:
            json.dump(metadata, f)

        return metadata

    def get_cached_metadata(self, force_refresh=False):
        cache_file = Config.CACHE_FILE
        if not force_refresh and os.path.exists(cache_file):
            age = time.time() - os.path.getmtime(cache_file)
            if age < 600:
                try:
                    with open(cache_file, "r") as f:
                        return json.load(f)
                except Exception:
                    pass
        return self.fetch_metadata()

    def sync_commands(self, commands):
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        enriched = []
        for cmd in commands:
            c = dict(cmd)
            c.setdefault("uuid", str(uuid.uuid4()))
            c.setdefault("created_at", now_iso)
            enriched.append(c)

        processed = server.process_commands(self.conn, enriched, self.user_id)
        self.sent.append(enriched)
        return {"status": "ok", "processed": processed}

    def add_project(self, name, parent_id=None, proj_id=None, child_order=0):
        """Directly seed a project into the DB without recording in self.sent."""
        pid = proj_id or str(uuid.uuid4())
        cur = self.conn.cursor()
        cur.execute(
            """
            INSERT INTO projects (id, name, color, parent_id, child_order, added_by_uid, is_deleted)
            VALUES (?, ?, 48, ?, ?, ?, 0)
            """,
            (pid, name, parent_id, child_order, self.user_id),
        )
        cur.execute(
            "INSERT OR IGNORE INTO collaborators (user_id, project_id, role) VALUES (?, ?, 'writer')",
            (self.user_id, pid),
        )
        self.conn.commit()
        return pid

    def add_label(self, name, label_id=None, item_order=0, added_by_uid=None):
        """Directly seed a label into the DB without recording in self.sent.

        added_by_uid defaults to the seeding client's own user id (per-user
        scoping); pass added_by_uid=None explicitly... it still stamps the
        owner. Pass added_by_uid='' or a raw SQL insert for legacy rows.
        """
        lid = label_id or str(uuid.uuid4())
        owner = self.user_id if added_by_uid is None else added_by_uid
        cur = self.conn.cursor()
        cur.execute(
            "INSERT INTO labels (id, name, color, is_deleted, item_order, added_by_uid) VALUES (?, ?, 30, 0, ?, ?)",
            (lid, name, item_order, owner),
        )
        self.conn.commit()
        return lid