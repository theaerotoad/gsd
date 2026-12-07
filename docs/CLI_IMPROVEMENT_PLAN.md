# GSD CLI Improvement Plan (v2, implementation handoff)

Companion to `CLI_FINDINGS.md` (issue IDs A1, B2, … refer to it).
Written so a less capable model can implement it one phase at a time.

---

## 0. Ground rules (every phase)

1. **One phase per change set.** Don't start the next phase until the current phase's Acceptance list is fully ticked.
2. **Keep existing command syntax.** Existing tests must keep passing, except the single assertion a phase explicitly corrects.
3. **Use `edit` with small search blocks** for existing code. Don't rewrite whole files unless a phase says "NEW file".
4. **Python and JavaScript both in scope** where a phase says "web". Behaviour must match between the two.
5. **Tests:** the user runs `cd gsd && pytest -q` (see `pytest.ini`). Baseline: 82 tests pass.
6. **Never call the real server from tests.** Use the fake backend from Phase 0.
7. **If something here conflicts with the code,** stop and report it. Don't guess.

---

## 1. Decisions (from the user)

| # | Topic | Decision |
|---|---|---|
| D1 | Auto-creating projects/labels | Same in `add` and `mod`. Missing project/label is created **and announced**: `NEW project created: #Name`. Update README. |
| D2 | `proj rm` on non-empty project | Requires `--force`. Without it: print counts, exit 1, send nothing. |
| D3 | Web app | Make web and CLI consistent: `public/js/query-compiler.js`, `public/js/nlp-processor.js`, `public/js/recurrence.js` change too. |
| D4 | Empty project headings in `ls` | **Keep** them. |
| D5 | Recurrence | CLI copies web rules exactly, quirks included. |

**Exit codes:** `0` ok · `1` user/input error · `2` argparse usage (already) · `3` backend/network error.

---

## 2. Phase summary

| Phase | Fixes | Server change | Web change | Risk |
|---|---|---|---|---|
| 0 | Test harness | no | no | none |
| 1 | `ls` returns correct tasks (A1, A4, A11) | no | yes | low |
| 2 | `add`/`mod` no silent damage (A2, A5, A6, A10, B3, C1, C2) | no | no | medium |
| 3 | Recurrence on CLI `do`/`undo` (A3) | no | yes (tests only) | medium |
| 4 | Project names: spaces, paths, duplicates (B1, B2, A9) | no | yes (filter) | medium |
| 5 | NLP precision (A7, A8, B4) | no | yes | high |
| 6 | Agent output: `--json`, `show`, `--dry-run`, multi-ID, `--force` (C3–C8) | no | no | low |
| 7 | Refactor + metadata caching (D1, D2, D4 in findings) | no | no | medium |

Phases 1–2 stop wrong results. Phase 5 is the riskiest parser change, so it comes after the safety net exists.

---

## Phase 0 — Test harness

**Goal:** a fake backend that runs real SQL and the real `server.process_commands`, so tests check real behaviour.

**Files**
- NEW `tests/cli_fakes.py` — copy from `docs/handoff/cli_fakes.py` (round-trip add → ls verified in the sandbox).
- EDIT `tests/conftest.py` — add a fixture:
  ```python
  from unittest.mock import patch
  from cli_fakes import FakeClient   # match how existing tests import (sys.path has tests/ or gsd/)

  @pytest.fixture
  def fake_cli():
      fc = FakeClient()
      with patch('gsd.ApiClient', return_value=fc):
          yield fc
  ```
  Use `tmp_path` cache override (`patch('cli.config.Config.CACHE_FILE', …)`) as `mock_cache` already does in `test_cli.py`.
- NEW `tests/test_cli_fakes.py::test_roundtrip_add_then_ls` — `gsd.cmd_add(Namespace(text=["Buy milk #P p1"]))`, then `gsd.cmd_ls(Namespace(filter="p1", flat=True))`; assert `Buy milk` in output.

**Acceptance**
- [ ] `pytest -q`: 82 original + 1 new pass.
- [ ] No network in any test.

---

## Phase 1 — `ls` returns correct tasks

Issues: A1 priority inverted · A4 bad dates silently mean "today" · A11 `?` in filter breaks SQL.

