import argparse
import os
import sqlite3
import sys
import uuid
import datetime
import queue
import time
import requests
from flask import Flask, request, jsonify, send_from_directory, Response

# Global configuration placeholders
CONFIG = {
    'HOST': '0.0.0.0',
    'PORT': 8001,
    'APP_DIR': '.',
    'DATA_DIR': 'data',
    'DB_PATH': 'data/master.db',
    'SCHEMA_PATH': 'schema.sql',
    'PUBLIC_DIR': 'public'
}

app = Flask(__name__)

# --- SSE INFRASTRUCTURE ---
# List of active queues for connected clients
sse_subscriptions = []

def notify_clients():
    """Put a signal into every active client queue."""
    # Iterate over a copy to avoid modification issues
    count = 0
    for q in list(sse_subscriptions):
        try:
            q.put_nowait('update')
            count += 1
        except queue.Full:
            pass # Client is lagging or disconnected, skip
    # print(f"Notified {count} clients of update")

# --- UTILS ---

def get_db_connection():
    conn = sqlite3.connect(CONFIG['DB_PATH'])
    conn.row_factory = sqlite3.Row
    return conn

def get_ro_db_connection():
    """Returns a strictly Read-Only connection to the SQLite database."""
    db_path = os.path.abspath(CONFIG['DB_PATH'])
    if os.name == 'nt':
        db_path = db_path.replace('\\', '/')
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    if not os.path.exists(CONFIG['SCHEMA_PATH']):
        print(f"Error: Schema file not found at {CONFIG['SCHEMA_PATH']}")
        sys.exit(1)
    
    if not os.path.exists(CONFIG['DATA_DIR']):
        os.makedirs(CONFIG['DATA_DIR'])

    db_exists = os.path.exists(CONFIG['DB_PATH'])
    conn = get_db_connection()
    cursor = conn.cursor()

    if not db_exists:
        with open(CONFIG['SCHEMA_PATH'], 'r') as f:
            cursor.executescript(f.read())
            conn.commit()
            print("Database initialized.")
    
    # Migrations (idempotent checks)
    try:
        # Phase 1 Migration: Projects
        cursor.execute("SELECT count(*) FROM pragma_table_info('projects') WHERE name='parent_id'")
        if cursor.fetchone()[0] == 0:
            print("Migrating: Adding parent_id/child_order/added_by_uid to projects")
            cursor.execute("ALTER TABLE projects ADD COLUMN parent_id TEXT")
            cursor.execute("ALTER TABLE projects ADD COLUMN child_order INTEGER DEFAULT 0")
            cursor.execute("ALTER TABLE projects ADD COLUMN added_by_uid TEXT")
            conn.commit()
            
        cursor.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='saved_filters'")
        if cursor.fetchone()[0] == 0:
             print("Migrating: Creating saved_filters table")
             cursor.execute("""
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
             """)
             conn.commit()

        # Phase 2 Migration: Archival & Completion Timestamp
        cursor.execute("SELECT count(*) FROM pragma_table_info('items') WHERE name='completed_at'")
        if cursor.fetchone()[0] == 0:
            print("Migrating: Adding completed_at and is_archived to items")
            cursor.execute("ALTER TABLE items ADD COLUMN completed_at TEXT")
            cursor.execute("ALTER TABLE items ADD COLUMN is_archived INTEGER DEFAULT 0")
            conn.commit()

        # Phase 3 Migration: Label Ordering
        cursor.execute("SELECT count(*) FROM pragma_table_info('labels') WHERE name='item_order'")
        if cursor.fetchone()[0] == 0:
            print("Migrating: Adding item_order to labels")
            cursor.execute("ALTER TABLE labels ADD COLUMN item_order INTEGER DEFAULT 0")
            conn.commit()

        # Phase 3b Migration: Label Ownership (NULL = legacy, visible to all)
        cursor.execute("SELECT count(*) FROM pragma_table_info('labels') WHERE name='added_by_uid'")
        if cursor.fetchone()[0] == 0:
            print("Migrating: Adding added_by_uid to labels")
            cursor.execute("ALTER TABLE labels ADD COLUMN added_by_uid TEXT")
            conn.commit()

        # Phase 4 Migration: LWW Resolution
        cursor.execute("SELECT count(*) FROM pragma_table_info('items') WHERE name='updated_at'")
        if cursor.fetchone()[0] == 0:
            print("Migrating: Adding updated_at for Last-Write-Wins (LWW)")
            cursor.execute("ALTER TABLE items ADD COLUMN updated_at TEXT")
            cursor.execute("UPDATE items SET updated_at = created_at")
            conn.commit()

        # Phase 5: Global Seeding (Ensures API queries work before user edits)
        sys_projects = [
            ('00000000-0000-0000-0000-000000000000', 'Inbox', 48, 1),
            ('00000000-0000-0000-0000-000000000001', 'Personal', 48, 0),
            ('00000000-0000-0000-0000-000000000002', 'Work', 49, 0)
        ]
        for p_id, p_name, p_color, is_inbox in sys_projects:
            cursor.execute("INSERT OR IGNORE INTO projects (id, name, color, inbox_project, is_deleted) VALUES (?, ?, ?, ?, 0)", (p_id, p_name, p_color, is_inbox))
            # Force update in case it was already inserted without the flag
            cursor.execute("UPDATE projects SET inbox_project = ? WHERE id = ?", (is_inbox, p_id))

        sys_labels = [
            ('00000000-0000-0000-0000-000000000010', 'calls', 30),
            ('00000000-0000-0000-0000-000000000011', 'errands', 31),
            ('00000000-0000-0000-0000-000000000012', 'urgent', 32)
        ]
        for l_id, l_name, l_color in sys_labels:
            cursor.execute("INSERT OR IGNORE INTO labels (id, name, color, is_deleted) VALUES (?, ?, ?, 0)", (l_id, l_name, l_color))
        conn.commit()

    except Exception as e:
        print(f"Migration/Seeding error: {e}")
    
    # Startup check: warn (only) if any user rows differ merely by case.
    try:
        check_conn = get_db_connection()
        cc = check_conn.cursor()
        cc.execute("""
            SELECT LOWER(username) AS lname, COUNT(*) AS c
            FROM users
            GROUP BY LOWER(username)
            HAVING COUNT(*) > 1
        """)
        for row in cc.fetchall():
            print(f"WARNING: {row['c']} user rows differ only by case (e.g. '{row['lname']}'). "
                  "This splits data between accounts. Please merge manually; not auto-merged.")
        check_conn.close()
    except Exception as e:
        print(f"Username case-collision check skipped: {e}")

