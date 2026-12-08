#!/usr/bin/env python3
import argparse
import sys
import requests

from cli.api_client import ApiClient, invalidate_metadata
from cli.config import Config
from cli.nlp_processor import parse
from cli.query_compiler import QueryCompiler, QueryError
from cli.commands.common import (
    SYSTEM_INBOX_ID,
    _bind,
    resolve_item,
    resolve_short_id,
    normalize_project_name,
    get_project_id,
    get_label_id,
)
from cli.commands.tasks import (
    cmd_add,
    cmd_do,
    cmd_undo,
    cmd_mod,
    cmd_edit,
    cmd_rm,
    cmd_archive,
    cmd_show,
)
from cli.commands.projects import cmd_proj
from cli.commands.labels import cmd_label
from cli.commands.ls import cmd_ls
from cli.commands.share import cmd_share


class GSDParser(argparse.ArgumentParser):
    def error(self, message):
        print(f"\nError: {message}\n")
        self.print_help()
        sys.exit(2)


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
    subparsers.add_parser("archive", help="Archive all completed tasks")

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
    proj_add.add_argument("--dry-run", action="store_true", help="Show commands that would be sent without modifying data")

    proj_rm = proj_subparsers.add_parser("rm", help="Delete a project")
    proj_rm.add_argument("name", help="Project name")
    proj_rm.add_argument("--force", action="store_true", help="Delete the project even if it has tasks or sub-projects; tasks and sub-projects are moved to #Inbox, never deleted")
    proj_rm.add_argument("--dry-run", action="store_true", help="Show commands that would be sent without deleting")

    proj_mod = proj_subparsers.add_parser("mod", help="Modify a project", epilog="Syntax: gsd proj mod <name> [new_name] [parent:<name>] [top|bottom|before:<name>|after:<name>]")
    proj_mod.add_argument("name", help="Target project name")
    proj_mod.add_argument("text", nargs=argparse.REMAINDER, help="Modifications (e.g. 'NewName parent:#Work top')")
    proj_mod.add_argument("--dry-run", action="store_true", help="Show commands that would be sent without modifying data")

    # The 'label' command (with 'context' alias)
    label_parser = subparsers.add_parser("label", aliases=["context"], help="Manage labels (contexts)")
    label_subparsers = label_parser.add_subparsers(dest="label_cmd", required=True)

    label_ls = label_subparsers.add_parser("ls", help="List all labels")
    label_ls.add_argument("--ids", action="store_true", help="Show label IDs")
    label_ls.add_argument("--json", action="store_true", help="Output result as JSON")

    label_add = label_subparsers.add_parser("add", help="Add a new label", epilog="Syntax: gsd label add <name> [top|bottom|before:<name>|after:<name>]")
    label_add.add_argument("name", nargs="+", help="Label name and modifiers (e.g. @urgent top)")

    label_rm = label_subparsers.add_parser("rm", help="Delete a label")
    label_rm.add_argument("name", help="Label name")

    label_mod = label_subparsers.add_parser("mod", help="Modify a label", epilog="Syntax: gsd label mod <name> [new_name] [top|bottom|before:<name>|after:<name>]")
    label_mod.add_argument("name", help="Target label name")
    label_mod.add_argument("text", nargs=argparse.REMAINDER, help="Modifications (e.g. 'newname top')")

    # The 'share' command
    share_parser = subparsers.add_parser("share", help="Share projects (folders) with other users", epilog="Sharing cascades into sub-folders; new sub-folders inherit shares. Revocation is explicit (share rm).")
    share_subparsers = share_parser.add_subparsers(dest="share_cmd", required=True)

    share_add = share_subparsers.add_parser("add", help="Share a project (and its sub-folders) with a user")
    share_add.add_argument("name", help="Project name/path (e.g. #Work/Sub or #id:<prefix>)")
    share_add.add_argument("username", help="Target username")
    share_add.add_argument("--dry-run", action="store_true", help="Show the request that would be made without sharing")

    share_rm = share_subparsers.add_parser("rm", help="Revoke a user's access to a project (cascades down)")
    share_rm.add_argument("name", help="Project name/path")
    share_rm.add_argument("username", help="Target username")
    share_rm.add_argument("--dry-run", action="store_true", help="Show the request that would be made without revoking")

    share_ls = share_subparsers.add_parser("ls", help="List collaborators on a project")
    share_ls.add_argument("name", help="Project name/path")
    share_ls.add_argument("--json", action="store_true", help="Output result as JSON")
    share_ls.add_argument("--ids", action="store_true", help="Show 8-character user IDs")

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
        elif args.command == "share":
            cmd_share(args, share_subparsers.choices[args.share_cmd] if args.share_cmd else subparsers.choices["share"])
    except requests.RequestException as e:
        print(f"Backend error: {e}")
        sys.exit(3)

    sys.exit(0)


if __name__ == "__main__":
    main()