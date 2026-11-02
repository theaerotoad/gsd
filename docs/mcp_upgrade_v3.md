# GSD CLI & MCP Upgrade Plan: Version 3.0

This document outlines the next phase of enhancements for the GSD system. These features target "power user" capabilities and agentic efficiency, focusing on discovery, bulk operations, workspace hygiene, and transactional safety.

---

## Phase 1: Full-Text Keyword Search Fallback
**Focus:** Enhancing the query compiler to support standard keyword text searches.

*   **Rationale:** Currently, the query compiler expects specific tokens (projects, labels, dates, priorities). If a user remembers a task is about "Taxes" but forgets the tags, they have to manually scan a flat list. 
*   **Intended Output:** Running `gsd ls "Taxes"` or `gsd ls "#Work & Taxes"` will compile the unrecognized string "Taxes" into a SQL `LIKE '%Taxes%'` clause against the `content` field.
*   **Files to Modify:**
    *   `cli/query_compiler.py` (Update `compile_keyword` or token parsing to wrap unrecognized strings in `LIKE` predicates).
    *   `tests/test_cli.py` (Add test case for keyword fallbacks).
*   **Test Cases:**
    1.  Execute `gsd ls "Taxes"`. Verify the compiled SQL contains `content LIKE ?` with the parameter `%Taxes%`.
    2.  Execute a combined query: `gsd ls "#Work & report"`. Verify it correctly scopes to the project and filters by the word "report".

---

## Phase 2: Project Merge & Migration Command
**Focus:** Allowing bulk migration of tasks from one project to another.

*   **Rationale:** Moving an entire project's worth of tasks currently requires an LLM or user to list all items, extract their IDs, and issue a massive `mod` command. A dedicated command simplifies this to a single operation.
*   **Intended Output:** `gsd proj merge <SourceProject> <DestinationProject>` will reassign all tasks from the source to the destination, and subsequently delete the source project.
*   **Files to Modify:**
    *   `gsd.py` (Add `merge` sub-command to the `proj` parser).
    *   `tests/test_cli.py` (Add test case for project merging).
*   **Test Cases:**
    1.  Execute `gsd proj merge #OldProj #NewProj`.
    2.  Verify a single sync payload is dispatched containing `item_update` commands for all affected tasks, followed by a `project_delete` command.
    3.  Verify the CLI outputs a clear summary: "Merged 15 tasks from #OldProj into #NewProj and deleted #OldProj."

---

## Phase 3: Workspace Hygiene (Usage Counts in LS)
**Focus:** Displaying active task counts alongside projects and labels during listing.

*   **Rationale:** Over time, users accumulate unused labels or empty projects. Instead of adding an `--empty` filter, displaying the active task count inline provides immediate, glanceable situational awareness.
*   **Intended Output:** When running `gsd proj ls` or `gsd label ls`, the output will append `(X tasks)` to each item.
*   **Files to Modify:**
    *   `gsd.py` (Update `cmd_proj` and `cmd_label` logic for the `ls` action).
    *   *Note on Backend:* Rather than heavily modifying the `sync` endpoint, the CLI can execute a highly efficient grouped count query via `client.query()` (e.g., `SELECT project_id, COUNT(id) as c FROM items WHERE is_deleted=0 GROUP BY project_id`) before rendering the tree/list.
*   **Test Cases:**
    1.  Execute `gsd proj ls`. Verify output resembles `#Work (12 tasks)` and `#OldProject (0 tasks)`.
    2.  Execute `gsd label ls`. Verify output resembles `@urgent (3 tasks)`.

---

## Phase 4: True Atomic Batching
**Focus:** Ensuring transactional safety for multi-step restructurings.

*   **Rationale:** The current MCP server achieves batching by shelling out to `gsd.py` sequentially. If command 3 out of 10 fails, commands 1 and 2 are already committed, leaving the user's workspace in a corrupted or half-migrated state.
*   **Intended Output:** A new `gsd batch` command that accepts a JSON string of multiple CLI raw text inputs. It will parse all of them in memory, aggregate all resulting operations into a single `commands` array, and send exactly one HTTP request to `/api/sync`. If any parsing fails, it aborts before the network call.
*   **Files to Modify:**
    *   `gsd.py` (Add `cmd_batch` that accepts JSON input, disabling the immediate `client.sync_commands` calls in the sub-functions and instead yielding them back up).
    *   `mcp_server.py` (Update `execute_gsd_cli` to pass batches to `gsd.py batch '{...}'`).
    *   `tests/test_cli.py` and `tests/test_mcp_server.py`.
*   **Test Cases:**
    1.  Send a valid batch of 5 commands. Verify exactly one `/api/sync` network call is made containing all modifications.
    2.  Send a batch where command 3 references an invalid/ambiguous project. Verify the CLI aborts gracefully and zero network calls are made to `/api/sync`.
