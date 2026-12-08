from datetime import datetime

from cli.query_compiler import QueryCompiler, QueryError
from cli.commands.common import (
    SYSTEM_INBOX_ID,
    create_client,
    _bind,
    _emit_json,
    _emit_error,
    _format_rrule,
)


def cmd_ls(args, parser=None):
    """
    Evaluates filter text through the query compiler and displays
    tasks in a highly compact, terminal-friendly format.
    """
    use_json = bool(getattr(args, 'json', False))
    client = create_client()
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

    fallback_warning = None
    if compiled.get('fallback_text_search'):
        fallback_warning = (
            "Warning: query could not be parsed; searched task text for the whole string instead."
        )

    base_sql = """
        SELECT i.id, i.content, i.priority, i.due_date, i.project_id, p.name as project_name, i.parent_id, i.checked,
               i.rrule, i.due_string, i.completed_at, i.child_order,
               (SELECT GROUP_CONCAT(l.name) FROM item_labels il JOIN labels l ON il.label_id = l.id WHERE il.item_id = i.id AND IFNULL(l.is_deleted, 0) = 0) as label_names
        FROM items i 
        LEFT JOIN projects p ON i.project_id = p.id
    """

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
        payload = {"tasks": tasks_out}
        if fallback_warning:
            payload["warning"] = fallback_warning
        _emit_json(payload)
        return

    tasks_by_id = {row['id']: dict(row, children=[]) for row in results}
    roots = []

    for row in tasks_by_id.values():
        pid = row.get('parent_id')
        if pid and pid in tasks_by_id:
            tasks_by_id[pid]['children'].append(row)
        else:
            roots.append(row)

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
                    if delta == 0:
                        rel = "Today"
                    elif delta == -1:
                        rel = "Yesterday"
                    elif -7 < delta < 0:
                        rel = target_date.strftime('%a')
                    else:
                        rel = target_date_str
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
                    if delta == 0:
                        rel = "Today"
                    elif delta == 1:
                        rel = "Tomorrow"
                    elif delta == -1:
                        rel = "Yesterday"
                    elif delta > 1:
                        rel = f"In {delta} days"
                    else:
                        rel = f"{abs(delta)} days ago"
                    due = f"due:{target_date_str} ({rel})"
            except Exception:
                due = target_date_str if is_checked else f"due:{target_date_str}"

        rrule_text = _format_rrule(node.get('rrule'), node.get('due_string')) if not is_checked and node.get('rrule') else ""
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
    if fallback_warning:
        print(fallback_warning)
    print(header + "\n")

    if getattr(args, 'flat', False):
        for root in sorted(roots, key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('priority') if x.get('priority') is not None else 4, x.get('id', ''))):
            render_node(root)
    else:
        metadata = client.get_cached_metadata()
        all_projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]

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