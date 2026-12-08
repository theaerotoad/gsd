import os
import sys
import json
import requests
import uuid
import argparse
import subprocess
from datetime import datetime, timezone
from mcp.server.mcpserver import MCPServer

# Global configuration placeholders
CONFIG = {
    'SERVER_URL': 'http://localhost:8001'
}

# Initialize MCPServer
mcp = MCPServer("GSD_AI_Helper")

def get_user_id_http(username: str) -> str:
    """Helper to resolve a human-readable username into their internal user_id via HTTP."""
    res = requests.post(f"{CONFIG['SERVER_URL']}/api/login", json={"username": username}, timeout=5)
    res.raise_for_status()
    return res.json()['user_id']

@mcp.tool()
def get_database_schema(username: str) -> str:
    """
    Returns the GSD application database schema (tables, columns, foreign keys).
    The LLM MUST call this to understand the schema before generating raw SQL.
    Requires the 'username' to provide context-aware security instructions.
    """
    try:
        user_id = get_user_id_http(username)
    except Exception as e:
        return f"Error resolving user: {e}"

    try:
        res = requests.get(f"{CONFIG['SERVER_URL']}/api/schema", timeout=5)
        res.raise_for_status()
        schema = res.text
            
        instructions = (
            f"-- SCHEMA AND SECURITY INSTRUCTIONS FOR USER '{username}' --\n"
            f"-- IMPORTANT: The current user has user_id = '{user_id}'.\n"
            f"-- This is a multi-user system. When writing raw SQL for 'items' or 'projects',\n"
            f"-- YOU MUST ALWAYS APPEND THIS ACCESS CHECK TO YOUR WHERE CLAUSES:\n"
            f"-- (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))\n"
            f"-- Failure to include this check will result in accessing other users' data, which is forbidden.\n\n"
        )
        return instructions + schema
    except Exception as e:
        return f"Error fetching schema: {e}"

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
    payload = {
        "username": username,
        "preset": preset,
        "target_name": target_name,
        "sql_query": sql_query
    }
    try:
        res = requests.post(f"{CONFIG['SERVER_URL']}/api/query", json=payload, timeout=10)
        res.raise_for_status()
        return json.dumps(res.json(), indent=2)
    except requests.RequestException as e:
        err = str(e)
        if e.response is not None:
            # If the backend returned a 400/403 with a specific JSON error message, surface it cleanly
            try:
                err_json = e.response.json()
                if "error" in err_json:
                    return f"API Error: {err_json['error']}"
            except json.JSONDecodeError:
                err += f" | Response: {e.response.text}"
        return f"Error connecting to server: {err}"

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
    try:
        user_id = get_user_id_http(username)
    except Exception as e:
        return f"Error resolving user: {e}"

    # Pre-process commands to relieve the LLM of mundane UUID/timestamp generation
    for cmd in commands:
        if not isinstance(cmd, dict):
            continue
        if 'uuid' not in cmd:
            cmd['uuid'] = str(uuid.uuid4())
        if 'created_at' not in cmd:
            cmd['created_at'] = datetime.now(timezone.utc).isoformat()
            
        # Auto-inject ID for add commands if the LLM forgot it
        if cmd.get('type') in ('item_add', 'project_add', 'label_add', 'filter_add'):
            if 'args' not in cmd:
                cmd['args'] = {}
            if 'id' not in cmd['args'] and 'temp_id' not in cmd:
                cmd['args']['id'] = str(uuid.uuid4())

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
            "executed_commands": commands  # Explicitly echo this back so the LLM sees auto-injected IDs
        }
        return f"Successfully executed commands.\nSummary: {json.dumps(summary, indent=2)}\nFull Response: {json.dumps(data, indent=2)}"
        
    except requests.RequestException as e:
        error_msg = str(e)
        if e.response is not None:
            error_msg += f" | Response: {e.response.text}"
        return f"Failed to execute sync commands against the primary server: {error_msg}"


