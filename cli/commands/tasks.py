import re
import sys
import uuid

from cli.nlp_processor import parse
from cli.ordering import compute_sibling_reorder, compute_task_position_order
from cli.recurrence import next_occurrence, spawned_item_id
from cli.commands.common import (
    SYSTEM_INBOX_ID,
    create_client,
    invalidate_metadata,
    _emit_json,
    _emit_error,
    _extract_remainder_flags,
    _parse_short_ids,
    _format_rrule,
    _print_dry_run,
    _resolve_item_with_error,
    resolve_item,
    resolve_short_id,
    format_project_path,
    get_project_id,
    get_label_id,
)


def cmd_add(args, parser=None):
    raw_text, use_json, dry_run = _extract_remainder_flags(args.text, args)
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    text = " ".join(raw_text).strip() if isinstance(raw_text, list) else str(raw_text or "").strip()
    if not text:
        if not use_json:
            print("\nError: Task description is required.\n")
            if parser:
                parser.print_help()
            sys.exit(1)
        _emit_error("Error: Task description is required.", use_json=True, exit_code=1)

    # Cache the label list before any command queues a label_add, so the
    # duplicate check in cmd_label sees it (best-effort).
    try:
        client.get_cached_metadata()
    except Exception:
        pass

    parsed = parse(text)
    commands = []

    proj_id = SYSTEM_INBOX_ID
    proj_errors = [] if use_json else None
    if parsed.get('project_name'):
        resolved_proj = get_project_id(client, parsed['project_name'], commands, errors=proj_errors)
        if resolved_proj is False:
            if use_json:
                _emit_json({"ok": False, "changed": [], "created": [], "errors": proj_errors or ["Error resolving project."]})
            sys.exit(1)
        if resolved_proj:
            proj_id = resolved_proj

    label_ids = []
    for lname in parsed.get('label_add', []):
        try:
            l_id = get_label_id(client, lname, commands)
        except ValueError as e:
            _emit_error(str(e), use_json=use_json, exit_code=1)
        if l_id:
            label_ids.append(l_id)

    parent_id = None
    if parsed.get('parent_id'):
        parent_item = resolve_item(client, parsed['parent_id'], user_id)
        if parent_item:
            parent_id = parent_item['id']
            if not parsed.get('project_name') and parent_item.get('project_id'):
                proj_id = parent_item['project_id']

    item_id = str(uuid.uuid4())
    child_order = 0

    if parsed.get('order_pos'):
        child_order = compute_task_position_order(client, parsed['order_pos'], parent_id, proj_id, user_id=user_id)
    elif parsed.get('order_before') or parsed.get('order_after'):
        target_id_str = parsed.get('order_before') or parsed.get('order_after')
        target_item = resolve_item(client, target_id_str, user_id)
        if target_item:
            if not parsed.get('parent_id') and not parsed.get('clear_parent'):
                parent_id = target_item.get('parent_id')
            if not parsed.get('project_name'):
                proj_id = target_item.get('project_id')

            p_clause = f"parent_id = '{parent_id}'" if parent_id else "parent_id IS NULL"
            proj_clause = f"project_id = '{proj_id}'" if proj_id else "project_id IS NULL"

            try:
                siblings = client.query(
                    f"SELECT id, child_order FROM items WHERE {p_clause} AND {proj_clause} "
                    f"AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0 "
                    f"AND (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}')) "
                    f"ORDER BY child_order ASC, priority ASC, id ASC"
                )
                if isinstance(siblings, list):
                    child_order, reorder_cmds = compute_sibling_reorder(
                        siblings,
                        item_id,
                        order_field="child_order",
                        update_type="item_update",
                        rel_target_id=target_item['id'],
                        insert_after=bool(parsed.get('order_after')),
                        exclude_target=True,
                        emit_self_update=False,
                        sort_siblings=False,
                    )
                    commands.extend(reorder_cmds)
            except Exception:
                pass

    cmd = {
        "type": "item_add",
        "uuid": str(uuid.uuid4()),
        "args": {
            "id": item_id,
            "content": parsed['title'],
            "priority": parsed.get('priority') if parsed.get('priority') is not None else 4,
            "project_id": proj_id,
            "parent_id": parent_id,
            "child_order": child_order,
            "label_ids": label_ids
        }
    }
    if parsed.get('due_date'):
        cmd['args']['due_date'] = parsed['due_date'].isoformat()
    if parsed.get('recurrence'):
        cmd['args']['due_string'] = parsed['recurrence'].get('text')
        cmd['args']['rrule'] = parsed['recurrence'].get('rrule_string')

    commands.append(cmd)

    created_objs = []
    changed_objs = []
    for c in commands:
        if c['type'] == 'project_add':
            created_objs.append({"type": "project", "id": c['args']['id'], "short_id": c['args']['id'][:8], "name": c['args']['name']})
        elif c['type'] == 'label_add':
            created_objs.append({"type": "label", "id": c['args']['id'], "short_id": c['args']['id'][:8], "name": c['args']['name']})
        elif c['type'] == 'item_add':
            created_objs.append({
                "type": "item",
                "id": item_id,
                "short_id": item_id[:8],
                "content": parsed['title'],
                "priority": cmd['args']['priority'],
                "project_id": proj_id,
                "due_date": cmd['args'].get('due_date'),
                "rrule": cmd['args'].get('rrule'),
                "parent_id": parent_id,
            })
        elif c['type'] == 'item_update':
            changed_objs.append({"type": "item", "id": c['args']['id'], "short_id": c['args']['id'][:8], **c['args']})

    if dry_run:
        if use_json:
            _emit_json({"ok": True, "dry_run": True, "changed": changed_objs, "created": created_objs, "errors": [], "commands": commands})
        else:
            _print_dry_run(commands)
        return

    try:
        client.sync_commands(commands)
        if any(c['type'] in ('project_add', 'label_add') for c in commands):
            invalidate_metadata()

        if use_json:
            _emit_json({"ok": True, "changed": changed_objs, "created": created_objs, "errors": []})
            return

        for c in commands:
            if c['type'] == 'project_add':
                print(f"NEW project created: #{c['args']['name']}")
            elif c['type'] == 'label_add':
                print(f"NEW label created: @{c['args']['name']}")

        # Resolve the real project name (e.g. for #id: or underscore references).
        # The metadata cache is already fresh here (get_project_id refreshes it
        # when the reference is not found in cache).
        pending_adds = {c['args']['id']: c['args']['name'] for c in commands if c['type'] == 'project_add'}
        try:
            proj_meta = client.get_cached_metadata() or {}
        except Exception:
            proj_meta = {}
        proj_name_shown = (
            format_project_path(proj_id, proj_meta.get('projects', []), pending_adds)
            or parsed['project_name']
        )

        details = []
        if parsed.get('priority') is not None:
            details.append(f"Priority [p{parsed['priority']}]")
        if parsed.get('project_name'):
            details.append(f"Project [#{proj_name_shown}]")
        if parsed.get('label_add'):
            details.append(f"Labels [{' '.join(f'@{l}' for l in parsed['label_add'])}]")
        if parsed.get('due_date'):
            details.append(f"Due [{parsed['due_date'].strftime('%Y-%m-%d')}]")
        if parent_id:
            details.append(f"Parent [{parent_id[:8]}]")

        details_str = " | ".join(details)
        if details_str:
            print(f"Added task {item_id[:8]}: '{parsed['title']}'\n  -> {details_str}")
        else:
            print(f"Added task {item_id[:8]}: '{parsed['title']}'")
    except Exception as e:
        _emit_error(f"Error adding task: {e}", use_json=use_json, exit_code=3)


