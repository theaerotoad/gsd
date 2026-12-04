#!/usr/bin/env python3
import sys
import argparse
import json
import uuid
import os
import re
import requests
from datetime import datetime
from cli.api_client import ApiClient
from cli.query_compiler import QueryCompiler, QueryError
from cli.nlp_processor import parse
from cli.recurrence import next_occurrence, spawned_item_id
from cli.config import Config


def _bind(sql, params):
    parts = sql.split('?')
    if len(parts) - 1 != len(params):
        raise QueryError("internal: placeholder count mismatch")
    out = [parts[0]]
    for p, rest in zip(params, parts[1:]):
        out.append("'" + p.replace("'", "''") + "'" if isinstance(p, str) else str(int(p)))
        out.append(rest)
    return ''.join(out)


def _emit_json(data):
    print(json.dumps(data, indent=2))


def _emit_error(msg, use_json=False, exit_code=1):
    if use_json:
        _emit_json({"ok": False, "changed": [], "created": [], "errors": [msg]})
    else:
        print(msg)
    sys.exit(exit_code)


def _extract_remainder_flags(raw_text, args):
    use_json = bool(getattr(args, 'json', False))
    dry_run = bool(getattr(args, 'dry_run', False))
    if isinstance(raw_text, list):
        kept = []
        for tok in raw_text:
            if tok == '--json':
                use_json = True
            elif tok == '--dry-run':
                dry_run = True
            else:
                kept.append(tok)
        return kept, use_json, dry_run
    return raw_text, use_json, dry_run


def _parse_short_ids(id_arg):
    if isinstance(id_arg, list):
        raw = " ".join(id_arg)
    else:
        raw = str(id_arg or "")
    return [s.strip() for s in re.split(r'[,\s]+', raw.strip()) if s.strip()]


def _format_rrule(rrule_str):
    if not rrule_str:
        return ""
    params = dict(part.split('=', 1) for part in rrule_str.split(';') if '=' in part)
    freq = params.get('FREQ')
    interval = int(params.get('INTERVAL', 1))
    if not freq:
        return "Recurring"
    if interval == 1:
        return {"DAILY": "Daily", "WEEKLY": "Weekly", "MONTHLY": "Monthly", "YEARLY": "Yearly"}.get(freq, "Recurring")
    return {"DAILY": f"Every {interval}d", "WEEKLY": f"Every {interval}w", "MONTHLY": f"Every {interval}mo", "YEARLY": f"Every {interval}y"}.get(freq, "Recurring")


def _print_dry_run(commands):
    print(f"[DRY RUN] Would send {len(commands)} command(s) (nothing sent):")
    for c in commands:
        ctype = c.get('type')
        cargs = c.get('args', {})
        summary = ", ".join(f"{k}={v!r}" for k, v in cargs.items() if v is not None and v != [])
        print(f"  - {ctype}: {summary}")


class GSDParser(argparse.ArgumentParser):
    def error(self, message):
        print(f"\nError: {message}\n")
        self.print_help()
        sys.exit(2)


def _resolve_item_with_error(client, short_id, user_id):
    if len(short_id.strip()) < 4:
        return None, "Error: ID must be at least 4 characters"
    # Prevent SQL injection via short_id
    safe_short = short_id.replace("'", "").replace("%", "")
    
    sql = f"""
        SELECT i.*, 
               (SELECT GROUP_CONCAT(label_id) FROM item_labels WHERE item_id = i.id) as current_labels 
        FROM items i 
        WHERE i.id LIKE '{safe_short}%' 
          AND IFNULL(i.is_deleted, 0) = 0 
          AND IFNULL(i.is_archived, 0) = 0 
          AND (i.added_by_uid = '{user_id}' OR i.project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}')) 
        LIMIT 2
    """
    res = client.query(sql)
    
    if isinstance(res, dict) and "error" in res:
        return None, f"API Error: {res['error']}"
    if not res:
        return None, f"Error: No task found matching ID {short_id}"
    if len(res) > 1:
        return None, f"Error: Multiple tasks match ID prefix {short_id}. Please provide more characters."
    return res[0], None


def resolve_item(client, short_id, user_id):
    item, err = _resolve_item_with_error(client, short_id, user_id)
    if err:
        print(err)
        return None
    return item

def resolve_short_id(client, short_id, user_id):
    item = resolve_item(client, short_id, user_id)
    return item['id'] if item else None

def normalize_project_name(name):
    return re.sub(r'[\s_-]+', ' ', (name or '').strip()).lower()

def get_project_id(client, proj_name, commands=None, errors=None):
    def _record_err(msg):
        if errors is not None:
            errors.append(msg)
        else:
            print(msg)

    if not proj_name: return None
    proj_name = proj_name.strip()
    if proj_name.startswith('#'):
        proj_name = proj_name[1:]
    if len(proj_name) >= 2 and proj_name[0] == '"' and proj_name[-1] == '"':
        proj_name = proj_name[1:-1]
    if not proj_name: return None

    SYSTEM_INBOX_ID = '00000000-0000-0000-0000-000000000000'
    proj_name_lower = proj_name.lower()
    if proj_name_lower in ['inbox', 'none', 'clear']:
        return SYSTEM_INBOX_ID

    # Direct ID lookup: #id:<prefix> (at least 4 chars)
    if proj_name_lower.startswith('id:'):
        id_prefix = proj_name[3:].strip().lower()
        if len(id_prefix) < 4:
            _record_err("Error: Project ID must be at least 4 characters.")
            return False

        def _find_by_id(prefix, projects):
            matches = [p for p in projects if p.get('id', '').lower().startswith(prefix)]
            if len(matches) == 1:
                return matches[0].get('id')
            if len(matches) > 1:
                hints = ", ".join(f"#id:{p['id'][:8]}" for p in matches)
                raise ValueError(f"Project ID prefix '{prefix}' is ambiguous ({hints}). Please provide more characters.")
            return None

        metadata = client.get_cached_metadata()
        projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]
        try:
            proj_id = _find_by_id(id_prefix, projects)
        except ValueError as e:
            _record_err(f"Error: {e}")
            return False

        if not proj_id:
            metadata = client.fetch_metadata()
            projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]
            try:
                proj_id = _find_by_id(id_prefix, projects)
            except ValueError as e:
                _record_err(f"Error: {e}")
                return False

        if not proj_id:
            _record_err(f"Error: No project found matching ID '{id_prefix}'.")
            return False
        return proj_id

    def _match_in_list(part, candidates):
        part_lower = part.lower()
        exact = [p for p in candidates if p.get('name', '').lower() == part_lower]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            hints = ", ".join(f"#id:{p['id'][:8]}" for p in exact)
            raise ValueError(f"Project name '{part}' is ambiguous. Please specify the parent path (e.g. parent/{part}) or use an ID ({hints}).")

        part_norm = normalize_project_name(part)
        norm_matches = [p for p in candidates if normalize_project_name(p.get('name', '')) == part_norm]
        if len(norm_matches) == 1:
            return norm_matches[0]
        if len(norm_matches) > 1:
            hints = ", ".join(f"#id:{p['id'][:8]}" for p in norm_matches)
            raise ValueError(f"Project name '{part}' is ambiguous. Please specify the parent path (e.g. parent/{part}) or use an ID ({hints}).")
        return None

    def _resolve(raw_name, projects):
        parts = [p.strip() for p in raw_name.split('/')]
        if len(parts) == 1:
            matched = _match_in_list(parts[0], projects)
            return (matched.get('id') if matched else None, None, None)

        parent_id = None
        for part in parts[:-1]:
            level = [p for p in projects if (p.get('parent_id') or None) == parent_id]
            matched = _match_in_list(part, level)
            if not matched:
                return (None, None, part)
            parent_id = matched.get('id')

        leaf_level = [p for p in projects if (p.get('parent_id') or None) == parent_id]
        leaf = _match_in_list(parts[-1], leaf_level)
        return (leaf.get('id') if leaf else None, parent_id, None)

    metadata = client.get_cached_metadata()
    projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]
    try:
        proj_id, resolved_parent_id, missing_parent = _resolve(proj_name, projects)
    except ValueError as e:
        _record_err(f"Error: {e}")
        return False

    if not proj_id:
        metadata = client.fetch_metadata()
        projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]
        try:
            proj_id, resolved_parent_id, missing_parent = _resolve(proj_name, projects)
        except ValueError as e:
            _record_err(f"Error: {e}")
            return False

    if missing_parent:
        _record_err(f"Error: Parent '#{missing_parent}' not found.")
        return False

    if not proj_id and commands is not None:
        proj_id = str(uuid.uuid4())
        base_name = proj_name.split('/')[-1].strip()
        cmd_args = {"id": proj_id, "name": base_name}
        if resolved_parent_id:
            cmd_args["parent_id"] = resolved_parent_id
        commands.append({
            "type": "project_add",
            "uuid": str(uuid.uuid4()),
            "args": cmd_args
        })
    return proj_id

