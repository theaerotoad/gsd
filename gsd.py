#!/usr/bin/env python3
import argparse
from cli.api_client import ApiClient
from cli.query_compiler import QueryCompiler

def cmd_ls(args):
    """
    Evaluates filter text through the query compiler and displays 
    tasks in a highly compact, terminal-friendly format.
    """
    client = ApiClient()
    try:
        user_id = client.login()
    except Exception as e:
        print(f"Error authenticating: {e}")
        return

    compiler = QueryCompiler()
    compiler.set_context(user_id)
    
    # "active" evaluates to uncompleted tasks implicitly via query compiler
    filter_str = args.filter or "active"
    compiled = compiler.compile(filter_str)
    
    # We must formulate raw SQL with user isolation safely embedded
    base_sql = """
        SELECT i.id, i.content, i.priority, i.due_date, p.name as project_name 
        FROM items i 
        LEFT JOIN projects p ON i.project_id = p.id
    """
    
    where_clause = compiled['sql']
    # Enforce strict multi-user privacy isolation
    where_clause = f"({where_clause}) AND (i.added_by_uid = '{user_id}' OR i.project_id IN (SELECT project_id FROM collaborators WHERE user_id = '{user_id}'))"
    
    final_sql = f"{base_sql} WHERE {where_clause}"
    
    if compiled['order_by']:
        final_sql += f" ORDER BY {compiled['order_by']}"
        
    # The server's `/api/query` raw SQL fallback does not accept bind parameters directly (as used in MCP).
    # We safely interpolate the generated bindings here before dispatch.
    for p in compiled['params']:
        if isinstance(p, str):
            # Basic escape for SQLite string literals
            safe_p = p.replace("'", "''")
            final_sql = final_sql.replace('?', f"'{safe_p}'", 1)
        else:
            final_sql = final_sql.replace('?', str(p), 1)

    try:
        results = client.query(final_sql)
    except Exception as e:
        print(f"Error querying backend: {e}")
        return
        
    if isinstance(results, dict) and "error" in results:
        print(f"API Error: {results['error']}")
        return

    # Render results (todo.txt inspired formatting)
    for row in results:
        short_id = row['id'][:8]
        pri = f"p{row['priority']}" if row.get('priority') else ""
        due = f"due:{row['due_date'][:10]}" if row.get('due_date') else ""
        proj = f"#{row['project_name']}" if row.get('project_name') else ""
        
        # Build line dropping empty segments
        parts = [short_id, pri, row['content'], proj, due]
        print(" ".join(filter(None, parts)))

def main():
    parser = argparse.ArgumentParser(prog="gsd", description="GSD Command Line Interface")
    subparsers = parser.add_subparsers(dest="command", required=True)
    
    # The 'ls' command
    ls_parser = subparsers.add_parser("ls", help="List tasks matching a filter")
    ls_parser.add_argument("filter", nargs="?", default="active", help="Natural language query filter (e.g. '#work & due:today')")
    
    args = parser.parse_args()
    
    if args.command == "ls":
        cmd_ls(args)

if __name__ == "__main__":
    main()