### 1a. Priority mapping (Python + web)
- EDIT `cli/query_compiler.py`:
  - In `compile_predicate`, branch `PRIORITY`: replace `p_map.get(val, 4)` with `val`.
  - In `compile_key_value`, branch `priority`: replace the `p_map` lookup with the parsed digit `p_val`.
  - Delete the now-unused `p_map` dict lines in both places.
- EDIT `public/js/query-compiler.js` (~lines 237–239 and 312–313): same — push the value directly, delete `pMap`.
- EDIT `tests/test_cli.py` ~line 107–109: change `assert 4 in res["params"]` to `assert 1 in res["params"]`; update the comment to "p1 = priority 1 (storage convention)".

### 1b. Date values and `QueryError`
- ADD to `cli/query_compiler.py`:
  ```python
  class QueryError(ValueError):
      pass
  ```
- REPLACE `parse_date_internal` with a function that tries, in order:
  1. Regex `^([+-]?\d+)\s*(day|week|month|year)s?$` → relative to today. week = 7 days. Month/year use calendar arithmetic and clamp the day to the month's length.
  2. `today`, `tomorrow`, `yesterday`.
  3. `YYYY-MM-DD` → as-is.
  4. `dateparser.parse(s, languages=['en'], settings={'RELATIVE_BASE': now, 'PREFER_DATES_FROM': 'future'})`.
  5. Otherwise `raise QueryError(f"Could not understand date '{s}'")`.
- In `compile()`: the broad `except Exception` fallback must **re-raise `QueryError`** first.
- `priority:` with a non-digit value → `QueryError("Could not understand priority 'x'")`.

Sandbox-verified results (ref 2026-12-04): `1 week`→2026-12-11, `+7 days`→2026-12-11, `2 weeks`→2026-12-18, `next friday`→2026-12-11, `Dec 25`→2026-12-25, `-7 days`→2026-11-27, `2026-12-10`→as-is, `blorp`→error.

### 1c. `?` in filter text (A11)
- EDIT `gsd.py` `cmd_ls`: replace the loop `for p in compiled['params']: ... final_sql.replace('?', ...)` with a single left-to-right binder applied to the compiled `where_clause` **before** the user-id clause is appended:
  ```python
  def _bind(sql, params):
      parts = sql.split('?')
      if len(parts) - 1 != len(params):
          raise QueryError("internal: placeholder count mismatch")
      out = [parts[0]]
      for p, rest in zip(params, parts[1:]):
          out.append("'" + p.replace("'", "''") + "'" if isinstance(p, str) else str(int(p)))
          out.append(rest)
      return ''.join(out)
  ```
  Sandbox-verified: `a LIKE ? AND b = ? AND c LIKE ?` with `["%Why?%", 1, "O'Neil"]` binds correctly.
- In `cmd_ls`: wrap `compiler.compile(filter_str)` in `try/except QueryError as e: print(f"Error: {e}"); sys.exit(1)`.

### Tests
NEW `tests/test_query_compiler.py` (reference date 2026-12-04; patch `get_date_str`/now as needed):

| Test | Input | Expect |
|---|---|---|
| `test_p1_binds_1` | `p1` | params contain `1` |
| `test_priority_keyvalue` | `priority: 1`, `priority:p2` | `[1]`, `[2]` |
| `test_no_priority_binds_4` | `no priority` | `[4]` |
| `test_due_before_week` | `due before: 1 week` | `2026-12-11` |
| `test_due_before_plus_days` | `due before: +7 days` | `2026-12-11` |
| `test_created_after_negative` | `created after: -7 days` | `2026-11-27` |
| `test_due_iso` | `due before: 2026-12-10` | `2026-12-10` |
| `test_bad_date_raises` | `due before: blorp` | `QueryError` |
| `test_bad_priority_raises` | `priority: high` | `QueryError` |
| `test_unbalanced_paren_ok` | `(#ZTest` | no exception |

In `tests/test_cli.py` (using `fake_cli`):
- `test_ls_p1_only_p1` — one p1 and one p4 task; `ls p1` shows only the p1 one.
- `test_ls_question_mark` — task "Why? Because" in `#P`; `ls "Why? #P"` lists it.
- `test_ls_bad_date_exit_1` — `SystemExit` code 1; output has `Could not understand date`.

