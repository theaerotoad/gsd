import sys
import uuid

from cli.nlp_processor import parse
from cli.ordering import compute_sibling_reorder
from cli.commands.common import (
    create_client,
    invalidate_metadata,
    _emit_json,
    format_short_id,
    get_label_id,
)


def cmd_label(args, parser=None):
    client = create_client()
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
                if not lid:
                    continue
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
                    "short_id": format_short_id(l['id'], sorted_labels),
                    "name": l['name'],
                    "item_order": l.get('item_order') if l.get('item_order') is not None else 0,
                    "task_count": stats['total'],
                    "done_count": stats['done'],
                })
            _emit_json({"labels": out_labels})
            return

        show_ids = getattr(args, 'ids', False)
        for l in sorted_labels:
            stats = label_counts.get(l['id'], {'total': 0, 'done': 0})
            total = stats['total']
            done = stats['done']
            task_word = "task" if total == 1 else "tasks"
            suffix = f" ({total} {task_word}, {done} done)" if done > 0 else f" ({total} {task_word})"
            id_part = f" [id:{format_short_id(l['id'], sorted_labels)}]" if show_ids else ""
            print(f"@{l['name']}{id_part}{suffix}")

    elif action == "add":
        text = " ".join(args.name).strip() if isinstance(args.name, list) else str(args.name).strip()
        if not text:
            print("Error: Label name is required.")
            sys.exit(1)

        parsed = parse(text)
        name = parsed['title'].replace('@', '').strip()
        if not name and parsed.get('label_add'):
            name = parsed['label_add'][0].replace('@', '').strip()
        if not name:
            print("Error: Label name is required.")
            sys.exit(1)

        try:
            l_id = get_label_id(client, name)
        except ValueError as e:
            print(str(e))
            sys.exit(1)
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

        if parsed.get('order_pos') or parsed.get('order_before') or parsed.get('order_after'):
            rel_id = None
            if parsed.get('order_before') or parsed.get('order_after'):
                rel_str = (parsed.get('order_before') or parsed.get('order_after')).replace('@', '')
                try:
                    rel_id = get_label_id(client, rel_str)
                except ValueError as e:
                    print(str(e))
                    sys.exit(1)

            new_order, reorder_cmds = compute_sibling_reorder(
                labels,
                l_id,
                order_field="item_order",
                update_type="label_update",
                order_pos=parsed.get('order_pos'),
                rel_target_id=rel_id,
                insert_after=bool(parsed.get('order_after')),
                exclude_target=False,
                emit_self_update=True,
                sort_siblings=True,
            )
            cmd["args"]["item_order"] = new_order
            commands.extend(reorder_cmds)

        try:
            client.sync_commands(commands)
            invalidate_metadata()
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
        try:
            l_id = get_label_id(client, name)
        except ValueError as e:
            print(str(e))
            sys.exit(1)
        if not l_id:
            print(f"Error: Label '@{name}' not found.")
            sys.exit(1)

        affected_tasks = 0
        try:
            res = client.query(
                f"SELECT COUNT(DISTINCT item_id) as c FROM item_labels il JOIN items i ON il.item_id = i.id "
                f"WHERE il.label_id = '{l_id}' AND IFNULL(i.is_deleted, 0) = 0 AND IFNULL(i.is_archived, 0) = 0 "
                f"AND (i.added_by_uid = '{user_id}' OR i.project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))"
            )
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
            invalidate_metadata()

            if affected_tasks > 0:
                print(f"Label '@{name}' deleted. Removed from {affected_tasks} task{'s' if affected_tasks != 1 else ''}.")
            else:
                print(f"Label '@{name}' deleted.")
        except Exception as e:
            print(f"Error deleting label: {e}")
            sys.exit(3)

    elif action == "mod":
        name = args.name.replace('@', '')
        try:
            l_id = get_label_id(client, name)
        except ValueError as e:
            print(str(e))
            sys.exit(1)
        if not l_id:
            print(f"Error: Label '@{name}' not found.")
            sys.exit(1)

        target_obj = next((l for l in labels if l['id'] == l_id), None)

        text = " ".join(args.text).strip()
        if not text:
            print("\nError: Modifications text is required.\n")
            if parser:
                parser.print_help()
            sys.exit(1)
        parsed = parse(text)
        commands = []
        update_args = {"id": l_id}

        if parsed.get('title'):
            new_name = parsed['title'].replace('@', '').strip()
            if new_name:
                update_args['name'] = new_name
        elif parsed.get('label_add'):
            update_args['name'] = parsed['label_add'][0].replace('@', '').strip()

        if 'name' in update_args and update_args['name']:
            # Refuse renaming onto another label's name (case-insensitive)
            fresh_metadata = client.fetch_metadata()
            fresh_labels = [l for l in fresh_metadata.get('labels', []) if not l.get('is_deleted')]
            if any(
                l['id'] != l_id
                and l.get('name', '').lower() == update_args['name'].lower()
                for l in fresh_labels
            ):
                print(f"Error: Label '@{update_args['name']}' already exists.")
                sys.exit(1)

        if parsed.get('order_pos') or parsed.get('order_before') or parsed.get('order_after'):
            rel_id = None
            if parsed.get('order_before') or parsed.get('order_after'):
                rel_str = (parsed.get('order_before') or parsed.get('order_after')).replace('@', '')
                try:
                    rel_id = get_label_id(client, rel_str)
                except ValueError as e:
                    print(str(e))
                    sys.exit(1)

            new_order, reorder_cmds = compute_sibling_reorder(
                labels,
                l_id,
                order_field="item_order",
                update_type="label_update",
                order_pos=parsed.get('order_pos'),
                rel_target_id=rel_id,
                insert_after=bool(parsed.get('order_after')),
                exclude_target=True,
                emit_self_update=False,
                sort_siblings=True,
            )
            update_args['item_order'] = new_order
            commands.extend(reorder_cmds)

        if len(update_args) > 1:
            commands.append({
                "type": "label_update",
                "uuid": str(uuid.uuid4()),
                "args": update_args
            })

        if commands:
            try:
                client.sync_commands(commands)
                invalidate_metadata()
                diffs = []
                if 'name' in update_args:
                    diffs.append(f"Name [{target_obj['name']} -> {update_args['name']}]")
                if 'item_order' in update_args:
                    diffs.append(f"Order [{target_obj.get('item_order', 0)} -> {update_args['item_order']}]")

                if diffs and target_obj:
                    print(f"Label '@{target_obj['name']}' updated: {', '.join(diffs)}")
                else:
                    print("Label updated.")
            except Exception as e:
                print(f"Error updating label: {e}")
                sys.exit(3)
        else:
            print("No modifications detected.")