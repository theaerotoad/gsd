import uuid
import datetime
import pytest

def test_login_new_user(client):
    res = client.post('/api/login', json={'username': 'alice'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['username'] == 'alice'
    assert 'user_id' in data

def test_login_existing_user(client):
    res1 = client.post('/api/login', json={'username': 'Bob'})
    res2 = client.post('/api/login', json={'username': 'bob '})
    
    assert res1.status_code == 200
    assert res2.status_code == 200
    assert res1.get_json()['user_id'] == res2.get_json()['user_id']
    # The original case 'Bob' should be preserved and returned on subsequent logins
    assert res2.get_json()['username'] == 'Bob'
    
def test_login_no_username(client):
    res = client.post('/api/login', json={})
    assert res.status_code == 400

def test_schema_endpoint(client):
    res = client.get('/api/schema')
    assert res.status_code == 200
    assert 'CREATE TABLE' in res.data.decode()

def test_sync_no_payload(client):
    res = client.post('/api/sync', json={})
    assert res.status_code == 400

def test_sync_item_add_and_update(client):
    user_res = client.post('/api/login', json={'username': 'charlie'})
    user_id = user_res.get_json()['user_id']

    item_id = str(uuid.uuid4())
    cmd_add_uuid = str(uuid.uuid4())
    time_now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    
    # 1. Add item
    add_payload = {
        'user_id': user_id,
        'sync_token': 0,
        'commands': [
            {
                'uuid': cmd_add_uuid,
                'type': 'item_add',
                'created_at': time_now,
                'args': {
                    'id': item_id,
                    'content': 'Test task',
                    'project_id': 'proj1'
                }
            }
        ]
    }
    
    res = client.post('/api/sync', json=add_payload)
    assert res.status_code == 200
    data = res.get_json()
    assert cmd_add_uuid in data['processed']
    assert data['sync_token'] > 0
    
    items_updated = [u for u in data['updates'] if u.get('type') == 'item']
    assert len(items_updated) == 1
    assert items_updated[0]['id'] == item_id
    assert items_updated[0]['content'] == 'Test task'

    sync_token = data['sync_token']

    # 2. Update item
    cmd_update_uuid = str(uuid.uuid4())
    update_time = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=1)).isoformat()
    update_payload = {
        'user_id': user_id,
        'sync_token': sync_token,
        'commands': [
            {
                'uuid': cmd_update_uuid,
                'type': 'item_update',
                'created_at': update_time,
                'args': {
                    'id': item_id,
                    'content': 'Updated task'
                }
            }
        ]
    }

    res2 = client.post('/api/sync', json=update_payload)
    assert res2.status_code == 200
    data2 = res2.get_json()
    assert cmd_update_uuid in data2['processed']
    
    items_updated_2 = [u for u in data2['updates'] if u.get('type') == 'item' and u.get('id') == item_id]
    assert len(items_updated_2) == 1
    assert items_updated_2[0]['content'] == 'Updated task'

def test_sync_lww_stale_update(client):
    user_res = client.post('/api/login', json={'username': 'dave'})
    user_id = user_res.get_json()['user_id']
    
    item_id = str(uuid.uuid4())
    time_base = datetime.datetime.now(datetime.timezone.utc)
    time_fresh = (time_base + datetime.timedelta(seconds=10)).isoformat()
    time_stale = (time_base - datetime.timedelta(seconds=10)).isoformat()
    
    # Add item with a "fresh" created_at/updated_at time
    client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'item_add',
            'created_at': time_fresh,
            'args': {'id': item_id, 'content': 'Original'}
        }]
    })
    
    # Try to send a stale update
    cmd_update_uuid = str(uuid.uuid4())
    res = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': [{
            'uuid': cmd_update_uuid,
            'type': 'item_update',
            'created_at': time_stale,
            'args': {'id': item_id, 'content': 'Stale Content'}
        }]
    })
    
    assert res.status_code == 200
    data = res.get_json()
    assert cmd_update_uuid in data['processed']
    
    # Content should not be updated since the timestamp is older
    items_updated = [u for u in data['updates'] if u.get('type') == 'item' and u.get('id') == item_id]
    assert len(items_updated) == 1
    assert items_updated[0]['content'] == 'Original'