Web: EDIT `public/js/test-suite.js` `QueryCompilerTests`: add `"p1 binds priority 1": () => { assert.isTrue(QueryCompiler.compile("p1").params.includes(1), "p1 should bind 1"); }`.

### Acceptance
- [ ] All tests above pass; all earlier tests pass.
- [ ] Live (`#ZVerify`, deleted afterwards): `ls "#ZVerify & p1"` shows only the p1 task; `ls "due before: blorp"` → `Error: Could not understand date`, exit 1.
- [ ] `public/test.html` shows the new web test passing.

---

## Phase 2 — `add`/`mod` never silently do the wrong thing

Issues: A2 leftover text dropped · A5/A6 `due:<date>` and `due none` ignored · A10 stale names in diff · B3 1-char IDs · C1 exit codes · C2 "Tasks updated" fallback.

### 2a. NLP: `due:` and `due none` (Python)
- EDIT `cli/nlp_processor.py` `parse()`:
  1. Before date parsing, rewrite `due:` to `due ` with regex `(?i)(?<!\S)due:(?=\S)`.
  2. Clear-due detection: extend the existing `clear_match` regex to also match `due none`, `due:none`, `due clear`, `due:clear`.
  3. Add `meta['unparsed']`: the title text left after all tokens are removed (project, labels, priority, date, recurrence, order, parent). For `add` it is ignored. `mod` uses it.

Sandbox-verified: `Meet due:2026-12-15`→title `Meet`, due 2026-12-15; `Meet due:tomorrow`, `Meet due:next friday`, `due none`, `due:clear`, `no due date` all work.

### 2b. `mod` safety (Python)
- EDIT `gsd.py` `cmd_mod`:
  1. After `parsed = parse(mod_text)`: if `parsed['meta']['unparsed']` is non-empty, print `Error: Didn't understand '<text>'. Nothing changed. Use 'gsd edit <id> <title>' to change the title.` and `sys.exit(1)` **before any sync**.
  2. Missing projects/labels are created (D1); print `NEW project created: #Name` (see 2c).
  3. Build `project_id_to_name` and `label_id_to_name` from **fresh** metadata, plus names created in this call. Fixes A10.
  4. If `commands` is empty: print `No changes (values already set).` Remove the generic `Tasks updated:` line.
  5. `Error:` cases exit 1; backend exceptions exit 3.

### 2c. `add` announcements (D1)
- EDIT `cmd_add`: when a project or label is created, print `NEW project created: #Name` / `NEW label created: @name` before `Added task …`.
- Similar-name warning: after normalising (lowercase; space, `_`, `-` equal), if the new name matches an existing project, **do not create** — resolve to the existing one (Phase 4 rule). Only names with no normalised match create a project. (This is the rule the Phase 2 test `test_add_similar_resolves` checks; the matching code itself lands in Phase 4, so in Phase 2 just leave creation as-is and skip that test until Phase 4.)

### 2d. Short IDs (B3)
- EDIT `gsd.py` `resolve_item`: if `len(short_id) < 4`, print `Error: ID must be at least 4 characters` and return None.

### 2e. Exit codes (C1)
- EDIT `gsd.py`: in `main()`, after each `cmd_*`, call `sys.exit(0)`. In `Error:` branches that currently `return`, use `sys.exit(1)`. Catch `requests.RequestException` at the top of `main()` → `sys.exit(3)`.
- EDIT `mcp_server.py` `execute_gsd_cli`: if `result.returncode != 0`, append `\n[exit code N]` to that command's output. Change nothing else.

### 2f. Help text
- EDIT `gsd.py` epilogs for `add` and `mod`: show `due:<date>` and `due none`. (`#"Multi Word"` gets added in Phase 4.)

### Tests
- `tests/test_cli_nlp.py` new class `TestDueColon`: `Meet due:2026-12-15`; `Meet due:tomorrow`; `due none`, `due:clear`, `no due date` → `clear_due_date`; `Business p2` → `meta['unparsed'] == 'Business'`; `+@x -@y p1 due tomorrow` → unparsed `''`.
- NEW `tests/test_cli_mod_safety.py` (uses `fake_cli`):

