# GSD CLI & MCP Upgrade Plan

This document outlines a phased implementation plan for upgrading the GSD (Get Stuff Done) CLI and MCP server. The goal is to move the tools from being "functionally correct" to "highly efficient and agentic," reducing LLM round-trips, lowering token usage, and significantly improving human readability.

---

## 🏗️ Phase 1: Formatting, Context, & Semantic Dates
**Focus:** Enhancing the read-path (`ls`) to be natively understood by markdown parsers and human eyes without altering core task logic.

*   **Rationale:** The current custom text output is dense. Transitioning to GitHub Flavored Markdown (GFM) checklists gives the LLM clear structural anchors (`- [ ]` vs `- [x]`). Adding semantic dates (e.g., "Tomorrow") prevents the LLM from hallucinating temporal math. Adding a contextual summary (e.g., "Showing 3 of 12 tasks") anchors the query scope.
*   **Intended Outcome:** When an LLM or user runs `gsd ls`, the output renders as a clean markdown checklist, dates are instantly readable, and a footer summarizes the query constraints.
*   **Files to Modify:**
    *   `gsd.py` (Focus on `cmd_ls` and `render_node`)
    *   `tests/test_cli.py` (Update `test_cmd_ls` to check for `- [ ]` and summary lines)
*   **Test Cases:**
    1.  Run `gsd ls "due:today"` -> Verify output starts with `- [ ]` (or `[x]` if completed).
    2.  Verify due dates append relative phrasing: `due:2026-11-03 (Tomorrow)`.
    3.  Verify the bottom of the output includes `Showing X tasks matching...`.

---

## 🔄 Phase 2: Explicit "Diff" Confirmations
**Focus:** Enhancing the write-path (`mod`) to close the feedback loop instantly.

*   **Rationale:** NLP parsing is fuzzy. When an LLM executes a `mod`, returning just "Tasks updated" forces it to run `ls` immediately after to verify the changes actually applied as intended. This wastes time and tokens.
*   **Intended Outcome:** The `cmd_mod` command calculates the delta between the old task state and the new task state, returning a specific diff.
*   **Files to Modify:**
    *   `gsd.py` (Focus on `cmd_mod`. Compare the `item` dict fetched at the start with the final `update_args` dict).
    *   `tests/test_cli.py` (Update mod tests to assert the new detailed output format).
*   **Test Cases:**
    1.  Run `gsd mod <id> +@urgent p1 due:tomorrow`.
    2.  Verify standard output matches: `Task <id> updated: Priority [None -> 1], Labels [+@urgent], Due Date [None -> 2026-11-03]`.

---

## 🗂️ Phase 3: Project-Centric Organization
**Focus:** Adding a `--grouped` flag to the `ls` command for high-level overviews.

*   **Rationale:** Flat hierarchical lists become a "wall of text" for users with dozens of active tasks. Grouping by project allows the LLM to summarize the user's workload across different domains (e.g., Work vs. Personal).
*   **Intended Outcome:** Passing `gsd ls --grouped` transforms the root tree iteration so that Projects act as the root nodes, with tasks rendering beneath their respective projects.
*   **Files to Modify:**
    *   `gsd.py` (Update `main` argparse for `ls`, modify tree-building logic in `cmd_ls`).
    *   `tests/test_cli.py` (Add `test_cmd_ls_grouped`).
*   **Test Cases:**
    1.  Run `gsd ls`. Verify standard task-hierarchical output.
    2.  Run `gsd ls --grouped`. Verify output uses Projects (e.g., `**#Work**`) as headers, with appropriate tasks nested underneath.

---

## 🚀 Phase 4: Batch Execution for MCP
**Focus:** Enabling atomic script-like execution for complex workflows.

*   **Rationale:** Reorganizing a task list often requires 3-5 commands (e.g., rename project, move 3 tasks, add a label). Firing these as separate LLM tool calls incurs massive latency penalties and risks mid-execution context loss. 
*   **Intended Outcome:** The MCP Server exposes a new tool (or updates the existing one) to accept a list of commands and executes them sequentially, returning an aggregated output string.
*   **Files to Modify:**
    *   `mcp_server.py` (Update `execute_gsd_cli` to accept a list of lists, or add `execute_gsd_cli_batch`).
    *   `tests/test_mcp_server.py` (Add test for batch tool execution).
*   **Test Cases:**
    1.  Invoke the batch tool via MCP with: `[["add", "Task 1", "#work"], ["add", "Task 2", "#work"]]`.
    2.  Verify the tool successfully runs both commands sequentially and returns a combined standard output.
    3.  Verify that if command 1 fails, command 2 either aborts (fast-fail) or reports its independent success/failure clearly.
