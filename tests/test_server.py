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

# --- SHARING CORE / REST ENDPOINT TESTS ---

def _mk_proj(client, user_id, name, parent_id=None):
    pid = str(uuid.uuid4())
    client.post('/api/sync', json={
        'user_id': user_id,
        'sync_token': 0,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'project_add',
            'args': {'id': pid, 'name': name, 'parent_id': parent_id}
        }]
    })
    return pid

def test_rest_share_basic_and_list(client):
    alice_id = client.post('/api/login', json={'username': 'alice'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'bob'})

    proj_id = _mk_proj(client, alice_id, 'ShareBase')
    res = client.post('/api/shares', json={
        'username': 'alice', 'project_id': proj_id, 'target_username': 'bob'
    })
    assert res.status_code == 200
    data = res.get_json()
    assert data['ok'] is True
    assert data['shared_with'] == 'bob'
    assert data['cascaded'] == 0

    # GET lists collaborators
    res = client.get(f'/api/shares?username=alice&project_id={proj_id}')
    assert res.status_code == 200
    shares = res.get_json()
    usernames = {s['username'] for s in shares}
    assert 'alice' in usernames and 'bob' in usernames
    assert any(s['is_owner'] for s in shares)

def test_rest_share_unknown_user_404(client):
    alice_id = client.post('/api/login', json={'username': 'alice2'}).get_json()['user_id']
    proj_id = _mk_proj(client, alice_id, 'NoTarget')
    res = client.post('/api/shares', json={
        'username': 'alice2', 'project_id': proj_id, 'target_username': 'ghost'
    })
    assert res.status_code == 404

def test_rest_share_unknown_project_404(client):
    client.post('/api/login', json={'username': 'alice3'})
    res = client.post('/api/shares', json={
        'username': 'alice3', 'project_id': 'no-such-project-uuid', 'target_username': 'alice3'
    })
    assert res.status_code == 404

def test_rest_share_no_access_403(client):
    alice_id = client.post('/api/login', json={'username': 'owner4'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'intruder4'})
    proj_id = _mk_proj(client, alice_id, 'Private4')
    res = client.post('/api/shares', json={
        'username': 'intruder4', 'project_id': proj_id, 'target_username': 'owner4'
    })
    assert res.status_code == 403

def test_rest_share_case_insensitive_user(client):
    alice_id = client.post('/api/login', json={'username': 'kim'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'grace'})
    proj_id = _mk_proj(client, alice_id, 'CaseProj')
    res = client.post('/api/shares', json={
        'username': 'kim', 'project_id': proj_id, 'target_username': 'GRACE'
    })
    assert res.status_code == 200
    # grace's sync sees the project (granted to the lowercase account)
    grace_id = client.post('/api/login', json={'username': 'grace'}).get_json()['user_id']
    sync = client.post('/api/sync', json={'user_id': grace_id, 'sync_token': 0, 'commands': []})
    seen = [u for u in sync.get_json()['updates'] if u.get('id') == proj_id]
    assert len(seen) == 1

def test_rest_share_cascade_subtree(client):
    alice_id = client.post('/api/login', json={'username': 'casc_owner'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'casc_recv'})
    a = _mk_proj(client, alice_id, 'CascA')
    b = _mk_proj(client, alice_id, 'CascB', parent_id=a)
    item = str(uuid.uuid4())
    client.post('/api/sync', json={'user_id': alice_id, 'sync_token': 0, 'commands': [
        {'uuid': str(uuid.uuid4()), 'type': 'item_add', 'args': {'id': item, 'content': 'ct', 'project_id': b}}
    ]})

    res = client.post('/api/shares', json={
        'username': 'casc_owner', 'project': 'CascA', 'target_username': 'casc_recv'
    })
    assert res.status_code == 200
    assert res.get_json()['cascaded'] == 1

    recv_id = client.post('/api/login', json={'username': 'casc_recv'}).get_json()['user_id']
    sync = client.post('/api/sync', json={'user_id': recv_id, 'sync_token': 0, 'commands': []})
    updates = sync.get_json()['updates']
    assert any(u.get('id') == a for u in updates)
    assert any(u.get('id') == b for u in updates)
    assert any(u.get('id') == item for u in updates)

def test_rest_unshare_revokes_and_recomputes(client, db_conn):
    alice_id = client.post('/api/login', json={'username': 'un_own'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'un_recv'})
    proj_id = _mk_proj(client, alice_id, 'UnshareMe')

    client.post('/api/shares', json={'username': 'un_own', 'project_id': proj_id, 'target_username': 'un_recv'})
    db_conn.execute("UPDATE projects SET is_shared = 1 WHERE id = ?", (proj_id,))
    db_conn.commit()

    res = client.delete('/api/shares', json={
        'username': 'un_own', 'project_id': proj_id, 'target_username': 'un_recv'
    })
    assert res.status_code == 200
    assert res.get_json()['ok'] is True

    row = db_conn.execute("SELECT is_shared FROM projects WHERE id = ?", (proj_id,)).fetchone()
    assert row[0] == 0
    collab = db_conn.execute(
        "SELECT COUNT(*) FROM collaborators WHERE project_id = ? AND user_id != ?", (proj_id, alice_id)
    ).fetchone()[0]
    assert collab == 0

