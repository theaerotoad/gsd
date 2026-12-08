import sys

from cli.commands.common import (
    create_client,
    invalidate_metadata,
    _emit_json,
    format_project_path,
    get_project_id,
)


def _resolve_for_share(client, name):
    """Pre-resolve a project reference for better errors.

    Uses the CLI's get_project_id (handles '#Name', '#Parent/Child', '#id:<prefix>')
    when it can; falls back to passing the raw string through so the server can
    resolve it (e.g. projects not yet in the local metadata cache).
    Returns the resolved id, or the raw (normalized) string.
    """
    raw = str(name).strip()
    if not raw:
        return None
    try:
        proj_id = get_project_id(client, raw)
    except Exception:
        proj_id = None
    if proj_id is False:
        # get_project_id already printed a hard error (ambiguity, bad id prefix)
        sys.exit(1)
    if proj_id:
        return proj_id
    # Fall back to the raw name (server does case-insensitive name/path/id resolution)
    return raw.lstrip('#').strip('"')


def _display_path(client, proj_id, fallback):
    try:
        metadata = client.get_cached_metadata()
        projects = [p for p in metadata.get('projects', []) if not p.get('is_deleted')]
        path = format_project_path(proj_id, projects)
        if path:
            return f"#{path}"
    except Exception:
        pass
    return f"#{str(fallback).lstrip('#').strip(chr(34))}"


def cmd_share(args, parser=None):
    client = create_client()
    try:
        client.login()
    except Exception as e:
        print(f"Error authenticating: {e}")
        sys.exit(3)

    action = args.share_cmd

    if action == "ls":
        proj_ref = _resolve_for_share(client, args.name)
        if not proj_ref:
            print("Error: Project name is required.")
            sys.exit(1)
        try:
            shares = client.list_shares(proj_ref)
        except RuntimeError as e:
            print(str(e))
            sys.exit(3)
        except Exception as e:
            print(f"Error listing shares: {e}")
            sys.exit(3)

        if getattr(args, 'json', False):
            _emit_json({"shares": shares})
            return

        if not shares:
            print("No collaborators found (or project not accessible).")
            return
        show_ids = bool(getattr(args, 'ids', False))
        for s in shares:
            role = s.get('role', 'writer')
            owner = " (owner)" if s.get('is_owner') else ""
            id_part = f" [id:{str(s.get('user_id', ''))[:8]}]" if show_ids else ""
            print(f"{s.get('username', '?')}{id_part} ({role}{owner})")
        return

    # add / rm
    proj_ref = _resolve_for_share(client, getattr(args, 'name', None))
    if not proj_ref:
        print("Error: Project name is required.")
        sys.exit(1)

    target = str(getattr(args, 'username', '') or '').strip()
    if not target:
        print("Error: A target username is required.")
        sys.exit(1)

    dry_run = bool(getattr(args, 'dry_run', False))
    if dry_run:
        verb = "POST" if action == "add" else "DELETE"
        scope = " (cascades to sub-folders)"
        print(f"[DRY RUN] Would {verb} /api/shares: project={proj_ref!r}, target={target!r}{scope} — nothing sent.")
        return

    try:
        if action == "add":
            data = client.share_project(proj_ref, target)
            invalidate_metadata()
            display = _display_path(client, data.get('project_id') or proj_ref, proj_ref)
            cascaded = data.get('cascaded', 0)
            cascade_note = f" ({cascaded} sub-folder{'s' if cascaded != 1 else ''} included)" if cascaded else ""
            print(f"Shared {display} with {data.get('shared_with', target)}{cascade_note}")
        else:
            data = client.unshare_project(proj_ref, target)
            invalidate_metadata()
            display = _display_path(client, data.get('project_id') or proj_ref, proj_ref)
            revoked = data.get('revoked', 0)
            scope_note = f" from {revoked} project{'s' if revoked != 1 else ''}" if revoked > 1 else ""
            print(f"Revoked {target}'s access to {display}{scope_note}.")
    except RuntimeError as e:
        print(str(e))
        sys.exit(3)
    except Exception as e:
        print(f"Error {'sharing' if action == 'add' else 'unsharing'} project: {e}")
        sys.exit(3)