# --- MIDDLEWARE ---

@app.after_request
def add_headers(response):
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
    # Don't cache API responses
    if request.path.startswith('/api'):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return response

# --- ROUTES ---

@app.route('/')
def serve_index():
    return send_from_directory(CONFIG['PUBLIC_DIR'], 'index.html')

@app.route('/<path:path>')
def serve_static(path):
    return send_from_directory(CONFIG['PUBLIC_DIR'], path)

@app.route('/api/query', methods=['POST'])
def query_db():
    """
    Execute read-only queries against the database (used by MCP).
    Strictly enforces multi-user isolation and uses a read-only SQLite connection.
    """
    data = request.get_json()
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400
        
    username = data.get('username')
    if not username:
        return jsonify({"error": "Username required"}), 400
        
    # Normalize for case-insensitive lookup
    lookup_username = username.strip().lower()
    preset = data.get('preset')
    target_name = data.get('target_name')
    sql_query = data.get('sql_query')
    
    conn = get_ro_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE LOWER(username) = ?", (lookup_username,))
        row = cursor.fetchone()
        if not row:
            return jsonify({"error": f"User '{username}' not found."}), 404
        
        user_id = row['id']
        # Highly resilient access clause (safely includes legacy items missing an owner)
        access_clause = f"(added_by_uid = '{user_id}' OR IFNULL(added_by_uid, '') = '' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))"
        
        if preset:
            preset = preset.lower()
            params = []
            base_sql = f"SELECT * FROM items WHERE IFNULL(is_deleted, 0) = 0 AND {access_clause}"
            active_only = "AND IFNULL(is_archived, 0) = 0"
            
            if preset == 'today':
                sql = f"{base_sql} {active_only} AND IFNULL(checked, 0) = 0 AND date(due_date) = date('now', 'localtime')"
            elif preset == 'inbox':
                sql = f"{base_sql} {active_only} AND IFNULL(checked, 0) = 0 AND (IFNULL(project_id, '') IN ('', 'inbox', 'null', 'None', '0', 'undefined', '00000000-0000-0000-0000-000000000000') OR project_id IN (SELECT id FROM projects WHERE inbox_project = 1))"
            elif preset == 'overdue':
                sql = f"{base_sql} {active_only} AND IFNULL(checked, 0) = 0 AND date(due_date) < date('now', 'localtime') AND date(due_date) IS NOT NULL"
            elif preset == 'due_next_week':
                sql = f"{base_sql} {active_only} AND IFNULL(checked, 0) = 0 AND date(due_date) BETWEEN date('now', 'localtime') AND date('now', '+7 days', 'localtime')"
            elif preset == 'completed_last_week':
                sql = f"{base_sql} AND IFNULL(checked, 0) = 1 AND datetime(completed_at) >= datetime('now', '-7 days', 'localtime')"
            elif preset == 'by_project':
                if not target_name:
                    return jsonify({"error": "'target_name' is required for the 'by_project' preset."}), 400
                sql = f"{base_sql} {active_only} AND IFNULL(checked, 0) = 0 AND project_id IN (SELECT id FROM projects WHERE name LIKE ?)"
                params.append(f"%{target_name}%")
            elif preset == 'by_context':
                if not target_name:
                    return jsonify({"error": "'target_name' is required for the 'by_context' preset."}), 400
                sql = f"{base_sql} {active_only} AND IFNULL(checked, 0) = 0 AND id IN (SELECT item_id FROM item_labels JOIN labels ON labels.id = item_labels.label_id WHERE labels.name LIKE ?)"
                params.append(f"%{target_name}%")
            elif preset == 'shared':
                sql = f"{base_sql} {active_only} AND project_id IN (SELECT project_id FROM collaborators WHERE user_id = ?)"
                params.append(user_id)
            elif preset == 'user_filters':
                sql = f"SELECT name, query FROM saved_filters WHERE user_id = ? AND IFNULL(is_deleted, 0) = 0"
                params.append(user_id)
            else:
                return jsonify({"error": f"Unknown preset '{preset}'"}), 400
                
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            return jsonify([dict(r) for r in rows])
            
        elif sql_query:
            # Raw SQL fallback execution
            if user_id not in sql_query:
                return jsonify({"error": f"Security violation. Your raw SQL query MUST include the user's ID ('{user_id}') to prevent accessing other users' data."}), 403
            
            cursor.execute(sql_query)
            rows = cursor.fetchall()
            return jsonify([dict(r) for r in rows])
        
        else:
            return jsonify({"error": "Must provide either 'preset' or 'sql_query'."}), 400
            
    except sqlite3.Error as e:
        return jsonify({"error": f"Database Execution Error: {e}"}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@app.route('/api/schema', methods=['GET'])
def get_schema():
    try:
        with open(CONFIG['SCHEMA_PATH'], 'r') as f:
            content = f.read()
        return Response(content, mimetype='text/plain')
    except FileNotFoundError:
        return jsonify({"error": "Schema file not found"}), 404

@app.route('/api/login', methods=['POST'])
def login():
    data = request.get_json()
    raw_username = data.get('username')

    if not raw_username:
        return jsonify({"error": "Username required"}), 400
        
    # Keep original case for display, but use lower for case-insensitive lookup
    original_username = raw_username.strip()
    lookup_username = original_username.lower()

    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        cursor.execute("SELECT id, username FROM users WHERE LOWER(username) = ?", (lookup_username,))
        row = cursor.fetchone()
        
        if row:
            user_id = row['id']
            # Return the originally saved case from the database
            display_username = row['username']
        else:
            user_id = str(uuid.uuid4())
            display_username = original_username
            cursor.execute("INSERT INTO users (id, username) VALUES (?, ?)", (user_id, display_username))
            conn.commit()
        
        return jsonify({"user_id": user_id, "username": display_username})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@app.route('/api/events')
def events():
    """
    Server-Sent Events (SSE) endpoint.
    Streams 'ping' (heartbeat) and 'update' (db changed) events.
    """
    def stream():
        q = queue.Queue(maxsize=5)
        sse_subscriptions.append(q)
        
        # Send initial connection confirmation
        yield "data: connected\n\n"
        
        try:
            while True:
                try:
                    # Wait for an update signal or timeout for heartbeat
                    msg = q.get(timeout=15) 
                    yield f"data: {msg}\n\n"
                except queue.Empty:
                    yield "data: ping\n\n"
        except GeneratorExit:
            # Client disconnected
            pass
        finally:
            if q in sse_subscriptions:
                sse_subscriptions.remove(q)

    return Response(stream(), mimetype='text/event-stream')

@app.route('/api/sync', methods=['POST'])
def sync():
    payload = request.get_json()
    if not payload:
        return jsonify({"error": "Invalid JSON"}), 400

    commands = payload.get('commands', [])
    client_token = int(payload.get('sync_token') or 0)
    user_id = payload.get('user_id')

    conn = get_db_connection()
    try:
        processed_ids = process_commands(conn, commands, user_id)
        delta = get_delta(conn, client_token, user_id)
        
        # If any commands were processed, notify other clients
        if processed_ids:
            notify_clients()

        response_data = {
            "status": "ok",
            "processed": processed_ids,
            "sync_token": delta['sync_token'],
            "updates": delta['updates'],
            "deletes": delta['deletes']
        }
        return jsonify(response_data)
    except Exception as e:
        print(f"Sync Error: {e}")
        return jsonify({"error": f"Internal Server Error: {e}"}), 500
    finally:
        conn.close()

@app.route('/api/transcribe', methods=['POST'])
def proxy_transcribe():
    if 'file' not in request.files:
        return jsonify({"error": "No audio file provided"}), 400

    target_endpoint = request.form.get('endpoint')
    if not target_endpoint:
        return jsonify({"error": "No target endpoint configured"}), 400

    audio_file = request.files['file']
    
    # Pass along the rest of the form data to the target endpoint
    payload = {k: v for k, v in request.form.items() if k != 'endpoint'}
    
    try:
        # Read the file into memory so 'requests' knows the exact Content-Length.
        # Passing the stream directly forces 'Transfer-Encoding: chunked', 
        # which many simple local AI servers reject with a 400 Bad Request.
        files = {'file': (audio_file.filename, audio_file.read(), audio_file.mimetype)}
        resp = requests.post(target_endpoint, data=payload, files=files, timeout=30)
        resp.raise_for_status()
        return jsonify(resp.json())
    except requests.RequestException as e:
        error_msg = str(e)
        if e.response is not None:
            error_msg += f" | Server Reply: {e.response.text}"
        print(f"Proxy Transcription Error: {error_msg}")
        return jsonify({"error": error_msg}), 502

# --- SYNC LOGIC ---

def process_commands(conn, commands, user_id):
    cursor = conn.cursor()
    processed_ids = []
    
    try:
        for cmd in commands:
            cmd_uuid = cmd.get('uuid')
            cmd_type = cmd.get('type')
            args = cmd.get('args', {})
            temp_id = cmd.get('temp_id')
            
            # Idempotency Check
            cursor.execute("SELECT id FROM transaction_log WHERE cmd_uuid = ?", (cmd_uuid,))
            if cursor.fetchone():
                processed_ids.append(cmd_uuid)
                continue
            
            # --- SIMPLE LAST-WRITE-WINS (LWW) ---
            cmd_time = cmd.get('created_at')
            if cmd_type.startswith('item_') and cmd_type != 'item_add' and cmd_time:
                item_id = args.get('id')
                if item_id:
                    cursor.execute("SELECT updated_at FROM items WHERE id = ?", (item_id,))
                    existing = cursor.fetchone()
                    if existing and existing['updated_at'] and cmd_time < existing['updated_at']:
                        # Stale update detected! Skip processing to protect newer data.
                        cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'SKIP_STALE')", (cmd_uuid, item_id))
                        processed_ids.append(cmd_uuid)
                        continue

            # --- ITEM COMMANDS ---
            if cmd_type == 'item_add':
                item_id = args.get('id', temp_id)
                cursor.execute("""
                    INSERT OR IGNORE INTO items (
                        id, content, project_id, section_id, parent_id, child_order,
                        priority, due_date, due_string, rrule,
                        checked, is_deleted, is_archived, added_by_uid, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, CURRENT_TIMESTAMP, ?)
                """, (item_id, args.get('content'), args.get('project_id'), args.get('section_id'), 
                      args.get('parent_id'), args.get('child_order', 0), args.get('priority', 4), 
                      args.get('due_date'), args.get('due_string'), args.get('rrule'), user_id, cmd_time))
                
                for lbl_id in args.get('label_ids', []):
                    cursor.execute("INSERT OR IGNORE INTO item_labels (item_id, label_id) VALUES (?, ?)", (item_id, lbl_id))

                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'INSERT')", (cmd_uuid, item_id))

            elif cmd_type == 'item_update':
                item_id = args.get('id')
                allowed = ['content', 'description', 'due_date', 'due_string', 'rrule', 'priority', 'project_id', 'section_id', 'parent_id', 'child_order', 'checked', 'is_deleted', 'is_archived', 'completed_at']
                updates = []
                params = []
                for f in allowed:
                    if f in args:
                        updates.append(f"{f} = ?")
                        params.append(args[f])
                
                if updates and item_id:
                    updates.append("updated_at = ?")
                    params.append(cmd_time or datetime.datetime.now(datetime.timezone.utc).isoformat())
                    params.append(item_id)
                    cursor.execute(f"UPDATE items SET {', '.join(updates)} WHERE id = ?", params)
                
                if 'label_ids' in args and item_id:
                    cursor.execute("DELETE FROM item_labels WHERE item_id = ?", (item_id,))
                    for lbl_id in args['label_ids']:
                        cursor.execute("INSERT OR IGNORE INTO item_labels (item_id, label_id) VALUES (?, ?)", (item_id, lbl_id))

                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'UPDATE')", (cmd_uuid, item_id))

            elif cmd_type == 'item_complete':
                item_id = args.get('id')
                completed_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
                cursor.execute("UPDATE items SET checked = 1, completed_at = ?, updated_at = ? WHERE id = ?", (completed_at, cmd_time, item_id))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'UPDATE')", (cmd_uuid, item_id))

            elif cmd_type == 'item_uncomplete':
                item_id = args.get('id')
                cursor.execute("UPDATE items SET checked = 0, completed_at = NULL, updated_at = ? WHERE id = ?", (cmd_time, item_id))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'UPDATE')", (cmd_uuid, item_id))

            elif cmd_type == 'item_delete':
                item_id = args.get('id')
                cursor.execute("UPDATE items SET is_deleted = 1, updated_at = ? WHERE id = ?", (cmd_time, item_id))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'DELETE')", (cmd_uuid, item_id))

            elif cmd_type == 'item_archive':
                item_id = args.get('id')
                cursor.execute("UPDATE items SET is_archived = 1, updated_at = ? WHERE id = ?", (cmd_time, item_id))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'UPDATE')", (cmd_uuid, item_id))

            # --- PROJECT COMMANDS ---
            elif cmd_type == 'project_add':
                proj_id = args.get('id', temp_id)
                cursor.execute("""
                    INSERT OR IGNORE INTO projects (id, name, color, parent_id, child_order, added_by_uid, is_deleted) 
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                """, (proj_id, args.get('name'), args.get('color', 48), args.get('parent_id'), args.get('child_order', 0), user_id))
                
                cursor.execute("INSERT OR IGNORE INTO collaborators (user_id, project_id, role) VALUES (?, ?, 'writer')", (user_id, proj_id))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'projects', ?, 'INSERT')", (cmd_uuid, proj_id))

            elif cmd_type == 'project_update':
                proj_id = args.get('id')
                updates = []
                params = []
                for f in ['name', 'color', 'parent_id', 'child_order', 'is_shared', 'is_favorite', 'inbox_project']:
                    if f in args:
                        updates.append(f"{f} = ?")
                        params.append(args[f])
                if updates:
                    params.append(proj_id)
                    cursor.execute(f"UPDATE projects SET {', '.join(updates)} WHERE id = ?", params)
                    cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'projects', ?, 'UPDATE')", (cmd_uuid, proj_id))

            elif cmd_type == 'project_delete':
                proj_id = args.get('id')
                
                # Fetch affected rows BEFORE modifying
                cursor.execute("SELECT id FROM items WHERE project_id = ?", (proj_id,))
                sub_items = cursor.fetchall()
                
                cursor.execute("SELECT id FROM projects WHERE parent_id = ?", (proj_id,))
                sub_projs = cursor.fetchall()
                
                # Soft-delete the project
                cursor.execute("UPDATE projects SET is_deleted = 1 WHERE id = ?", (proj_id,))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'projects', ?, 'DELETE')", (cmd_uuid, proj_id))
                
                # Move items to Inbox instead of deleting them
                if sub_items:
                    inbox_id = '00000000-0000-0000-0000-000000000000'
                    update_time = cmd_time or datetime.datetime.now(datetime.timezone.utc).isoformat()
                    cursor.execute("UPDATE items SET project_id = ?, updated_at = ? WHERE project_id = ?", (inbox_id, update_time, proj_id))
                    
                    for sub in sub_items:
                        sub_uuid = str(uuid.uuid4())
                        cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'UPDATE')", (sub_uuid, sub['id']))
                        
                # Move sub-projects to Root (parent_id = NULL)
                if sub_projs:
                    cursor.execute("UPDATE projects SET parent_id = NULL WHERE parent_id = ?", (proj_id,))
                    for sp in sub_projs:
                        sp_uuid = str(uuid.uuid4())
                        cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'projects', ?, 'UPDATE')", (sp_uuid, sp['id']))

            elif cmd_type == 'project_share':
                proj_id = args.get('id')
                target_username = args.get('username')
                cursor.execute("SELECT id FROM users WHERE username = ?", (target_username,))
                target_user = cursor.fetchone()
                
                if target_user:
                    t_uid = target_user['id']
                    cursor.execute("INSERT OR IGNORE INTO collaborators (user_id, project_id, role) VALUES (?, ?, 'writer')", (t_uid, proj_id))
                    cursor.execute("UPDATE projects SET is_shared = 1 WHERE id = ?", (proj_id,))
                    
                    log_uuid = str(uuid.uuid4())
                    cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'projects', ?, 'INSERT')", (log_uuid, proj_id))
                    
                    cursor.execute("SELECT id FROM items WHERE project_id = ? AND is_deleted = 0", (proj_id,))
                    items = cursor.fetchall()
                    for it in items:
                        i_uuid = str(uuid.uuid4())
                        cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'items', ?, 'INSERT')", (i_uuid, it['id']))

            # --- LABEL COMMANDS ---
            elif cmd_type == 'label_add':
                lbl_id = args.get('id', temp_id)
                cursor.execute("INSERT OR IGNORE INTO labels (id, name, color, is_deleted, added_by_uid) VALUES (?, ?, ?, 0, ?)", 
                               (lbl_id, args.get('name'), args.get('color', 30), user_id))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'labels', ?, 'INSERT')", (cmd_uuid, lbl_id))

            elif cmd_type == 'label_update':
                lbl_id = args.get('id')
                # Ownership guard: a label with a non-empty owner other than the
                # acting user may not be mutated (system seeds and legacy
                # NULL/'' owners stay mutable by anyone).
                cursor.execute("SELECT added_by_uid FROM labels WHERE id = ?", (lbl_id,))
                lbl_row = cursor.fetchone()
                is_system_lbl = isinstance(lbl_id, str) and lbl_id.startswith('00000000-0000-0000-0000-')
                lbl_owner = lbl_row['added_by_uid'] if lbl_row else None
                if lbl_row is not None and not is_system_lbl and lbl_owner and lbl_owner != user_id:
                    cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'labels', ?, 'SKIP_NOT_OWNER')", (cmd_uuid, lbl_id))
                    processed_ids.append(cmd_uuid)
                    continue

                updates = []
                params = []
                for f in ['name', 'color', 'item_order']:
                    if f in args:
                        updates.append(f"{f} = ?")
                        params.append(args[f])
                if updates:
                    params.append(lbl_id)
                    cursor.execute(f"UPDATE labels SET {', '.join(updates)} WHERE id = ?", params)
                    cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'labels', ?, 'UPDATE')", (cmd_uuid, lbl_id))

            elif cmd_type == 'label_delete':
                lbl_id = args.get('id')
                cursor.execute("SELECT added_by_uid FROM labels WHERE id = ?", (lbl_id,))
                lbl_row = cursor.fetchone()
                is_system_lbl = isinstance(lbl_id, str) and lbl_id.startswith('00000000-0000-0000-0000-')
                lbl_owner = lbl_row['added_by_uid'] if lbl_row else None
                if lbl_row is not None and not is_system_lbl and lbl_owner and lbl_owner != user_id:
                    cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'labels', ?, 'SKIP_NOT_OWNER')", (cmd_uuid, lbl_id))
                    processed_ids.append(cmd_uuid)
                    continue

                cursor.execute("UPDATE labels SET is_deleted = 1 WHERE id = ?", (lbl_id,))
                cursor.execute("DELETE FROM item_labels WHERE label_id = ?", (lbl_id,))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'labels', ?, 'DELETE')", (cmd_uuid, lbl_id))

            # --- FILTER COMMANDS ---
            elif cmd_type == 'filter_add':
                f_id = args.get('id', temp_id)
                cursor.execute("""
                    INSERT OR IGNORE INTO saved_filters (id, user_id, name, query, color, item_order, is_deleted)
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                """, (f_id, user_id, args.get('name'), args.get('query'), args.get('color', 48), args.get('item_order', 0)))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'saved_filters', ?, 'INSERT')", (cmd_uuid, f_id))

            elif cmd_type == 'filter_update':
                f_id = args.get('id')
                updates = []
                params = []
                for f in ['name', 'query', 'color', 'item_order']:
                    if f in args:
                        updates.append(f"{f} = ?")
                        params.append(args[f])
                if updates:
                    params.append(f_id)
                    params.append(user_id)
                    cursor.execute(f"UPDATE saved_filters SET {', '.join(updates)} WHERE id = ? AND user_id = ?", params)
                    cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'saved_filters', ?, 'UPDATE')", (cmd_uuid, f_id))

            elif cmd_type == 'filter_delete':
                f_id = args.get('id')
                cursor.execute("UPDATE saved_filters SET is_deleted = 1 WHERE id = ? AND user_id = ?", (f_id, user_id))
                cursor.execute("INSERT INTO transaction_log (cmd_uuid, table_affected, row_id, operation) VALUES (?, 'saved_filters', ?, 'DELETE')", (cmd_uuid, f_id))

            processed_ids.append(cmd_uuid)

        conn.commit()
        return processed_ids
    except sqlite3.Error as e:
        conn.rollback()
        raise e