def test_sync_item_delete(client):
    user_res = client.post('/api/login', json={'username': 'eve'})
    user_id = user_res.get_json()['user_id']
    
    item_id = str(uuid.uuid4())
    
    res1 = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'item_add',
            'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'args': {'id': item_id, 'content': 'To be deleted'}
        }]
    })
    sync_token = res1.get_json()['sync_token']
    
    res2 = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': sync_token,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'item_delete',
            'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'args': {'id': item_id}
        }]
    })
    
    data2 = res2.get_json()
    assert len(data2['deletes']) == 1
    assert data2['deletes'][0]['id'] == item_id

def test_sync_project_delete_cascades_to_inbox(client):
    user_res = client.post('/api/login', json={'username': 'delete_tester'})
    user_id = user_res.get_json()['user_id']
    
    proj_id = str(uuid.uuid4())
    sub_proj_id = str(uuid.uuid4())
    item_id = str(uuid.uuid4())
    
    # Setup: 1 Project, 1 Sub-Project, 1 Item in the Project
    client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': [
            {'uuid': str(uuid.uuid4()), 'type': 'project_add', 'args': {'id': proj_id, 'name': 'Root'}},
            {'uuid': str(uuid.uuid4()), 'type': 'project_add', 'args': {'id': sub_proj_id, 'name': 'Sub', 'parent_id': proj_id}},
            {'uuid': str(uuid.uuid4()), 'type': 'item_add', 'args': {'id': item_id, 'content': 'Orphaned Task', 'project_id': proj_id}}
        ]
    })
    
    # Delete the root project
    client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0, # Force full fetch next
        'commands': [
            {'uuid': str(uuid.uuid4()), 'type': 'project_delete', 'args': {'id': proj_id}}
        ]
    })
    
    # Fetch fresh state
    res = client.post('/api/sync', json={'user_id': user_id, 'sync_token': 0, 'commands': []})
    updates = res.get_json()['updates']
    
    # Assertions
    inbox_id = '00000000-0000-0000-0000-000000000000'
    
    # 1. Project should be gone
    assert len([u for u in updates if u.get('id') == proj_id]) == 0
    
    # 2. Sub-project should now be at the root (parent_id is None/null)
    sub_proj = next((u for u in updates if u.get('id') == sub_proj_id), None)
    assert sub_proj is not None
    assert sub_proj.get('parent_id') is None
    
    # 3. Item should be moved to Inbox
    item = next((u for u in updates if u.get('id') == item_id), None)
    assert item is not None
    assert item.get('project_id') == inbox_id


def test_sync_project_share(client):
    # Setup users
    user_res = client.post('/api/login', json={'username': 'frank'})
    frank_id = user_res.get_json()['user_id']
    
    user_res2 = client.post('/api/login', json={'username': 'grace'})
    grace_id = user_res2.get_json()['user_id']
    
    project_id = str(uuid.uuid4())
    
    # Frank creates a project
    client.post('/api/sync', json={
        'user_id': frank_id,
        'sync_token': 0,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'project_add',
            'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'args': {'id': project_id, 'name': 'Secret Project'}
        }]
    })
    
    # Grace syncs, she should NOT see it
    grace_sync = client.post('/api/sync', json={'user_id': grace_id, 'sync_token': 0, 'commands': []})
    assert len([u for u in grace_sync.get_json()['updates'] if u.get('id') == project_id]) == 0
    
    # Frank shares it with Grace
    client.post('/api/sync', json={
        'user_id': frank_id,
        'sync_token': 0,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'project_share',
            'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'args': {'id': project_id, 'username': 'grace'}
        }]
    })
    
    # Grace syncs again, she should now see it
    grace_sync2 = client.post('/api/sync', json={'user_id': grace_id, 'sync_token': 0, 'commands': []})
    projects_seen = [u for u in grace_sync2.get_json()['updates'] if u.get('type') == 'project' and u.get('id') == project_id]
    assert len(projects_seen) == 1
    assert projects_seen[0]['name'] == 'Secret Project'

def test_sync_item_archive(client):
    user_res = client.post('/api/login', json={'username': 'heidi'})
    user_id = user_res.get_json()['user_id']
    
    item_id = str(uuid.uuid4())
    
    res1 = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'item_add',
            'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'args': {'id': item_id, 'content': 'To be archived'}
        }]
    })
    sync_token = res1.get_json()['sync_token']
    
    # Archive item
    res2 = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': sync_token,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'item_archive',
            'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'args': {'id': item_id}
        }]
    })
    
    # An archived item should either come through in updates (if it's not a full sync pruning) 
    # Let's check initial sync pruning (sync_token = 0). It shouldn't appear!
    res_pruned = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': []
    })
    
    data = res_pruned.get_json()
    items = [u for u in data['updates'] if u.get('type') == 'item' and u.get('id') == item_id]
    assert len(items) == 0