| Test | Scenario | Expect |
|---|---|---|
| `test_mod_due_colon` | `mod <id> due:2026-12-15` | due set, diff printed, exit 0 |
| `test_mod_due_none` | item has due; `mod <id> due none` | due cleared |
| `test_mod_leftover_aborts` | projects `TSS`, `TSS Business` exist; `mod <id> #TSS Business` | exit 1; `fake_cli.sent == []`; output mentions `Business` |
| `test_mod_new_project_notice` | `mod <id> #Brand` | `NEW project created: #Brand`; exit 0 |
| `test_mod_fresh_names` | project created after cache written | diff uses real name, not `Inbox` |
| `test_mod_noop` | item already p2; `mod <id> p2` | `No changes` |
| `test_add_new_project_notice` | `add x #Brand` | `NEW project created: #Brand` |
| `test_short_id_rejected` | `do ab` | exit 1; `at least 4` |
| `test_unknown_id_exit_1` | `rm deadbeef` | exit 1 |

- `tests/test_mcp_server.py`: `test_execute_gsd_cli_exit_code` — patch `subprocess.run` with `returncode=1`; output ends with `[exit code 1]`.

### Acceptance
- [ ] All tests pass; existing `test_cmd_mod_list_text` unchanged.
- [ ] Live (`#ZVerify`): `mod X due:2026-12-15` shows the diff; `mod X "#TSS Business"` (with that project existing) → Error, nothing changed, exit 1; `mod X #ZVerifyTypo` → `NEW project created` (then delete the project).

---

## Phase 3 — Recurrence on CLI completion (A3)

**Reference:** `public/js/recurrence.js` `getNextDate` and `public/js/sync-engine.js` ~lines 193–247.

**Rules to copy exactly:**
- Relative if `due_string` contains `!`: base = today's local date.
- Absolute: base = calendar date of `due_date` (part before `T`).
- DAILY +interval days · WEEKLY +7×interval days · MONTHLY and YEARLY use JS overflow semantics: Jan 31 +1 month → Mar 3 (non-leap year); Feb 29 +1 year → Mar 1. **Do not clamp.**
- Unknown FREQ, or missing rrule/due → no next occurrence.
- BYDAY is ignored (JS quirk, kept on purpose).
- Output: `YYYY-MM-DD`.

**Spawned ID:** `uuid.uuid5(uuid.NAMESPACE_URL, f"gsd-spawn:{item_id}|{next_date}")`. Same input gives the same ID, so `INSERT OR IGNORE` makes a repeat completion harmless. JS keeps its random IDs (see Known Gaps).

