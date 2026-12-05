import uuid


def compute_task_position_order(client, order_pos, parent_id, proj_id, user_id=None):
    """Computes child_order for absolute 'top'/'bottom' task placement."""
    if order_pos == 'top':
        return -1
    if order_pos == 'bottom':
        p_clause = f"parent_id = '{parent_id}'" if parent_id else "parent_id IS NULL"
        proj_clause = f"project_id = '{proj_id}'" if proj_id else "project_id IS NULL"
        uid = user_id or getattr(client, 'user_id', None)
        access_clause = (
            f" AND (added_by_uid = '{uid}' OR project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{uid}'))"
            if uid else ""
        )
        try:
            res = client.query(
                f"SELECT MAX(child_order) as mx FROM items WHERE {p_clause} AND {proj_clause} AND IFNULL(is_deleted, 0) = 0{access_clause}"
            )
            if res and res[0]['mx'] is not None:
                return res[0]['mx'] + 1
        except Exception:
            pass
        return 0
    return 0


def compute_sibling_reorder(
    siblings,
    target_id,
    *,
    order_field="child_order",
    update_type="item_update",
    order_pos=None,
    rel_target_id=None,
    insert_after=False,
    exclude_target=True,
    emit_self_update=False,
    sort_siblings=True,
):
    """
    Reorders a list of sibling entities (tasks, projects, or labels) and returns
    (target_new_order, update_commands) using dense 0..N ordering.
    """
    ordered = list(siblings)
    if sort_siblings:
        ordered.sort(
            key=lambda x: (
                x.get(order_field) if x.get(order_field) is not None else 0,
                x.get('id', ''),
            )
        )

    if exclude_target:
        sibling_ids = [s['id'] for s in ordered if s['id'] != target_id]
    else:
        sibling_ids = [s['id'] for s in ordered]

    insert_idx = len(sibling_ids)
    if order_pos == 'top':
        insert_idx = 0
    elif order_pos == 'bottom':
        insert_idx = len(sibling_ids)
    elif rel_target_id is not None and rel_target_id in sibling_ids:
        insert_idx = sibling_ids.index(rel_target_id)
        if insert_after:
            insert_idx += 1

    sibling_ids.insert(insert_idx, target_id)

    target_order = insert_idx
    update_commands = []
    default_missing = 0 if sort_siblings else None

    for i, sid in enumerate(sibling_ids):
        if sid == target_id:
            target_order = i
            if emit_self_update:
                update_commands.append({
                    "type": update_type,
                    "uuid": str(uuid.uuid4()),
                    "args": {"id": target_id, order_field: i},
                })
        else:
            old_order = next(
                (s.get(order_field, default_missing) for s in ordered if s['id'] == sid),
                None,
            )
            if old_order != i:
                update_commands.append({
                    "type": update_type,
                    "uuid": str(uuid.uuid4()),
                    "args": {"id": sid, order_field: i},
                })

    return target_order, update_commands