def cmd_do(args, parser=None):
    use_json = bool(getattr(args, 'json', False))
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    short_ids = _parse_short_ids(args.id)
    if not short_ids:
        _emit_error("Error: Task ID is required.", use_json=use_json, exit_code=1)

    resolved = []
    seen_ids = set()
    for sid in short_ids:
        item, err = _resolve_item_with_error(client, sid, user_id)
        if err:
            _emit_error(err, use_json=use_json, exit_code=1)
        if item['id'] not in seen_ids:
            seen_ids.add(item['id'])
            resolved.append((sid, item))

    commands = []
    changed_objs = []
    created_objs = []
    messages = []

    for sid, item in resolved:
        full_id = item['id']
        commands.append({
            "type": "item_complete",
            "uuid": str(uuid.uuid4()),
            "args": {"id": full_id}
        })
        changed_objs.append({"type": "item", "id": full_id, "short_id": full_id[:8], "action": "completed"})

        next_date = None
        if item.get('rrule'):
            next_date = next_occurrence(item.get('rrule'), item.get('due_string'), item.get('due_date'))
            if next_date:
                raw_labels = item.get('current_labels')
                label_ids = [lid for lid in raw_labels.split(',') if lid] if raw_labels else []
                spawn_id = spawned_item_id(full_id, next_date)
                commands.append({
                    "type": "item_add",
                    "uuid": str(uuid.uuid4()),
                    "args": {
                        "id": spawn_id,
                        "content": item.get('content'),
                        "project_id": item.get('project_id'),
                        "section_id": item.get('section_id'),
                        "parent_id": item.get('parent_id'),
                        "priority": item.get('priority') if item.get('priority') is not None else 4,
                        "child_order": item.get('child_order') if item.get('child_order') is not None else 0,
                        "due_date": f"{next_date}T12:00:00",
                        "due_string": item.get('due_string'),
                        "rrule": item.get('rrule'),
                        "label_ids": label_ids
                    }
                })
                created_objs.append({
                    "type": "item",
                    "id": spawn_id,
                    "short_id": spawn_id[:8],
                    "content": item.get('content'),
                    "due_date": f"{next_date}T12:00:00",
                    "rrule": item.get('rrule'),
                })

        if next_date:
            messages.append(f"Task completed: {sid}. Next occurrence due {next_date}.")
        else:
            messages.append(f"Task completed: {sid}")

    try:
        client.sync_commands(commands)
    except Exception as e:
        _emit_error(f"Error completing task: {e}", use_json=use_json, exit_code=3)

    if use_json:
        _emit_json({"ok": True, "changed": changed_objs, "created": created_objs, "errors": []})
    else:
        print("\n".join(messages))


