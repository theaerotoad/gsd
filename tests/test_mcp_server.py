import os
import json
import pytest
from unittest.mock import patch
import sys

# Ensure the root directory is in sys.path so we can import mcp_server
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import mcp_server

@pytest.fixture
def setup_mcp_config(test_app):
    """
    Syncs the MCP server's CONFIG with the testing Flask app's CONFIG
    so they both point to the same temporary SQLite database and schema.
    """
    from server import CONFIG as SERVER_CONFIG
    
    orig_db = mcp_server.CONFIG['DB_PATH']
    orig_schema = mcp_server.CONFIG['SCHEMA_PATH']
    
    mcp_server.CONFIG['DB_PATH'] = SERVER_CONFIG['DB_PATH']
    mcp_server.CONFIG['SCHEMA_PATH'] = SERVER_CONFIG['SCHEMA_PATH']
    mcp_server.CONFIG['SERVER_URL'] = 'http://localhost:8001' # Dummy URL for mock
    
    yield
    
    # Teardown
    mcp_server.CONFIG['DB_PATH'] = orig_db
    mcp_server.CONFIG['SCHEMA_PATH'] = orig_schema


def test_mcp_get_database_schema(setup_mcp_config, db_conn):
    # Setup test user
    db_conn.execute("INSERT INTO users (id, username) VALUES ('u1', 'alice')")
    db_conn.commit()
    
    res = mcp_server.get_database_schema('alice')
    assert "CREATE TABLE" in res
    assert "added_by_uid = 'u1'" in res # Checks if security instructions are injected


def test_mcp_get_database_schema_unknown_user(setup_mcp_config):
    res = mcp_server.get_database_schema('unknown_user')
    assert "not found" in res.lower()


def test_mcp_read_gsd_database_presets(setup_mcp_config, db_conn):
    db_conn.execute("INSERT INTO users (id, username) VALUES ('u2', 'bob')")
    
    # Add a task due today for Bob
    db_conn.execute("""
        INSERT INTO items (id, content, added_by_uid, is_deleted, is_archived, checked, due_date) 
        VALUES ('item1', 'Buy groceries', 'u2', 0, 0, 0, date('now', 'localtime'))
    """)
    # Add a task due tomorrow (shouldn't show in 'today')
    db_conn.execute("""
        INSERT INTO items (id, content, added_by_uid, is_deleted, is_archived, checked, due_date) 
        VALUES ('item2', 'Future task', 'u2', 0, 0, 0, date('now', '+1 days', 'localtime'))
    """)
    db_conn.commit()
    
    res_json = mcp_server.read_gsd_database('bob', preset='today')
    
    # Verify we got valid JSON and the correct item back
    data = json.loads(res_json)
    assert len(data) == 1
    assert data[0]['content'] == 'Buy groceries'
    assert data[0]['id'] == 'item1'


def test_mcp_read_gsd_database_raw_sql_security(setup_mcp_config, db_conn):
    db_conn.execute("INSERT INTO users (id, username) VALUES ('u3', 'charlie')")
    db_conn.commit()
    
    # Missing user_id in the query should be rejected
    malicious_sql = "SELECT * FROM items;"
    res1 = mcp_server.read_gsd_database('charlie', sql_query=malicious_sql)
    assert "Security violation" in res1
    
    # Including user_id should be accepted
    safe_sql = "SELECT * FROM items WHERE added_by_uid = 'u3';"
    res2 = mcp_server.read_gsd_database('charlie', sql_query=safe_sql)
    assert "Security violation" not in res2
    assert isinstance(json.loads(res2), list)


@patch('mcp_server.requests.post')
def test_mcp_execute_sync_commands(mock_post, setup_mcp_config, db_conn):
    db_conn.execute("INSERT INTO users (id, username) VALUES ('u4', 'dave')")
    db_conn.commit()
    
    # Mock the HTTP response from the Flask backend
    class MockResponse:
        def raise_for_status(self): pass
        def json(self):
            return {"status": "ok", "processed": ["fake-cmd-uuid"], "updates": []}
            
    mock_post.return_value = MockResponse()
    
    commands = [{"type": "item_add", "args": {"content": "New AI Task"}}]
    res = mcp_server.execute_gsd_sync_commands('dave', commands)
    
    assert "Successfully executed commands" in res
    assert mock_post.called
    
    # Check the payload sent to requests.post
    call_args = mock_post.call_args
    payload = call_args[1]['json']
    
    assert payload['user_id'] == 'u4'
    assert len(payload['commands']) == 1
    
    # Verify MCPServer tool injected uuid and created_at automatically
    cmd = payload['commands'][0]
    assert cmd['type'] == 'item_add'
    assert 'uuid' in cmd
    assert 'created_at' in cmd