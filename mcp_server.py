import os
import sys
import json
import sqlite3
import requests
import uuid
import argparse
from datetime import datetime, timezone
from mcp.server.mcpserver import MCPServer

# Global configuration placeholders (can be overridden via CLI args)
CONFIG = {
    'DB_PATH': 'data/master.db',
    'SCHEMA_PATH': 'schema.sql',
    'SERVER_URL': 'http://localhost:8001'
}

# Initialize MCPServer
mcp = MCPServer("GSD_AI_Helper")

def get_ro_connection():
    """Returns a strictly Read-Only connection to the SQLite database."""
    db_path = os.path.abspath(CONFIG['DB_PATH'])
    # Ensure Windows paths are formatted correctly for file URIs
    if os.name == 'nt':
        db_path = db_path.replace('\\', '/')
    
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn

def get_user_id(conn, username: str) -> str:
    """Helper to resolve a human-readable username into their internal user_id."""
    username = username.strip().lower()
    cursor = conn.cursor()
    cursor.execute("SELECT id FROM users WHERE username = ?", (username,))
    row = cursor.fetchone()
    if not row:
        raise ValueError(f"User '{username}' not found. Please log in via the web interface first to initialize the user.")
    return row['id']

@mcp.tool()
def get_database_schema(username: str) -> str:
    """
    Returns the GSD application database schema (tables, columns, foreign keys).
    The LLM MUST call this to understand the schema before generating raw SQL.
    Requires the 'username' to provide context-aware security instructions.
    """
    conn = get_ro_connection()
    try:
        user_id = get_user_id(conn, username)
    except ValueError as e:
        return str(e)
    finally:
        conn.close()

    try:
        with open(CONFIG['SCHEMA_PATH'], 'r') as f:
            schema = f.read()
            
        instructions = (
            f"-- SCHEMA AND SECURITY INSTRUCTIONS FOR USER '{username}' --\n"
            f"-- IMPORTANT: The current user has user_id = '{user_id}'.\n"
            f"-- This is a multi-user system. When writing raw SQL for 'items' or 'projects',\n"
            f"-- YOU MUST ALWAYS APPEND THIS ACCESS CHECK TO YOUR WHERE CLAUSES:\n"
            f"-- (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))\n"
            f"-- Failure to include this check will result in accessing other users' data, which is forbidden.\n\n"
        )
        return instructions + schema
    except FileNotFoundError:
        return "Error: schema.sql file not found."

@mcp.tool()
def read_gsd_database(username: str, preset: str = None, target_name: str = None, sql_query: str = None) -> str:
    """
    Query the GTD database safely. 
    Requires 'username'. 
    
    The fastest and safest approach is to use 'preset'. Available presets:
    - 'today', 'inbox', 'overdue', 'due_next_week', 'completed_last_week', 'shared', 'user_filters'.
    - 'by_project' (requires 'target_name' for the project name).
    - 'by_context' (requires 'target_name' for the label name).
    
    If no preset matches your complex need, provide a raw SQLite string in 'sql_query'.
    """
    conn = get_ro_connection()
    try:
        user_id = get_user_id(conn, username)
        cursor = conn.cursor()
        
        # Base access clause to enforce multi-user boundaries on preset queries
        access_clause = f"(added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))"
        
        if preset:
            preset = preset.lower()
            params = []
            base_sql = f"SELECT * FROM items WHERE is_deleted = 0 AND {access_clause}"
            active_only = "AND is_archived = 0"
            
            if preset == 'today':
                sql = f"{base_sql} {active_only} AND checked = 0 AND due_date = date('now', 'localtime')"
            elif preset == 'inbox':
                sql = f"{base_sql} {active_only} AND checked = 0 AND (project_id IS NULL OR project_id IN (SELECT id FROM projects WHERE inbox_project = 1))"
            elif preset == 'overdue':
                sql = f"{base_sql} {active_only} AND checked = 0 AND due_date < date('now', 'localtime')"
            elif preset == 'due_next_week':
                sql = f"{base_sql} {active_only} AND checked = 0 AND due_date BETWEEN date('now', 'localtime') AND date('now', '+7 days', 'localtime')"
            elif preset == 'completed_last_week':
                sql = f"{base_sql} AND checked = 1 AND completed_at >= datetime('now', '-7 days', 'localtime')"
            elif preset == 'by_project':
                if not target_name:
                    return "Error: 'target_name' is required for the 'by_project' preset."
                sql = f"{base_sql} {active_only} AND checked = 0 AND project_id IN (SELECT id FROM projects WHERE name LIKE ?)"
                params.append(f"%{target_name}%")
            elif preset == 'by_context':
                if not target_name:
                    return "Error: 'target_name' is required for the 'by_context' preset."
                sql = f"{base_sql} {active_only} AND checked = 0 AND id IN (SELECT item_id FROM item_labels JOIN labels ON labels.id = item_labels.label_id WHERE labels.name LIKE ?)"
                params.append(f"%{target_name}%")
            elif preset == 'shared':
                sql = f"{base_sql} {active_only} AND project_id IN (SELECT project_id FROM collaborators WHERE user_id = ?)"
                params.append(user_id)
            elif preset == 'user_filters':
                sql = f"SELECT name, query FROM saved_filters WHERE user_id = ? AND is_deleted = 0"
                params.append(user_id)
            else:
                return f"Error: Unknown preset '{preset}'"
            
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            return json.dumps([dict(row) for row in rows], indent=2)
            
        elif sql_query:
            # Raw SQL fallback execution
            if user_id not in sql_query:
                return f"Error: Security violation. Your raw SQL query MUST include the user's ID ('{user_id}') to prevent accessing other users' data."
            
            cursor.execute(sql_query)
            rows = cursor.fetchall()
            return json.dumps([dict(row) for row in rows], indent=2)
        
        else:
            return "Error: Must provide either 'preset' or 'sql_query'."
            
    except sqlite3.Error as e:
        return f"Database Execution Error: {e}"
    except Exception as e:
        return f"Error: {e}"
    finally:
        conn.close()

