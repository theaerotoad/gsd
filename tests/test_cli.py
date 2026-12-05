import pytest
import os
from unittest.mock import patch, MagicMock
from argparse import Namespace
from datetime import datetime

from cli.config import Config
from cli.api_client import ApiClient, invalidate_metadata
from cli.query_compiler import QueryCompiler
import gsd

@pytest.fixture
def mock_cache(tmp_path):
    """Overrides the cache file location to use a temporary directory during tests."""
    cache_path = tmp_path / "gsd_cache.json"
    with patch('cli.config.Config.CACHE_FILE', str(cache_path)):
        yield cache_path

class TestApiClient:
    @patch('cli.api_client.requests.post')
    def test_api_login(self, mock_post):
        mock_post.return_value.json.return_value = {"user_id": "test-uuid-123", "username": "testuser"}
        mock_post.return_value.raise_for_status = MagicMock()
        
        client = ApiClient()
        client.username = "testuser"
        uid = client.login()
        
        assert uid == "test-uuid-123"
        mock_post.assert_called_once()
        assert "api/login" in mock_post.call_args[0][0]
        assert mock_post.call_args[1]["json"]["username"] == "testuser"

    @patch('cli.api_client.requests.post')
    def test_api_query(self, mock_post):
        mock_post.return_value.json.return_value = [{"id": "item-123", "content": "Test Item"}]
        mock_post.return_value.raise_for_status = MagicMock()
        
        client = ApiClient()
        client.user_id = "test-uuid-123"
        client.username = "testuser"
        
        res = client.query("SELECT * FROM items")
        assert len(res) == 1
        assert res[0]["id"] == "item-123"
        
        payload = mock_post.call_args[1]["json"]
        assert payload["sql_query"] == "SELECT * FROM items"

    @patch('cli.api_client.requests.post')
    def test_api_sync_commands(self, mock_post):
        mock_post.return_value.json.return_value = {"status": "ok"}
        mock_post.return_value.raise_for_status = MagicMock()
        
        client = ApiClient()
        client.user_id = "test-uuid-123"
        
        cmds = [{"type": "item_complete", "args": {"id": "123"}}]
        client.sync_commands(cmds)
        
        payload = mock_post.call_args[1]["json"]
        assert payload["user_id"] == "test-uuid-123"
        assert len(payload["commands"]) == 1
        assert "created_at" in payload["commands"][0]
        assert "uuid" in payload["commands"][0]

    @patch('cli.api_client.ApiClient.fetch_metadata')
    def test_api_get_cached_metadata_expiration(self, mock_fetch, mock_cache):
        import time
        import json
        client = ApiClient()
        
        # Scenario 1: Cache file doesn't exist
        client.get_cached_metadata()
        mock_fetch.assert_called_once()
        mock_fetch.reset_mock()
        
        # Create a dummy cache file
        with open(mock_cache, 'w') as f:
            json.dump({"projects": [], "labels": []}, f)
            
        # Scenario 2: Fresh cache file
        res = client.get_cached_metadata()
        mock_fetch.assert_not_called()
        assert "projects" in res
        
        # Scenario 3: Stale cache file (older than 10 mins)
        old_time = time.time() - 605
        os.utime(mock_cache, (old_time, old_time))
        client.get_cached_metadata()
        mock_fetch.assert_called_once()
        mock_fetch.reset_mock()
        
        # Scenario 4: Force refresh manually triggered
        os.utime(mock_cache, (time.time(), time.time()))  # Make fresh again
        client.get_cached_metadata(force_refresh=True)
        mock_fetch.assert_called_once()

    @patch('cli.api_client.requests.post')
    def test_metadata_no_full_sync(self, mock_post, mock_cache):
        import json

        def side_effect(url, json=None, **kwargs):
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            assert "/api/sync" not in url, "fetch_metadata must not trigger a full sync"
            assert "/api/query" in url
            sql = json["sql_query"]
            assert "test-uuid-123" in sql
            if "FROM projects" in sql:
                resp.json.return_value = [{"id": "p-1", "name": "Work", "is_deleted": 0}]
            elif "FROM labels" in sql:
                resp.json.return_value = [{"id": "l-1", "name": "urgent", "is_deleted": 0}]
            else:
                resp.json.return_value = []
            return resp

        mock_post.side_effect = side_effect

        client = ApiClient()
        client.user_id = "test-uuid-123"
        client.username = "testuser"

        meta = client.fetch_metadata()
        assert mock_post.call_count == 2
        assert len(meta["projects"]) == 1
        assert meta["projects"][0]["name"] == "Work"
        assert len(meta["labels"]) == 1
        assert meta["labels"][0]["name"] == "urgent"

        with open(mock_cache, 'r') as f:
            cached = json.load(f)
        assert cached == meta

        # Verify invalidate_metadata removes the cache file cleanly and is idempotent
        invalidate_metadata()
        assert not os.path.exists(mock_cache)
        invalidate_metadata()

