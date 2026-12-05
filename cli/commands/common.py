import json
import re
import sys
import uuid

from cli.api_client import ApiClient, invalidate_metadata
from cli.query_compiler import QueryError

SYSTEM_INBOX_ID = '00000000-0000-0000-0000-000000000000'


def create_client():
    """Creates an ApiClient, honoring patches on gsd.ApiClient."""
    gsd_mod = sys.modules.get("gsd")
    cls = getattr(gsd_mod, "ApiClient", ApiClient) if gsd_mod is not None else ApiClient
    return cls()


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


def _resolve_item_with_error(client, short_id, user_id):
    if len(short_id.strip()) < 4:
        return None, "Error: ID must be at least 4 characters"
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


def format_project_id(proj_id, projects):
    """Returns 8-char prefix when unique across active projects, else full UUID."""
    prefix = (proj_id or '')[:8]
    collisions = sum(1 for p in projects if (p.get('id') or '')[:8] == prefix)
    return proj_id if collisions > 1 else prefix


def get_project_id(client, proj_name, commands=None, errors=None):
    def _record_err(msg):
        if errors is not None:
            errors.append(msg)
        else:
            print(msg)

    if not proj_name:
        return None
    proj_name = proj_name.strip()
    if proj_name.startswith('#'):
        proj_name = proj_name[1:]
    if len(proj_name) >= 2 and proj_name[0] == '"' and proj_name[-1] == '"':
        proj_name = proj_name[1:-1]
    if not proj_name:
        return None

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
                hints = ", ".join(f"#id:{format_project_id(p['id'], projects)}" for p in matches)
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
            hints = ", ".join(f"#id:{format_project_id(p['id'], projects)}" for p in exact)
            raise ValueError(f"Project name '{part}' is ambiguous. Please specify the parent path (e.g. parent/{part}) or use an ID ({hints}).")

        part_norm = normalize_project_name(part)
        norm_matches = [p for p in candidates if normalize_project_name(p.get('name', '')) == part_norm]
        if len(norm_matches) == 1:
            return norm_matches[0]
        if len(norm_matches) > 1:
            hints = ", ".join(f"#id:{format_project_id(p['id'], projects)}" for p in norm_matches)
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
    if not label_name:
        return None
    if label_name.startswith('@'):
        label_name = label_name[1:]
    lname_lower = label_name.lower()

    def _find(name, labels):
        for l in labels:
            if l.get('name', '').lower() == name:
                return l.get('id')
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


__all__ = [
    "SYSTEM_INBOX_ID",
    "create_client",
    "invalidate_metadata",
    "_bind",
    "_emit_json",
    "_emit_error",
    "_extract_remainder_flags",
    "_parse_short_ids",
    "_format_rrule",
    "_print_dry_run",
    "_resolve_item_with_error",
    "resolve_item",
    "resolve_short_id",
    "normalize_project_name",
    "format_project_id",
    "get_project_id",
    "get_label_id",
]