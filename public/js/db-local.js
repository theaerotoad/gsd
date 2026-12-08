import CONFIG from './config.js';

class DBLocal extends EventTarget {
    constructor() {
        super();
        this.promiser = null;
        this.isEphemeral = false; // Flag to track if data persists on refresh
    }

    log(msg) {
        // Since we patched console.log in app.js, this will display on screen
        console.log(`[DB] ${msg}`);
    }

    async init() {
        this.dispatchEvent(new CustomEvent('initializing'));

        if (typeof window.sqlite3Worker1Promiser !== 'function') throw new Error("sqlite3Worker1Promiser missing");

        this.promiser = await new Promise((resolve) => {
            const _promiser = window.sqlite3Worker1Promiser({
                onready: () => resolve(_promiser),
                worker: () => new Worker("vendor/sqlite3-worker1.js")
            });
        });

        await this._openWithFallback();
        await this._ensureSchema();
    }

    async _openWithFallback() {
        // Mode 1: OPFS (Fastest, but strict security requirements)
        try {
            const isSecure = window.location.protocol === 'https:' || 
                             window.location.hostname === 'localhost' || 
                             window.location.hostname === '127.0.0.1';

            if (!isSecure) {
                throw new Error("Insecure Context (LAN/HTTP) - Skipping OPFS");
            }

            await this.promiser('open', { filename: CONFIG.DB_NAME, vfs: 'opfs' });
            this.log(`Storage: OPFS (Persistent / Fast).`);
            return;
        } catch (e) {
            console.warn("DB: OPFS unavailable, trying fallback.", e);
        }

        // Mode 2: IndexedDB (kvvfs)
        try {
            await this.promiser('open', { filename: CONFIG.DB_NAME, vfs: 'kvvfs' });
            this.log(`Storage: IndexedDB (Persistent).`);
            return;
        } catch (e) {
            console.warn("DB: IndexedDB unavailable, trying fallback.", e);
        }

        // Mode 3: Memory (Transient)
        try {
            await this.promiser('open', { filename: ':memory:' });
            this.isEphemeral = true;
            this.log(`WARNING: Storage is Memory ONLY. Data lost on refresh.`);
        } catch (e) {
            this.log(`CRITICAL: Could not open any database mode.`);
        }
    }

    async _ensureSchema() {
        try {
            // Basic Check: If 'items' table missing, run full schema
            const res = await this.queryOne("SELECT count(*) as c FROM sqlite_master WHERE type='table' AND name='items'");
            if (!res || res.c === 0) {
                const response = await fetch(CONFIG.API_SCHEMA);
                if (!response.ok) throw new Error("Schema fetch failed");
                const schemaSql = await response.text();
                await this.exec(schemaSql);
                await this._createClientTables();
                return;
            }

            // --- MIGRATIONS ---
            
            // Phase 1: Projects (Parent/Child/Owner)
            const pCols = await this.queryOne("SELECT count(*) as c FROM pragma_table_info('projects') WHERE name='parent_id'");
            if (pCols && pCols.c === 0) {
                this.log("Migrating: Projects schema...");
                await this.exec("ALTER TABLE projects ADD COLUMN parent_id TEXT");
                await this.exec("ALTER TABLE projects ADD COLUMN child_order INTEGER DEFAULT 0");
                await this.exec("ALTER TABLE projects ADD COLUMN added_by_uid TEXT");
            }
            
            // Phase 2: Items (Recurrence, Archival)
            const iCols = await this.queryOne("SELECT count(*) as c FROM pragma_table_info('items') WHERE name='rrule'");
            if (iCols && iCols.c === 0) {
                await this.exec("ALTER TABLE items ADD COLUMN rrule TEXT");
                await this.exec("ALTER TABLE items ADD COLUMN parent_id TEXT");
                await this.exec("ALTER TABLE items ADD COLUMN child_order INTEGER DEFAULT 0");
            }

            const iArch = await this.queryOne("SELECT count(*) as c FROM pragma_table_info('items') WHERE name='completed_at'");
            if (iArch && iArch.c === 0) {
                 this.log("Migrating: Adding completed_at/is_archived");
                 await this.exec("ALTER TABLE items ADD COLUMN completed_at TEXT");
                 await this.exec("ALTER TABLE items ADD COLUMN is_archived INTEGER DEFAULT 0");
            }

            const iUpd = await this.queryOne("SELECT count(*) as c FROM pragma_table_info('items') WHERE name='updated_at'");
            if (iUpd && iUpd.c === 0) {
                 this.log("Migrating: Adding updated_at for LWW");
                 await this.exec("ALTER TABLE items ADD COLUMN updated_at TEXT");
            }

            // Phase 3: Saved Filters
            const fTable = await this.queryOne("SELECT count(*) as c FROM sqlite_master WHERE type='table' AND name='saved_filters'");
            if (!fTable || fTable.c === 0) {
                 this.log("Migrating: Creating saved_filters table");
                 await this.exec(`
                    CREATE TABLE IF NOT EXISTS saved_filters (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        query TEXT NOT NULL,
                        color INTEGER DEFAULT 48,
                        item_order INTEGER DEFAULT 0,
                        is_favorite INTEGER DEFAULT 0,
                        is_deleted INTEGER DEFAULT 0
                    )
                 `);
            }
            
            // Phase 4: Label Ordering
            const lCols = await this.queryOne("SELECT count(*) as c FROM pragma_table_info('labels') WHERE name='item_order'");
            if (lCols && lCols.c === 0) {
                 this.log("Migrating: Adding item_order to labels");
                 await this.exec("ALTER TABLE labels ADD COLUMN item_order INTEGER DEFAULT 0");
            }

            // Phase 4b: Label Ownership (per-user scoping)
            const lOwn = await this.queryOne("SELECT count(*) as c FROM pragma_table_info('labels') WHERE name='added_by_uid'");
            if (lOwn && lOwn.c === 0) {
                 this.log("Migrating: Adding added_by_uid to labels");
                 await this.exec("ALTER TABLE labels ADD COLUMN added_by_uid TEXT");
            }

            await this._createClientTables();

        } catch (err) {
            console.error("Schema Assurance Failed:", err);
        }
    }

