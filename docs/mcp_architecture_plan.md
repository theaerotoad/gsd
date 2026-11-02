# MCP Integration Strategy

## Overview
Integrate a lightweight Model Context Protocol (MCP) server directly alongside the existing Flask backend to allow local AI to interact with the GTD system.

## Core Philosophy
1. **Bypass the Frontend**: Skip the JavaScript `QueryCompiler` and UI rendering logic. Instead, interface the AI directly with the raw SQLite data layer (for reading) and the robust Sync Command Queue (for writing).
2. **Multi-User Isolation**: Because `master.db` contains data for multiple family members, the LLM cannot be allowed to query or modify data globally. Every MCP tool *must* explicitly require a `user_id` parameter, which the AI receives from the client's current context. The Python backend then uses this `user_id` to strictly scope all reads and writes.

## Required MCP Tools (Minimal Surface Area)

### 1. `get_database_schema()`
* **Purpose**: Allows the LLM to dynamically understand the database structure (tables, columns, foreign keys).
* **Implementation**: Reads and returns the contents of `schema.sql`. Includes explicit instructions in the tool description reminding the LLM that this is a multi-user system and it must filter by `added_by_uid` or check `collaborators` for shared projects.

### 2. `read_gsd_database(user_id: str, sql_query: str = None, preset: str = None)`
* **Purpose**: Allows the LLM to search, filter, and aggregate tasks without struggling with complex SQL joins, while strictly enforcing data privacy.
* **Implementation**: Requires the `user_id` as a mandatory parameter. Can be used in two ways:
    1. **Presets (The 80% Path)**: Pass a string to `preset` (e.g., `"today"`, `"overdue"`, `"inbox"`, `"priority_1"`). The Python backend executes pre-baked, highly reliable SQL queries defined in a dictionary, safely injecting the `user_id` as a bound parameter (e.g., `SELECT * FROM items WHERE added_by_uid = ? AND due_date = ...`).
    2. **Raw SQL (The 20% Path)**: If the user's request is complex/custom, the LLM falls back to passing raw SQLite syntax into `sql_query`. The tool definition strictly instructs the LLM to include the provided `user_id` in its `WHERE` clauses (e.g., `WHERE added_by_uid = '{user_id}'`). 
* **Why it works**: You get the reliability, speed, and token-efficiency of predefined queries for common questions, without bloating your MCP server with 15 different tools. The edge cases are still covered by the raw SQL fallback.

*(Note: An alternative to Python presets is adding `CREATE VIEW` definitions directly to `schema.sql` (e.g., `v_my_active_tasks`) that rely on context variables, but parameterized preset queries are generally easier to implement in a lightweight Python script).*

### 3. `execute_gsd_sync_commands(user_id: str, commands: list)`
* **Purpose**: Allows the LLM to create, update, complete, or delete items and projects on behalf of the user.
* **Implementation**: Takes the `user_id` and the standard sync JSON payloads (`item_add`, `item_update`, etc.). It reuses the exact same `process_commands(conn, commands, user_id)` logic already running in `server.py`. 
* **Why it works**: Ensures the AI respects all existing idempotency, archiving, multi-user ownership, and collaboration rules already built into the backend sync engine. If the LLM tries to delete an item owned by another family member, `process_commands` will naturally block it. Automatically triggers the SSE `notify_clients()` broadcast, allowing real-time UI updates on the user's connected web client.
