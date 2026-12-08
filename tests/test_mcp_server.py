import os
import json
import pytest
from unittest.mock import patch
import sys

# Ensure the root directory is in sys.path so we can import mcp_server
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import mcp_server

# A helper to simulate the HTTP responses of the Flask API
def mock_requests_post(url, json=None, **kwargs):
    class MockResponse:
        def __init__(self, data, status_code=200):
            self._data = data
            self.status_code = status_code
            self.text = str(data)
            
        def json(self):
            return self._data
            
        def raise_for_status(self):
            if self.status_code >= 400:
                from requests.exceptions import HTTPError
                raise HTTPError(f"HTTP Error {self.status_code}", response=self)

    if url.endswith('/api/login'):
        return MockResponse({"user_id": "u_mocked", "username": json.get("username")})
        
    if url.endswith('/api/query'):
        if json.get('preset') == 'today':
            return MockResponse([{"id": "item1", "content": "Mocked Task"}])
        elif json.get('sql_query'):
            if "u_mocked" not in json.get('sql_query'):
                return MockResponse({"error": "Security violation"}, status_code=403)
            return MockResponse([{"id": "item2", "content": "SQL Task"}])
            
    if url.endswith('/api/sync'):
        return MockResponse({"status": "ok", "processed": ["uuid1"], "updates": []})

    return MockResponse({"error": "Not Found"}, status_code=404)

def mock_requests_get(url, **kwargs):
    class MockResponse:
        def __init__(self, text):
            self.text = text
        def raise_for_status(self): pass

    if url.endswith('/api/schema'):
        return MockResponse("CREATE TABLE items (id TEXT);")


@patch('mcp_server.requests.post', side_effect=mock_requests_post)
@patch('mcp_server.requests.get', side_effect=mock_requests_get)
def test_mcp_get_database_schema(mock_get, mock_post):
    res = mcp_server.get_database_schema('alice')
    # Validates login happens, schema is fetched, and instructions are injected
    assert mock_post.call_count == 1
    assert mock_get.call_count == 1
    assert "CREATE TABLE" in res
    assert "added_by_uid = 'u_mocked'" in res


@patch('mcp_server.requests.post', side_effect=mock_requests_post)
def test_mcp_read_gsd_database_presets(mock_post):
    res_json = mcp_server.read_gsd_database('bob', preset='today')
    data = json.loads(res_json)
    assert len(data) == 1
    assert data[0]['content'] == 'Mocked Task'


@patch('mcp_server.requests.post', side_effect=mock_requests_post)
def test_mcp_read_gsd_database_raw_sql_security(mock_post):
    # Missing user_id in the query should be rejected (simulated by our mock)
    res1 = mcp_server.read_gsd_database('charlie', sql_query="SELECT * FROM items;")
    assert "API Error: Security violation" in res1
    
    # Including user_id should be accepted
    res2 = mcp_server.read_gsd_database('charlie', sql_query="SELECT * FROM items WHERE added_by_uid = 'u_mocked';")
    assert isinstance(json.loads(res2), list)


@patch('mcp_server.requests.post', side_effect=mock_requests_post)
def test_mcp_execute_sync_commands(mock_post):
    commands = [{"type": "item_add", "args": {"content": "New AI Task"}}]
    res = mcp_server.execute_gsd_sync_commands('dave', commands)
    
    assert "Successfully executed commands" in res
    
    # Extract the payload sent to the /api/sync endpoint (the second call, after login)
    sync_call_args = mock_post.call_args_list[1]
    payload = sync_call_args[1]['json']
    
    assert payload['user_id'] == 'u_mocked'
    assert len(payload['commands']) == 1
    
    # Verify MCPServer tool injected uuid and created_at automatically
    cmd = payload['commands'][0]
    assert cmd['type'] == 'item_add'
    assert 'uuid' in cmd
    assert 'created_at' in cmd


# --- share_gsd_project tool tests ---

def _mock_shares_response(payload, status_code=200):
    class MockResponse:
        def __init__(self):
            self._payload = payload
            self.status_code = status_code
            self.ok = status_code < 400
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

        def raise_for_status(self):
            if not self.ok:
                from requests.exceptions import HTTPError
                raise HTTPError(f"HTTP Error {self.status_code}", response=self)
    return MockResponse()