def test_inherit_on_create(client):
    alice_id = client.post('/api/login', json={'username': 'inh_owner'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'inh_recv'})
    a = _mk_proj(client, alice_id, 'InhA')

    client.post('/api/shares', json={'username': 'inh_owner', 'project_id': a, 'target_username': 'inh_recv'})
    recv_id = client.post('/api/login', json={'username': 'inh_recv'}).get_json()['user_id']

    # inh_recv's token captured BEFORE the new sub-folder is created
    tok = client.post('/api/sync', json={'user_id': recv_id, 'sync_token': 0, 'commands': []}).get_json()['sync_token']

    # inh_owner creates a new sub-folder; inh_recv should inherit automatically
    c = _mk_proj(client, alice_id, 'InhC', parent_id=a)

    sync = client.post('/api/sync', json={'user_id': recv_id, 'sync_token': tok, 'commands': []})
    seen = [u for u in sync.get_json()['updates'] if u.get('id') == c]
    assert len(seen) == 1
    # Badge flag: a folder created inside a shared folder is shared from birth
    assert seen[0].get('is_shared') == 1

    # And collaborator rows exist for the new child
    import server as server_mod
    c2 = server_mod.get_db_connection()
    n = c2.execute(
        "SELECT COUNT(*) FROM collaborators WHERE project_id = ? AND user_id = (SELECT id FROM users WHERE username = 'inh_recv')",
        (c,)
    ).fetchone()[0]
    c2.close()
    assert n == 1

def test_inherit_on_move_and_retained_after_move_out(client):
    alice_id = client.post('/api/login', json={'username': 'mv_owner'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'mv_recv'})
    client.post('/api/login', json={'username': 'mv_other'})
    a = _mk_proj(client, alice_id, 'MvShared')
    b = _mk_proj(client, alice_id, 'MvChild')

    client.post('/api/shares', json={'username': 'mv_owner', 'project_id': a, 'target_username': 'mv_recv'})

    # Move B under shared A -> inherits mv_recv
    move_res = client.post('/api/sync', json={'user_id': alice_id, 'sync_token': 0, 'commands': [
        {'uuid': str(uuid.uuid4()), 'type': 'project_update', 'args': {'id': b, 'parent_id': a}}
    ]})
    import server as server_mod
    c2 = server_mod.get_db_connection()
    n = c2.execute(
        "SELECT COUNT(*) FROM collaborators WHERE project_id = ? AND user_id = (SELECT id FROM users WHERE username = 'mv_recv')",
        (b,)
    ).fetchone()[0]
    row = c2.execute("SELECT is_shared FROM projects WHERE id = ?", (b,)).fetchone()
    c2.close()
    assert n == 1
    # Drag-in sets the shared badge flag, and the actor's own delta carries it
    assert row[0] == 1
    actor_updates = [u for u in move_res.get_json()['updates'] if u.get('id') == b]
    assert actor_updates and actor_updates[0].get('is_shared') == 1

    # Move shared A's child back out -> access RETAINED (once shared, always shared)
    client.post('/api/sync', json={'user_id': alice_id, 'sync_token': 0, 'commands': [
        {'uuid': str(uuid.uuid4()), 'type': 'project_update', 'args': {'id': b, 'parent_id': None}}
    ]})
    recv_id = client.post('/api/login', json={'username': 'mv_recv'}).get_json()['user_id']
    sync = client.post('/api/sync', json={'user_id': recv_id, 'sync_token': 0, 'commands': []})
    seen = [u for u in sync.get_json()['updates'] if u.get('id') == b]
    assert len(seen) == 1

def test_unshare_cascade_delta_deletes(client):
    alice_id = client.post('/api/login', json={'username': 'uc_own'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'uc_recv'})
    a = _mk_proj(client, alice_id, 'UcA')
    b = _mk_proj(client, alice_id, 'UcB', parent_id=a)

    client.post('/api/shares', json={'username': 'uc_own', 'project_id': a, 'target_username': 'uc_recv'})
    recv_id = client.post('/api/login', json={'username': 'uc_recv'}).get_json()['user_id']
    tok = client.post('/api/sync', json={'user_id': recv_id, 'sync_token': 0, 'commands': []}).get_json()['sync_token']

    client.delete('/api/shares', json={'username': 'uc_own', 'project_id': a, 'target_username': 'uc_recv'})

    sync = client.post('/api/sync', json={'user_id': recv_id, 'sync_token': tok, 'commands': []})
    deletes = sync.get_json()['deletes']
    deleted_ids = {d['id'] for d in deletes}
    assert a in deleted_ids and b in deleted_ids