def get_label_id(client, label_name, commands=None):
    if not label_name: return None
    if label_name.startswith('@'):
        label_name = label_name[1:]
    lname_lower = label_name.lower()
    
    def _find(name, labels):
        for l in labels:
            if l.get('name', '').lower() == name: return l.get('id')
        return None

    metadata = client.get_cached_metadata()
    labels = [l for l in metadata.get('labels', []) if not l.get('is_deleted')]
    l_id = _find(lname_lower, labels)
    
    if not l_id:
        metadata = client.fetch_metadata()
        labels = [l for l in metadata.get('labels', []) if not l.get('is_deleted')]
        l_id = _find(lname_lower, labels)
        
    if not l_id and commands is not None:
        l_id = str(uuid.uuid4())
        commands.append({
            "type": "label_add",
            "uuid": str(uuid.uuid4()),
            "args": {"id": l_id, "name": label_name}
        })
    return l_id

def cmd_add(args, parser=None):
    raw_text, use_json, dry_run = _extract_remainder_flags(args.text, args)
    client = ApiClient()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    text = " ".join(raw_text).strip() if isinstance(raw_text, list) else str(raw_text or "").strip()
    if not text:
        if not use_json:
            print("\nError: Task description is required.\n")
            if parser: parser.print_help()
            sys.exit(1)
        _emit_error("Error: Task description is required.", use_json=True, exit_code=1)

    parsed = parse(text)
    commands = []
    
    # Resolve Project
    SYSTEM_INBOX_ID = '00000000-0000-0000-0000-000000000000'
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
    
    # Resolve Labels
    label_ids = []
    for lname in parsed.get('label_add', []):
        l_id = get_label_id(client, lname, commands)
        if l_id: label_ids.append(l_id)
        
    # Parent/Order Resolution
    parent_id = None
    if parsed.get('parent_id'):
        parent_item = resolve_item(client, parsed['parent_id'], user_id)
        if parent_item:
            parent_id = parent_item['id']
            if not parsed.get('project_name') and parent_item.get('project_id'):
                proj_id = parent_item['project_id']
                
    # Build Item Add (Generate ID early so we can use it in sibling shifting)
    item_id = str(uuid.uuid4())
    
    child_order = 0
    if parsed.get('order_pos'):
        # For 'bottom', fetch max child_order at this parent/project level and add 1
        if parsed['order_pos'] == 'bottom':
            p_clause = f"parent_id = '{parent_id}'" if parent_id else "parent_id IS NULL"
            proj_clause = f"project_id = '{proj_id}'" if proj_id else "project_id IS NULL"
            try:
                res = client.query(f"SELECT MAX(child_order) as mx FROM items WHERE {p_clause} AND {proj_clause} AND IFNULL(is_deleted, 0) = 0")
                if res and res[0]['mx'] is not None:
                    child_order = res[0]['mx'] + 1
            except:
                pass
        elif parsed['order_pos'] == 'top':
            child_order = -1 # dense ordering naturally handles negatives
            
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
                siblings = client.query(f"SELECT id, child_order FROM items WHERE {p_clause} AND {proj_clause} AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0 ORDER BY child_order ASC, priority ASC, id ASC")
                if isinstance(siblings, list):
                    sibling_ids = [s['id'] for s in siblings]
                    
                    insert_idx = len(sibling_ids)
                    if target_item['id'] in sibling_ids:
                        insert_idx = sibling_ids.index(target_item['id'])
                        if parsed.get('order_after'):
                            insert_idx += 1
                            
                    sibling_ids.insert(insert_idx, item_id)
                    
                    for i, sid in enumerate(sibling_ids):
                        if sid == item_id:
                            child_order = i
                        else:
                            old_order = next((s['child_order'] for s in siblings if s['id'] == sid), None)
                            if old_order != i:
                                commands.append({
                                    "type": "item_update",
                                    "uuid": str(uuid.uuid4()),
                                    "args": {"id": sid, "child_order": i}
                                })
            except Exception as e:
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
        # Invalidate cache if we added projects/labels so the next run pulls the new ones
        if len(commands) > 1 and os.path.exists(Config.CACHE_FILE):
            os.remove(Config.CACHE_FILE)

        if use_json:
            _emit_json({"ok": True, "changed": changed_objs, "created": created_objs, "errors": []})
            return

        for c in commands:
            if c['type'] == 'project_add':
                print(f"NEW project created: #{c['args']['name']}")
            elif c['type'] == 'label_add':
                print(f"NEW label created: @{c['args']['name']}")
            
        details = []
        if parsed.get('priority') is not None:
            details.append(f"Priority [p{parsed['priority']}]")
        if parsed.get('project_name'):
            details.append(f"Project [#{parsed['project_name']}]")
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
    client = ApiClient()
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
    client = ApiClient()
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
    client = ApiClient()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    text_parts = raw_text_tokens if isinstance(raw_text_tokens, list) else [str(raw_text_tokens or "")]
    raw_str = " ".join([args.id] + text_parts).strip()
    
    # Isolate comma-separated IDs from the rest of the text
    m = re.match(r'^([a-zA-Z0-9\-]+(?:\s*,\s*[a-zA-Z0-9\-]+)*)(?:\s+(.*))?$', raw_str)
    if not m:
        if not use_json:
            print("\nError: Could not parse IDs and modification text. Format: gsd mod id1, id2 +@label p1\n")
            if parser: parser.print_help()
            sys.exit(1)
        _emit_error("Error: Could not parse IDs and modification text.", use_json=True, exit_code=1)
        
    ids_str = m.group(1)
    mod_text = m.group(2) or ""
    
    if not mod_text.strip():
        if not use_json:
            print("\nError: Modifications text is required.\n")
            if parser: parser.print_help()
            sys.exit(1)
        _emit_error("Error: Modifications text is required.", use_json=True, exit_code=1)
        
    short_ids = [s.strip() for s in ids_str.split(',')]
    
    # Resolve all items first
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
    
    # Pre-compute shared attributes (Project, Due Date, Priority)
    shared_update_args = {}
    
    # Priority
    if parsed.get('priority') is not None:
        shared_update_args['priority'] = parsed['priority']
        
    # Project
    proj_errors = [] if use_json else None
    if parsed.get('project_name'):
        resolved_proj = get_project_id(client, parsed['project_name'], commands, errors=proj_errors)
        if resolved_proj is False:
            if use_json:
                _emit_json({"ok": False, "changed": [], "created": [], "errors": proj_errors or ["Error resolving project."]})
            sys.exit(1)
        if resolved_proj:
            shared_update_args['project_id'] = resolved_proj
    
    # Due Date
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
            
    # Parent Resolution
    if parsed.get('clear_parent'):
        shared_update_args['parent_id'] = None
    elif parsed.get('parent_id'):
        parent_item = resolve_item(client, parsed['parent_id'], user_id)
        if parent_item:
            shared_update_args['parent_id'] = parent_item['id']
            # Implicitly move to parent's project if we didn't explicitly specify one
            if not parsed.get('project_name') and parent_item.get('project_id'):
                shared_update_args['project_id'] = parent_item['project_id']
                
    # Order Position
    if parsed.get('order_pos'):
        # For multiple items, we'll calculate this dynamically per item in the loop below
        pass

    # Pre-compute Add Labels
    add_label_ids = []
    for lname in parsed.get('label_add', []):
        l_id = get_label_id(client, lname, commands)
        if l_id: add_label_ids.append(l_id)
        
    remove_label_names = [ln.lower() for ln in parsed.get('label_remove', [])]
    
    # Fetch fresh metadata plus any projects/labels created in this call
    metadata = client.get_cached_metadata(force_refresh=True)
    label_id_to_name = {l['id']: l['name'] for l in metadata.get('labels', [])}
    project_id_to_name = {p['id']: p['name'] for p in metadata.get('projects', [])}
    for c in commands:
        if c['type'] == 'project_add':
            project_id_to_name[c['args']['id']] = c['args']['name']
        elif c['type'] == 'label_add':
            label_id_to_name[c['args']['id']] = c['args']['name']
    diffs = []
    
    for item in items:
        update_args = shared_update_args.copy()
        update_args['id'] = item['id']
        
        # Calculate dynamic child_order if requested
        if parsed.get('order_pos'):
            tgt_parent = update_args.get('parent_id', item.get('parent_id'))
            tgt_proj = update_args.get('project_id', item.get('project_id'))
            p_clause = f"parent_id = '{tgt_parent}'" if tgt_parent else "parent_id IS NULL"
            proj_clause = f"project_id = '{tgt_proj}'" if tgt_proj else "project_id IS NULL"
            
            if parsed['order_pos'] == 'bottom':
                try:
                    res = client.query(f"SELECT MAX(child_order) as mx FROM items WHERE {p_clause} AND {proj_clause} AND IFNULL(is_deleted, 0) = 0")
                    update_args['child_order'] = (res[0]['mx'] + 1) if (res and res[0]['mx'] is not None) else 0
                except:
                    update_args['child_order'] = 0
            elif parsed['order_pos'] == 'top':
                update_args['child_order'] = -1
                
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
                    siblings = client.query(f"SELECT id, child_order FROM items WHERE {p_clause} AND {proj_clause} AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0 ORDER BY child_order ASC, priority ASC, id ASC")
                    if isinstance(siblings, list):
                        sibling_ids = [s['id'] for s in siblings if s['id'] != item['id']]
                        
                        insert_idx = len(sibling_ids)
                        if target_item['id'] in sibling_ids:
                            insert_idx = sibling_ids.index(target_item['id'])
                            if parsed.get('order_after'):
                                insert_idx += 1
                                
                        sibling_ids.insert(insert_idx, item['id'])
                        
                        for i, sid in enumerate(sibling_ids):
                            if sid == item['id']:
                                update_args['child_order'] = i
                            else:
                                old_order = next((s['child_order'] for s in siblings if s['id'] == sid), None)
                                if old_order != i:
                                    commands.append({
                                        "type": "item_update",
                                        "uuid": str(uuid.uuid4()),
                                        "args": {"id": sid, "child_order": i}
                                    })
                except Exception as e:
                    pass

        # Labels per item
        current_labels = item.get('current_labels')
        label_ids = set(current_labels.split(',')) if current_labels else set()
        
        labels_changed = False
        
        # Removes
        active_labels = [l for l in metadata.get('labels', []) if not l.get('is_deleted')]
        for lname_lower in remove_label_names:
            for l in active_labels:
                if l.get('name', '').lower() == lname_lower:
                    if l.get('id') in label_ids:
                        label_ids.remove(l.get('id'))
                        labels_changed = True
                    break
                    
        # Adds
        for l_id in add_label_ids:
            if l_id not in label_ids:
                label_ids.add(l_id)
                labels_changed = True
                
        if labels_changed:
            update_args['label_ids'] = list(label_ids)

        # Strip unchanged fields so no-op updates don't emit empty commands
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
            
        # Check if any changes were made beyond the 'id'
        if len(update_args) > 1:
            commands.append({
                "type": "item_update",
                "uuid": str(uuid.uuid4()),
                "args": update_args
            })
            
            item_diff = []
            if 'priority' in update_args and update_args['priority'] != item.get('priority'):
                item_diff.append(f"Priority [{item.get('priority')} -> {update_args['priority']}]")
                
            if 'due_date' in update_args:
                old_due = item.get('due_date')[:10] if item.get('due_date') else 'None'
                new_due = update_args['due_date'][:10] if update_args.get('due_date') else 'None'
                if old_due != new_due:
                    item_diff.append(f"Due Date [{old_due} -> {new_due}]")
            if 'rrule' in update_args and (update_args.get('rrule') or None) != (item.get('rrule') or None):
                item_diff.append(f"Recurrence [{item.get('rrule') or 'None'} -> {update_args.get('rrule') or 'None'}]")
                    
            if 'project_id' in update_args and update_args['project_id'] != item.get('project_id'):
                old_p = project_id_to_name.get(item.get('project_id'), 'Inbox')
                new_p = project_id_to_name.get(update_args['project_id'], 'Inbox')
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
            if diffs:
                print("\n".join(diffs))
        else:
            print("[DRY RUN] No changes (values already set).")
        return

    if commands:
        try:
            client.sync_commands(commands)
            if any(c['type'] in ['project_add', 'label_add'] for c in commands) and os.path.exists(Config.CACHE_FILE):
                os.remove(Config.CACHE_FILE)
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
    client = ApiClient()
    try:
        user_id = client.login()
    except Exception as e:
        print(f"Error authenticating: {e}")
        sys.exit(3)
        
    text = " ".join(args.text).strip() if isinstance(args.text, list) else str(args.text or "").strip()
    if not text:
        print("\nError: New title is required.\n")
        if parser: parser.print_help()
        sys.exit(1)
        
    full_id = resolve_short_id(client, args.id, user_id)
    if not full_id: sys.exit(1)
    
    client.sync_commands([{
        "type": "item_update",
        "uuid": str(uuid.uuid4()),
        "args": {"id": full_id, "content": text}
    }])
    print(f"Task {args.id} renamed to: '{text}'")