    async _createClientTables() {
        await this.exec(`
            CREATE TABLE IF NOT EXISTS sync_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uuid TEXT NOT NULL UNIQUE,
                command_type TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
        `);
        // Per-user sidebar ordering (personal view preference; hierarchy stays
        // shared via projects.parent_id). Populated from full-sync payloads.
        await this.exec(`
            CREATE TABLE IF NOT EXISTS project_view_orders (
                user_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                sort_key REAL NOT NULL,
                updated_at TEXT,
                PRIMARY KEY (user_id, project_id)
            );
        `);
    }

    async seedData() {
        const uid = localStorage.getItem('user_id');

        // 1. Ensure Inbox Exists
        await this.exec("INSERT OR IGNORE INTO projects (id, name, color, inbox_project, added_by_uid, is_deleted) VALUES (?, 'Inbox', 48, 1, ?, 0)", 
            [CONFIG.INBOX_PROJECT_ID, uid]);

        // 2. Migration: Move orphans to Inbox and inform the server
        const orphans = await this.query("SELECT id FROM items WHERE project_id IS NULL AND is_deleted = 0");
        if (orphans.length > 0) {
            for (const o of orphans) {
                const uuidStr = 'mig-' + Date.now() + Math.floor(Math.random()*1000);
                const payload = {
                    type: 'item_update',
                    uuid: uuidStr,
                    temp_id: o.id,
                    args: { id: o.id, project_id: CONFIG.INBOX_PROJECT_ID },
                    created_at: new Date().toISOString()
                };
                await this.exec("INSERT INTO sync_queue (uuid, command_type, payload, status) VALUES (?, ?, ?, 'pending')", [uuidStr, 'item_update', JSON.stringify(payload)]);
                await this.exec(`UPDATE items SET project_id = ? WHERE id = ?`, [CONFIG.INBOX_PROJECT_ID, o.id]);
            }
        }

        // 3. Default Projects (if empty)
        const pCount = await this.queryOne("SELECT count(*) as c FROM projects WHERE is_deleted = 0 AND inbox_project = 0");
        if (pCount.c === 0) {
            // Create default projects
            await this.exec("INSERT OR IGNORE INTO projects (id, name, color, added_by_uid) VALUES (?, 'Personal', 48, ?)", 
                ["00000000-0000-0000-0000-000000000001", uid]);
            await this.exec("INSERT OR IGNORE INTO projects (id, name, color, added_by_uid) VALUES (?, 'Work', 49, ?)", 
                ["00000000-0000-0000-0000-000000000002", uid]);
        }

        // 4. Default Labels (if empty)
        const lCount = await this.queryOne("SELECT count(*) as c FROM labels WHERE is_deleted = 0");
        if (lCount.c === 0) {
            await this.exec("INSERT OR IGNORE INTO labels (id, name, color) VALUES (?, 'calls', 30)", ["00000000-0000-0000-0000-000000000010"]);
            await this.exec("INSERT OR IGNORE INTO labels (id, name, color) VALUES (?, 'errands', 31)", ["00000000-0000-0000-0000-000000000011"]);
            await this.exec("INSERT OR IGNORE INTO labels (id, name, color) VALUES (?, 'urgent', 32)", ["00000000-0000-0000-0000-000000000012"]);
        }
    }

    async exec(sql, bind = []) {
        if (!this.promiser) throw new Error("DB not ready");
        try {
            const res = await this.promiser('exec', { sql, bind, rowMode: 'object', returnValue: 'resultRows' });
            return res.result.resultRows || [];
        } catch (err) {
            // UNWRAP WORKER ERROR: The worker returns { type: 'error', result: { message: '...' } }
            let msg = "Unknown DB Error";
            if (err.result && err.result.message) msg = err.result.message;
            else if (err.message) msg = err.message;
            
            console.error(`SQL Failed: ${sql}`, err);
            throw new Error(`DB Error: ${msg}`);
        }
    }

    async query(sql, bind = []) { return await this.exec(sql, bind); }
    async queryOne(sql, bind = []) { const r = await this.exec(sql, bind); return r[0] || null; }
    async run(sql, bind = []) { await this.exec(sql, bind); }
}

export default new DBLocal();