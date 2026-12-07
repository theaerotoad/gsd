![](public/favicon.png)

# Getting Stuff Done (GSD) App

A powerful, keyboard-centric task management application featuring offline-first syncing, natural language processing, and an advanced query compiler.  Inspired by a combination of techniques from David Allen (GTD), Gina Trapani (todo.txt), and Todoist.

Written for local networks and multi-user, currently with no authentication.

---

## Natural Language Task Entry (NLP)

When adding or modifying a task, the NLP processor automatically extracts metadata like projects, labels, priorities, and due dates directly from what you type.

### Basic Syntax
- **Projects**: Use `#` followed by the project name (e.g., `Buy milk #Groceries`). Only one project per task is supported.
  - **Multi-word project names**: Wrap names containing spaces in quotes (`#"Multi Word"`) or join words with underscores/hyphens (`#Multi_Word` or `#Multi-Word`). Matching normalises case, spaces, `_`, and `-`, with exact name matches taking precedence over normalised matches.
  - **Nested project paths**: Target or create a sub-project with `#Parent/Child`. If the parent project does not exist, the CLI reports an error and makes no changes.
  - **Targeting by ID**: Use `#id:<prefix>` (at least 4 characters) to unambiguously select a project by ID. Run `gsd proj ls --ids` to view project ID prefixes.
  - **Auto-creation**: In both `gsd add` and `gsd mod`, if a referenced project does not exist (and has no normalised match), it is created automatically and announced with `NEW project created: #Name`.
- **Labels**: Use `@` followed by the label name (e.g., `Call John @urgent @phone`). Multiple labels are supported. If a label does not exist, it is created automatically and announced with `NEW label created: @name`.
- **Priority**: Type `p1`, `p2`, `p3`, or `p4` anywhere in the task to set its priority (e.g., `Fix server bug p1`). `p1` is highest, `p4` is the lowest/default priority.
- **Due Dates**: Type natural dates anywhere in your task (e.g., `today`, `tomorrow`, `next Friday`, `Oct 31`, `due:2026-12-15`). Use `due none` or `clear due date` to clear a due date. The date text is automatically parsed and cleanly removed from the task title.

### Recurring Tasks
When typing recurring dates (e.g., `every 3 days`, `every week`), you have two distinct ways to handle when the *next* occurrence is scheduled once completed:

1. **Absolute Recurrence (Standard)**: `every 3 days`
  - The next due date is calculated based on the *original due date*, regardless of when you actually complete the task. (Useful for strict schedules like rent or weekly meetings).
2. **Relative Recurrence (From Completion)**: `every! 3 days`
   - Notice the exclamation mark (`!`). The next due date is calculated strictly from *the moment you check off the task*. (Useful for chores like watering plants or cleaning, where the interval matters more than the calendar date). `every!` schedules from the completion date, so completing early can give the same due date again.

---

## CLI Label Commands

- `gsd label ls [--ids] [--json]`: List all labels with task counts. With `--ids`, each label shows its ID as `@name [id:<prefix>]` (8 characters, or the full UUID when two labels' prefixes collide).
- `gsd label add <name>`: Create a label. Fails (exit code 1) if a label with the same name already exists (case-insensitive).
- `gsd label rm <name>`: Delete a label. Target by name, or unambiguously by ID with `gsd label rm id:<prefix>` (at least 4 characters). If two labels share a name, the CLI reports the ambiguity and lists `@id:` hints instead of guessing.
- `gsd label mod <name> [new_name]`: Rename a label or reorder it (`top`, `bottom`, `before:<name>`, `after:<name>`). Renaming onto an existing label's name is refused (case-insensitive); renaming to a different case of its own name is allowed.
- In `gsd add` and `gsd mod`, labels can also be referenced by ID: `+@id:<prefix>` (and `-@id:<prefix>` to remove).

> **Note:** Labels are personal to each account — two users may each own a label with the same name, and you only see, list, rename, and delete your own. Labels that existed before this change (legacy labels with no owner) remain visible to all users. Logins are case-insensitive: `Todd` and `todd` resolve to the same account.

---

## Filter & Query Syntax

The built-in Query Compiler allows you to build custom views using a powerful, Todoist-inspired syntax. It transpiles your input safely into optimized local SQLite queries.

### Basic Keywords
You can use these standalone keywords to quickly filter your tasks:
- `today`, `tomorrow`, `yesterday`
- `overdue` or `od`
- `done` or `completed`
- `uncompleted` or `active`
- `subtask`
- `nodate` or `no date`
- `no priority` (Finds `p4` tasks)

*Note: Any standard text typed without keywords will perform a fuzzy search on the task's content.*

### Key-Value Filters
Use the `key: value` syntax to narrow down results.

**By Project, Section, and Label**
- `project: Work` (Matches tasks in the "Work" project)
- `#Work` or `#"Multi Word"` (Shorthand for project search; quote names with spaces)
- `##Work` or `##"Multi Word"` (Recursive project search; matches the project AND all of its nested sub-projects)
- `label: urgent` or `@urgent` (Shorthand label search)
- `label: no labels` (Finds tasks with zero tags)
- `section: Todo` or `/Todo` (Shorthand section search)

**By Priority**
- `priority: 1` or `priority: p1`

**By Assignment**
- `assigned to: me` or `assigned to: others`
- `added by: me` (or any specific username)

**By Date**
Supports exact dates, relative dates (`+3 days`, `2 weeks`), and smart dates (`next Friday`, `today`).
- `due: today` or `due on: tomorrow` or `date: Oct 31`
- `due before: 2 weeks` or `date before: today`
- `due after: tomorrow`
- `created: yesterday`
- `created before: -7 days`
- `created after: +1 month`

### Boolean Logic
Combine filters using Boolean operators and parentheses for complex queries:
- **AND**: `&` or `AND` (Note: AND is implicit between terms, so `@urgent #Work` is exactly the same as `@urgent & #Work`)
- **OR**: `|` or `OR` (e.g., `@urgent | @high`)
- **NOT**: `!` or `-` (e.g., `!@waiting` or `-#Work`)
- **Parentheses**: `( )` (e.g., `#Work & (@urgent | due: today)`)

### Sorting
You can append a sort directive anywhere in your query using `asc:` (ascending) or `desc:` (descending). Only one sort directive is supported per query.

**Supported Sort Fields**:
- `due` or `date` (Due Date)
- `priority` (Priority 1-4)
- `added` or `created` (Creation Date)
- `name` or `content` (Alphabetical by task title)
- `order` (Manual drag-and-drop order)

**Example Queries:**
- `#Work & !completed desc:priority` (Finds active work tasks, sorted highest priority first)
- `(today | overdue) & !@waiting asc:due` (Finds actionable items due today or earlier, sorting the most overdue to the top)
