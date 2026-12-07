# GSD CLI: Test Findings & Root Causes

Session: 2026-12-04, testing the live `gsd` CLI through MCP `execute_gsd_cli`, checked against the source in this workspace.
Severity: **S1** = wrong data or silent data loss · **S2** = misleading output or a broken documented feature · **S3** = friction.

## A. Silent wrong results (most important)

| # | Sev | Repro | Observed | Root cause |
|---|-----|-------|----------|------------|
| A1 | S1 | `ls p1`, `ls priority: 1` | Returns every task **except** p1. `ls p4` returns the p1 tasks. | `cli/query_compiler.py:202,253` maps p1→4 (Todoist API convention), but storage uses p1=1 (`cmd_add` stores the parsed value; `ui-renderer.js:361` renders 1 as red). The same bug is in `public/js/query-compiler.js:237,312`. `tests/test_cli.py:108` asserts the buggy behavior. |
| A2 | S1 | `mod <id> #TSS Business` | Prints "Project [#TSS_Business -> #Inbox]". The task actually moved to a **newly created** second `#TSS`. "Business" was silently dropped. | (a) `nlp_processor.py:196` project regex is `#(\w[\w/-]*)`, so it stops at the space. (b) `get_project_id` auto-creates a project in `mod` too (`gsd.py:356` passes `commands`). (c) The diff uses stale cached metadata that doesn't contain the new project, so it shows "Inbox" (`gsd.py:403,513`). (d) Leftover text in `mod` is ignored with no error. |
| A3 | S1 | `do <recurring id>` | The task is checked off and **no next occurrence is created**. | Recurrence-on-complete only exists in the web client (`public/js/sync-engine.js:193-216`). The server's `item_complete` (`server.py:473`) just sets checked=1. CLI/MCP completions end the recurrence. |
| A4 | S1 | `ls due before: 1 week`, `+7 days`, `next friday` | 0 results, no warning. | The Python `parse_date_internal` (`query_compiler.py:238-248`) only knows today/tomorrow/yesterday/ISO and **falls back to today** for anything else. The JS version handles relative and smart dates; the Python port never got that code. |
| A5 | S2 | `add Meet ... due:2026-12-15` | `due:2026-12-15` stays in the title and no due date is set. `ls` then displays it like a real due date. | The NLP has no `due:` key:value handling. `simple_search_dates` doesn't match ISO dates, and `search_dates` misses `due:YYYY-MM-DD`. The `add`/`mod` help text advertises `due:<date>`. |
| A6 | S2 | `mod <id> due:2026-12-15`, `mod <id> due none`, `mod <id> nonsense` | "No modifications detected." | Same as A5, plus unparsed remainder text is discarded. Only `no due date` / `clear due date` clears a date (`nlp_processor.py:215`). |
| A7 | S2 | `add Book trip from January 20-21 due wednesday` | Due 2027-01-20. Title becomes "Book trip -21 due wednesday". | `simple_search_dates` returns matches in *rule order* (month-day before bare weekday), and `parse` takes `valid_matches[0]`. An explicit `due` prefix gets no priority. Removing only "from January 20" leaves "-21". |
| A8 | S2 | `add Read the Today show transcript` → due today. `add Top priority: call mom` → title "priority: call mom". `add Fix issue #123 in parser #ZKid` → project `#123`, and "#ZKid" left in the title. | Bare words anywhere in the text are treated as commands: `top`/`bottom` (`nlp:234`), today/tomorrow (`nlp:127`). Only the *first* `#` token is used as the project. |
| A9 | S2 | `add y #Work/NewSub` | Creates root-level project `NewSub`, not a child of Work. | `get_project_id` (`gsd.py:99-106`) uses only `base_name` when it auto-creates and ignores the resolved parent path. |
| A10 | S2 | `mod <id> #NewTypoProj` | Reports "Project [#Inbox -> #Inbox]" and silently creates the project. | Same causes as A2 (b) and (c). |
| A11 | S2 | `ls "Why? #ZKid"` | `400 BAD REQUEST`. | `cmd_ls` (`gsd.py:1185-1191`) builds SQL with `str.replace('?', ..., 1)`. A `?` inside an already-substituted value gets replaced on the next pass. |

