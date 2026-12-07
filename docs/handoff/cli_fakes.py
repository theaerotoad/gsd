
import os, sqlite3, uuid
import server

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(server.__file__)), "schema.sql")
INBOX_ID = "00000000-0000-0000-0000-000000000000"
USER_ID = "11111111-2222-3333-4444-555555555555"

class FakeBackendError(Exception):
    """Raised where the real ApiClient would raise requests.HTTPError (HTTP 400)."""

class FakeClient:
    """Drop-in replacement for cli.api_client.ApiClient backed by an in-memory SQLite DB.
    query() runs the CLI's raw SQL for real; sync_commands() uses the real server.process_commands."""
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        with open(SCHEMA_PATH) as f:
            self.conn.executescript(f.read())
        # schema.sql predates the LWW migration in server.init_db(); apply it here too.
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(items)")]
        if "updated_at" not in cols:
            self.conn.execute("ALTER TABLE items ADD COLUMN updated_at TEXT")
        self.conn.execute("INSERT INTO users (id, username) VALUES (?, 'tester')", (USER_ID,))
        self.conn.execute("INSERT INTO projects (id, name, inbox_project, is_deleted) VALUES (?, 'Inbox', 1, 0)", (INBOX_ID,))
        self.conn.commit()
        self.user_id = USER_ID
        self.username = "tester"
        self.sent = []            # every batch passed to sync_commands, in order

    # --- ApiClient interface ---
    def login(self):
        return USER_ID

    def query(self, sql_query):
        if USER_ID not in sql_query:     # same rule as server.py /api/query
            return {"error": "Security violation"}
        try:
            return [dict(r) for r in self.conn.execute(sql_query).fetchall()]
        except sqlite3.Error as e:
            raise FakeBackendError(f"400 Client Error: {e}")

    def fetch_metadata(self):
        projects = [dict(r, type="project") for r in self.conn.execute("SELECT * FROM projects WHERE is_deleted = 0")]
        labels = [dict(r, type="label") for r in self.conn.execute("SELECT * FROM labels WHERE is_deleted = 0")]
        return {"projects": projects, "labels": labels, "saved_filters": []}

    def get_cached_metadata(self, force_refresh=False):
        return self.fetch_metadata()

    def sync_commands(self, commands):
        for c in commands:
            c.setdefault("uuid", str(uuid.uuid4()))
        self.sent.append(commands)
        server.process_commands(self.conn, commands, USER_ID)
        return {"status": "ok"}

    # --- test helpers ---
    def add_project(self, name, parent_id=None, pid=None):
        pid = pid or str(uuid.uuid4())
        self.conn.execute("INSERT INTO projects (id, name, parent_id, is_deleted, added_by_uid) VALUES (?, ?, ?, 0, ?)", (pid, name, parent_id, USER_ID))
        self.conn.execute("INSERT INTO collaborators (user_id, project_id, role) VALUES (?, ?, 'writer')", (USER_ID, pid))
        self.conn.commit()
        return pid

    def add_label(self, name, lid=None):
        lid = lid or str(uuid.uuid4())
        self.conn.execute("INSERT INTO labels (id, name, is_deleted) VALUES (?, ?, 0)", (lid, name))
        self.conn.commit()
        return lid

    def add_item(self, content, project_id=INBOX_ID, iid=None, **cols):
        iid = iid or str(uuid.uuid4())
        row = {"id": iid, "content": content, "project_id": project_id, "priority": 4,
               "checked": 0, "is_deleted": 0, "is_archived": 0, "added_by_uid": USER_ID}
        row.update(cols)
        keys = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        self.conn.execute(f"INSERT INTO items ({keys}) VALUES ({marks})", list(row.values()))
        self.conn.commit()
        return iid

    def item(self, iid):
        r = self.conn.execute("SELECT * FROM items WHERE id = ?", (iid,)).fetchone()
        return dict(r) if r else None

    def items(self, where="1=1"):
        return [dict(r) for r in self.conn.execute(f"SELECT * FROM items WHERE {where}")]

    def projects(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM projects WHERE is_deleted = 0")]

    def sent_types(self):
        return [c["type"] for batch in self.sent for c in batch]