def test_sync_share_wrapper_skips_no_access(client):
    alice_id = client.post('/api/login', json={'username': 'w_own'}).get_json()['user_id']
    mallory_id = client.post('/api/login', json={'username': 'w_mallory'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'w_target'})
    proj_id = _mk_proj(client, alice_id, 'WrapProj')

    # Mallory (no access) sends a legacy project_share command: skipped, not failed
    res = client.post('/api/sync', json={
        'user_id': mallory_id,
        'sync_token': 0,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'project_share',
            'args': {'id': proj_id, 'username': 'w_target'}
        }]
    })
    assert res.status_code == 200
    cmd_uuids = res.get_json()['processed']
    assert len(cmd_uuids) == 1  # processed (skipped) but batch didn't fail

    import server as server_mod
    c2 = server_mod.get_db_connection()
    n = c2.execute(
        "SELECT COUNT(*) FROM collaborators WHERE project_id = ? AND user_id = (SELECT id FROM users WHERE username = 'w_target')",
        (proj_id,)
    ).fetchone()[0]
    c2.close()
    assert n == 0

def test_sync_unshare_command(client):
    alice_id = client.post('/api/login', json={'username': 'su_own'}).get_json()['user_id']
    client.post('/api/login', json={'username': 'su_recv'})
    proj_id = _mk_proj(client, alice_id, 'SyncUnshare')
    client.post('/api/shares', json={'username': 'su_own', 'project_id': proj_id, 'target_username': 'su_recv'})

    res = client.post('/api/sync', json={
        'user_id': alice_id,
        'sync_token': 0,
        'commands': [{
            'uuid': str(uuid.uuid4()),
            'type': 'project_unshare',
            'args': {'id': proj_id, 'username': 'su_recv'}
        }]
    })
    assert res.status_code == 200

    import server as server_mod
    c2 = server_mod.get_db_connection()
    n = c2.execute(
        "SELECT COUNT(*) FROM collaborators WHERE project_id = ? AND user_id = (SELECT id FROM users WHERE username = 'su_recv')",
        (proj_id,)
    ).fetchone()[0]
    c2.close()
    assert n == 0

# --- PER-USER PROJECT SIDEBAR ORDERING (project_reorder) ---

def _sync(client, user_id, commands, token=0):
    return client.post('/api/sync', json={'user_id': user_id, 'sync_token': token, 'commands': commands})

def test_project_reorder_is_per_user(client, db_conn):
    alice_id = client.post('/api/login', json={'username': 'ro_alice'}).get_json()['user_id']
    bob_id = client.post('/api/login', json={'username': 'ro_bob'}).get_json()['user_id']
    p1 = _mk_proj(client, alice_id, 'RoA')
    p2 = _mk_proj(client, alice_id, 'RoB')

    # Alice rearranges: RoB before RoA
    res = _sync(client, alice_id, [{
        'uuid': str(uuid.uuid4()), 'type': 'project_reorder',
        'args': {'orders': [{'project_id': p2, 'sort_key': 0.5}, {'project_id': p1, 'sort_key': 1.5}]}
    }])
    assert res.status_code == 200

    # Shared hierarchy column is untouched
    row = db_conn.execute("SELECT child_order FROM projects WHERE id = ?", (p1,)).fetchone()
    assert row[0] in (0, None)

    # Alice's full sync carries her personal order
    data = _sync(client, alice_id, [], token=0).get_json()
    orders = {o['project_id']: o['sort_key'] for o in data.get('project_orders', [])}
    assert orders[p2] == 0.5 and orders[p1] == 1.5

    # Bob's full sync carries HIS order, not Alice's
    bdata = _sync(client, bob_id, [], token=0).get_json()
    border = {o['project_id']: o['sort_key'] for o in bdata.get('project_orders', [])}
    assert p2 not in border or border.get(p2) != 0.5

    # Delta syncs never carry project orders
    tok = _sync(client, alice_id, [], token=0).get_json()['sync_token']
    ddata = _sync(client, alice_id, [], token=tok).get_json()
    assert 'project_orders' not in ddata

def test_project_reorder_batch_form(client):
    alice_id = client.post('/api/login', json={'username': 'ro_batch'}).get_json()['user_id']
    p = _mk_proj(client, alice_id, 'RoBatch')
    res = _sync(client, alice_id, [{
        'uuid': str(uuid.uuid4()), 'type': 'project_reorder',
        'args': {'id': p, 'sort_key': 42.0}
    }])
    assert res.status_code == 200
    data = _sync(client, alice_id, [], token=0).get_json()
    orders = {o['project_id']: o['sort_key'] for o in data.get('project_orders', [])}
    assert orders[p] == 42.0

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