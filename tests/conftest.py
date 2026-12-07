import os
import tempfile
import pytest
import sys
from unittest.mock import patch

# Add the root directory to sys.path so we can import server
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from server import app, CONFIG, init_db, get_db_connection
from tests.cli_fakes import FakeClient

@pytest.fixture
def test_app():
    db_fd, db_path = tempfile.mkstemp()
    os.close(db_fd)
    os.unlink(db_path)
    
    # Save original config
    original_db = CONFIG['DB_PATH']
    original_data_dir = CONFIG['DATA_DIR']
    original_schema = CONFIG['SCHEMA_PATH']
    
    server_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    schema_path = os.path.join(server_dir, 'schema.sql')
    
    temp_schema_path = None
    if not os.path.exists(schema_path):
        temp_schema_fd, temp_schema_path = tempfile.mkstemp(suffix='.sql')
        with open(temp_schema_path, 'w') as f:
            f.write("""
CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT);
CREATE TABLE transaction_log (id INTEGER PRIMARY KEY AUTOINCREMENT, cmd_uuid TEXT, table_affected TEXT, row_id TEXT, operation TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE items (id TEXT PRIMARY KEY, content TEXT, project_id TEXT, section_id TEXT, parent_id TEXT, child_order INTEGER, priority INTEGER, due_date TEXT, due_string TEXT, rrule TEXT, checked INTEGER, is_deleted INTEGER, is_archived INTEGER, added_by_uid TEXT, created_at TEXT, updated_at TEXT, completed_at TEXT);
CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, color INTEGER, parent_id TEXT, child_order INTEGER, added_by_uid TEXT, is_deleted INTEGER, is_shared INTEGER, is_favorite INTEGER);
CREATE TABLE collaborators (user_id TEXT, project_id TEXT, role TEXT);
CREATE TABLE labels (id TEXT PRIMARY KEY, name TEXT, color INTEGER, is_deleted INTEGER, item_order INTEGER, added_by_uid TEXT);
CREATE TABLE item_labels (item_id TEXT, label_id TEXT, UNIQUE(item_id, label_id));
CREATE TABLE saved_filters (id TEXT PRIMARY KEY, user_id TEXT, name TEXT, query TEXT, color INTEGER, item_order INTEGER, is_favorite INTEGER, is_deleted INTEGER);
            """)
        schema_path = temp_schema_path
        
    CONFIG['DB_PATH'] = db_path
    CONFIG['DATA_DIR'] = os.path.dirname(db_path)
    CONFIG['SCHEMA_PATH'] = schema_path
    
    app.config['TESTING'] = True

    with app.app_context():
        init_db()

    yield app

    # Teardown
    if os.path.exists(db_path):
        os.unlink(db_path)
    if temp_schema_path:
        os.close(temp_schema_fd)
        os.unlink(temp_schema_path)
    
    CONFIG['DB_PATH'] = original_db
    CONFIG['DATA_DIR'] = original_data_dir
    CONFIG['SCHEMA_PATH'] = original_schema


@pytest.fixture
def client(test_app):
    return test_app.test_client()


@pytest.fixture
def db_conn(test_app):
    conn = get_db_connection()
    yield conn
    conn.close()


@pytest.fixture
def fake_cli(tmp_path):
    cache_path = tmp_path / "gsd_cache.json"
    fc = FakeClient()
    with patch('cli.config.Config.CACHE_FILE', str(cache_path)), \
         patch('gsd.ApiClient', return_value=fc):
        yield fc
    fc.close()