def cmd_undo(args, parser=None):
    use_json = bool(getattr(args, 'json', False))
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    short_ids = _parse_short_ids(args.id)
    if not short_ids:
        _emit_error("Error: Task ID is required.", use_json=use_json, exit_code=1)

    resolved = []
    seen_ids = set()
    for sid in short_ids:
        item, err = _resolve_item_with_error(client, sid, user_id)
        if err:
            _emit_error(err, use_json=use_json, exit_code=1)
        if item['id'] not in seen_ids:
            seen_ids.add(item['id'])
            resolved.append((sid, item))

    commands = []
    changed_objs = []
    messages = []

    for sid, item in resolved:
        full_id = item['id']
        commands.append({
            "type": "item_uncomplete",
            "uuid": str(uuid.uuid4()),
            "args": {"id": full_id}
        })
        changed_objs.append({"type": "item", "id": full_id, "short_id": full_id[:8], "action": "uncompleted"})

        if item.get('rrule'):
            next_date = next_occurrence(
                item.get('rrule'),
                item.get('due_string'),
                item.get('due_date'),
                now=item.get('completed_at')
            )
            if next_date:
                spawn_id = spawned_item_id(full_id, next_date)
                commands.append({
                    "type": "item_delete",
                    "uuid": str(uuid.uuid4()),
                    "args": {"id": spawn_id}
                })
                changed_objs.append({"type": "item", "id": spawn_id, "short_id": spawn_id[:8], "action": "deleted_spawn"})

                # Robustness fallback: for relative ('every!') rules the spawn may
                # carry a different deterministic id if the client-side 'do'
                # clock and the server-stamped completed_at straddle a day
                # boundary. Find the real active spawn by content (mirroring the
                # JS fuzzy lookup in public/js/sync-engine.js) and delete it too.
                try:
                    proj_cond = f"project_id = '{item.get('project_id')}'" if item.get('project_id') else "project_id IS NULL"
                    lookup_sql = (
                        "SELECT id, created_at FROM items "
                        f"WHERE content = '{item.get('content')}' AND rrule = '{item.get('rrule')}' "
                        "AND IFNULL(checked, 0) = 0 AND IFNULL(is_deleted, 0) = 0 "
                        f"AND id != '{full_id}' AND {proj_cond} "
                        "ORDER BY created_at DESC LIMIT 1"
                    )
                    matches = client.query(lookup_sql)
                except Exception:
                    matches = []
                for row in (matches or []):
                    if isinstance(row, dict) and row.get('id') and row['id'] != spawn_id:
                        commands.append({
                            "type": "item_delete",
                            "uuid": str(uuid.uuid4()),
                            "args": {"id": row['id']}
                        })
                        changed_objs.append({"type": "item", "id": row['id'], "short_id": row['id'][:8], "action": "deleted_spawn"})

        messages.append(f"Task uncompleted: {sid}")

    try:
        client.sync_commands(commands)
    except Exception as e:
        _emit_error(f"Error uncompleting task: {e}", use_json=use_json, exit_code=3)

    if use_json:
        _emit_json({"ok": True, "changed": changed_objs, "created": [], "errors": []})
    else:
        print("\n".join(messages))