def cmd_rm(args, parser=None):
    use_json = bool(getattr(args, 'json', False))
    dry_run = bool(getattr(args, 'dry_run', False))
    client = ApiClient()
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
    client = ApiClient()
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

    rec_human = _format_rrule(item.get('rrule')) if item.get('rrule') else None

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
    client = ApiClient()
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


def cmd_proj(args, parser=None):
    client = ApiClient()
    try:
        user_id = client.login()
    except Exception as e:
        print(f"Error authenticating: {e}")
        sys.exit(3)

    SYSTEM_INBOX_ID = '00000000-0000-0000-0000-000000000000'
    action = args.proj_cmd
    
    metadata = client.get_cached_metadata(force_refresh=(action == "ls"))
    projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]

    if action == "ls":
        query = f"SELECT project_id, checked, COUNT(*) as c FROM items WHERE IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0 AND (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}')) GROUP BY project_id, checked"
        try:
            res = client.query(query)
        except Exception:
            res = []
            
        proj_counts = {}
        if isinstance(res, list):
            for row in res:
                pid = row.get('project_id')
                if not pid: continue
                if pid not in proj_counts:
                    proj_counts[pid] = {'total': 0, 'done': 0}
                c = row.get('c', 0)
                proj_counts[pid]['total'] += c
                if row.get('checked'):
                    proj_counts[pid]['done'] += c
                    
        def get_suffix(pid):
            stats = proj_counts.get(pid, {'total': 0, 'done': 0})
            total = stats['total']
            done = stats['done']
            task_word = "task" if total == 1 else "tasks"
            if done > 0:
                return f" ({total} {task_word}, {done} done)"
            return f" ({total} {task_word})"

        tasks_by_id = {p['id']: dict(p, children=[]) for p in projects if p['id'] != SYSTEM_INBOX_ID}
        roots = []
        for p in sorted(tasks_by_id.values(), key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('id', ''))):
            pid = p.get('parent_id')
            if pid and pid in tasks_by_id:
                tasks_by_id[pid]['children'].append(p)
            else:
                roots.append(p)

        if getattr(args, 'json', False):
            out_projects = []

            def collect_node(node):
                stats = proj_counts.get(node['id'], {'total': 0, 'done': 0})
                out_projects.append({
                    "id": node['id'],
                    "short_id": node['id'][:8],
                    "name": node['name'],
                    "parent_id": node.get('parent_id'),
                    "child_order": node.get('child_order') if node.get('child_order') is not None else 0,
                    "task_count": stats['total'],
                    "done_count": stats['done'],
                })
                for child in sorted(node['children'], key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('id', ''))):
                    collect_node(child)

            for root in roots:
                collect_node(root)
            _emit_json({"projects": out_projects})
            return

        show_ids = getattr(args, 'ids', False)

        def render_node(node, depth=0):
            prefix = "  " * depth
            if depth > 0: prefix += "↳ "
            suffix = get_suffix(node['id'])
            id_part = f" [id:{node['id'][:8]}]" if show_ids else ""
            print(f"{prefix}#{node['name']}{id_part}{suffix}")
            for child in sorted(node['children'], key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('id', ''))):
                render_node(child, depth + 1)

        for root in roots:
            render_node(root)
            
    elif action == "add":
        text = " ".join(args.name).strip() if isinstance(args.name, list) else str(args.name).strip()
        if not text:
            print("Error: Project name is required.")
            sys.exit(1)
            
        parsed = parse(text)
        name = parsed['title'].replace('#', '')
        
        if name.lower() == 'inbox':
            print("Error: Cannot create a project named 'Inbox'.")
            sys.exit(1)
            
        parent_id = None
        if args.parent:
            parent_id = get_project_id(client, args.parent)
        elif parsed.get('parent_id'):
            parent_id = get_project_id(client, parsed['parent_id'])
            
        if parent_id == SYSTEM_INBOX_ID:
            print("Error: Inbox cannot have sub-projects.")
            sys.exit(1)
        if parent_id is False: sys.exit(1) # Ambiguous

        norm_new = normalize_project_name(name)
        tgt_parent = parent_id or None
        if any(
            (p.get('parent_id') or None) == tgt_parent and normalize_project_name(p.get('name', '')) == norm_new
            for p in projects
        ):
            print(f"Error: '#{name}' already exists.")
            sys.exit(1)
            
        proj_id = str(uuid.uuid4())
        cmd = {
            "type": "project_add",
            "uuid": str(uuid.uuid4()),
            "args": {"id": proj_id, "name": name}
        }
        if parent_id:
            cmd["args"]["parent_id"] = parent_id
            
        commands = [cmd]
        
        # Sibling Reordering
        if parsed.get('order_pos') or parsed.get('order_before') or parsed.get('order_after'):
            tgt_parent = parent_id
            siblings = [p for p in projects if p.get('parent_id') == tgt_parent]
            siblings.sort(key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('id', '')))
            sibling_ids = [s['id'] for s in siblings]
            
            insert_idx = len(sibling_ids)
            
            if parsed.get('order_pos') == 'top':
                insert_idx = 0
            elif parsed.get('order_pos') == 'bottom':
                insert_idx = len(sibling_ids)
            elif parsed.get('order_before') or parsed.get('order_after'):
                rel_str = parsed.get('order_before') or parsed.get('order_after')
                rel_id = get_project_id(client, rel_str)
                if rel_id in sibling_ids:
                    insert_idx = sibling_ids.index(rel_id)
                    if parsed.get('order_after'): insert_idx += 1
                    
            sibling_ids.insert(insert_idx, proj_id)
            
            for i, sid in enumerate(sibling_ids):
                if sid == proj_id:
                    cmd["args"]["child_order"] = i
                    commands.append({
                        "type": "project_update",
                        "uuid": str(uuid.uuid4()),
                        "args": {"id": proj_id, "child_order": i}
                    })
                else:
                    old_order = next((s.get('child_order', 0) for s in siblings if s['id'] == sid), None)
                    if old_order != i:
                        commands.append({
                            "type": "project_update",
                            "uuid": str(uuid.uuid4()),
                            "args": {"id": sid, "child_order": i}
                        })
        
        try:
            client.sync_commands(commands)
            if os.path.exists(Config.CACHE_FILE): os.remove(Config.CACHE_FILE)
            details = []
            if parent_id:
                parent_name = next((p['name'] for p in projects if p['id'] == parent_id), parent_id[:8])
                details.append(f"Parent [#{parent_name}]")
            if 'child_order' in cmd["args"]:
                details.append(f"Order [{cmd['args']['child_order']}]")
            details_str = f"\n  -> {' | '.join(details)}" if details else ""
            print(f"Project '{name}' created.{details_str}")
        except Exception as e:
            print(f"Error creating project: {e}")
            sys.exit(3)

    elif action == "rm":
        proj_id = get_project_id(client, args.name)
        if proj_id == SYSTEM_INBOX_ID:
            print("Error: Cannot delete Inbox.")
            sys.exit(1)
        if proj_id is False: sys.exit(1)
        if not proj_id:
            print(f"Error: Project '{args.name}' not found.")
            sys.exit(1)
            
        affected_subprojs = len([p for p in projects if p.get('parent_id') == proj_id])
        affected_tasks = 0
        try:
            res = client.query(f"SELECT COUNT(*) as c FROM items WHERE project_id = '{proj_id}' AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0")
            if res and isinstance(res, list) and len(res) > 0 and isinstance(res[0], dict) and 'c' in res[0]:
                affected_tasks = res[0]['c']
        except Exception:
            pass

        dry_run = bool(getattr(args, 'dry_run', False))
        force = bool(getattr(args, 'force', False))

        if (affected_tasks > 0 or affected_subprojs > 0) and not force and not dry_run:
            task_word = "task" if affected_tasks == 1 else "tasks"
            sub_word = "sub-project" if affected_subprojs == 1 else "sub-projects"
            print(f"Error: Project '{args.name}' has {affected_tasks} {task_word} and {affected_subprojs} {sub_word}. Use --force to delete.")
            sys.exit(1)

        cmd = {
            "type": "project_delete",
            "uuid": str(uuid.uuid4()),
            "args": {"id": proj_id}
        }
        if dry_run:
            if (affected_tasks > 0 or affected_subprojs > 0) and not force:
                task_word = "task" if affected_tasks == 1 else "tasks"
                sub_word = "sub-project" if affected_subprojs == 1 else "sub-projects"
                print(f"[DRY RUN] Note: Project '{args.name}' has {affected_tasks} {task_word} and {affected_subprojs} {sub_word} (--force required to execute).")
            _print_dry_run([cmd])
            return
        try:
            client.sync_commands([cmd])
            if os.path.exists(Config.CACHE_FILE): os.remove(Config.CACHE_FILE)
            
            details = []
            if affected_tasks > 0:
                details.append(f"{affected_tasks} task{'s' if affected_tasks != 1 else ''}")
            if affected_subprojs > 0:
                details.append(f"{affected_subprojs} sub-project{'s' if affected_subprojs != 1 else ''}")
                
            if details:
                print(f"Project '{args.name}' deleted. {' and '.join(details)} moved to the Inbox.")
            else:
                print(f"Project '{args.name}' deleted.")
        except Exception as e:
            print(f"Error deleting project: {e}")
            sys.exit(3)

    elif action == "mod":
        target = get_project_id(client, args.name)
        if target == SYSTEM_INBOX_ID:
            print("Error: Cannot modify Inbox.")
            sys.exit(1)
        if target is False: sys.exit(1)
        if not target:
            print(f"Error: Project '{args.name}' not found.")
            sys.exit(1)

        text = " ".join(args.text).strip()
        if not text:
            print("\nError: Modifications text is required.\n")
            if parser: parser.print_help()
            sys.exit(1)
        parsed = parse(text)
        commands = []
        update_args = {"id": target}
        
        if parsed.get('title'):
            new_name = parsed['title'].replace('#', '')
            if new_name: update_args['name'] = new_name
            
        target_obj = next((p for p in projects if p['id'] == target), None)
        
        if parsed.get('clear_parent'):
            update_args['parent_id'] = None
        elif parsed.get('parent_id'):
            new_parent_id = get_project_id(client, parsed['parent_id'])
            if new_parent_id == SYSTEM_INBOX_ID:
                print("Error: Inbox cannot have sub-projects.")
                sys.exit(1)
            if new_parent_id is False: sys.exit(1)
            if new_parent_id: update_args['parent_id'] = new_parent_id

        if 'name' in update_args or 'parent_id' in update_args:
            eff_name = update_args.get('name', target_obj['name'] if target_obj else '')
            eff_parent = update_args['parent_id'] if 'parent_id' in update_args else (target_obj.get('parent_id') if target_obj else None)
            norm_eff = normalize_project_name(eff_name)
            if any(
                p['id'] != target
                and (p.get('parent_id') or None) == (eff_parent or None)
                and normalize_project_name(p.get('name', '')) == norm_eff
                for p in projects
            ):
                print(f"Error: '#{eff_name}' already exists.")
                sys.exit(1)

        # Sibling Reordering
        if parsed.get('order_pos') or parsed.get('order_before') or parsed.get('order_after'):
            tgt_parent = update_args.get('parent_id', target_obj.get('parent_id') if target_obj else None)
            siblings = [p for p in projects if p.get('parent_id') == tgt_parent and p['id'] != target]
            siblings.sort(key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('id', '')))
            sibling_ids = [s['id'] for s in siblings]
            
            insert_idx = len(sibling_ids)
            
            if parsed.get('order_pos') == 'top':
                insert_idx = 0
            elif parsed.get('order_pos') == 'bottom':
                insert_idx = len(sibling_ids)
            elif parsed.get('order_before') or parsed.get('order_after'):
                rel_str = parsed.get('order_before') or parsed.get('order_after')
                rel_id = get_project_id(client, rel_str)
                if rel_id in sibling_ids:
                    insert_idx = sibling_ids.index(rel_id)
                    if parsed.get('order_after'): insert_idx += 1
                    
            sibling_ids.insert(insert_idx, target)
            
            for i, sid in enumerate(sibling_ids):
                if sid == target:
                    update_args['child_order'] = i
                else:
                    old_order = next((s.get('child_order', 0) for s in siblings if s['id'] == sid), None)
                    if old_order != i:
                        commands.append({
                            "type": "project_update",
                            "uuid": str(uuid.uuid4()),
                            "args": {"id": sid, "child_order": i}
                        })
                        
        if len(update_args) > 1:
            commands.append({
                "type": "project_update",
                "uuid": str(uuid.uuid4()),
                "args": update_args
            })
            
        if commands:
            try:
                client.sync_commands(commands)
                if os.path.exists(Config.CACHE_FILE): os.remove(Config.CACHE_FILE)
                diffs = []
                if 'name' in update_args:
                    diffs.append(f"Name [{target_obj['name']} -> {update_args['name']}]")
                if 'parent_id' in update_args:
                    old_p = next((p['name'] for p in projects if p['id'] == target_obj.get('parent_id')), 'None') if target_obj.get('parent_id') else 'None'
                    new_p = next((p['name'] for p in projects if p['id'] == update_args['parent_id']), 'None') if update_args.get('parent_id') else 'None'
                    diffs.append(f"Parent [#{old_p} -> #{new_p}]")
                if 'child_order' in update_args:
                    diffs.append(f"Order [{target_obj.get('child_order', 0)} -> {update_args['child_order']}]")
                    
                if diffs:
                    print(f"Project '#{target_obj['name']}' updated: {', '.join(diffs)}")
                else:
                    print(f"Project updated.")
            except Exception as e:
                print(f"Error updating project: {e}")
                sys.exit(3)
        else:
            print("No modifications detected.")