def get_delta(conn, client_token, user_id):
    cursor = conn.cursor()
    
    cursor.execute("SELECT MAX(id) FROM transaction_log")
    res = cursor.fetchone()
    server_token = res[0] if res and res[0] else 0
    
    updates = []
    deletes = []
    
    # Always fetch allowed projects (Collaborator list) for both delta and parity checks
    cursor.execute("SELECT project_id FROM collaborators WHERE user_id = ?", (user_id,))
    allowed_projects = set([r['project_id'] for r in cursor.fetchall()])

    if client_token == 0:
        # --- FULL SYNC ---
        # 1. Items
        cursor.execute("SELECT * FROM items WHERE is_deleted = 0 AND is_archived = 0")
        for item in cursor.fetchall():
            pid = item['project_id']
            # Access Check: Item in Shared Project OR Private Item owned by user (resilient to legacy nulls)
            if (pid and pid in allowed_projects) or item['added_by_uid'] == user_id or not item['added_by_uid']:
                i_dict = dict(item)
                cursor.execute("SELECT label_id FROM item_labels WHERE item_id = ?", (item['id'],))
                i_dict['label_ids'] = [r['label_id'] for r in cursor.fetchall()]
                i_dict['type'] = 'item'
                updates.append(i_dict)

        # 2. Projects
        cursor.execute("SELECT * FROM projects")
        for proj in cursor.fetchall():
            is_system_proj = isinstance(proj['id'], str) and proj['id'].startswith('00000000-0000-0000-0000-')
            # Soft-deleted user projects are skipped, but we MUST send soft-deleted system seeds 
            # so fresh clients overwrite their local default seeds to hide them.
            if proj['is_deleted'] == 1 and not is_system_proj:
                continue
            if proj['id'] in allowed_projects or is_system_proj:
                p_dict = dict(proj)
                p_dict['type'] = 'project'
                updates.append(p_dict)

        # 3. Labels (own labels + legacy/NULL-owner labels visible to everyone)
        cursor.execute("""
            SELECT * FROM labels
            WHERE added_by_uid IS NULL OR added_by_uid = '' OR added_by_uid = ?
        """, (user_id,))
        for lbl in cursor.fetchall():
            is_system_lbl = isinstance(lbl['id'], str) and lbl['id'].startswith('00000000-0000-0000-0000-')
            if lbl['is_deleted'] == 1 and not is_system_lbl:
                continue
            l_dict = dict(lbl)
            l_dict['type'] = 'label'
            updates.append(l_dict)

        # 4. Filters
        cursor.execute("SELECT * FROM saved_filters WHERE user_id = ? AND is_deleted = 0", (user_id,))
        for filt in cursor.fetchall():
            f_dict = dict(filt)
            f_dict['type'] = 'saved_filter'
            updates.append(f_dict)
            
    elif client_token < server_token:
        # --- DELTA SYNC ---
        cursor.execute("""
            SELECT row_id, table_affected, MAX(id) as last_log_id, operation
            FROM transaction_log 
            WHERE id > ?
            GROUP BY row_id, table_affected
        """, (client_token,))
        
        changes = cursor.fetchall()
        
        for row in changes:
            row_id = row['row_id']
            table = row['table_affected']
            op = row['operation']
            
            if op == 'DELETE':
                deletes.append({"id": row_id, "table": table})
                continue

            if table == 'items':
                cursor.execute("SELECT * FROM items WHERE id = ?", (row_id,))
                item = cursor.fetchone()
                if item:
                    pid = item['project_id']
                    if (pid and pid in allowed_projects) or item['added_by_uid'] == user_id or not item['added_by_uid']:
                        i_dict = dict(item)
                        cursor.execute("SELECT label_id FROM item_labels WHERE item_id = ?", (row_id,))
                        i_dict['label_ids'] = [r['label_id'] for r in cursor.fetchall()]
                        i_dict['type'] = 'item'
                        updates.append(i_dict)
                    else:
                        deletes.append({"id": row_id, "table": table})
                else:
                    deletes.append({"id": row_id, "table": table})

            elif table == 'projects':
                is_system_proj = isinstance(row_id, str) and row_id.startswith('00000000-0000-0000-0000-')
                if row_id in allowed_projects or is_system_proj:
                    cursor.execute("SELECT * FROM projects WHERE id = ?", (row_id,))
                    proj = cursor.fetchone()
                    if proj:
                        p_dict = dict(proj)
                        p_dict['type'] = 'project'
                        updates.append(p_dict)
                    else:
                        deletes.append({"id": row_id, "table": table})
                else:
                    deletes.append({"id": row_id, "table": table})

            elif table == 'labels':
                cursor.execute("SELECT * FROM labels WHERE id = ?", (row_id,))
                lbl = cursor.fetchone()
                # Labels owned by another user are never sent (no delete either:
                # the client never had them).
                if lbl and (lbl['added_by_uid'] is None or lbl['added_by_uid'] == '' or lbl['added_by_uid'] == user_id):
                    l_dict = dict(lbl)
                    l_dict['type'] = 'label'
                    updates.append(l_dict)
            
            elif table == 'saved_filters':
                cursor.execute("SELECT * FROM saved_filters WHERE id = ?", (row_id,))
                filt = cursor.fetchone()
                if filt and filt['user_id'] == user_id:
                    f_dict = dict(filt)
                    f_dict['type'] = 'saved_filter'
                    updates.append(f_dict)

    # Calculate exact active item parity count for this user
    params = [user_id]
    proj_clause = ""
    if allowed_projects:
        proj_placeholders = ','.join(['?'] * len(allowed_projects))
        proj_clause = f"OR project_id IN ({proj_placeholders})"
        params.extend(list(allowed_projects))
        
    cursor.execute(f"""
        SELECT count(id) FROM items 
        WHERE is_deleted = 0 AND is_archived = 0 
        AND (added_by_uid = ? OR IFNULL(added_by_uid, '') = '' {proj_clause})
    """, params)
    server_item_count = cursor.fetchone()[0]

    return {
        "sync_token": server_token,
        "updates": updates,
        "deletes": deletes,
        "server_item_count": server_item_count
    }

# --- MAIN ---

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Distributed GTD System Backend")
    parser.add_argument('--host', default='0.0.0.0', help='Host to bind to')
    parser.add_argument('--port', type=int, default=8001, help='Port to bind to')
    parser.add_argument('--appdir', default='.', help='Base directory for application data/public')
    
    args = parser.parse_args()
    
    # Update Config
    CONFIG['HOST'] = args.host
    CONFIG['PORT'] = args.port
    CONFIG['APP_DIR'] = args.appdir
    CONFIG['DATA_DIR'] = os.path.join(args.appdir, 'data')
    CONFIG['DB_PATH'] = os.path.join(CONFIG['DATA_DIR'], 'master.db')
    CONFIG['SCHEMA_PATH'] = os.path.join(args.appdir, 'schema.sql')
    CONFIG['PUBLIC_DIR'] = os.path.join(args.appdir, 'public')

    print(f"Starting GTD Server on {args.host}:{args.port}")
    print(f"App Dir: {os.path.abspath(args.appdir)}")

    init_db()
    # THREADING ENABLED for SSE support
    app.run(host=args.host, port=args.port, threaded=True)
