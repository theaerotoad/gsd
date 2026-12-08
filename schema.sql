-- Projects: The top-level containers
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color INTEGER,
    view_style TEXT DEFAULT 'list',
    is_shared INTEGER DEFAULT 0,
    is_favorite INTEGER DEFAULT 0,
    inbox_project INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0,
    parent_id TEXT,
    child_order INTEGER DEFAULT 0,
    added_by_uid TEXT,
    FOREIGN KEY(parent_id) REFERENCES projects(id)
);

-- Sections: Kanban columns within projects
CREATE TABLE IF NOT EXISTS sections (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    section_order INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0,
    FOREIGN KEY(project_id) REFERENCES projects(id)
);

-- Items: The Tasks
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    description TEXT,
    project_id TEXT,
    section_id TEXT,
    parent_id TEXT,
    child_order INTEGER DEFAULT 0,
    priority INTEGER DEFAULT 4,
    
    checked INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0,
    is_archived INTEGER DEFAULT 0, -- NEW: Hides completed tasks from main view
    
    due_date TEXT,
    due_string TEXT,
    rrule TEXT,
    
    added_by_uid TEXT,
    assigned_by_uid TEXT,
    responsible_uid TEXT,
    sync_id TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT, -- NEW: Timestamp when checked became 1
    
    FOREIGN KEY(project_id) REFERENCES projects(id),
    FOREIGN KEY(section_id) REFERENCES sections(id),
    FOREIGN KEY(parent_id) REFERENCES items(id)
);

-- Labels: Contexts
CREATE TABLE IF NOT EXISTS labels (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color INTEGER,
    item_order INTEGER DEFAULT 0,
    is_favorite INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0,
    added_by_uid TEXT
);

-- Item <-> Label Join Table
CREATE TABLE IF NOT EXISTS item_labels (
    item_id TEXT NOT NULL,
    label_id TEXT NOT NULL,
    PRIMARY KEY (item_id, label_id),
    FOREIGN KEY(item_id) REFERENCES items(id),
    FOREIGN KEY(label_id) REFERENCES labels(id)
);

-- Saved Filters: Custom Views
CREATE TABLE IF NOT EXISTS saved_filters (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    query TEXT NOT NULL,
    color INTEGER DEFAULT 48,
    item_order INTEGER DEFAULT 0,
    is_favorite INTEGER DEFAULT 0,
    is_deleted INTEGER DEFAULT 0
);

-- Server-Side Specific Tables

CREATE TABLE IF NOT EXISTS transaction_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cmd_uuid TEXT NOT NULL UNIQUE,
    table_affected TEXT NOT NULL,
    row_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    server_timestamp TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    email TEXT
);

CREATE TABLE IF NOT EXISTS collaborators (
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    role TEXT DEFAULT 'reader',
    PRIMARY KEY (user_id, project_id),
    FOREIGN KEY(user_id) REFERENCES users(id),
    FOREIGN KEY(project_id) REFERENCES projects(id)
);

-- Per-user sidebar ordering of projects. Hierarchy (parent_id) stays shared;
-- sibling ORDER is a personal view preference so one user's drag never
-- rearranges another user's sidebar.
CREATE TABLE IF NOT EXISTS project_view_orders (
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    sort_key REAL NOT NULL,
    updated_at TEXT,
    PRIMARY KEY (user_id, project_id)
);