def cmd_mod(args, parser=None):
    raw_text_tokens, use_json, dry_run = _extract_remainder_flags(args.text, args)
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    text_parts = raw_text_tokens if isinstance(raw_text_tokens, list) else [str(raw_text_tokens or "")]
    raw_str = " ".join([args.id] + text_parts).strip()

    m = re.match(r'^([a-zA-Z0-9\-]+(?:\s*,\s*[a-zA-Z0-9\-]+)*)(?:\s+(.*))?$', raw_str)
    if not m:
        if not use_json:
            print("\nError: Could not parse IDs and modification text. Format: gsd mod id1, id2 +@label p1\n")
            if parser:
                parser.print_help()
            sys.exit(1)
        _emit_error("Error: Could not parse IDs and modification text.", use_json=True, exit_code=1)

    ids_str = m.group(1)
    mod_text = m.group(2) or ""

    if not mod_text.strip():
        if not use_json:
            print("\nError: Modifications text is required.\n")
            if parser:
                parser.print_help()
            sys.exit(1)
        _emit_error("Error: Modifications text is required.", use_json=True, exit_code=1)

    short_ids = [s.strip() for s in ids_str.split(',')]

    items = []
    for sid in short_ids:
        item, err = _resolve_item_with_error(client, sid, user_id)
        if err:
            _emit_error(err, use_json=use_json, exit_code=1)
        items.append(item)

    parsed = parse(mod_text)
    unparsed = parsed.get('meta', {}).get('unparsed', '').strip()
    if unparsed:
        _emit_error(
            f"Error: Didn't understand '{unparsed}'. Nothing changed. Use 'gsd edit <id> <title>' to change the title.",
            use_json=use_json,
            exit_code=1,
        )

    commands = []
    shared_update_args = {}

    if parsed.get('priority') is not None:
        shared_update_args['priority'] = parsed['priority']

    proj_errors = [] if use_json else None
    if parsed.get('project_name'):
        resolved_proj = get_project_id(client, parsed['project_name'], commands, errors=proj_errors)
        if resolved_proj is False:
            if use_json:
                _emit_json({"ok": False, "changed": [], "created": [], "errors": proj_errors or ["Error resolving project."]})
            sys.exit(1)
        if resolved_proj:
            shared_update_args['project_id'] = resolved_proj

    if parsed.get('clear_due_date'):
        shared_update_args['due_date'] = None
        shared_update_args['due_string'] = None
        shared_update_args['rrule'] = None
    elif parsed.get('due_date'):
        shared_update_args['due_date'] = parsed['due_date'].isoformat()
        if parsed.get('recurrence'):
            shared_update_args['due_string'] = parsed['recurrence'].get('text')
            shared_update_args['rrule'] = parsed['recurrence'].get('rrule_string')
        else:
            shared_update_args['due_string'] = None
            shared_update_args['rrule'] = None

    if parsed.get('clear_parent'):
        shared_update_args['parent_id'] = None
    elif parsed.get('parent_id'):
        parent_item = resolve_item(client, parsed['parent_id'], user_id)
        if parent_item:
            shared_update_args['parent_id'] = parent_item['id']
            if not parsed.get('project_name') and parent_item.get('project_id'):
                shared_update_args['project_id'] = parent_item['project_id']

    add_label_ids = []
    for lname in parsed.get('label_add', []):
        try:
            l_id = get_label_id(client, lname, commands)
        except ValueError as e:
            _emit_error(str(e), use_json=use_json, exit_code=1)
        if l_id:
            add_label_ids.append(l_id)

    remove_label_names = [ln.lower() for ln in parsed.get('label_remove', [])]

    metadata = client.get_cached_metadata(force_refresh=True)
    label_id_to_name = {l['id']: l['name'] for l in metadata.get('labels', [])}
    project_id_to_name = {p['id']: p['name'] for p in metadata.get('projects', [])}
    pending_adds = {}
    for c in commands:
        if c['type'] == 'project_add':
            project_id_to_name[c['args']['id']] = c['args']['name']
            pending_adds[c['args']['id']] = c['args']['name']
        elif c['type'] == 'label_add':
            label_id_to_name[c['args']['id']] = c['args']['name']
    meta_projects = metadata.get('projects', [])
    diffs = []

    for item in items:
        update_args = shared_update_args.copy()
        update_args['id'] = item['id']

        if parsed.get('order_pos'):
            tgt_parent = update_args.get('parent_id', item.get('parent_id'))
            tgt_proj = update_args.get('project_id', item.get('project_id'))
            update_args['child_order'] = compute_task_position_order(
                client, parsed['order_pos'], tgt_parent, tgt_proj, user_id=user_id
            )
        elif parsed.get('order_before') or parsed.get('order_after'):
            target_id_str = parsed.get('order_before') or parsed.get('order_after')
            target_item = resolve_item(client, target_id_str, user_id)
            if target_item:
                if 'parent_id' not in update_args and not parsed.get('clear_parent'):
                    update_args['parent_id'] = target_item.get('parent_id')
                if 'project_id' not in update_args:
                    update_args['project_id'] = target_item.get('project_id')

                tgt_parent = update_args.get('parent_id')
                tgt_proj = update_args.get('project_id')

                p_clause = f"parent_id = '{tgt_parent}'" if tgt_parent else "parent_id IS NULL"
                proj_clause = f"project_id = '{tgt_proj}'" if tgt_proj else "project_id IS NULL"

                try:
                    siblings = client.query(
                        f"SELECT id, child_order FROM items WHERE {p_clause} AND {proj_clause} "
                        f"AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0 "
                        f"AND (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}')) "
                        f"ORDER BY child_order ASC, priority ASC, id ASC"
                    )
                    if isinstance(siblings, list):
                        new_order, reorder_cmds = compute_sibling_reorder(
                            siblings,
                            item['id'],
                            order_field="child_order",
                            update_type="item_update",
                            rel_target_id=target_item['id'],
                            insert_after=bool(parsed.get('order_after')),
                            exclude_target=True,
                            emit_self_update=False,
                            sort_siblings=False,
                        )
                        update_args['child_order'] = new_order
                        commands.extend(reorder_cmds)
                except Exception:
                    pass

        current_labels = item.get('current_labels')
        label_ids = set(current_labels.split(',')) if current_labels else set()
        labels_changed = False

        active_labels = [l for l in metadata.get('labels', []) if not l.get('is_deleted')]
        for lname_lower in remove_label_names:
            for l in active_labels:
                if l.get('name', '').lower() == lname_lower:
                    if l.get('id') in label_ids:
                        label_ids.remove(l.get('id'))
                        labels_changed = True
                    break

        for l_id in add_label_ids:
            if l_id not in label_ids:
                label_ids.add(l_id)
                labels_changed = True

        if labels_changed:
            update_args['label_ids'] = list(label_ids)

        if 'priority' in update_args and update_args['priority'] == item.get('priority'):
            del update_args['priority']
        if 'project_id' in update_args and update_args['project_id'] == item.get('project_id'):
            del update_args['project_id']
        if 'parent_id' in update_args and (update_args['parent_id'] or None) == (item.get('parent_id') or None):
            del update_args['parent_id']
        if 'child_order' in update_args and update_args['child_order'] == item.get('child_order'):
            del update_args['child_order']
        if 'due_date' in update_args:
            old_due_day = item.get('due_date')[:10] if item.get('due_date') else None
            new_due_day = update_args['due_date'][:10] if update_args.get('due_date') else None
            old_rrule = item.get('rrule') or None
            new_rrule = update_args.get('rrule') or None
            old_due_str = item.get('due_string') or None
            new_due_str = update_args.get('due_string') or None
            if old_due_day == new_due_day and old_rrule == new_rrule and old_due_str == new_due_str:
                del update_args['due_date']
                update_args.pop('due_string', None)
                update_args.pop('rrule', None)

        if len(update_args) > 1:
            commands.append({
                "type": "item_update",
                "uuid": str(uuid.uuid4()),
                "args": update_args
            })

            item_diff = []
            if 'priority' in update_args and update_args['priority'] != item.get('priority'):
                item_diff.append(f"Priority [p{item.get('priority')} -> p{update_args['priority']}]")

            if 'due_date' in update_args:
                old_due = item.get('due_date')[:10] if item.get('due_date') else 'None'
                new_due = update_args['due_date'][:10] if update_args.get('due_date') else 'None'
                if old_due != new_due:
                    item_diff.append(f"Due Date [{old_due} -> {new_due}]")
            if 'rrule' in update_args and (update_args.get('rrule') or None) != (item.get('rrule') or None):
                item_diff.append(f"Recurrence [{item.get('rrule') or 'None'} -> {update_args.get('rrule') or 'None'}]")

            if 'project_id' in update_args and update_args['project_id'] != item.get('project_id'):
                old_p = format_project_path(item.get('project_id'), meta_projects, pending_adds) or project_id_to_name.get(item.get('project_id'), 'Inbox')
                new_p = format_project_path(update_args['project_id'], meta_projects, pending_adds) or project_id_to_name.get(update_args['project_id'], 'Inbox')
                item_diff.append(f"Project [#{old_p} -> #{new_p}]")

            if 'parent_id' in update_args and update_args['parent_id'] != item.get('parent_id'):
                old_parent = item.get('parent_id')[:8] if item.get('parent_id') else 'None'
                new_parent = update_args['parent_id'][:8] if update_args.get('parent_id') else 'None'
                item_diff.append(f"Parent [{old_parent} -> {new_parent}]")

            if 'child_order' in update_args and update_args['child_order'] != item.get('child_order'):
                item_diff.append(f"Order [{item.get('child_order', 0)} -> {update_args['child_order']}]")

            if labels_changed:
                old_labels = item.get('current_labels')
                old_set = set(old_labels.split(',')) if old_labels else set()
                new_set = set(update_args['label_ids'])

                added_ids = new_set - old_set
                removed_ids = old_set - new_set

                added_names = [f"+@{label_id_to_name.get(lid, lid[:8])}" for lid in added_ids]
                removed_names = [f"-@{label_id_to_name.get(lid, lid[:8])}" for lid in removed_ids]

                if added_names or removed_names:
                    item_diff.append(f"Labels [{' '.join(added_names + removed_names)}]")

            if item_diff:
                diffs.append(f"Task {item['id'][:8]} updated: {', '.join(item_diff)}")

    created_objs = []
    changed_objs = []
    for c in commands:
        if c['type'] == 'project_add':
            created_objs.append({"type": "project", "id": c['args']['id'], "short_id": c['args']['id'][:8], "name": c['args']['name']})
        elif c['type'] == 'label_add':
            created_objs.append({"type": "label", "id": c['args']['id'], "short_id": c['args']['id'][:8], "name": c['args']['name']})
        elif c['type'] == 'item_update':
            changed_objs.append({"type": "item", "id": c['args']['id'], "short_id": c['args']['id'][:8], **c['args']})

    if dry_run:
        if use_json:
            _emit_json({"ok": True, "dry_run": True, "changed": changed_objs, "created": created_objs, "errors": [], "commands": commands})
        elif commands:
            _print_dry_run(commands)
            for c in commands:
                if c['type'] == 'project_add':
                    print(f"[DRY RUN] Would create project: #{c['args']['name']}")
            if diffs:
                print("\n".join(
                    d.replace(" updated: ", " would be updated: ", 1).replace("Task ", "[DRY RUN] Task ", 1)
                    for d in diffs
                ))
        else:
            print("[DRY RUN] No changes (values already set).")
        return

    if commands:
        try:
            client.sync_commands(commands)
            if any(c['type'] in ('project_add', 'label_add') for c in commands):
                invalidate_metadata()
            if use_json:
                _emit_json({"ok": True, "changed": changed_objs, "created": created_objs, "errors": []})
                return
            for c in commands:
                if c['type'] == 'project_add':
                    print(f"NEW project created: #{c['args']['name']}")
                elif c['type'] == 'label_add':
                    print(f"NEW label created: @{c['args']['name']}")
            if diffs:
                print("\n".join(diffs))
        except Exception as e:
            _emit_error(f"Error updating task: {e}", use_json=use_json, exit_code=3)
    else:
        if use_json:
            _emit_json({"ok": True, "changed": [], "created": [], "errors": []})
        else:
            print("No changes (values already set).")


