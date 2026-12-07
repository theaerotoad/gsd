# GSD CLI: Round-5 Fix Plan and Test Script

Companion to `CLI_FINDINGS.md` and `CLI_IMPROVEMENT_PLAN.md`. Written for an implementing LLM that has:
- this repo in `gsd/`, and
- the live `gsd` CLI available as the MCP tool `execute_gsd_cli`.

**Important:** the MCP tool runs the *installed* copy of the CLI. After you change code, **stop and ask the user to restart/update the MCP tool** before any live testing. Live results from before that restart test the old code.

---

## 0. Ground rules

1. Fix one item at a time, smallest edit that works. Use `edit` with small search blocks; don't rewrite files.
2. Keep all existing command syntax and all existing tests passing (`cd gsd && pytest -q`).
3. Add a pytest test for every fix (use the `fake_cli` fixture from `tests/conftest.py`; never call the real server).
4. Exit codes stay as defined: `0` ok · `1` user/input error · `2` argparse usage · `3` backend error.
5. If something in this plan conflicts with the code, stop and report it. Don't guess.

---

## 1. Current state (verified live on the previous build)

Working and **must not regress**: priority filters, relative/invalid dates in `ls`, `?` in filters, `mod` leftover-text abort, `due:`/`due none`, `NEW project/label created` notices, 4-char minimum IDs, exit codes, NLP precision cases, `#Parent/Child` in `add` and `ls` (`#`, `##`, `project:`), quoted/underscore project names, `#id:` for projects, duplicate-project refusal (`proj add`, `proj mod`), `proj rm` `--force` guard, recurrence spawn/undo, `--json`, `show`, `--dry-run` on `add`/`rm`/`proj rm`, multi-ID atomic failure, `help`.

Decided and **not to change**: `proj ls --ids` shows the full UUID only for projects whose 8-char prefix collides (`format_project_id`, `cli/commands/common.py:131-135`). Apply the same rule to labels (item R4).

---

## 2. Issues to fix