## B. Identity / ambiguity

- **B1 (S2) Duplicate project names are allowed.** Two root `#TSS` projects now exist. After that, `mod x #TSS` → "ambiguous, specify parent path". Root-level duplicates have no path that tells them apart, so neither can be targeted from the CLI.
- **B2 (S2) Multi-word project names can be created** (`proj add Z Space Proj` works) **but can't be referenced** in `add`/`mod`/`ls` with `#`. `ls '#TSS Business'` became `project LIKE 'TSS' AND content LIKE '%Business%'`. Only `ls 'project: TSS Business'` works.
- **B3 (S3) Short-ID prefixes of any length are accepted.** `mod 2 p1` modified a task. That's risky for an agent working from a remembered ID. A minimum of 4 characters is suggested.
- **B4 (S3) Quoting can't help.** The MCP wrapper and argparse `REMAINDER` re-join all tokens with spaces (`gsd.py:146,317`), so argument boundaries are lost before the NLP runs.

## C. Feedback & agent-ergonomics

- **C1 (S2) Exit codes are always 0 for logical errors.** "No task found", "ambiguous", and API errors are all `print` + `return`. `execute_gsd_cli` doesn't surface the exit status either. The agent has to scrape text.
- **C2 (S2) `mod` reports success when it didn't do what was asked.** "Tasks updated" or a diff is printed whenever *any* command was produced, and unconsumed text is not reported.
- **C3 (S3) No machine-readable output:** no `--json` on `ls`, `add`, `mod`, or `proj ls`.
- **C4 (S3) No `show <id>`, no `--dry-run`, no `help` subcommand** (`gsd help` errors out).
- **C5 (S3) `proj rm` on a non-empty project runs without confirmation.** The tasks go to Inbox and sub-projects become root. The output does report it accurately. Consider `--force` when there are tasks or children.
- **C6 (S3) `edit` doesn't parse NLP**, so `edit <id> Review doc tomorrow #Work p1` stores that literal title. That's arguably correct, but the help should say so.
- **C7 (S3) `do`/`undo`/`rm` take only one ID**, while `mod` takes several (`a,b`).
- **C8 (S3) The `ls` header says "Showing N tasks"** but lists empty project headings for "" / "active" filters. That's noisy for agents.

## D. Structural / performance

- **D1** Every CLI invocation runs `login` plus possibly `fetch_metadata`. `fetch_metadata` performs a **full sync (sync_token 0) that returns every item** just to read projects and labels (`api_client.py:39-63`, `server.py:645`).
- **D2** The metadata cache in `/tmp` stays valid for 10 minutes and is invalidated inconsistently (e.g. `mod` only clears it after sync). That causes the stale names in A2 and A10.
- **D3** Business logic is duplicated: the NLP and the query compiler exist in both Python and JS and have drifted apart (A1, A4). Recurrence lives only in JS (A3).
- **D4** `gsd.py` is a 1,456-line single module. `cmd_mod`, `cmd_add`, and `cmd_proj` each re-implement sibling reordering.
- **D5 (security, noted only)** `/api/query` accepts raw SQL if the user_id substring appears anywhere in it (`server.py:246`). The labels in a full sync aren't scoped to the user (`server.py:673`).

## What worked well
- Batch mode in MCP (`[[...],[...]]`) is efficient and the output is clearly delimited.
- `add` echoes the parsed fields (`-> Priority | Project | Due`). That is the best feedback in the tool, and `mod` should do the same.
- Per-field diffs in `mod` (when correct), label add/remove, multi-ID `mod`, `##Work` recursion, `--flat`, sorting, `done`, `nodate`, `context:` alias, `proj`/`label` CRUD, and the ambiguity error for duplicate names.
- `every 3 days`, `every! 3 days`, `every month`, and `every monday` all parse correctly at add time.