def test_query_endpoint_presets_and_security(client, db_conn):
    user_res = client.post('/api/login', json={'username': 'query_tester'})
    user_id = user_res.get_json()['user_id']
    
    # Add a task due today bypassing sync to write directly to DB
    db_conn.execute("""
        INSERT INTO items (id, content, added_by_uid, is_deleted, is_archived, checked, due_date) 
        VALUES ('q1', 'Query Task', ?, 0, 0, 0, date('now', 'localtime'))
    """, (user_id,))
    db_conn.commit()
    
    # 1. Test Preset
    res = client.post('/api/query', json={'username': 'query_tester', 'preset': 'today'})
    assert res.status_code == 200
    data = res.get_json()
    assert len(data) == 1
    assert data[0]['id'] == 'q1'
    
    # 2. Test Raw SQL Security rejection (missing user_id)
    res2 = client.post('/api/query', json={
        'username': 'query_tester', 
        'sql_query': 'SELECT * FROM items'
    })
    assert res2.status_code == 403
    assert 'Security violation' in res2.get_json()['error']
    
    # 3. Test Raw SQL Allowed
    res3 = client.post('/api/query', json={
        'username': 'query_tester', 
        'sql_query': f"SELECT * FROM items WHERE added_by_uid = '{user_id}'"
    })
    assert res3.status_code == 200
    assert len(res3.get_json()) == 1

def test_query_endpoint_mutation_blocked(client):
    user_res = client.post('/api/login', json={'username': 'hacker'})
    user_id = user_res.get_json()['user_id']
    
    # Attempt to execute a DELETE statement via the query API
    res = client.post('/api/query', json={
        'username': 'hacker',
        'sql_query': f"DELETE FROM items WHERE added_by_uid = '{user_id}'"
    })
    
    # The read-only SQLite connection must throw an OperationalError
    assert res.status_code == 400
    error_msg = res.get_json()['error']
    assert 'Database Execution Error' in error_msg
    assert 'readonly database' in error_msg.lower()


def test_sync_full_seed_propagation(client):
    """
    Ensures that a full sync (sync_token = 0) properly sends down the system seeds
    (default projects and labels) which were seeded during initialization and have
    no transaction_log entries.
    """
    user_res = client.post('/api/login', json={'username': 'seed_tester'})
    user_id = user_res.get_json()['user_id']
    
    res = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': []
    })
    
    assert res.status_code == 200
    data = res.get_json()
    updates = data['updates']
    
    # Verify System Projects
    projects = [u for u in updates if u.get('type') == 'project']
    proj_ids = [p['id'] for p in projects]
    assert '00000000-0000-0000-0000-000000000000' in proj_ids  # Inbox
    assert '00000000-0000-0000-0000-000000000001' in proj_ids  # Personal
    assert '00000000-0000-0000-0000-000000000002' in proj_ids  # Work
    
    # Verify System Labels
    labels = [u for u in updates if u.get('type') == 'label']
    label_ids = [l['id'] for l in labels]
    assert '00000000-0000-0000-0000-000000000010' in label_ids  # calls
    assert '00000000-0000-0000-0000-000000000011' in label_ids  # errands


def test_sync_delta_skips_seeds(client):
    """
    Ensures that a delta sync (sync_token > 0) does not unnecessarily send down
    system seeds if they haven't been modified.
    """
    user_res = client.post('/api/login', json={'username': 'delta_tester'})
    user_id = user_res.get_json()['user_id']

    # Trigger an initial mutation so the sync_token advances > 0
    client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': [{
            'uuid': 'init-cmd-123',
            'type': 'item_add',
            'args': {'id': 'init-item-123', 'content': 'Init'}
        }]
    })

    # 1. Get initial token
    res1 = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': []
    })
    token = res1.get_json()['sync_token']
    assert token > 0
    
    # 2. Perform delta sync
    res2 = client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': token,
        'commands': []
    })
    
    data = res2.get_json()
    updates = data['updates']
    
    # System seeds shouldn't be sent down again since they weren't in the delta log
    system_seeds = [u for u in updates if u.get('id', '').startswith('00000000-0000-0000-0000-')]
    assert len(system_seeds) == 0