def cmd_label(args, parser=None):
    client = ApiClient()
    try:
        user_id = client.login()
    except Exception as e:
        print(f"Error authenticating: {e}")
        sys.exit(3)

    action = args.label_cmd
    metadata = client.get_cached_metadata(force_refresh=(action == "ls"))
    labels = [l for l in metadata.get('labels', []) if not l.get('is_deleted')]

    if action == "ls":
        query = f"SELECT il.label_id, i.checked, COUNT(DISTINCT i.id) as c FROM item_labels il JOIN items i ON il.item_id = i.id WHERE IFNULL(i.is_deleted, 0) = 0 AND IFNULL(i.is_archived, 0) = 0 AND (i.added_by_uid = '{user_id}' OR i.project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}')) GROUP BY il.label_id, i.checked"
        try:
            res = client.query(query)
        except Exception:
            res = []
            
        label_counts = {}
        if isinstance(res, list):
            for row in res:
                lid = row.get('label_id')
                if not lid: continue
                if lid not in label_counts:
                    label_counts[lid] = {'total': 0, 'done': 0}
                c = row.get('c', 0)
                label_counts[lid]['total'] += c
                if row.get('checked'):
                    label_counts[lid]['done'] += c
                    
        sorted_labels = sorted(labels, key=lambda x: (x.get('item_order') if x.get('item_order') is not None else 0, x.get('id', '')))
        if getattr(args, 'json', False):
            out_labels = []
            for l in sorted_labels:
                stats = label_counts.get(l['id'], {'total': 0, 'done': 0})
                out_labels.append({
                    "id": l['id'],
                    "short_id": l['id'][:8],
                    "name": l['name'],
                    "item_order": l.get('item_order') if l.get('item_order') is not None else 0,
                    "task_count": stats['total'],
                    "done_count": stats['done'],
                })
            _emit_json({"labels": out_labels})
            return

        for l in sorted_labels:
            stats = label_counts.get(l['id'], {'total': 0, 'done': 0})
            total = stats['total']
            done = stats['done']
            task_word = "task" if total == 1 else "tasks"
            suffix = f" ({total} {task_word}, {done} done)" if done > 0 else f" ({total} {task_word})"
            print(f"@{l['name']}{suffix}")
            
    elif action == "add":
        text = " ".join(args.name).strip() if isinstance(args.name, list) else str(args.name).strip()
        if not text:
            print("Error: Label name is required.")
            sys.exit(1)
            
        parsed = parse(text)
        name = parsed['title'].replace('@', '').strip()
        if not name and parsed.get('label_add'):
            name = parsed['label_add'][0].replace('@', '').strip()
            
        l_id = get_label_id(client, name)
        if l_id:
            print(f"Error: Label '@{name}' already exists.")
            sys.exit(1)
            
        l_id = str(uuid.uuid4())
        cmd = {
            "type": "label_add",
            "uuid": str(uuid.uuid4()),
            "args": {"id": l_id, "name": name}
        }
        commands = [cmd]
        
        # Sibling Reordering
        if parsed.get('order_pos') or parsed.get('order_before') or parsed.get('order_after'):
            labels_sorted = sorted(labels, key=lambda x: (x.get('item_order') if x.get('item_order') is not None else 0, x.get('id', '')))
            sibling_ids = [s['id'] for s in labels_sorted]
            
            insert_idx = len(sibling_ids)
            
            if parsed.get('order_pos') == 'top':
                insert_idx = 0
            elif parsed.get('order_pos') == 'bottom':
                insert_idx = len(sibling_ids)
            elif parsed.get('order_before') or parsed.get('order_after'):
                rel_str = (parsed.get('order_before') or parsed.get('order_after')).replace('@', '')
                rel_id = get_label_id(client, rel_str)
                if rel_id in sibling_ids:
                    insert_idx = sibling_ids.index(rel_id)
                    if parsed.get('order_after'): insert_idx += 1
                    
            sibling_ids.insert(insert_idx, l_id)
            
            for i, sid in enumerate(sibling_ids):
                if sid == l_id:
                    cmd["args"]["item_order"] = i
                    commands.append({
                        "type": "label_update",
                        "uuid": str(uuid.uuid4()),
                        "args": {"id": l_id, "item_order": i}
                    })
                else:
                    old_order = next((s.get('item_order', 0) for s in labels_sorted if s['id'] == sid), None)
                    if old_order != i:
                        commands.append({
                            "type": "label_update",
                            "uuid": str(uuid.uuid4()),
                            "args": {"id": sid, "item_order": i}
                        })
        
        try:
            client.sync_commands(commands)
            if os.path.exists(Config.CACHE_FILE): os.remove(Config.CACHE_FILE)
            details = []
            if 'item_order' in cmd["args"]:
                details.append(f"Order [{cmd['args']['item_order']}]")
            details_str = f"\n  -> {' | '.join(details)}" if details else ""
            print(f"Label '@{name}' created.{details_str}")
        except Exception as e:
            print(f"Error creating label: {e}")
            sys.exit(3)

    elif action == "rm":
        name = args.name.replace('@', '')
        l_id = get_label_id(client, name)
        if not l_id:
            print(f"Error: Label '@{name}' not found.")
            sys.exit(1)
            
        affected_tasks = 0
        try:
            res = client.query(f"SELECT COUNT(DISTINCT item_id) as c FROM item_labels il JOIN items i ON il.item_id = i.id WHERE il.label_id = '{l_id}' AND IFNULL(i.is_deleted, 0) = 0 AND IFNULL(i.is_archived, 0) = 0")
            if res and isinstance(res, list) and len(res) > 0 and isinstance(res[0], dict) and 'c' in res[0]:
                affected_tasks = res[0]['c']
        except Exception:
            pass

        cmd = {
            "type": "label_delete",
            "uuid": str(uuid.uuid4()),
            "args": {"id": l_id}
        }
        try:
            client.sync_commands([cmd])
            if os.path.exists(Config.CACHE_FILE): os.remove(Config.CACHE_FILE)
            
            if affected_tasks > 0:
                print(f"Label '@{name}' deleted. Removed from {affected_tasks} task{'s' if affected_tasks != 1 else ''}.")
            else:
                print(f"Label '@{name}' deleted.")
        except Exception as e:
            print(f"Error deleting label: {e}")
            sys.exit(3)

    elif action == "mod":
        name = args.name.replace('@', '')
        l_id = get_label_id(client, name)
        if not l_id:
            print(f"Error: Label '@{name}' not found.")
            sys.exit(1)

        target_obj = next((l for l in labels if l['id'] == l_id), None)

        text = " ".join(args.text).strip()
        if not text:
            print("\nError: Modifications text is required.\n")
            if parser: parser.print_help()
            sys.exit(1)
        parsed = parse(text)
        commands = []
        update_args = {"id": l_id}
        
        # NLP Parser might interpret a new name starting with '@' as an 'add' directive
        if parsed.get('title'):
            new_name = parsed['title'].replace('@', '').strip()
            if new_name: update_args['name'] = new_name
        elif parsed.get('label_add'):
            update_args['name'] = parsed['label_add'][0].replace('@', '').strip()
            
        # Sibling Reordering
        if parsed.get('order_pos') or parsed.get('order_before') or parsed.get('order_after'):
            labels_sorted = sorted(labels, key=lambda x: (x.get('item_order') if x.get('item_order') is not None else 0, x.get('id', '')))
            sibling_ids = [s['id'] for s in labels_sorted if s['id'] != l_id]
            
            insert_idx = len(sibling_ids)
            
            if parsed.get('order_pos') == 'top':
                insert_idx = 0
            elif parsed.get('order_pos') == 'bottom':
                insert_idx = len(sibling_ids)
            elif parsed.get('order_before') or parsed.get('order_after'):
                rel_str = (parsed.get('order_before') or parsed.get('order_after')).replace('@', '')
                rel_id = get_label_id(client, rel_str)
                if rel_id in sibling_ids:
                    insert_idx = sibling_ids.index(rel_id)
                    if parsed.get('order_after'): insert_idx += 1
                    
            sibling_ids.insert(insert_idx, l_id)
            
            for i, sid in enumerate(sibling_ids):
                if sid == l_id:
                    update_args['item_order'] = i
                else:
                    old_order = next((s.get('item_order', 0) for s in labels_sorted if s['id'] == sid), None)
                    if old_order != i:
                        commands.append({
                            "type": "label_update",
                            "uuid": str(uuid.uuid4()),
                            "args": {"id": sid, "item_order": i}
                        })
                        
        if len(update_args) > 1:
            commands.append({
                "type": "label_update",
                "uuid": str(uuid.uuid4()),
                "args": update_args
            })
            
        if commands:
            try:
                client.sync_commands(commands)
                if os.path.exists(Config.CACHE_FILE): os.remove(Config.CACHE_FILE)
                diffs = []
                if 'name' in update_args:
                    diffs.append(f"Name [{target_obj['name']} -> {update_args['name']}]")
                if 'item_order' in update_args:
                    diffs.append(f"Order [{target_obj.get('item_order', 0)} -> {update_args['item_order']}]")
                
                if diffs and target_obj:
                    print(f"Label '@{target_obj['name']}' updated: {', '.join(diffs)}")
                else:
                    print(f"Label updated.")
            except Exception as e:
                print(f"Error updating label: {e}")
                sys.exit(3)
        else:
            print("No modifications detected.")