**Files**
- NEW `cli/recurrence.py`: `next_occurrence(rrule, due_string, due_date_iso, now=None) -> str|None`, implementing the rules above.
- EDIT `gsd.py` `cmd_do`: fetch `rrule, due_string, due_date, content, project_id, section_id, parent_id, priority, child_order` plus labels. If `rrule` is set: compute next; send `item_complete` **and** `item_add` (deterministic id, same fields, `due_date = next + 'T12:00:00'`, `due_string`, `rrule`, label_ids) **in one** `sync_commands` call. Print `Task completed: X. Next occurrence due YYYY-MM-DD.`
- EDIT `gsd.py` `cmd_undo`: if the item has `rrule`, send `item_uncomplete` and `item_delete` (deterministic id, computed from the item's completed due date) in one call. If the spawned item doesn't exist, the delete is harmless.
- EDIT `public/js/test-suite.js`: inline the vectors and assert `recurrence.getNextDate` matches. Vectors are in `docs/handoff/recurrence_vectors.json`.

**Important:** `recurrence_vectors.json` was generated by a **Python port** of the JS rules, not by running the JS. Before trusting it, run the JS in the browser test page and fix any mismatch.

**Tests** — NEW `tests/test_cli_recurrence.py`:
- `test_vectors_match` — parametrised over the JSON.
- `test_do_one_batch` — one `sync_commands` call containing `item_complete` then `item_add`; labels copied.
- `test_do_deterministic_id` — two runs give the same spawned id.
- `test_do_nonrecurring_only_complete`.
- `test_undo_removes_spawn`.
- `test_undo_without_spawn_safe`.

### Acceptance
- [ ] Live: `add "ZV weekly every monday #ZVerify"` → `do <id>` → copy due +7 days; `undo <id>` removes the copy.
- [ ] Web `test.html` recurrence tests pass.

---

## Phase 4 — Project names: spaces, paths, duplicates

Issues: B2 names with spaces can't be referenced · B1 duplicate names · A9 `Work/Sub` creates a root project.

**Matching rules**
- Normalise: lowercase; runs of space, `_`, `-` become one space.
- Exact name match beats normalised match. Two normalised matches → ambiguity error that also suggests `#id:xxxx`.
- `#"Multi Word"` and `#Multi_Word` both reference `Multi Word`.
- `#Parent/Child` creates or finds the child under the parent. Missing parent → exit 1 `Parent '#X' not found`.
- `#id:<prefix>` (≥4 chars) selects by ID.

**Files**
- EDIT `cli/nlp_processor.py` `parse()`: accept `#"…"` (regex `#"([^"]+)"`). Return `project_candidates` (all `#` tokens); `project_name` stays the first.
- EDIT `gsd.py` `get_project_id`: normalised matching, `id:` form, parent resolution for paths.
- EDIT `gsd.py` `cmd_proj add`/`mod`: refuse a new or renamed name equal to a sibling after normalisation → `Error: '#X' already exists`, exit 1.
- EDIT `gsd.py` `cmd_proj ls`: `--ids` flag shows 8-char ids.
- EDIT `cli/query_compiler.py` and `public/js/query-compiler.js`: `#"Multi Word"` in a filter → `LIKE 'Multi Word'`.
- EDIT `README.md`: quoting, `_`, paths, `id:`, and the D1 announcement.

**Tests** — NEW `tests/test_cli_projects.py`: `test_quoted_project_with_space`, `test_underscore_matches_space`, `test_exact_beats_normalised`, `test_path_creates_nested`, `test_path_missing_parent_exit_1`, `test_hash_number_stays_in_title` (`Fix issue #123 in parser #ZKid` → project ZKid, title keeps `#123`), `test_proj_add_duplicate_refused`, `test_id_reference`, `test_ls_quoted_filter`, and `test_add_similar_resolves` (moved from Phase 2).

### Acceptance
- [ ] Live: `proj ls --ids` shows both `#TSS` entries. Clean-up of test projects (`ZKid`, `ZChild2`, `Z Space Proj`, `#123`, `NewTypoProj`, `NewSub`, `TSS_Business`, second `#TSS`) only after the user confirms.

---

## Phase 5 — NLP precision (highest risk)

Issues: A7 "from January 20-21 due wednesday" · A8 "Read the Today show", "Top priority: call mom" · B4 no literal text.

**Rules** (sandbox prototype `docs/handoff/nlp_proto.py` passes all 30 existing NLP tests):
1. `"…"` text is literal: no date, label, project or position parsing inside it. Strip the quotes from the final title.
2. An explicit `due …` / `due:…` wins: only text from the last `due` onward is searched for a date.
3. Standalone `today`/`tomorrow`/`yesterday`/`tonight` count only at the start or end of the text, or right after `due|on|by|starting|starts|until|till`. Otherwise they stay in the title.
4. `top`/`bottom` count only as the last token, or as `pos:top`/`pos:bottom`.
5. `from` is no longer a date trigger.
6. Date ranges without `due` (e.g. `January 20-21`) keep the whole phrase in the title. Known gap; no orphan `-21`.
7. Adverb recurrences (`weekly`, `daily`) must run **after** `every …` patterns, so `Weekly every monday` gives title `Weekly` and the every-monday rule. Prototype places the adverb block after the every-patterns.

**Files**
- EDIT `cli/nlp_processor.py`: port the rules from `docs/handoff/nlp_proto.py`. Keep existing helper functions; the prototype is a patched copy, so port logic, don't paste the file.
- EDIT `public/js/nlp-processor.js`: apply the same pre-processing (quotes, `due:`, due-wins, position words) before `parseSmartDate`, and strip quotes from the title. Source of the web parser (chrono + tokenizer) is in `public/vendor/smartdate.js.map` (`sourcesContent`).

**Tests** — NEW class `TestPrecision` in `tests/test_cli_nlp.py` (ref 2026-12-04 12:00):

| Input | Title | Due / other |
|---|---|---|
| `Book trip from January 20-21 due wednesday` | `Book trip from January 20-21` | 2026-12-09 |
| `"Read the Today show transcript"` | `Read the Today show transcript` | none |
| `Read the Today show transcript` | same | none |
| `Top priority: call mom` | same | order None |
| `call mom top` | `call mom` | order top |
| `Plan next steps for launch` | same | none |
| `Pay rent every month` | `Pay rent` | monthly recurrence |
| `Weekly every monday` | `Weekly` | 2026-12-07, weekly |
| `Meet Dec 10 re: Dec 20 plan due Dec 15` | `Meet Dec 10 re: Dec 20 plan` | 2026-12-15 |
| `go to gym on Friday` | `go to gym` | a Friday |

All existing NLP tests must still pass.

### Acceptance
- [ ] NLP and CLI tests pass.
- [ ] Web quick-add: `Read the Today show transcript` keeps its title.

---

## Phase 6 — Agent-friendly output (additive)

| Feature | Detail |
|---|---|
| `--json` | On `ls`, `add`, `mod`, `do`, `undo`, `rm`, `show`, `proj ls`, `label ls`. One JSON object. `ls` → `{"tasks":[{id, short_id, content, priority, due_date, project, labels, checked, rrule, parent_id}]}`. Mutations → `{"ok", "changed", "created", "errors"}`. |
| `show <id>` | All fields, labels, parent, children, recurrence. |
| `--dry-run` | On `add`, `mod`, `rm`, `proj rm`: show what would be sent, send nothing. |
| Multi-ID | `do`, `undo`, `rm` accept `a,b`. Resolve all first; any failure sends nothing. |
| `help [cmd]` | Alias for `-h`. |
| `proj rm --force` (D2) | Without `--force`, with tasks or sub-projects present: `Project 'X' has N tasks and M sub-projects. Use --force to delete.` exit 1. |

**Files:** `gsd.py`, `mcp_server.py` (docstring examples), `README.md`.
**Tests:** NEW `tests/test_cli_output.py` — one test per row.

### Acceptance
- [ ] Live: `ls "#ZVerify" --json` parses; `proj rm` on a non-empty project without `--force` exits 1.

---

## Phase 7 — Structure and performance (no behaviour change)

- `cli/api_client.py` `fetch_metadata`: fetch projects and labels only, not a full sync (D1 in findings). Test: `test_metadata_no_full_sync`.
- One `invalidate_metadata()` helper, called after any project or label mutation (D2 in findings).
- Split `gsd.py` into `cli/commands/{tasks,projects,labels,ls}.py` and `cli/ordering.py` (sibling-reorder code is repeated three times). `gsd.py` stays the entry point so `python gsd.py …` and `from gsd import cmd_ls` keep working.
- **Acceptance:** full suite passes unchanged.

---

## 3. Known gaps (deliberately left)

- Python dateparser and web chrono disagree on some phrases (`next week`, `end of month`).
- BYDAY ignored in recurrence (matches JS).
- Web app and CLI can both complete the same recurring task and create two next copies (JS ids are random).
- `/api/query` raw SQL check is a substring match on the user id (`server.py` ~246). Security, separate task.
- ~~Labels in full sync are not user-scoped (`server.py` ~673). Separate task.~~ **ADDRESSED**: labels are now per-user scoped via `labels.added_by_uid` (server sync filters, ownership guards with `SKIP_NOT_OWNER`, CLI visibility filter). Legacy NULL-owner labels remain visible/mutable to all (grandfathered; candidate for a one-off admin backfill). Known limitation: a `label rm`/`mod` racing another user's claim prints optimistic success (server skips the mutation).
- Web app can still create duplicate project names (duplicate prevention is CLI-only).

---

## 4. Handoff files (`docs/handoff/`)

| File | Status |
|---|---|
| `cli_fakes.py` | Fake backend. Round-trip add/ls verified. Move to `tests/` in Phase 0. |
| `nlp_proto.py` | Prototype `parse` for Phase 5. All 30 NLP tests and the 31 `test_cli.py` tests pass with it patched in. Port the logic; don't paste blindly. |
| `recurrence_vectors.json` | Generated by a **Python** port. Verify against the real JS before use. |

## 5. Sandbox notes

- Full existing suite: 82 passed in the sandbox (with the `mcp` package stubbed).
- `schema.sql` lacks `items.updated_at`; the server adds it in `init_db`. The fake backend must do the same (already in `cli_fakes.py`).