@mcp.tool()
def share_gsd_project(username: str, project: str, target_username: str, action: str = "share") -> str:
    """
    Manage sharing of a project (folder) with another user.

    - 'action': "share" (default), "unshare" (explicit revocation), or "list".
    - 'project' accepts '#Name', '#Parent/Child' paths, or id prefixes.
    - Sharing CASCADES into all sub-folders (tasks are visible via their project).
    - New sub-folders created inside a shared folder inherit its collaborators
      automatically; moving folders around never changes access.
    - Access is ONLY removed by explicit unshare ("once shared, always shared"
      applies to hierarchy moves, not to revocation).
    - 'username' is the acting user, 'target_username' the recipient.

    NOTE: this LAN instance has no authentication — anyone may act as any user.

    The equivalent CLI route also works via execute_gsd_cli:
    ['share', 'add'|'rm'|'ls', <project>, <target_username>].
    """
    payload = {
        "username": username,
        "project_id": project,
        "target_username": target_username,
    }
    url = f"{CONFIG['SERVER_URL']}/api/shares"
    try:
        if action == "list":
            res = requests.get(url, params={
                "username": username,
                "project_id": project,
            }, timeout=10)
        elif action == "share":
            res = requests.post(url, json=payload, timeout=10)
        elif action == "unshare":
            res = requests.delete(url, json=payload, timeout=10)
        else:
            return f"API Error: Unknown action '{action}'. Use 'share', 'unshare', or 'list'."

        if res.ok:
            return json.dumps(res.json(), indent=2)
        try:
            err = res.json().get("error")
            if err:
                return f"API Error: {err}"
        except json.JSONDecodeError:
            pass
        return f"API Error: HTTP {res.status_code} | Response: {res.text}"
    except requests.RequestException as e:
        err = str(e)
        if e.response is not None:
            try:
                err_json = e.response.json()
                if "error" in err_json:
                    return f"API Error: {err_json['error']}"
            except (json.JSONDecodeError, AttributeError):
                err += f" | Response: {e.response.text}"
        return f"Error connecting to server: {err}"


@mcp.tool()
def execute_gsd_cli(command_args: list, username: str = None) -> str:
    """
    Execute GTD/GSD CLI command(s) directly as if typed in the terminal.
    'username' is optional if the server is already configured with a default user via environment variables.
    'command_args' can be a single command (list of strings) OR a batch of commands (list of lists of strings).
    Examples:
      Single:   ['add', 'Fix bug', '#work', '@urgent', 'p1', 'due:2026-12-15', '--json']
      Inspect:  ['show', 'abcd1234', '--json'] or ['ls', '#work & p1', '--json']
      Dry-run:  ['mod', 'abcd1234', 'p1', 'due none', '--dry-run']
      Multi-ID: ['do', 'abcd1234,efgh5678', '--json'] or ['rm', 'abcd1234,efgh5678']
      Projects: ['proj', 'ls', '--ids', '--json'] or ['proj', 'rm', 'OldProj', '--force']
      Help:     ['help', 'mod']
      Batch:    [['proj', 'mod', 'OldProj', 'NewProj'], ['mod', 'abcd1234', '+@calls'], ['ls', '--json']]
    Note: 'proj rm --force' moves tasks/sub-projects to #Inbox; it never deletes tasks.
    'proj add'/'proj mod' support --dry-run (shows the commands that would be sent).
    Non-zero CLI exit codes are appended as '[exit code N]'.
    """
    try:
        env = os.environ.copy()
        if username:
            env['GSD_USER'] = username
        env['GSD_URL'] = CONFIG['SERVER_URL']
        
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gsd.py')
        
        if not command_args:
            return "No commands provided."
            
        # Normalize to list of commands
        if isinstance(command_args[0], str):
            commands = [command_args]
        elif isinstance(command_args[0], list):
            commands = command_args
        else:
            return "Invalid command format. Must be a list of strings or list of lists."
            
        output_log = []
        for i, cmd_args in enumerate(commands):
            cmd = [sys.executable, script_path] + cmd_args
            result = subprocess.run(cmd, env=env, capture_output=True, text=True)
            
            output = result.stdout.strip()
            if result.stderr:
                output += "\n" + result.stderr.strip()
                
            if not output:
                if isinstance(result.returncode, int) and result.returncode != 0:
                    output = f"[exit code {result.returncode}]"
                else:
                    output = "Command executed successfully (no output)."
            elif isinstance(result.returncode, int) and result.returncode != 0:
                output += f"\n[exit code {result.returncode}]"
                
            if len(commands) > 1:
                cmd_str = " ".join(cmd_args)
                output_log.append(f"--- Command [{i+1}/{len(commands)}]: {cmd_str} ---")
            output_log.append(output)
            
        return "\n\n".join(output_log)
    except Exception as e:
        return f"Error executing CLI: {e}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="GSD MCP LLM Helper Server (HTTP Only)")
    parser.add_argument("--server", default=CONFIG["SERVER_URL"], help="URL of main GSD server (Flask backend)")
    
    args, unknown = parser.parse_known_args()
    CONFIG["SERVER_URL"] = args.server
    
    # Launch standard I/O loop for MCP
    mcp.run()