def cmd_ls(args, parser=None):
    """
    Evaluates filter text through the query compiler and displays 
    tasks in a highly compact, terminal-friendly format.
    """
    use_json = bool(getattr(args, 'json', False))
    client = ApiClient()
    try:
        user_id = client.login()
    except Exception as e:
        _emit_error(f"Error authenticating: {e}", use_json=use_json, exit_code=3)

    compiler = QueryCompiler()
    compiler.set_context(user_id)
    
    filter_str = args.filter if args.filter is not None else ""
    try:
        compiled = compiler.compile(filter_str)
        bound_where = _bind(compiled['sql'], compiled['params'])
    except QueryError as e:
        _emit_error(f"Error: {e}", use_json=use_json, exit_code=1)
    
    # We must formulate raw SQL with user isolation safely embedded
    base_sql = """
        SELECT i.id, i.content, i.priority, i.due_date, i.project_id, p.name as project_name, i.parent_id, i.checked,
               i.rrule, i.completed_at, i.child_order,
               (SELECT GROUP_CONCAT(l.name) FROM item_labels il JOIN labels l ON il.label_id = l.id WHERE il.item_id = i.id AND IFNULL(l.is_deleted, 0) = 0) as label_names
        FROM items i 
        LEFT JOIN projects p ON i.project_id = p.id
    """
    
    # Enforce strict multi-user privacy isolation and hide deleted/archived items
    where_clause = f"({bound_where}) AND IFNULL(i.is_deleted, 0) = 0 AND IFNULL(i.is_archived, 0) = 0 AND (i.added_by_uid = '{user_id}' OR i.project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))"
    
    final_sql = f"{base_sql} WHERE {where_clause}"
    
    if compiled['order_by']:
        final_sql += f" ORDER BY {compiled['order_by']}, i.id ASC"
    else:
        final_sql += " ORDER BY COALESCE(i.child_order, 0) ASC, COALESCE(i.priority, 4) ASC, i.id ASC"

    try:
        results = client.query(final_sql)
    except Exception as e:
        _emit_error(f"Error querying backend: {e}", use_json=use_json, exit_code=3)
        
    if isinstance(results, dict) and "error" in results:
        _emit_error(f"API Error: {results['error']}", use_json=use_json, exit_code=3)

    if use_json:
        tasks_out = []
        for row in results:
            lbls = [l for l in row['label_names'].split(',') if l] if row.get('label_names') else []
            tasks_out.append({
                "id": row['id'],
                "short_id": row['id'][:8],
                "content": row['content'],
                "priority": row.get('priority'),
                "due_date": row.get('due_date'),
                "project": row.get('project_name') or "Inbox",
                "labels": lbls,
                "checked": bool(row.get('checked')),
                "rrule": row.get('rrule'),
                "parent_id": row.get('parent_id'),
            })
        _emit_json({"tasks": tasks_out})
        return

    # Build Tree Structure
    tasks_by_id = {row['id']: dict(row, children=[]) for row in results}
    roots = []
    
    for row in tasks_by_id.values():
        pid = row.get('parent_id')
        if pid and pid in tasks_by_id:
            tasks_by_id[pid]['children'].append(row)
        else:
            roots.append(row)
            
    format_rrule = _format_rrule

    def render_node(node, depth=0, hide_project=False):
        short_id = node['id'][:8]
        pri = f"p{node['priority']}" if node.get('priority') else ""
        is_checked = bool(node.get('checked'))
        
        due = ""
        target_str = node.get('completed_at') if is_checked and node.get('completed_at') else node.get('due_date')
        if target_str:
            target_date_str = target_str[:10]
            try:
                target_date = datetime.strptime(target_date_str, '%Y-%m-%d').date()
                today = datetime.now().date()
                delta = (target_date - today).days
                
                if is_checked:
                    if delta == 0: rel = "Today"
                    elif delta == -1: rel = "Yesterday"
                    elif -7 < delta < 0: rel = target_date.strftime('%a')
                    else: rel = target_date_str
                    due = f"done:{rel}"
                    
                    if node.get('due_date') and node.get('completed_at'):
                        due_date = datetime.strptime(node['due_date'][:10], '%Y-%m-%d').date()
                        due_diff = (due_date - target_date).days
                        if due_diff < 0:
                            abs_diff = abs(due_diff)
                            day_str = "day" if abs_diff == 1 else "days"
                            due += f" ({abs_diff} {day_str} after due)"
                        elif due_diff > 0:
                            day_str = "day" if due_diff == 1 else "days"
                            due += f" ({due_diff} {day_str} before due)"
                else:
                    if delta == 0: rel = "Today"
                    elif delta == 1: rel = "Tomorrow"
                    elif delta == -1: rel = "Yesterday"
                    elif delta > 1: rel = f"In {delta} days"
                    else: rel = f"{abs(delta)} days ago"
                    due = f"due:{target_date_str} ({rel})"
            except Exception:
                due = target_date_str if is_checked else f"due:{target_date_str}"
                
        rrule_text = format_rrule(node.get('rrule')) if not is_checked and node.get('rrule') else ""
        if rrule_text:
            rrule_text = f"recurs {rrule_text.lower()}"
            
        proj = f"#{node['project_name']}" if node.get('project_name') and not hide_project else ""
        lbls = " ".join([f"@{l}" for l in node['label_names'].split(',')]) if node.get('label_names') else ""
        
        prefix = "    " * depth
        checkbox = "[x]" if is_checked else "[ ]"
        
        parts = [f"{prefix}- {checkbox} {short_id}", pri, node['content'], proj, lbls, due, rrule_text]
        print(" ".join(filter(None, parts)))
        
        for child in sorted(node['children'], key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('priority') if x.get('priority') is not None else 4, x.get('id', ''))):
            render_node(child, depth + 1, hide_project)

    now = datetime.now().astimezone()
    time_str = now.strftime("%I:%M:%S %p %Z")
    if time_str.startswith('0'):
        time_str = time_str[1:]
    header = f"As of {now.strftime('%a %b')} {now.day:2} ({now.strftime('%Y-%m-%d')}) {time_str}; Showing {len(results)} tasks"
    if filter_str:
        header += f" matching '{filter_str}'"
    print(header + "\n")

    # Render results as GFM checklists (Grouped by Project by default)
    if getattr(args, 'flat', False):
        for root in sorted(roots, key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('priority') if x.get('priority') is not None else 4, x.get('id', ''))):
            render_node(root)
    else:
        metadata = client.get_cached_metadata()
        all_projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]
        
        SYSTEM_INBOX_ID = '00000000-0000-0000-0000-000000000000'
        proj_by_id = {p['id']: dict(p, children=[]) for p in all_projects if p['id'] != SYSTEM_INBOX_ID}
        proj_roots = []
        
        for p in sorted(proj_by_id.values(), key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('id', ''))):
            pid = p.get('parent_id')
            if pid and pid in proj_by_id:
                proj_by_id[pid]['children'].append(p)
            else:
                proj_roots.append(p)
                
        ordered_proj_ids = [SYSTEM_INBOX_ID]
        proj_depths = {SYSTEM_INBOX_ID: 0}
        proj_names = {SYSTEM_INBOX_ID: "Inbox"}
        
        def traverse_projs(node, depth=0):
            ordered_proj_ids.append(node['id'])
            proj_depths[node['id']] = depth
            proj_names[node['id']] = node['name']
            for child in node['children']:
                traverse_projs(child, depth + 1)
                
        for r in proj_roots:
            traverse_projs(r)
            
        grouped = {pid: [] for pid in ordered_proj_ids}
        
        for root in roots:
            pid = root.get('project_id') or SYSTEM_INBOX_ID
            if pid not in grouped:
                grouped[pid] = []
                if pid not in ordered_proj_ids:
                    ordered_proj_ids.append(pid)
            grouped[pid].append(root)
            
        show_empty = filter_str.strip() in ["", "active"]
        
        first = True
        for pid in ordered_proj_ids:
            if not show_empty and not grouped.get(pid):
                continue
                
            if not first:
                print("")
            first = False
            
            depth = proj_depths.get(pid, 0)
            name = proj_names.get(pid, "Unknown")
            
            if depth > 0:
                p_obj = next((p for p in all_projects if p['id'] == pid), None)
                if p_obj and p_obj.get('parent_id'):
                    parent_name = proj_names.get(p_obj['parent_id'], "Unknown")
                    print(f"#{name} (sub of #{parent_name})")
                else:
                    print(f"#{name}")
            else:
                print(f"#{name}")
            
            roots_to_render = sorted(grouped.get(pid, []), key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('priority') if x.get('priority') is not None else 4, x.get('id', '')))
            for root in roots_to_render:
                render_node(root, depth=0, hide_project=True)