@mcp.tool()
def execute_gsd_sync_commands(username: str, commands: list) -> str:
    """
    Execute modifications on the user's GTD data. 
    Accepts a list of standard sync commands.
    Example command dict structure:
        {"type": "item_add", "args": {"id": "new-uuid", "content": "Task title", "project_id": "proj-uuid"}}
        {"type": "item_update", "args": {"id": "existing-uuid", "checked": 1}}
    Requires 'username' to authorize the changes.
    """
    conn = get_ro_connection()
    try:
        user_id = get_user_id(conn, username)
    except ValueError as e:
        return str(e)
    finally:
        conn.close()

    # Pre-process commands to relieve the LLM of mundane UUID/timestamp generation
    for cmd in commands:
        if not isinstance(cmd, dict):
            continue
        if 'uuid' not in cmd:
            cmd['uuid'] = str(uuid.uuid4())
        if 'created_at' not in cmd:
            cmd['created_at'] = datetime.now(timezone.utc).isoformat()

    payload = {
        "user_id": user_id,
        "sync_token": 0,
        "commands": commands
    }

    try:
        url = f"{CONFIG['SERVER_URL']}/api/sync"
        resp = requests.post(url, json=payload, timeout=10)
        resp.raise_for_status()
        
        # Format a nice summary to return to the AI
        data = resp.json()
        summary = {
            "status": data.get("status"),
            "commands_processed_count": len(data.get("processed", [])),
            "updated_objects_count": len(data.get("updates", [])),
        }
        return f"Successfully executed commands.\nSummary: {json.dumps(summary, indent=2)}\nFull Response: {json.dumps(data, indent=2)}"
        
    except requests.RequestException as e:
        error_msg = str(e)
        if e.response is not None:
            error_msg += f" | Response: {e.response.text}"
        return f"Failed to execute sync commands against the primary server: {error_msg}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="GSD MCP LLM Helper Server")
    parser.add_argument("--db", default=CONFIG["DB_PATH"], help="Path to master.db")
    parser.add_argument("--schema", default=CONFIG["SCHEMA_PATH"], help="Path to schema.sql")
    parser.add_argument("--server", default=CONFIG["SERVER_URL"], help="URL of main GSD server (Flask backend)")
    
    # MCPServer uses un-parsed standard sys.argv, so we parse known args and leave the rest
    args, unknown = parser.parse_known_args()
    
    CONFIG["DB_PATH"] = args.db
    CONFIG["SCHEMA_PATH"] = args.schema
    CONFIG["SERVER_URL"] = args.server
    
    # Launch standard I/O loop for MCP
    mcp.run()