@patch('mcp_server.requests.post', return_value=_mock_shares_response({"ok": True, "shared_with": "bob", "cascaded": 1}))
def test_mcp_share_gsd_project_share(mock_post):
    res = mcp_server.share_gsd_project('alice', '#Work', 'bob')
    data = json.loads(res)
    assert data['ok'] is True
    assert data['cascaded'] == 1
    call = mock_post.call_args
    assert call[0][0].endswith('/api/shares')
    body = call[1]['json']
    assert body['username'] == 'alice'
    assert body['project_id'] == '#Work'
    assert body['target_username'] == 'bob'


@patch('mcp_server.requests.delete', return_value=_mock_shares_response({"ok": True, "revoked": 2}))
def test_mcp_share_gsd_project_unshare(mock_delete):
    res = mcp_server.share_gsd_project('alice', '#Work', 'bob', action='unshare')
    data = json.loads(res)
    assert data['revoked'] == 2
    assert mock_delete.call_args[0][0].endswith('/api/shares')


@patch('mcp_server.requests.get', return_value=_mock_shares_response([{"username": "alice", "role": "writer", "is_owner": True}]))
def test_mcp_share_gsd_project_list(mock_get):
    res = mcp_server.share_gsd_project('alice', '#Work', '', action='list')
    data = json.loads(res)
    assert data[0]['username'] == 'alice'
    assert mock_get.call_args[1]['params']['project_id'] == '#Work'


@patch('mcp_server.requests.post', return_value=_mock_shares_response({"error": "User 'ghost' not found."}, status_code=404))
def test_mcp_share_gsd_project_404(mock_post):
    res = mcp_server.share_gsd_project('alice', '#Work', 'ghost')
    assert res.startswith("API Error:")
    assert "not found" in res


@patch('mcp_server.requests.post', return_value=_mock_shares_response({"error": "You don't have access to that project."}, status_code=403))
def test_mcp_share_gsd_project_403(mock_post):
    res = mcp_server.share_gsd_project('alice', '#Work', 'bob')
    assert res.startswith("API Error:")
    assert "access" in res


def test_mcp_share_gsd_project_bad_action():
    res = mcp_server.share_gsd_project('alice', '#Work', 'bob', action='explode')
    assert res.startswith("API Error:")


@patch('mcp_server.subprocess.run')
def test_mcp_execute_gsd_cli(mock_run):
    mock_run.return_value.stdout = "Added task: Test (ID: 12345678)"
    mock_run.return_value.stderr = ""
    
    res = mcp_server.execute_gsd_cli(['add', 'Test task', '#work'], username='alice')
    assert "Added task: Test" in res
    
    # verify environment was set
    called_env = mock_run.call_args[1]['env']
    assert called_env['GSD_USER'] == 'alice'
    
    # verify command was constructed correctly
    called_cmd = mock_run.call_args[0][0]
    assert called_cmd[-3:] == ['add', 'Test task', '#work']
    assert 'gsd.py' in called_cmd[1]

@patch('mcp_server.subprocess.run')
def test_mcp_execute_gsd_cli_batch(mock_run):
    mock_run.return_value.stdout = "Success"
    mock_run.return_value.stderr = ""
    
    batch = [
        ['proj', 'add', 'NewProject'],
        ['add', 'Task 1', '#NewProject'],
        ['ls']
    ]
    res = mcp_server.execute_gsd_cli(batch, username='bob')
    
    assert mock_run.call_count == 3
    assert "--- Command [1/3]: proj add NewProject ---" in res
    assert "--- Command [2/3]: add Task 1 #NewProject ---" in res
    assert "--- Command [3/3]: ls ---" in res
    assert res.count("Success") == 3


@patch('mcp_server.subprocess.run')
def test_execute_gsd_cli_exit_code(mock_run):
    mock_run.return_value.stdout = "Error: No task found"
    mock_run.return_value.stderr = ""
    mock_run.return_value.returncode = 1

    res = mcp_server.execute_gsd_cli(['rm', 'deadbeef'], username='alice')
    assert res.endswith("[exit code 1]")