def main():
    parser = GSDParser(prog="gsd", description="GSD Command Line Interface")
    subparsers = parser.add_subparsers(dest="command", required=True)
    
    # The 'ls' command
    ls_parser = subparsers.add_parser("ls", help="List tasks matching a filter", epilog="Examples: gsd ls '#work & due:today' | gsd ls '#\"Multi Word\"' | gsd ls 'context:errands' --json")
    ls_parser.add_argument("filter", nargs="?", default="", help="Natural language query filter")
    ls_parser.add_argument("--flat", action="store_true", help="Display tasks in a flat list without grouping by project")
    ls_parser.add_argument("--json", action="store_true", help="Output result as JSON")
    
    # The 'show' command
    show_parser = subparsers.add_parser("show", help="Show full details for a task")
    show_parser.add_argument("id", help="Task ID (short UUID, min 4 chars)")
    show_parser.add_argument("--json", action="store_true", help="Output result as JSON")
    
    # The 'add' command
    add_parser = subparsers.add_parser("add", help="Add a new task using natural language", epilog="Syntax: gsd add [--json] [--dry-run] <description> [#project|#\"Multi Word\"|#Parent/Child|#id:<prefix>] [@label] [p1-p4] [due:<date>|due none] [recurrence]")
    add_parser.add_argument("--json", action="store_true", help="Output result as JSON")
    add_parser.add_argument("--dry-run", action="store_true", help="Show commands that would be sent without modifying data")
    add_parser.add_argument("text", nargs=argparse.REMAINDER, help="Task description (e.g. 'Buy milk #groceries p2 due:2026-12-15')")
    
    # The 'do' command
    do_parser = subparsers.add_parser("do", help="Mark one or more tasks as complete")
    do_parser.add_argument("id", nargs="+", help="Task ID(s) (comma-separated short UUIDs)")
    do_parser.add_argument("--json", action="store_true", help="Output result as JSON")
    
    # The 'undo' command
    undo_parser = subparsers.add_parser("undo", help="Mark one or more tasks as uncompleted")
    undo_parser.add_argument("id", nargs="+", help="Task ID(s) (comma-separated short UUIDs)")
    undo_parser.add_argument("--json", action="store_true", help="Output result as JSON")
    
    # The 'rm' command
    rm_parser = subparsers.add_parser("rm", help="Delete one or more tasks")
    rm_parser.add_argument("id", nargs="+", help="Task ID(s) (comma-separated short UUIDs)")
    rm_parser.add_argument("--json", action="store_true", help="Output result as JSON")
    rm_parser.add_argument("--dry-run", action="store_true", help="Show commands that would be sent without deleting")
    
    # The 'archive' command
    archive_parser = subparsers.add_parser("archive", help="Archive all completed tasks")
    
    # The 'mod' command
    mod_parser = subparsers.add_parser("mod", help="Modify attributes on one or more tasks", epilog="Syntax: gsd mod [--json] [--dry-run] <id1,id2> [#project|#\"Multi Word\"|#id:<prefix>] [+@add_label] [-@rm_label] [p1-p4] [due:<date>|due none] [parent:<id>] [top|bottom|before:<id>|after:<id>]")
    mod_parser.add_argument("--json", action="store_true", help="Output result as JSON")
    mod_parser.add_argument("--dry-run", action="store_true", help="Show commands that would be sent without modifying data")
    mod_parser.add_argument("id", help="Task ID(s) (comma-separated short UUIDs)")
    mod_parser.add_argument("text", nargs=argparse.REMAINDER, help="Modifications (e.g. '+@urgent -@calls p1 due:2026-12-15' or 'due none')")
    
    # The 'edit' command
    edit_parser = subparsers.add_parser("edit", help="Edit the literal text/title of a task (no NLP parsing)", epilog="Syntax: gsd edit <id> <new literal title> (Note: stores text literally without parsing dates, projects, or labels)")
    edit_parser.add_argument("id", help="Task ID (short UUID)")
    edit_parser.add_argument("text", nargs=argparse.REMAINDER, help="The new literal task title")
    
    # The 'proj' command
    proj_parser = subparsers.add_parser("proj", help="Manage projects")
    proj_subparsers = proj_parser.add_subparsers(dest="proj_cmd", required=True)
    
    proj_ls = proj_subparsers.add_parser("ls", help="List all projects in a tree")
    proj_ls.add_argument("--ids", action="store_true", help="Show 8-character project IDs")
    proj_ls.add_argument("--json", action="store_true", help="Output result as JSON")
    
    proj_add = proj_subparsers.add_parser("add", help="Add a new project", epilog="Syntax: gsd proj add <name> [--parent <parent_name>] [top|bottom|before:<name>|after:<name>]")
    proj_add.add_argument("name", nargs="+", help="Project name and modifiers (e.g. #NewProject parent:Work)")
    proj_add.add_argument("--parent", help="Parent project name (e.g. #Work)")
    
    proj_rm = proj_subparsers.add_parser("rm", help="Delete a project")
    proj_rm.add_argument("name", help="Project name")
    proj_rm.add_argument("--force", action="store_true", help="Delete even when the project contains tasks or sub-projects")
    proj_rm.add_argument("--dry-run", action="store_true", help="Show commands that would be sent without deleting")
    
    proj_mod = proj_subparsers.add_parser("mod", help="Modify a project", epilog="Syntax: gsd proj mod <name> [new_name] [parent:<name>] [top|bottom|before:<name>|after:<name>]")
    proj_mod.add_argument("name", help="Target project name")
    proj_mod.add_argument("text", nargs=argparse.REMAINDER, help="Modifications (e.g. 'NewName parent:#Work top')")

    # The 'label' command (with 'context' alias)
    label_parser = subparsers.add_parser("label", aliases=["context"], help="Manage labels (contexts)")
    label_subparsers = label_parser.add_subparsers(dest="label_cmd", required=True)
    
    label_ls = label_subparsers.add_parser("ls", help="List all labels")
    label_ls.add_argument("--json", action="store_true", help="Output result as JSON")
    
    label_add = label_subparsers.add_parser("add", help="Add a new label", epilog="Syntax: gsd label add <name> [top|bottom|before:<name>|after:<name>]")
    label_add.add_argument("name", nargs="+", help="Label name and modifiers (e.g. @urgent top)")
    
    label_rm = label_subparsers.add_parser("rm", help="Delete a label")
    label_rm.add_argument("name", help="Label name")
    
    label_mod = label_subparsers.add_parser("mod", help="Modify a label", epilog="Syntax: gsd label mod <name> [new_name] [top|bottom|before:<name>|after:<name>]")
    label_mod.add_argument("name", help="Target label name")
    label_mod.add_argument("text", nargs=argparse.REMAINDER, help="Modifications (e.g. 'newname top')")

    # The 'help' command
    help_parser = subparsers.add_parser("help", help="Show help for gsd or a specific subcommand")
    help_parser.add_argument("topic", nargs="*", help="Subcommand to show help for (e.g. 'add', 'proj rm')")

    args = parser.parse_args()

    try:
        if args.command == "help":
            if not args.topic:
                parser.print_help()
            else:
                cmd_name = args.topic[0]
                if cmd_name not in subparsers.choices:
                    print(f"Error: Unknown command '{cmd_name}'.")
                    parser.print_help()
                    sys.exit(1)
                if len(args.topic) >= 2 and cmd_name == "proj" and args.topic[1] in proj_subparsers.choices:
                    proj_subparsers.choices[args.topic[1]].print_help()
                elif len(args.topic) >= 2 and cmd_name in ["label", "context"] and args.topic[1] in label_subparsers.choices:
                    label_subparsers.choices[args.topic[1]].print_help()
                else:
                    subparsers.choices[cmd_name].print_help()
        elif args.command == "ls":
            cmd_ls(args, subparsers.choices["ls"])
        elif args.command == "show":
            cmd_show(args, subparsers.choices["show"])
        elif args.command == "add":
            cmd_add(args, subparsers.choices["add"])
        elif args.command == "do":
            cmd_do(args, subparsers.choices["do"])
        elif args.command == "undo":
            cmd_undo(args, subparsers.choices["undo"])
        elif args.command == "rm":
            cmd_rm(args, subparsers.choices["rm"])
        elif args.command == "archive":
            cmd_archive(args, subparsers.choices["archive"])
        elif args.command == "mod":
            cmd_mod(args, subparsers.choices["mod"])
        elif args.command == "edit":
            cmd_edit(args, subparsers.choices["edit"])
        elif args.command == "proj":
            cmd_proj(args, proj_subparsers.choices[args.proj_cmd] if args.proj_cmd else subparsers.choices["proj"])
        elif args.command in ["label", "context"]:
            cmd_label(args, label_subparsers.choices[args.label_cmd] if args.label_cmd else subparsers.choices[args.command])
    except requests.RequestException as e:
        print(f"Backend error: {e}")
        sys.exit(3)

    sys.exit(0)

if __name__ == "__main__":
    main()