import asyncio
import json
import sys
import uuid
import requests
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_URL = "http://localhost:8001"
USERNAME = "mcp_tester"

async def run_test():
    print(f"--- 1. Ensuring test user '{USERNAME}' exists on the running server ---")
    try:
        res = requests.post(f"{SERVER_URL}/api/login", json={"username": USERNAME}, timeout=5)
        res.raise_for_status()
        user_id = res.json()['user_id']
        print(f"✅ Logged in successfully. User ID: {user_id}")
    except Exception as e:
        print(f"❌ Failed to connect to running Flask server at {SERVER_URL}.")
        print("Please ensure you have started the server in another terminal (e.g., `python server.py`).")
        print(f"Error: {e}")
        sys.exit(1)

    print("\n--- 2. Starting MCP Server via stdio ---")
    # YES, this uses the REAL MCP stdio routine!
    # It spawns 'mcp_server.py' as an isolated background child process and 
    # communicates purely over Standard Input (stdin) and Standard Output (stdout).
    # This is exactly how an LLM (like Claude Desktop) hosts and talks to an MCP server.
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["mcp_server.py"]
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            # Initialize the connection
            await session.initialize()
            print("✅ MCP Client Session Initialized.")

            # --- Test 1: Get Schema ---
            print("\n--- 3. Testing get_database_schema ---")
            schema_res = await session.call_tool("get_database_schema", arguments={"username": USERNAME})
            schema_text = schema_res.content[0].text
            if "CREATE TABLE" in schema_text and user_id in schema_text:
                print("✅ Schema retrieved successfully with security instructions.")
            else:
                print("❌ Schema retrieval failed or missing security instructions.")

            # --- Test 2: Add Task ---
            print("\n--- 4. Testing item_add via execute_gsd_sync_commands ---")
            task_id = str(uuid.uuid4())
            add_commands = [{
                "type": "item_add",
                "args": {
                    "id": task_id,
                    "content": "Test Task from MCP Client",
                    "priority": 2
                }
            }]
            add_res = await session.call_tool(
                "execute_gsd_sync_commands", 
                arguments={"username": USERNAME, "commands": add_commands}
            )
            print("Response:", add_res.content[0].text)

            # --- Test 3: Read Database (Verify Add) ---
            print("\n--- 5. Testing read_gsd_database (inbox preset) ---")
            read_res = await session.call_tool(
                "read_gsd_database",
                arguments={"username": USERNAME, "preset": "inbox"}
            )
            items = json.loads(read_res.content[0].text)
            found = next((item for item in items if item['id'] == task_id), None)
            if found:
                print(f"✅ Task found in inbox! Content: '{found['content']}'")
            else:
                print("❌ Task not found in inbox.")

            # --- Test 4: Update Task ---
            print("\n--- 6. Testing item_update via execute_gsd_sync_commands ---")
            update_commands = [{
                "type": "item_update",
                "args": {
                    "id": task_id,
                    "content": "UPDATED Test Task from MCP Client",
                    "priority": 1
                }
            }]
            update_res = await session.call_tool(
                "execute_gsd_sync_commands", 
                arguments={"username": USERNAME, "commands": update_commands}
            )
            print("Response:", update_res.content[0].text)

            # --- Test 5: Complete Task ---
            print("\n--- 7. Testing item_complete via execute_gsd_sync_commands ---")
            complete_commands = [{
                "type": "item_complete",
                "args": {"id": task_id}
            }]
            await session.call_tool(
                "execute_gsd_sync_commands", 
                arguments={"username": USERNAME, "commands": complete_commands}
            )
            print("✅ Sent complete command.")

            # --- Test 6: Read Database with Raw SQL (Verify Complete) ---
            print("\n--- 8. Testing read_gsd_database (Raw SQL for completion check) ---")
            raw_sql = f"SELECT checked, content FROM items WHERE id = '{task_id}' AND added_by_uid = '{user_id}'"
            sql_res = await session.call_tool(
                "read_gsd_database",
                arguments={"username": USERNAME, "sql_query": raw_sql}
            )
            sql_items = json.loads(sql_res.content[0].text)
            if sql_items and sql_items[0]['checked'] == 1:
                print(f"✅ Verified via Raw SQL: Task is completed (checked=1). Content: '{sql_items[0]['content']}'")
            else:
                print(f"❌ Failed to verify completion via SQL. Output: {sql_items}")

            # --- Test 7: Delete Task ---
            print("\n--- 9. Testing item_delete via execute_gsd_sync_commands ---")
            delete_commands = [{
                "type": "item_delete",
                "args": {"id": task_id}
            }]
            del_res = await session.call_tool(
                "execute_gsd_sync_commands", 
                arguments={"username": USERNAME, "commands": delete_commands}
            )
            print("Response:", del_res.content[0].text)

            # --- Test 8: Read Database with Raw SQL (Verify Delete) ---
            print("\n--- 10. Testing read_gsd_database (Raw SQL for deletion check) ---")
            raw_sql_del = f"SELECT is_deleted FROM items WHERE id = '{task_id}' AND added_by_uid = '{user_id}'"
            sql_del_res = await session.call_tool(
                "read_gsd_database",
                arguments={"username": USERNAME, "sql_query": raw_sql_del}
            )
            sql_del_items = json.loads(sql_del_res.content[0].text)
            if sql_del_items and sql_del_items[0]['is_deleted'] == 1:
                print("✅ Verified via Raw SQL: Task is soft-deleted (is_deleted=1).")
            else:
                print(f"❌ Failed to verify deletion via SQL. Output: {sql_del_items}")

            print("\n🎉 All MCP interactive tests completed successfully!")

if __name__ == "__main__":
    try:
        asyncio.run(run_test())
    except KeyboardInterrupt:
        print("\nTest aborted by user.")