def cmd_edit(args, parser=None):
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        print(f"Error authenticating: {e}")
        sys.exit(3)

    text = " ".join(args.text).strip() if isinstance(args.text, list) else str(args.text or "").strip()
    if not text:
        print("\nError: New title is required.\n")
        if parser:
            parser.print_help()
        sys.exit(1)

    full_id = resolve_short_id(client, args.id, user_id)
    if not full_id:
        sys.exit(1)

    client.sync_commands([{
        "type": "item_update",
        "uuid": str(uuid.uuid4()),
        "args": {"id": full_id, "content": text}
    }])
    print(f"Task {args.id} renamed to: '{text}'")


def cmd_rm(args, parser=None):
    use_json = bool(getattr(args, 'json', False))
    dry_run = bool(getattr(args, 'dry_run', False))
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    short_ids = _parse_short_ids(args.id)
    if not short_ids:
        _emit_error("Error: Task ID is required.", use_json=use_json, exit_code=1)

    resolved = []
    seen_ids = set()
    for sid in short_ids:
        item, err = _resolve_item_with_error(client, sid, user_id)
        if err:
            _emit_error(err, use_json=use_json, exit_code=1)
        if item['id'] not in seen_ids:
            seen_ids.add(item['id'])
            resolved.append((sid, item))

    commands = []
    changed_objs = []
    for sid, item in resolved:
        full_id = item['id']
        commands.append({
            "type": "item_delete",
            "uuid": str(uuid.uuid4()),
            "args": {"id": full_id}
        })
        changed_objs.append({"type": "item", "id": full_id, "short_id": full_id[:8], "content": item.get('content'), "action": "deleted"})

    if dry_run:
        if use_json:
            _emit_json({"ok": True, "dry_run": True, "changed": changed_objs, "created": [], "errors": [], "commands": commands})
        else:
            _print_dry_run(commands)
        return

    try:
        client.sync_commands(commands)
    except Exception as e:
        _emit_error(f"Error deleting task: {e}", use_json=use_json, exit_code=3)

    if use_json:
        _emit_json({"ok": True, "changed": changed_objs, "created": [], "errors": []})
    else:
        for sid, _ in resolved:
            print(f"Task deleted: {sid}")