### R1. `mod --dry-run` prints a success line (S2)
**Repro:** `mod <id> p1 --dry-run` prints `[DRY RUN] Would send … (nothing sent)` and then `Task <id> updated: Priority [3 -> 1]`. Nothing was changed, but the second line says it was.
**Where:** `cli/commands/tasks.py` `cmd_mod`, dry-run branch ~lines 600-609 (`if diffs: print("\n".join(diffs))`).
**Fix:** In the dry-run branch, print the diffs with a dry-run wording, e.g. replace the leading `Task ` with `[DRY RUN] Task ` and ` updated:` with ` would be updated:`. Simplest: build the line in the dry-run branch as
`print("\n".join(d.replace(" updated: ", " would be updated: ", 1).replace("Task ", "[DRY RUN] Task ", 1) for d in diffs))`.
Also check `NEW project/label created` lines never print in dry-run (they currently don't; keep it that way). For a dry-run that would create a project, print `[DRY RUN] Would create project: #Name`.
**Test (pytest, `tests/test_cli_output.py`):** `test_mod_dry_run_wording`: add task p4, `cmd_mod(... text=["p1"], dry_run=True)`; assert `fake_cli.sent == []`, output contains `would be updated`, output does **not** contain ` updated: ` without `would be`. Also: dry-run `mod <id> #BrandNew` → output contains `Would create project`, and the project doesn't exist afterwards.

### R2. `label mod` allows renaming to an existing name (S2)
**Repro:** with `@a` and `@b`, `label mod b a` succeeds and leaves two labels named `a`.
**Where:** `cli/commands/labels.py` `cmd_label`, `mod` branch ~lines 182-187 (where `update_args['name']` is set). `label add` already refuses (line 81-84) via `get_label_id`.
**Fix:** after computing `new_name`, if any **other** active label (id != `l_id`) has `name.lower() == new_name.lower()`, print `Error: Label '@<new_name>' already exists.` and `sys.exit(1)` before any sync. Renaming a label to a different case of its own name (`label mod a A`) must still be allowed.
Use fresh metadata for this check (`client.fetch_metadata()`), not the cache.
**Tests (NEW `tests/test_cli_labels.py`):**
- `test_label_mod_duplicate_refused`: seed `a`, `b`; `label mod b a` → `SystemExit(1)`, `fake_cli.sent == []`, output `already exists`.
- `test_label_mod_case_only_allowed`: seed `a`; `label mod a A` → succeeds.
- `test_label_add_duplicate_refused_case_insensitive`: seed `errands`; `label add Errands` → exit 1.

### R3. Duplicate label names are resolved silently (S2)
**Repro:** if two labels share a name (old data, or created by the web app — see Known gaps in the improvement plan), `label rm x`, `label mod x …`, `mod <id> +@x`, and `ls @x` act on whichever row comes first. No warning.
**Where:** `cli/commands/common.py` `get_label_id`, inner `_find` ~lines 275-279 returns the first match.
**Fix:**
1. `_find` collects all matches. If >1, raise `ValueError("Label name 'x' is ambiguous. Use an ID (@id:<prefix>, @id:<prefix>).")` using the R4 short-ID formatter for the hints. Callers already handle `ValueError` for projects — mirror that: in `cmd_label` (`rm`, `mod`, and `before:`/`after:` lookups) and in `cmd_add`/`cmd_mod` label handling, catch it, print the message, `sys.exit(1)`, send nothing. Find the label call sites with `grep -n "get_label_id" cli/commands/*.py`.
2. Support `id:<prefix>` (≥4 chars) in `get_label_id`, matching the project rule in `get_project_id` (~lines 159-175). `label rm id:7d5d`, `label mod id:7d5d newname`, `mod <id> +@id:7d5d`.
   - Check that the NLP label regex accepts `@id:xxxx` (`cli/nlp_processor.py`, search for the `@` label pattern). If it doesn't, extend it the same way `#id:` was added for projects.
3. `ls @x` with a duplicate name may keep matching both (it's a filter by name) — acceptable; leave it.
**Tests (`tests/test_cli_labels.py`):** seed two labels named `dup` with `fake_cli.add_label`:
- `test_label_rm_ambiguous`: `label rm dup` → exit 1, `sent == []`, output contains `ambiguous` and both `@id:` hints.
- `test_label_rm_by_id`: `label rm id:<prefix of first>` → only that one deleted.
- `test_mod_add_ambiguous_label`: `mod <task> +@dup` → exit 1, nothing sent.
- `test_label_id_too_short`: `label rm id:ab` → exit 1, `at least 4 characters`.

### R4. Label short IDs collide; no `label ls --ids` (S3)
**Repro:** `label ls --json` gives `short_id: "00000000"` for all three system labels (`…0010`, `…0011`, `…0012`). `label ls --ids` → argparse error (exit 2).
**Where:**
- `cli/commands/labels.py:53` (`"short_id": l['id'][:8]`).
- `gsd.py:118-119` (`label_ls` parser — no `--ids`).
- `cli/commands/common.py:131-135` `format_project_id`.
**Fix:**
1. Generalise `format_project_id` into `format_short_id(obj_id, objs)` (same logic); keep `format_project_id` as a thin alias so existing imports/tests work. Export it in `__all__`.
2. Use it for label `short_id` in `label ls --json` and for the R3 hints.
3. Add `label_ls.add_argument("--ids", action="store_true", help="Show label IDs")` in `gsd.py`; in `cmd_label` `ls`, when set, print `@name [id:<short>] (N tasks)`.
**Tests:** `test_label_ls_ids_collision`: with default seeds, `label ls --ids` output contains the full `00000000-0000-0000-0000-000000000010`; a seeded random label shows 8 chars. `test_label_ls_json_short_ids_unique`: all `short_id` values in `label ls --json` are distinct.

### R5. Messages echo the raw reference instead of the name (S3)
**Repro:** `proj rm #id:502e4672` → `Project '#id:502e4672' deleted.`; `add x #id:da042a90` → `-> Project [#id:da042a90]`. Same for path/underscore forms (`-> Project [#Z_Space_Proj]` when the project is `Z Space Proj`).
**Where:**
- `cli/commands/projects.py` `rm` branch ~lines 249, 261, 275, 277 (uses `args.name`).
- `cli/commands/tasks.py` `cmd_add` ~line 179-180 (uses `parsed['project_name']`).
- Check `proj mod` messages (`Project '#ZR3Typo' updated` is fine because it was a name; make sure `proj mod id:xxxx …` also prints the name).
**Fix:** after resolving `proj_id`, look up the project's real name (fresh metadata, or the name from a `project_add` command created in this call) and use it in messages. For nested projects show the path `#Parent/Child`. Do the same in `label rm/mod` once `id:` exists (R3).
**Tests:** `test_proj_rm_by_id_prints_name` (output contains the real name, not `id:`); `test_add_by_id_prints_name`; `test_add_underscore_prints_real_name` (`#Z_Space_Proj` → `Project [#Z Space Proj]`).

### R6. `#id:00000000` ambiguity hint lists a hidden project (S3)
**Repro:** `add x #id:00000000` → error lists `…0000` (Inbox), `…0001`, `…0002`. Inbox is never shown in `proj ls`, so the first hint is confusing.
**Where:** `cli/commands/common.py` `_find_by_id` ~lines 166-173.
**Fix (recommended):** exclude `SYSTEM_INBOX_ID` / `inbox_project = 1` from `#id:` candidates. Inbox stays reachable as `#inbox`. Keep `#id:<full inbox uuid>` working if you want, but it must not appear in ambiguity hints.
**Test:** `test_id_prefix_hint_excludes_inbox`: default seeds; `add x #id:00000000` → exit 1; output contains `…0001` and `…0002`, not `…0000`.

### R7. `mod` priority diff uses raw numbers (S3)
**Repro:** `mod <id> p2` → `Priority [4 -> 2]`; `add` prints `Priority [p2]`.
**Where:** `cli/commands/tasks.py:550`.
**Fix:** `f"Priority [p{item.get('priority')} -> p{update_args['priority']}]"`. Check existing tests that assert the old text (`grep -rn "Priority \[" tests/`) and update only those exact assertions.
**Test:** `test_mod_priority_diff_format` → output contains `Priority [p4 -> p2]`.

### R8. No change — document only
Relative recurrence (`every! 3 days`) completed early spawns a copy due today+3, which can equal the current due date. This is the copied web rule (decision D5). **Do not change code.** Add one sentence to `README.md` under recurrence: "`every!` schedules from the completion date, so completing early can give the same due date again."

---

## 3. Implementation order

1. R7 (one line) → R1 (dry-run wording) → R5 (names in messages) → R6 (inbox hint).
2. R4 (`format_short_id`, `label ls --ids`) — needed by R3's hints.
3. R3 (label ambiguity + `id:`) → R2 (label rename duplicate check).
4. R8 README sentence. Update `README.md` for `label ls --ids`, `@id:` and `label rm id:`.
5. Run `cd gsd && pytest -q`. All old tests and all new tests must pass.
6. **Stop. Ask the user to restart/update the MCP tool.** Don't run live tests until they confirm.

---

## 4. Live test script (MCP, from scratch)

The live database persists between sessions and **will not look like the one this plan was written against**. So:

- **Run commands sequentially.** Don't launch several MCP calls in parallel; batches inside one call are fine (they run in order).
- **Never type a task title where an ID is expected.** Copy the 8-char ID from the `Added task XXXXXXXX:` line of the previous output. Below, `<A>`, `<B>`, … mean "the ID you recorded".
- Every name below starts with `ZQ`. Before starting, run step L0 and pick a different prefix (e.g. `ZQ2`) if any `ZQ…` project or label already exists.
- Today's date matters for NLP cases; expected dates are written relative to "today".

### L0. Survey (record, don't change)
```
[["proj","ls","--ids"],["label","ls","--json"],["ls","ZQ","--flat"]]
```
Expect: no `ZQ…` projects, labels, or tasks. Note which system projects/labels exist (a fresh DB has Inbox (hidden), `Personal`, `Work`, labels `calls`, `errands`, `urgent` — the user's may be renamed).

### L1. Setup
```
[["proj","add","ZQParent"],
 ["proj","add","ZQParent/ZQChild"],
 ["add","ZQ alpha #ZQParent p1"],
 ["add","ZQ beta #ZQParent p4"],
 ["add","ZQ nested #ZQParent/ZQChild"],
 ["label","add","zqa"],
 ["label","add","zqb"]]
```
Expect: two projects created (`ZQChild` with `-> Parent [#ZQParent]`), three `Added task` lines — record `<A>` (alpha), `<B>` (beta), `<N>` (nested) — two labels created.

### L2. New fixes

| # | Command(s) | Expected |
|---|---|---|
| R7 | `mod <B> p2` | `Priority [p4 -> p2]` |
| R1 | `mod <B> p1 --dry-run` then `show <B>` | first: `[DRY RUN] Would send…` and `[DRY RUN] Task <B> would be updated: Priority [p2 -> p1]`; no plain `updated:` line. `show`: still `p2`. |
| R1 | `mod <B> #ZQNever --dry-run` then `proj ls` | `Would create project: #ZQNever`; `proj ls` has no `ZQNever` |
| R2 | `label mod zqb zqa` | `Error: Label '@zqa' already exists.` `[exit code 1]` |
| R2 | `label mod zqb ZQB` | succeeds (case-only rename) |
| R2 | `label add ZQA` | `already exists`, exit 1 |
| R4 | `label ls --ids` | each label has `[id:…]`; system labels whose 8-char prefixes collide show full UUIDs; `zqa`/`ZQB` show 8 chars |
| R4 | `label ls --json` | every `short_id` distinct |
| R3 | take `zqa`'s id from `label ls --ids` → `mod <A> +@id:<zqa8>` | `Labels [+@zqa]` |
| R3 | `label rm id:ab` | `at least 4 characters`, exit 1 |
| R5 | `proj ls --ids` → take `ZQChild` id → `add ZQ byid #id:<child8>` | `-> Project [#ZQParent/ZQChild]` (or `#ZQChild`), **not** `#id:…`. Record `<I>`. |
| R5 | `proj add "ZQ Space"` then `add ZQ sp #ZQ_Space` | `-> Project [#ZQ Space]`. Record `<S>`. |
| R6 | `add ZQ x #id:00000000` | if the system projects exist: ambiguity error whose hints **do not** include `…000000000000`; exit 1. If no collision exists in this DB, note "not applicable". |
| R5 | `proj add ZQTemp` → `proj ls --ids` → `proj rm id:<temp8>` (or `#id:`) | `Project 'ZQTemp' deleted.` (name, not id) |

**R3 ambiguity (duplicate labels):** the fixed CLI can't create duplicate labels, so this is covered by pytest. Only if the user's DB already contains a duplicate label name (check `label ls`), also run `label rm <dupname>` → ambiguity error, exit 1, nothing deleted.

### L3. Regression battery (run after L2, in this order)

| Area | Command(s) | Expected |
|---|---|---|
| Priority | `ls "#ZQParent & p1"` | only `ZQ alpha` (note: `<B>` is p2 now) |
| Priority | `ls "priority: 2" --flat` | includes `ZQ beta`, no p1/p4 tasks |
| Dates | `ls "due before: blorp"` | `Could not understand date 'blorp'`, exit 1 |
| Dates | `add ZQ due7 #ZQParent due:<today+5 as YYYY-MM-DD>` → `ls "due before: 1 week & #ZQParent"` | lists `ZQ due7` |
| `?` | `add Why? ZQ q #ZQParent` → `ls "Why? #ZQParent"` | lists it |
| mod safety | `mod <A> #ZQParent Business` | `Didn't understand 'Business'. Nothing changed.`, exit 1 |
| mod safety | `mod <A> nonsense` | same error, exit 1 |
| mod due | `mod <A> due:<today+10>` then `mod <A> due none` | `Due Date [None -> …]`, then `[… -> None]` |
| no-op | `mod <A> p1` | `No changes (values already set).` |
| new proj | `mod <A> #ZQTypo` | `NEW project created: #ZQTypo`, `Project [#ZQParent -> #ZQTypo]` |
| fuzzy | `mod <A> #zq-typo` | resolves to `ZQTypo` (no new project) |
| short ID | `do ab` | `at least 4 characters`, exit 1 |
| unknown | `rm deadbeef` | `No task found`, exit 1 |
| dup proj | `proj add ZQParent`, `proj add zqparent`, `proj add ZQ_Parent` | all `already exists`, exit 1 |
| dup proj | `proj mod ZQTypo ZQParent` | `already exists`, exit 1 |
| paths | `proj add ZQGhost/Deep` | `Parent '#ZQGhost' not found`, exit 1 |
| paths | `add ZQ q #ZQParent/ZQGhost/Deep` | `Parent '#ZQGhost' not found`, exit 1 |
| paths | `ls "#ZQParent/ZQChild" --flat`, `ls "##ZQParent" --flat`, `ls "project: ZQParent/ZQChild" --flat` | first and third list `ZQ nested` (+`ZQ byid`); `##` also lists ZQParent's own tasks |
| quoting | `ls '#"ZQ Space"' --flat`, `ls "#ZQ_Space" --flat` | both list `ZQ sp` |
| ambig proj | `proj add ZQParent/ZQDup`, `proj add ZQTypo/ZQDup`, then `add ZQ amb #ZQDup` | `ambiguous … #id:…, #id:…`, exit 1 |
| NLP | `add Book trip from January 20-21 due wednesday #ZQParent` | title `Book trip from January 20-21`, due next Wednesday |
| NLP | `add Read the Today show transcript #ZQParent` | title unchanged, no due |
| NLP | `add "Read the Today show transcript" #ZQParent` | same |
| NLP | `add Top priority: call mom #ZQParent` | title unchanged |
| NLP | `add call mom top #ZQParent` | title `call mom` |
| NLP | `add Meet Dec 10 re: Dec 20 plan due Dec 15 #ZQParent` | title `Meet Dec 10 re: Dec 20 plan`, due Dec 15 |
| NLP | `add go to gym on Friday #ZQParent` | title `go to gym`, due next Friday |
| NLP | `add Fix issue #123 in parser #ZQParent` | title keeps `#123`, project ZQParent, **no** project `#123` created |
| recurrence | `add ZQ weekly every monday #ZQParent` (record `<W>`) → `do <W>` → `ls "ZQ weekly" --flat` → `undo <W>` → `ls "ZQ weekly" --flat` | `Next occurrence due <due+7>`; 2 rows; after undo 1 row with original due |
| multi-ID | `do <A>,<B>` → `undo <A>,<B>` | both completed / uncompleted |
| multi-ID | `rm <A>,zzzz` | `No task found matching ID zzzz`, exit 1; `show <A>` still exists |
| output | `ls "#ZQParent" --json`, `show <A> --json`, `mod <A> p3 --json`, `do <A> --json`, `undo <A> --json`, `proj ls --json`, `label ls --json` | each is one valid JSON object |
| dry-run | `add ZQ dry #ZQParent --dry-run`, `rm <A> --dry-run` | `[DRY RUN]`, `ls ZQ dry` → 0 rows, `show <A>` exists |
| labels | `mod <A> +@zqa`, `mod <A> +@zqnew`, `ls @zqa --flat`, `mod <A> -@zqa` | `Labels [+@zqa]`; `NEW label created: @zqnew`; listed; `Labels [-@zqa]` |
| edit | `edit <A> Review doc tomorrow #ZQParent p1` → `show <A>` | content literal, priority/project unchanged |
| proj rm guard | `proj rm ZQParent` | `has N tasks and M sub-projects. Use --force`, exit 1 |
| help | `help`, `help add`, `help label ls` | usage text; `label ls` shows `--ids` |

### L4. `archive` (ask first)
`archive` archives **all** completed tasks for the user, not just test ones. Run `ls done --flat` first. If anything there is not `ZQ…`, ask the user before running `archive`. If only `ZQ…` tasks are done: `do <B>` → `archive` → `ls done --flat` shows no `ZQ beta`.

### L5. Clean-up
1. `ls ZQ --flat` and `ls "Why? ZQ" --flat`, `ls "Book trip" --flat`, etc. — collect the IDs of every task created in L1–L4 (titles not starting with `ZQ`: the NLP rows, `Why? ZQ q`, `Fix issue #123 in parser`). Delete with one multi-ID `rm a,b,c…`. If it fails on one ID (e.g. a recurrence copy already removed by `undo`), drop that ID and retry — nothing is deleted on failure.
2. Delete projects child-first: `ZQParent/ZQDup`, `ZQTypo/ZQDup`, `ZQParent/ZQChild`, then `ZQParent`, `ZQTypo`, `ZQ Space` (use `--force` only if a re-check shows they're empty of your own tasks; otherwise delete remaining tasks first).
3. `label rm zqa`, `label rm ZQB`, `label rm zqnew`.
4. Run L0 again: no `ZQ…` projects, labels or tasks remain.

---

## 5. Definition of done

- [ ] `cd gsd && pytest -q`: all previous tests pass; every new test in §2 exists and passes.
- [ ] MCP tool restarted by the user after the final code change.
- [ ] Every row in L2 matches its expected result (R6 may be "not applicable" only if the DB has no colliding IDs — say so).
- [ ] Every row in L3 matches (no regressions).
- [ ] L4 done, or skipped with the user's agreement.
- [ ] L5 clean-up complete; L0 re-run shows nothing left.
- [ ] `README.md` updated: `label ls --ids`, `@id:`/`label rm id:`, `every!` note.
- [ ] Report to the user: a table of R1–R7 with pass/fail and the exact live output line that shows it, plus anything that didn't match and was left unfixed.

## 6. Known gaps (still not in scope)
Web app can still create duplicate projects/labels; `/api/query` raw-SQL check; labels not user-scoped in full sync; Python/JS date-parser differences; BYDAY ignored in recurrence.