class TestQueryCompiler:
    def test_compile_basic_filter(self):
        qc = QueryCompiler()
        qc.set_context("user-123")
        res = qc.compile("#work & p1")
        
        sql = res["sql"]
        assert "project_id IN" in sql
        assert "priority = ?" in sql
        # p1 = priority 1 (storage convention)
        assert 1 in res["params"]
        # The query compiler allows exact matches unless a wildcard (*) is specified
        assert "work" in res["params"]

    def test_compile_context_alias(self):
        qc = QueryCompiler()
        res = qc.compile("context:errands")
        assert "item_labels" in res["sql"]
        assert "errands" in res["params"]

    def test_compile_date_filter(self):
        qc = QueryCompiler()
        res = qc.compile("due:today")
        
        sql = res["sql"]
        assert "due_date LIKE ?" in sql
        
        today_str = datetime.now().strftime('%Y-%m-%d')
        assert any(today_str in str(p) for p in res["params"])

    def test_compile_empty(self):
        qc = QueryCompiler()
        res = qc.compile("")
        assert res["sql"] == "1=1"
        assert res["params"] == []


class TestCliCommands:
    @patch('gsd.ApiClient')
    def test_cmd_ls(self, MockClient, capsys):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [{"id": "proj1", "name": "Groceries"}],
            "labels": []
        }
        today_str = datetime.now().strftime('%Y-%m-%d')
        mock_client.query.return_value = [
            {
                "id": "uuid12345678", 
                "content": "Buy milk", 
                "priority": 1, 
                "project_id": "proj1",
                "project_name": "Groceries", 
                "due_date": f"{today_str}T12:00:00",
                "rrule": "FREQ=WEEKLY;INTERVAL=2",
                "completed_at": None,
                "label_names": "urgent,store",
                "checked": 0
            },
            {
                "id": "uuid87654321", 
                "content": "Done task", 
                "priority": 4, 
                "project_id": "proj1",
                "project_name": "Groceries", 
                "due_date": f"{today_str}T12:00:00",
                "rrule": None,
                "completed_at": f"{today_str}T12:00:00",
                "label_names": None,
                "checked": 1
            }
        ]
        
        args = Namespace(filter="active", command="ls", flat=False)
        gsd.cmd_ls(args)
        
        # Verify the correct SQL was sent
        mock_client.query.assert_called_once()
        sql = mock_client.query.call_args[0][0]
        assert "is_deleted" in sql
        assert "is_archived" in sql
        
        captured = capsys.readouterr()
        # Verify markdown checklist, relative dates, and project grouping
        assert "#Groceries\n" in captured.out
        assert "- [ ] uuid1234" in captured.out
        assert "Buy milk" in captured.out
        assert "p1" in captured.out
        assert f"due:{today_str}" in captured.out
        assert "(Today)" in captured.out
        assert "@urgent @store" in captured.out
        # In grouped mode, the inline #Groceries should be hidden
        assert "recurs every 2w" in captured.out
        assert "- [ ] uuid1234 p1 Buy milk @urgent @store" in captured.out
        assert "- [x] uuid8765" in captured.out
        assert "done:Today" in captured.out
        assert "As of " in captured.out
        assert "Showing 2 tasks matching 'active'" in captured.out
        
        # Test flat mode
        args_flat = Namespace(filter="active", command="ls", flat=True)
        gsd.cmd_ls(args_flat)
        captured_flat = capsys.readouterr()
        assert "#Groceries\n" not in captured_flat.out
        assert "#Groceries" in captured_flat.out

    @patch('gsd.ApiClient')
    def test_cmd_add(self, MockClient, mock_cache, capsys):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [{"id": "proj-uuid", "name": "work"}],
            "labels": [{"id": "lbl-uuid", "name": "urgent"}]
        }
        
        # Test NLP parsing passed directly to API client execution
        args = Namespace(text=["Fix", "bug", "#work", "@urgent", "p2", "due", "tomorrow"], command="add")
        gsd.cmd_add(args)
        
        mock_client.sync_commands.assert_called_once()
        cmds = mock_client.sync_commands.call_args[0][0]
        
        assert len(cmds) == 1
        item_cmd = cmds[0]
        assert item_cmd["type"] == "item_add"
        assert item_cmd["args"]["content"] == "Fix bug"
        assert item_cmd["args"]["project_id"] == "proj-uuid"
        assert "lbl-uuid" in item_cmd["args"]["label_ids"]
        assert item_cmd["args"]["priority"] == 2
        assert "due_date" in item_cmd["args"]
        
        captured = capsys.readouterr()
        assert "Priority [p2]" in captured.out
        assert "Project [#work]" in captured.out
        assert "Labels [@urgent]" in captured.out

    @patch('gsd.ApiClient')
    def test_cmd_add_default_inbox(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {"projects": [], "labels": []}
        
        args = Namespace(text="Task with no project", command="add")
        gsd.cmd_add(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["args"]["project_id"] == "00000000-0000-0000-0000-000000000000"

    @patch('gsd.ApiClient')
    def test_cmd_add_new_project_and_label(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [],
            "labels": []
        }
        
        args = Namespace(text="New thing #unknown @newlabel", command="add")
        gsd.cmd_add(args)
        
        mock_client.sync_commands.assert_called_once()
        cmds = mock_client.sync_commands.call_args[0][0]
        
        # Should generate project_add, label_add, AND item_add
        assert len(cmds) == 3
        types = [c["type"] for c in cmds]
        assert "project_add" in types
        assert "label_add" in types
        assert "item_add" in types

    @patch('gsd.ApiClient')
    def test_cmd_add_auto_refresh_on_cache_miss(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        
        # Simulating a stale cache that doesn't have the project
        mock_client.get_cached_metadata.return_value = {"projects": [], "labels": []}
        
        # Simulating fresh server data that DOES have the project
        mock_client.fetch_metadata.return_value = {
            "projects": [{"id": "remote-proj-123", "name": "work"}],
            "labels": []
        }
        
        args = Namespace(text="Task for work #work", command="add")
        gsd.cmd_add(args)
        
        mock_client.fetch_metadata.assert_called_once()
        cmds = mock_client.sync_commands.call_args[0][0]
        
        # Since it was found on the server, it shouldn't issue a project_add
        assert len(cmds) == 1
        assert cmds[0]["type"] == "item_add"
        assert cmds[0]["args"]["project_id"] == "remote-proj-123"

    @patch('gsd.ApiClient')
    def test_cmd_add_hierarchical_resolution(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [
                {"id": "p-work", "name": "work", "parent_id": None},
                {"id": "c-subwork-1", "name": "subwork", "parent_id": "p-work"},
                {"id": "p-personal", "name": "personal", "parent_id": None},
                {"id": "c-subwork-2", "name": "subwork", "parent_id": "p-personal"}
            ],
            "labels": []
        }
        
        # User disambiguates via path
        args = Namespace(text="Do thing #work/subwork", command="add")
        gsd.cmd_add(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["args"]["project_id"] == "c-subwork-1"

    @patch('gsd.ApiClient')
    def test_cmd_add_with_parent_and_order(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {"projects": [], "labels": []}
        
        # Mock resolve_item finding the parent and calculating bottom order
        def mock_query(sql):
            if "LIKE 'p-123%'" in sql:
                return [{"id": "p-123-full", "project_id": "proj-1", "current_labels": ""}]
            if "MAX(child_order)" in sql:
                return [{"mx": 5}]
            return []
            
        mock_client.query.side_effect = mock_query
        
        args = Namespace(text="Child task parent:p-123 bottom", command="add")
        gsd.cmd_add(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["args"]["parent_id"] == "p-123-full"
        assert cmds[0]["args"]["project_id"] == "proj-1"  # Inherits from parent
        assert cmds[0]["args"]["child_order"] == 6  # 5 + 1

    @patch('gsd.ApiClient')
    def test_cmd_add_with_relative_ordering(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {"projects": [], "labels": []}
        
        def mock_query(sql):
            if "LIKE 'abc1%'" in sql:
                # Target item resolve
                return [{"id": "abc1-full", "project_id": "proj-1", "parent_id": None, "current_labels": ""}]
            if "ORDER BY child_order ASC" in sql:
                # Siblings fetch
                return [
                    {"id": "other1", "child_order": 0},
                    {"id": "abc1-full", "child_order": 1},
                    {"id": "other2", "child_order": 2}
                ]
            return []
            
        mock_client.query.side_effect = mock_query
        
        args = Namespace(text="New task before:abc1", command="add")
        gsd.cmd_add(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        # We expect 1 item_add, and 2 item_updates (abc1 and other2 get shifted down)
        assert len(cmds) == 3
        
        item_add = next(c for c in cmds if c["type"] == "item_add")
        assert item_add["args"]["project_id"] == "proj-1"
        assert item_add["args"]["child_order"] == 1
        
        updates = [c for c in cmds if c["type"] == "item_update"]
        assert len(updates) == 2
        assert any(u["args"]["id"] == "abc1-full" and u["args"]["child_order"] == 2 for u in updates)
        assert any(u["args"]["id"] == "other2" and u["args"]["child_order"] == 3 for u in updates)

    @patch('gsd.ApiClient')
    def test_cmd_mod_parent_and_order(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {"projects": [], "labels": []}
        
        def mock_query(sql):
            if "LIKE 'child1%'" in sql:
                return [{"id": "child1-full", "parent_id": None, "project_id": None, "current_labels": ""}]
            if "LIKE 'new-parent%'" in sql:
                return [{"id": "new-parent-full", "project_id": "proj-2", "current_labels": ""}]
            return []
            
        mock_client.query.side_effect = mock_query
        
        args = Namespace(id="child1", text=["parent:new-parent", "top"], command="mod")
        gsd.cmd_mod(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["args"]["parent_id"] == "new-parent-full"
        assert cmds[0]["args"]["project_id"] == "proj-2"
        assert cmds[0]["args"]["child_order"] == -1

    @patch('gsd.ApiClient')
    def test_cmd_add_ambiguous_project_aborts(self, MockClient, mock_cache, capsys):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [
                {"id": "p-work", "name": "work", "parent_id": None},
                {"id": "c-subwork-1", "name": "subwork", "parent_id": "p-work"},
                {"id": "p-personal", "name": "personal", "parent_id": None},
                {"id": "c-subwork-2", "name": "subwork", "parent_id": "p-personal"}
            ],
            "labels": []
        }
        
        # Ambiguous flat name
        args = Namespace(text="Do thing #subwork", command="add")
        with pytest.raises(SystemExit) as exc:
            gsd.cmd_add(args)
        assert exc.value.code == 1
        
        # Verify it safely aborted without making sync changes
        mock_client.sync_commands.assert_not_called()
        captured = capsys.readouterr()
        assert "ambiguous" in captured.out
        assert "parent path" in captured.out

    @patch('gsd.ApiClient')
    def test_cmd_do(self, MockClient):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.query.return_value = [{"id": "full-uuid-1234", "current_labels": ""}]
        
        args = Namespace(id="full-uu", command="do")
        gsd.cmd_do(args)
        
        # Verify query was called to resolve short ID
        mock_client.query.assert_called_once()
        sql = mock_client.query.call_args[0][0]
        assert "LIKE 'full-uu%'" in sql
        
        # Verify complete command was sent
        mock_client.sync_commands.assert_called_once()
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["type"] == "item_complete"
        assert cmds[0]["args"]["id"] == "full-uuid-1234"

    @patch('gsd.ApiClient')
    def test_cmd_rm(self, MockClient):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.query.return_value = [{"id": "full-uuid-1234", "current_labels": ""}]
        
        args = Namespace(id="full", command="rm")
        gsd.cmd_rm(args)
        
        mock_client.sync_commands.assert_called_once()
        cmds = mock_client.sync_commands.call_args[0][0]
        assert cmds[0]["type"] == "item_delete"

    @patch('gsd.ApiClient')
    def test_cmd_mod_list_text(self, MockClient, mock_cache, capsys):
        # tests that nargs=argparse.REMAINDER list format is parsed properly
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        
        mock_client.query.return_value = [{
            "id": "full-uuid-1234",
            "content": "Old title",
            "priority": 4,
            "project_id": "old-proj",
            "current_labels": "lbl-errands"
        }]
        mock_client.get_cached_metadata.return_value = {
            "projects": [],
            "labels": [{"id": "lbl-errands", "name": "errands"}, {"id": "lbl-calls", "name": "calls"}]
        }
        
        # Argparse provides REMAINDER as a list of strings
        args = Namespace(id="full", text=["-@errands", "+@calls"], command="mod")
        gsd.cmd_mod(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        item_cmd = cmds[0]
        assert "lbl-calls" in item_cmd["args"]["label_ids"]
        assert "lbl-errands" not in item_cmd["args"]["label_ids"]
        # content should NOT be in args because mod only changes attributes
        assert "content" not in item_cmd["args"]
        
        captured = capsys.readouterr()
        assert "+@calls" in captured.out
        assert "-@errands" in captured.out

    @patch('gsd.ApiClient')
    def test_cmd_mod_multiple_ids(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        
        def mock_query(sql):
            if "abc1" in sql: return [{"id": "abc1-full", "current_labels": ""}]
            if "def2" in sql: return [{"id": "def2-full", "current_labels": ""}]
            return []
            
        mock_client.query.side_effect = mock_query
        mock_client.get_cached_metadata.return_value = {"projects": [], "labels": []}
        
        args = Namespace(id="abc1,", text=["def2", "p1"], command="mod")
        gsd.cmd_mod(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        # Should be two item_update commands
        assert len(cmds) == 2
        assert cmds[0]["args"]["id"] == "abc1-full"
        assert cmds[0]["args"]["priority"] == 1
        assert cmds[1]["args"]["id"] == "def2-full"
        assert cmds[1]["args"]["priority"] == 1

    @patch('gsd.ApiClient')
    def test_cmd_proj_add_and_rm(self, MockClient, mock_cache, capsys):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [{"id": "p-123", "name": "work"}],
            "labels": []
        }
        
        args = Namespace(command="proj", proj_cmd="add", name="subwork", parent="work")
        gsd.cmd_proj(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["type"] == "project_add"
        assert cmds[0]["args"]["name"] == "subwork"
        assert cmds[0]["args"]["parent_id"] == "p-123"
        
        captured = capsys.readouterr()
        assert "Project 'subwork' created." in captured.out
        assert "Parent [#work]" in captured.out
        
        args = Namespace(command="proj", proj_cmd="rm", name="work")
        gsd.cmd_proj(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["type"] == "project_delete"
        assert cmds[0]["args"]["id"] == "p-123"

    @patch('gsd.ApiClient')
    def test_cmd_proj_add_with_modifiers(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [
                {"id": "p-123", "name": "work", "parent_id": None, "child_order": 0},
                {"id": "p-456", "name": "personal", "parent_id": None, "child_order": 1}
            ],
            "labels": []
        }
        
        args = Namespace(command="proj", proj_cmd="add", name=["SubWork", "parent:work", "top"], parent=None)
        gsd.cmd_proj(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 2
        
        add_cmd = next(c for c in cmds if c["type"] == "project_add")
        assert add_cmd["args"]["name"] == "SubWork"
        assert add_cmd["args"]["parent_id"] == "p-123"
        assert add_cmd["args"]["child_order"] == 0
        
        update_cmd = next(c for c in cmds if c["type"] == "project_update")
        assert update_cmd["args"]["id"] == add_cmd["args"]["id"]
        assert update_cmd["args"]["child_order"] == 0

    @patch('gsd.ApiClient')
    def test_cmd_proj_mod_order_and_nesting(self, MockClient, mock_cache, capsys):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        
        mock_client.get_cached_metadata.return_value = {
            "projects": [
                {"id": "p-123", "name": "work", "parent_id": None, "child_order": 0},
                {"id": "p-456", "name": "personal", "parent_id": None, "child_order": 1},
                {"id": "p-789", "name": "hobby", "parent_id": None, "child_order": 2}
            ],
            "labels": []
        }
        
        # Nest hobby under work, and put it before personal? Actually we'll just put it top
        args = Namespace(command="proj", proj_cmd="mod", name="hobby", text=["parent:work", "top"])
        gsd.cmd_proj(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        # Should just be one update since it has no siblings under 'work' yet
        assert len(cmds) == 1
        assert cmds[0]["type"] == "project_update"
        assert cmds[0]["args"]["id"] == "p-789"
        assert cmds[0]["args"]["parent_id"] == "p-123"
        assert cmds[0]["args"]["child_order"] == 0
        
        captured = capsys.readouterr()
        assert "Parent [#None -> #work]" in captured.out
        assert "Order [2 -> 0]" in captured.out

    @patch('gsd.ApiClient')
    def test_cmd_proj_rm_inbox_blocked(self, MockClient, mock_cache, capsys):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {"projects": [], "labels": []}
        
        args = Namespace(command="proj", proj_cmd="rm", name="inbox")
        with pytest.raises(SystemExit) as exc:
            gsd.cmd_proj(args)
        assert exc.value.code == 1
        
        # Verify it safely aborted without making sync changes
        mock_client.sync_commands.assert_not_called()
        captured = capsys.readouterr()
        assert "Cannot delete Inbox" in captured.out

    @patch('gsd.ApiClient')
    def test_cmd_proj_rm_success_messaging(self, MockClient, mock_cache, capsys):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [{"id": "p-123", "name": "work"}],
            "labels": []
        }
        mock_client.query.return_value = [{"c": 5}]
        
        args = Namespace(command="proj", proj_cmd="rm", name="work", force=True)
        gsd.cmd_proj(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["type"] == "project_delete"
        assert cmds[0]["args"]["id"] == "p-123"
        
        # Verify the new descriptive messaging is printed
        captured = capsys.readouterr()
        assert "Project 'work' deleted" in captured.out
        assert "5 tasks moved to the Inbox" in captured.out

    @patch('gsd.ApiClient')
    def test_cmd_label_add_and_rm(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [],
            "labels": [{"id": "l-123", "name": "errands"}]
        }
        
        args = Namespace(command="label", label_cmd="add", name="@calls")
        gsd.cmd_label(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["type"] == "label_add"
        assert cmds[0]["args"]["name"] == "calls"
        
        args = Namespace(command="label", label_cmd="rm", name="@errands")
        gsd.cmd_label(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["type"] == "label_delete"
        assert cmds[0]["args"]["id"] == "l-123"

    @patch('gsd.ApiClient')
    def test_cmd_label_add_with_modifiers(self, MockClient, mock_cache):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        mock_client.get_cached_metadata.return_value = {
            "projects": [],
            "labels": [
                {"id": "l-123", "name": "errands", "item_order": 0},
                {"id": "l-456", "name": "calls", "item_order": 1}
            ]
        }
        
        args = Namespace(command="label", label_cmd="add", name=["urgent", "top"])
        gsd.cmd_label(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        # 1 add + 1 update for urgent + 2 updates for errands and calls shifting down
        assert len(cmds) == 4
        
        add_cmd = next(c for c in cmds if c["type"] == "label_add")
        assert add_cmd["args"]["name"] == "urgent"
        assert add_cmd["args"]["item_order"] == 0
        
        urgent_update = next(c for c in cmds if c["type"] == "label_update" and c["args"]["id"] == add_cmd["args"]["id"])
        assert urgent_update["args"]["item_order"] == 0
        
        errands_update = next(c for c in cmds if c["type"] == "label_update" and c["args"]["id"] == "l-123")
        assert errands_update["args"]["item_order"] == 1

    @patch('gsd.ApiClient')
    def test_cmd_label_mod_order_and_rename(self, MockClient, mock_cache, capsys):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        
        mock_client.get_cached_metadata.return_value = {
            "projects": [],
            "labels": [
                {"id": "l-123", "name": "errands", "item_order": 0},
                {"id": "l-456", "name": "calls", "item_order": 1},
                {"id": "l-789", "name": "urgent", "item_order": 2}
            ]
        }
        
        # Rename 'calls' and move it before 'errands' (which means to the top, index 0)
        args = Namespace(command="label", label_cmd="mod", name="calls", text=["phonecalls", "before:errands"])
        gsd.cmd_label(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        # 'calls' (l-456) gets item_order 0, 'errands' (l-123) shifts to 1
        assert len(cmds) == 2
        
        l456_update = next(c for c in cmds if c["args"]["id"] == "l-456")
        assert l456_update["args"]["name"] == "phonecalls"
        assert l456_update["args"]["item_order"] == 0
        
        l123_update = next(c for c in cmds if c["args"]["id"] == "l-123")
        assert l123_update["args"]["item_order"] == 1
        
        captured = capsys.readouterr()
        assert "Name [calls -> phonecalls]" in captured.out
        assert "Order [1 -> 0]" in captured.out

    @patch('gsd.ApiClient')
    def test_cmd_edit(self, MockClient):
        mock_client = MockClient.return_value
        mock_client.login.return_value = "user-123"
        
        # Edit command resolves item just to check it exists and get full UUID
        mock_client.query.return_value = [{"id": "full-uuid-1234", "current_labels": ""}]
        
        args = Namespace(id="full", text=["New", "title", "here"], command="edit")
        gsd.cmd_edit(args)
        
        cmds = mock_client.sync_commands.call_args[0][0]
        assert len(cmds) == 1
        assert cmds[0]["type"] == "item_update"
        assert cmds[0]["args"]["id"] == "full-uuid-1234"
        assert cmds[0]["args"]["content"] == "New title here"

    def test_ls_p1_only_p1(self, fake_cli, capsys):
        gsd.cmd_add(Namespace(text=["Urgent task p1"]))
        gsd.cmd_add(Namespace(text=["Low priority task p4"]))
        capsys.readouterr()

        gsd.cmd_ls(Namespace(filter="p1", flat=True))
        out = capsys.readouterr().out

        assert "Urgent task" in out
        assert "Low priority task" not in out

    def test_ls_question_mark(self, fake_cli, capsys):
        gsd.cmd_add(Namespace(text=["Why? Because #P"]))
        capsys.readouterr()

        gsd.cmd_ls(Namespace(filter="Why? #P", flat=True))
        out = capsys.readouterr().out

        assert "Why? Because" in out

    def test_ls_bad_date_exit_1(self, fake_cli, capsys):
        with pytest.raises(SystemExit) as exc:
            gsd.cmd_ls(Namespace(filter="due before: blorp", flat=True))

        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "Could not understand date" in out