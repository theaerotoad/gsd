import os
import json
import requests
import uuid
from datetime import datetime, timezone
from cli.config import Config

class ApiClient:
    """
    Handles all HTTP communication with the GSD backend.
    Mirrors the network layer utilized by the Web UI and MCP Server.
    """
    def __init__(self):
        self.base_url = Config.URL
        self.username = Config.USER
        self.user_id = None
    
    def login(self):
        """Resolves the username to a UUID using the backend."""
        res = requests.post(f"{self.base_url}/api/login", json={"username": self.username}, timeout=5)
        res.raise_for_status()
        data = res.json()
        self.user_id = data["user_id"]
        return self.user_id

    def query(self, sql_query):
        """Executes a read-only query through the safe backend endpoint."""
        if not self.user_id:
            self.login()
            
        payload = {
            "username": self.username,
            "sql_query": sql_query
        }
        res = requests.post(f"{self.base_url}/api/query", json=payload, timeout=10)
        res.raise_for_status()
        return res.json()

    def fetch_metadata(self):
        """Fetches active projects and labels via read-only queries instead of a full sync."""
        if not self.user_id:
            self.login()

        proj_sql = (
            "SELECT * FROM projects "
            "WHERE IFNULL(is_deleted, 0) = 0 "
            f"AND (id IN (SELECT project_id FROM collaborators WHERE user_id = '{self.user_id}') "
            f"OR added_by_uid = '{self.user_id}' "
            "OR id LIKE '00000000-0000-0000-0000-%')"
        )
        label_sql = (
            f"SELECT * FROM labels WHERE IFNULL(is_deleted, 0) = 0 AND '{self.user_id}' != '' "
            f"AND (added_by_uid IS NULL OR added_by_uid = '' OR added_by_uid = '{self.user_id}')"
        )

        projects = self.query(proj_sql)
        labels = self.query(label_sql)

        cache_data = {
            "projects": projects if isinstance(projects, list) else [],
            "labels": labels if isinstance(labels, list) else [],
        }

        os.makedirs(os.path.dirname(os.path.abspath(Config.CACHE_FILE)), exist_ok=True)
        with open(Config.CACHE_FILE, 'w') as f:
            json.dump(cache_data, f)

        return cache_data

    def invalidate_metadata(self):
        """Clears the local metadata cache file."""
        invalidate_metadata()
    
    def get_cached_metadata(self, force_refresh=False):
        """Returns cached metadata or fetches if missing or stale."""
        import time
        if force_refresh or not os.path.exists(Config.CACHE_FILE):
            return self.fetch_metadata()
            
        # Refresh if cache is older than 10 minutes
        if (time.time() - os.path.getmtime(Config.CACHE_FILE)) > 600:
            return self.fetch_metadata()

        with open(Config.CACHE_FILE, 'r') as f:
            return json.load(f)

    def sync_commands(self, commands):
        """Sends mutation commands to the backend."""
        if not self.user_id:
            self.login()
            
        for cmd in commands:
            if 'uuid' not in cmd:
                cmd['uuid'] = str(uuid.uuid4())
            if 'created_at' not in cmd:
                cmd['created_at'] = datetime.now(timezone.utc).isoformat()
                
        payload = {
            "user_id": self.user_id,
            "sync_token": 0,  
            "commands": commands
        }
        res = requests.post(f"{self.base_url}/api/sync", json=payload, timeout=10)
        res.raise_for_status()
        return res.json()


def invalidate_metadata():
    """Removes the local metadata cache file if it exists."""
    if os.path.exists(Config.CACHE_FILE):
        try:
            os.remove(Config.CACHE_FILE)
        except OSError:
            pass