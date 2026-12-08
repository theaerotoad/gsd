import sys
import uuid

from cli.nlp_processor import parse
from cli.ordering import compute_sibling_reorder
from cli.commands.common import (
    SYSTEM_INBOX_ID,
    create_client,
    invalidate_metadata,
    _emit_json,
    _extract_remainder_flags,
    _print_dry_run,
    normalize_project_name,
    format_project_id,
    format_project_path,
    get_project_id,
)


def cmd_proj(args, parser=None):
    client = create_client()
    try:
        user_id = client.login()
    except Exception as e:
        print(f"Error authenticating: {e}")
        sys.exit(3)

    action = args.proj_cmd
    metadata = client.get_cached_metadata(force_refresh=(action in ("ls", "rm")))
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
                if not pid:
                    continue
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
                    "short_id": format_project_id(node['id'], projects),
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
            if depth > 0:
                prefix += "↳ "
            suffix = get_suffix(node['id'])
            id_part = f" [id:{format_project_id(node['id'], projects)}]" if show_ids else ""
            print(f"{prefix}#{node['name']}{id_part}{suffix}")
            for child in sorted(node['children'], key=lambda x: (x.get('child_order') if x.get('child_order') is not None else 0, x.get('id', ''))):
                render_node(child, depth + 1)

        for root in roots:
            render_node(root)

    elif action == "add":
        raw_name_tokens, _json, dry_run = _extract_remainder_flags(args.name, args)
        text = " ".join(raw_name_tokens).strip() if isinstance(raw_name_tokens, list) else str(raw_name_tokens or "").strip()
        if not text:
            print("Error: Project name is required.")
            sys.exit(1)

        parsed = parse(text)
        name = parsed['title'].replace('#', '').strip()
        if not name and parsed.get('project_name'):
            name = parsed['project_name'].strip()
        if not name:
            print("Error: Project name is required.")
            sys.exit(1)

        raw_parent = args.parent or parsed.get('parent_id')
        parent_path = raw_parent.lstrip('#').strip() if raw_parent else None
        missing_parent_label = parent_path

        if '/' in name:
            parts = [p.strip() for p in name.split('/')]
            if any(not p for p in parts):
                print(f"Error: Invalid project path '{name}'.")
                sys.exit(1)
            name = parts[-1]
            path_parent = "/".join(parts[:-1])
            missing_parent_label = parts[-2]
            parent_path = f"{parent_path}/{path_parent}" if parent_path else path_parent

        if name.lower() == 'inbox':
            print("Error: Cannot create a project named 'Inbox'.")
            sys.exit(1)

        parent_id = None
        if parent_path:
            parent_id = get_project_id(client, parent_path)
            if parent_id is False:
                sys.exit(1)
            if not parent_id:
                print(f"Error: Parent '#{missing_parent_label}' not found.")
                sys.exit(1)

        if parent_id == SYSTEM_INBOX_ID:
            print("Error: Inbox cannot have sub-projects.")
            sys.exit(1)

        # Refresh local projects snapshot in case get_project_id fetched fresh metadata
        metadata = client.get_cached_metadata()
        projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]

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

        if parsed.get('order_pos') or parsed.get('order_before') or parsed.get('order_after'):
            siblings = [p for p in projects if p.get('parent_id') == parent_id]
            rel_id = None
            if parsed.get('order_before') or parsed.get('order_after'):
                rel_str = parsed.get('order_before') or parsed.get('order_after')
                rel_id = get_project_id(client, rel_str)

            new_order, reorder_cmds = compute_sibling_reorder(
                siblings,
                proj_id,
                order_field="child_order",
                update_type="project_update",
                order_pos=parsed.get('order_pos'),
                rel_target_id=rel_id,
                insert_after=bool(parsed.get('order_after')),
                exclude_target=False,
                emit_self_update=True,
                sort_siblings=True,
            )
            cmd["args"]["child_order"] = new_order
            commands.extend(reorder_cmds)

        if dry_run:
            _print_dry_run(commands)
            return

        try:
            client.sync_commands(commands)
            invalidate_metadata()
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
        if proj_id is False:
            sys.exit(1)
        if not proj_id:
            print(f"Error: Project '{args.name}' not found.")
            sys.exit(1)
        dry_run = bool(getattr(args, 'dry_run', False))
        force = bool(getattr(args, 'force', False))

        # Refresh local projects snapshot in case get_project_id triggered a fetch
        metadata = client.get_cached_metadata()
        projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]
        proj_name = format_project_path(proj_id, projects) or str(args.name).lstrip('#').strip('"')
        affected_subprojs = len([p for p in projects if p.get('parent_id') == proj_id])
        affected_tasks = 0
        try:
            res = client.query(
                f"SELECT COUNT(*) as c FROM items WHERE project_id = '{proj_id}' "
                f"AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0 "
                f"AND (added_by_uid = '{user_id}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))"
            )
            if isinstance(res, dict) and "error" in res:
                if not force:
                    print(f"API Error checking project tasks: {res['error']}")
                    sys.exit(3)
            elif res and isinstance(res, list) and len(res) > 0 and isinstance(res[0], dict) and 'c' in res[0]:
                affected_tasks = res[0]['c']
        except Exception as e:
            if not force:
                print(f"Error checking project tasks: {e}")
                sys.exit(3)

        if (affected_tasks > 0 or affected_subprojs > 0) and not force and not dry_run:
            task_word = "task" if affected_tasks == 1 else "tasks"
            sub_word = "sub-project" if affected_subprojs == 1 else "sub-projects"
            print(f"Error: Project '{proj_name}' has {affected_tasks} {task_word} and {affected_subprojs} {sub_word}. Use --force to delete.")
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
                print(f"[DRY RUN] Note: Project '{proj_name}' has {affected_tasks} {task_word} and {affected_subprojs} {sub_word} (--force required to execute).")
            _print_dry_run([cmd])
            return
        try:
            client.sync_commands([cmd])
            invalidate_metadata()

            details = []
            if affected_tasks > 0:
                details.append(f"{affected_tasks} task{'s' if affected_tasks != 1 else ''}")
            if affected_subprojs > 0:
                details.append(f"{affected_subprojs} sub-project{'s' if affected_subprojs != 1 else ''}")

            if details:
                print(f"Project '{proj_name}' deleted. {' and '.join(details)} moved to the Inbox.")
            else:
                print(f"Project '{proj_name}' deleted.")
        except Exception as e:
            print(f"Error deleting project: {e}")
            sys.exit(3)

    elif action == "mod":
        raw_text_tokens, _json, dry_run = _extract_remainder_flags(args.text, args)
        target = get_project_id(client, args.name)
        if target == SYSTEM_INBOX_ID:
            print("Error: Cannot modify Inbox.")
            sys.exit(1)
        if target is False:
            sys.exit(1)
        if not target:
            print(f"Error: Project '{args.name}' not found.")
            sys.exit(1)

        text = " ".join(raw_text_tokens).strip() if isinstance(raw_text_tokens, list) else str(raw_text_tokens or "").strip()
        if not text:
            print("\nError: Modifications text is required.\n")
            if parser:
                parser.print_help()
            sys.exit(1)
        parsed = parse(text)
        commands = []
        update_args = {"id": target}

        if parsed.get('title'):
            new_name = parsed['title'].replace('#', '')
            if new_name:
                update_args['name'] = new_name

        target_obj = next((p for p in projects if p['id'] == target), None)

        if parsed.get('clear_parent'):
            update_args['parent_id'] = None
        elif parsed.get('parent_id'):
            new_parent_id = get_project_id(client, parsed['parent_id'])
            if new_parent_id == SYSTEM_INBOX_ID:
                print("Error: Inbox cannot have sub-projects.")
                sys.exit(1)
            if new_parent_id is False:
                sys.exit(1)
            if new_parent_id:
                update_args['parent_id'] = new_parent_id

        if ('name' in update_args or 'parent_id' in update_args) and target_obj:
            eff_name = update_args.get('name', target_obj['name'])
            eff_parent = update_args['parent_id'] if 'parent_id' in update_args else target_obj.get('parent_id')
            norm_eff = normalize_project_name(eff_name)
            if any(
                p['id'] != target
                and (p.get('parent_id') or None) == (eff_parent or None)
                and normalize_project_name(p.get('name', '')) == norm_eff
                for p in projects
            ):
                print(f"Error: '#{eff_name}' already exists.")
                sys.exit(1)

        if parsed.get('order_pos') or parsed.get('order_before') or parsed.get('order_after'):
            tgt_parent = update_args.get('parent_id', target_obj.get('parent_id') if target_obj else None)
            siblings = [p for p in projects if p.get('parent_id') == tgt_parent]
            rel_id = None
            if parsed.get('order_before') or parsed.get('order_after'):
                rel_str = parsed.get('order_before') or parsed.get('order_after')
                rel_id = get_project_id(client, rel_str)

            new_order, reorder_cmds = compute_sibling_reorder(
                siblings,
                target,
                order_field="child_order",
                update_type="project_update",
                order_pos=parsed.get('order_pos'),
                rel_target_id=rel_id,
                insert_after=bool(parsed.get('order_after')),
                exclude_target=True,
                emit_self_update=False,
                sort_siblings=True,
            )
            update_args['child_order'] = new_order
            commands.extend(reorder_cmds)

        if len(update_args) > 1:
            commands.append({
                "type": "project_update",
                "uuid": str(uuid.uuid4()),
                "args": update_args
            })

        if commands:
            if dry_run:
                _print_dry_run(commands)
                return
            try:
                client.sync_commands(commands)
                invalidate_metadata()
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
                    print("Project updated.")
            except Exception as e:
                print(f"Error updating project: {e}")
                sys.exit(3)
        else:
            print("No modifications detected.")