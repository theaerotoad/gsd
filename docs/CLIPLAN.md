# GSD CLI Architecture & Implementation Plan

## Overview
The GSD CLI (`gsd`) is a terminal-based interface designed to mimic the exact functionality and ergonomics of the GSD Web UI. It communicates with the existing Python backend (`server.py`) over HTTP, utilizing the exact same read (`/api/query`) and write (`/api/sync`) pipelines as the web client and MCP server.

Because the Web UI relies heavily on offline-first JavaScript for parsing Natural Language (NLP) and compiling filter queries, the CLI must replicate this logic locally in Python. This ensures the CLI sends standard, validated payloads to the backend without requiring server-side architectural changes.

---

## Core Architecture

### 1. State Management & Entity Resolution
To map natural language like `#work` or `@urgent` to UUIDs, the CLI needs local state. Instead of relying on a fixed configuration directory (like `~/.gsd_cli/`), it will be entirely driven by Environment Variables to allow seamless integration into other workflows (like the MCP client itself).
* **Configuration**: `GSD_URL`, `GSD_USER`, and `GSD_TOKEN` will define the server endpoint, authentication, and current sync token.
* **Caching**: `GSD_CACHE` will dictate where the CLI stores a local, temporary mirror of the user's projects and labels (fetched via `/api/query`). If unset, it can default to an ephemeral or standard temp location.

### 2. The Query Compiler (`cli/query_compiler.py`)
A 1:1 Python port of `query-compiler.js`. 
* **Lexer**: Tokenizes input strings (e.g., `#work & due:today` into `PROJECT`, `OPERATOR`, `KEY_VALUE`).
* **Parser**: Recursive descent parser generating an Abstract Syntax Tree (AST).
* **Generator**: Compiles the AST into safe SQLite `WHERE` clauses for the backend `/api/query` fallback mechanism.

### 3. The NLP Engine (`cli/nlp_processor.py`)
Instead of porting the minified `smartdate.js` line-by-line, the Python CLI uses mature libraries (`dateparser`, `python-dateutil`) to recreate the *behavior*.
* **Strictly Test-Driven**: Development is anchored by `tests/test_cli_nlp.py`, a direct port of the original TypeScript test suite. 
* **Pipeline**:
  1. Regex extractors strip Priority (`p1`), Projects (`#`), and Labels (`@`).
  2. Recurrence regex engine extracts standard intents (`every [interval] [freq]`).
  3. Residual text is passed to `dateparser` to resolve `due_date`.
  4. `dateutil.rrule` generates standard iCal `RRULE` strings.

---

## Implementation Phases

### Phase 1: Foundation & API Client
**Goal**: Establish the scaffolding, configuration, and network communication.
1. Update `requirements.txt` to include CLI dependencies: `dateparser`, `python-dateutil`, `requests`, `click` or standard `argparse`.
2. Create `cli/config.py`: Handles parsing `GSD_URL`, `GSD_USER`, `GSD_TOKEN`, and `GSD_CACHE` from `os.environ`.
3. Create `cli/api_client.py`:
   - `login()`: Retrieves user UUID utilizing the env variables.
   - `fetch_metadata()`: Runs raw SQL via `/api/query` to get all projects and labels, caching them locally based on `GSD_CACHE`.
   - `sync_commands(commands)`: Wraps the `/api/sync` payload generator, mimicking `execute_gsd_sync_commands` from the MCP server.

### Phase 2: The Query Compiler (Python Port)
**Goal**: Enable complex filtering from the terminal.
1. Create `cli/query_compiler.py`.
2. Port the JS Lexer (Tokens: `OPERATOR`, `KEY_VALUE`, `PROJECT`, `KEYWORD`).
3. Port the JS Parser (Recursive descent generating the AST).
4. Port the SQL Generator (Translating AST to SQLite WHERE clauses).
5. Implement the **`gsd ls`** command:
   - Example: `gsd ls "#work & due:today"`
   - Output format: Highly compact, terminal-friendly, `todo.txt` style. UUIDs truncated to 8 chars. No ANSI colors initially for max compatibility.

### Phase 3: The NLP Processor (Test-Driven)
**Goal**: Enable frictionless, natural language task entry.
1. Create `tests/test_cli_nlp.py` (already drafted) based on the original TypeScript suite.
2. Create `cli/nlp_processor.py`.
3. Implement `extract_recurrence_intent()` to match JS logic (`every X days`, `every! 3w`).
4. Implement `generate_rrule()` using `dateutil.rrule`.
5. Implement `parse()`: 
   - Extract `p[1-4]`.
   - Extract `#project_name` and `@label_name` (matching against local cache).
   - Use `dateparser` for the remaining date text.
6. Run `pytest tests/test_cli_nlp.py` until the Python implementation achieves 100% parity with the legacy JS tests.
7. Implement the **`gsd add`** command:
   - Example: `gsd add "Buy milk #groceries p2 due tomorrow"`
   - Uses the parsed NLP dictionary to generate an `item_add` sync command.

### Phase 4: Operations & Polish
**Goal**: Complete the core CLI CRUD loop.
1. Implement **`gsd do <short-uuid>`**: Translates to an `item_complete` sync command.
2. Implement **`gsd undo <short-uuid>`**: Translates to an `item_uncomplete` sync command.
3. Implement **`gsd rm <short-uuid>`**: Translates to an `item_delete` sync command.
4. **Formatting & UX**: Ensure outputs gracefully handle missing server connections and sync token tracking to minimize payload sizes on repeated commands.