def cmd_show(args, parser=None):
    use_json = bool(getattr(args, 'json', False))
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    item, err = _resolve_item_with_error(client, args.id, user_id)
    if err:
        _emit_error(err, use_json=use_json, exit_code=1)

    metadata = client.get_cached_metadata()
    projects_by_id = {p['id']: p['name'] for p in metadata.get('projects', []) if not p.get('is_deleted')}
    labels_by_id = {l['id']: l['name'] for l in metadata.get('labels', []) if not l.get('is_deleted')}

    proj_id = item.get('project_id')
    if proj_id and proj_id not in projects_by_id:
        metadata = client.fetch_metadata()
        projects_by_id = {p['id']: p['name'] for p in metadata.get('projects', []) if not p.get('is_deleted')}
        labels_by_id = {l['id']: l['name'] for l in metadata.get('labels', []) if not l.get('is_deleted')}

    project_name = projects_by_id.get(proj_id, 'Inbox')
    raw_labels = item.get('current_labels')
    label_ids = [lid for lid in raw_labels.split(',') if lid] if raw_labels else []
    label_names = [labels_by_id.get(lid, lid[:8]) for lid in label_ids]

    parent = None
    if item.get('parent_id'):
        p_sql = (
            f"SELECT id, content, checked FROM items WHERE id = '{item['parent_id']}' "
            f"AND IFNULL(is_deleted, 0) = 0 "
            f"AND (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}')) "
            f"LIMIT 1"
        )
        try:
            p_res = client.query(p_sql)
            if isinstance(p_res, list) and p_res:
                parent = p_res[0]
        except Exception:
            parent = None

    children = []
    c_sql = (
        f"SELECT id, content, checked, priority, child_order FROM items WHERE parent_id = '{item['id']}' "
        f"AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0 "
        f"AND (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}')) "
        f"ORDER BY COALESCE(child_order, 0) ASC, COALESCE(priority, 4) ASC, id ASC"
    )
    try:
        c_res = client.query(c_sql)
        if isinstance(c_res, list):
            children = c_res
    except Exception:
        children = []

    rec_human = _format_rrule(item.get('rrule'), item.get('due_string')) if item.get('rrule') else None

    if use_json:
        _emit_json({
            "id": item['id'],
            "short_id": item['id'][:8],
            "content": item.get('content'),
            "description": item.get('description'),
            "priority": item.get('priority'),
            "project_id": proj_id,
            "project": project_name,
            "due_date": item.get('due_date'),
            "due_string": item.get('due_string'),
            "rrule": item.get('rrule'),
            "recurrence": rec_human,
            "checked": bool(item.get('checked')),
            "completed_at": item.get('completed_at'),
            "created_at": item.get('created_at'),
            "updated_at": item.get('updated_at'),
            "child_order": item.get('child_order'),
            "parent_id": item.get('parent_id'),
            "parent": {"id": parent['id'], "short_id": parent['id'][:8], "content": parent.get('content')} if parent else None,
            "children": [
                {"id": c['id'], "short_id": c['id'][:8], "content": c.get('content'), "checked": bool(c.get('checked'))}
                for c in children
            ],
            "labels": label_names,
        })
        return

    status = f"Completed ({item.get('completed_at')})" if item.get('checked') else "Active"
    print(f"Task:       {item['id'][:8]} ({item['id']})")
    print(f"Content:    {item.get('content')}")
    if item.get('description'):
        print(f"Notes:      {item.get('description')}")
    print(f"Status:     {status}")
    print(f"Priority:   p{item.get('priority') if item.get('priority') is not None else 4}")
    print(f"Project:    #{project_name}")
    print(f"Due:        {item.get('due_date') or 'None'}")
    if item.get('rrule') or item.get('due_string'):
        rec_parts = [p for p in [item.get('due_string'), rec_human, item.get('rrule')] if p]
        print(f"Recurrence: {' | '.join(rec_parts)}")
    else:
        print("Recurrence: None")
    print(f"Labels:     {' '.join(f'@{n}' for n in label_names) if label_names else 'None'}")
    if parent:
        print(f"Parent:     {parent['id'][:8]} {parent.get('content')}")
    elif item.get('parent_id'):
        print(f"Parent:     {item['parent_id'][:8]}")
    else:
        print("Parent:     None")
    if children:
        print(f"Children:   ({len(children)})")
        for c in children:
            box = "[x]" if c.get('checked') else "[ ]"
            print(f"  - {box} {c['id'][:8]} {c.get('content')}")
    else:
        print("Children:   None")
    print(f"Order:      {item.get('child_order') if item.get('child_order') is not None else 0}")
    print(f"Created:    {item.get('created_at') or 'None'}")
    print(f"Updated:    {item.get('updated_at') or 'None'}")


def cmd_archive(args, parser=None):
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        print(f"Error authenticating: {e}")
        sys.exit(3)

    query = f"SELECT id FROM items WHERE checked = 1 AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0 AND (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))"
    try:
        res = client.query(query)
    except Exception as e:
        print(f"Error querying backend: {e}")
        sys.exit(3)

    if isinstance(res, dict) and "error" in res:
        print(f"API Error: {res['error']}")
        sys.exit(3)

    if not res:
        print("No completed tasks found to archive.")
        return

    commands = []
    for row in res:
        commands.append({
            "type": "item_archive",
            "uuid": str(uuid.uuid4()),
            "args": {"id": row['id']}
        })

    try:
        client.sync_commands(commands)
        print(f"Archived {len(commands)} completed tasks.")
    except Exception as e:
        print(f"Error archiving tasks: {e}")
        sys.exit(3)