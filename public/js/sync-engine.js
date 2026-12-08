import dbLocal from './db-local.js';
import CONFIG from './config.js';
import recurrence from './recurrence.js';

class SyncEngine extends EventTarget {
    constructor() {
        super();
        this.isSyncing = false;
        this.pendingPush = false;
        this.networkStatus = navigator.onLine ? 'online' : 'offline';
        try {
            this.syncToken = parseInt(localStorage.getItem('sync_token') || '0');
        } catch (e) {
            console.warn("localStorage read failed", e);
            this.syncToken = 0;
        }
        
        // SSE & Backoff State
        this.eventSource = null;
        this.reconnectTimer = null;
        this.backoffDelay = 1000; // Start with 1s
        this.maxBackoff = 60000;  // Max 60s
        
        window.addEventListener('online', () => this.handleNetworkChange(true));
        window.addEventListener('offline', () => this.handleNetworkChange(false));
        window.addEventListener('storage', (e) => {
            if (e.key === 'sync_token') {
                const newToken = parseInt(e.newValue || '0');
                if (newToken > this.syncToken) {
                    this.syncToken = newToken;
                }
            }
        });
    }

    log(msg) { 
        dbLocal.log(`[Sync] ${msg}`); 
    }

    async init() {
        try {
            const res = await dbLocal.queryOne("SELECT count(*) as c FROM items");
            const itemCount = res ? res.c : 0;

            if ((dbLocal.isEphemeral || itemCount === 0) && this.syncToken > 0) {
                this.log("Detected empty/ephemeral DB with high token. Resetting to 0 (Full Sync).");
                this.syncToken = 0;
                try { localStorage.setItem('sync_token', '0'); } catch(e){}
            }
            
            // Initial Sync (Soft Fail)
            try {
                await this.pushSync();
            } catch (err) {
                console.warn("Initial sync failed (Offline?), continuing...", err);
            }
            
            this.connectSSE();

        } catch (e) {
            console.error("Sync Init Error:", e);
        }
    }

    handleNetworkChange(isOnline) {
        this.networkStatus = isOnline ? 'online' : 'offline';
        this.log(`Network changed: ${this.networkStatus}`);
        
        if (isOnline) {
            this.forceReconnect();
        } else {
            this.closeSSE();
            this.dispatchEvent(new CustomEvent('status-change', { detail: { status: 'offline' } }));
        }
    }

    // --- SSE & REALTIME LOGIC ---

    connectSSE() {
        if (!navigator.onLine) return;
        if (this.eventSource) this.closeSSE();

        this.log(`Connecting SSE (Backoff: ${this.backoffDelay}ms)...`);
        
        this.eventSource = new EventSource('api/events');

        this.eventSource.onopen = () => {
            this.log("SSE Connected.");
            this.backoffDelay = 1000; // Reset backoff on success
            
            // Reconnect Jitter: Delay the initial push by 0-2500ms to prevent 
            // a "Thundering Herd" SQLite lock when the server restarts
            const jitterMs = Math.floor(Math.random() * 2500);
            setTimeout(() => this.pushSync(), jitterMs);
            
            this.dispatchEvent(new CustomEvent('status-change', { detail: { status: 'sse-connected' } }));
        };

        this.eventSource.onmessage = (e) => {
            if (e.data === 'ping') {
                // Heartbeat - kept alive
            } else if (e.data === 'update') {
                this.log("Received remote update signal.");
                this.pushSync();
            } else if (e.data === 'connected') {
                // Initial handshake
            }
        };

        this.eventSource.onerror = (e) => {
            // EventSource doesn't give details on error, usually connection reset or timeout
            this.log("SSE Disconnected.");
            this.closeSSE(); 
            
            this.dispatchEvent(new CustomEvent('status-change', { detail: { status: 'reconnecting' } }));
            
            if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
            this.reconnectTimer = setTimeout(() => {
                this.connectSSE();
            }, this.backoffDelay);

            // Exponential Backoff
            this.backoffDelay = Math.min(this.backoffDelay * 1.5, this.maxBackoff);
        };
    }

    closeSSE() {
        if (this.eventSource) {
            this.eventSource.close();
            this.eventSource = null;
        }
        if (this.reconnectTimer) {
            clearTimeout(this.reconnectTimer);
            this.reconnectTimer = null;
        }
    }

    forceReconnect() {
        this.log("Forcing Reconnect...");
        this.backoffDelay = 500; // Fast retry
        this.closeSSE();
        this.pushSync(); // Attempt immediate data fetch
        this.connectSSE();
    }

    // --- STANDARD SYNC LOGIC ---

    generateUUID() {
        if (typeof crypto !== 'undefined' && crypto.randomUUID) {
            return crypto.randomUUID();
        }
        return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function(c) {
            var r = Math.random() * 16 | 0, v = c == 'x' ? r : (r & 0x3 | 0x8);
            return v.toString(16);
        });
    }

    async queueCommand(type, args, options = {}) {
        this.log(`Queueing command: ${type}`);
        const shouldEmit = options.emit !== false;
        
        // --- AUTO-ORDER LOGIC ---
        // Ensure new items are added to the bottom of the list
        if (type === 'item_add' && args.child_order === undefined) {
            try {
                let sql = "SELECT MAX(child_order) as max_ord FROM items WHERE is_deleted = 0";
                let params = [];
                
                if (args.project_id) {
                    sql += " AND project_id = ?";
                    params.push(args.project_id);
                } else {
                    sql += " AND project_id IS NULL";
                }

                if (args.parent_id) {
                    sql += " AND parent_id = ?";
                    params.push(args.parent_id);
                } else {
                    sql += " AND parent_id IS NULL";
                }

                const res = await dbLocal.queryOne(sql, params);
                const max = (res && res.max_ord !== null) ? res.max_ord : 0;
                // Increment by a reasonable step (e.g. 1) to put it at the end
                args.child_order = max + 1;
            } catch (e) {
                console.warn("Failed to calculate child_order", e);
                args.child_order = 0; // Fallback
            }
        }

        // --- INTERCEPT: Recurrence on Completion ---
        if (type === 'item_complete') {
            const item = await dbLocal.queryOne("SELECT * FROM items WHERE id = ?", [args.id]);
            if (item && item.rrule) {
                const nextDate = recurrence.getNextDate(item.rrule, item.due_string, item.due_date);
                if (nextDate) {
                    this.log(`Recurrence Triggered. Next: ${nextDate}`);
                    const lbls = await dbLocal.query("SELECT label_id FROM item_labels WHERE item_id = ?", [item.id]);
                    const labelIds = lbls.map(l => l.label_id);

                    await this.queueCommand('item_add', {
                        content: item.content,
                        project_id: item.project_id,
                        section_id: item.section_id,
                        parent_id: item.parent_id,
                        priority: item.priority,
                        due_date: nextDate,
                        due_string: item.due_string,
                        rrule: item.rrule,
                        label_ids: labelIds
                    }, options); // Inherit options
                }
            }
        }
        
        // --- INTERCEPT: Undo Recurrence on Uncheck ---
        if (type === 'item_uncomplete') {
            const item = await dbLocal.queryOne("SELECT * FROM items WHERE id = ?", [args.id]);
            if (item && item.rrule) {
                // Find the spawned active copy (same content, rrule, and project)
                let querySql = "SELECT id FROM items WHERE content = ? AND rrule = ? AND checked = 0 AND is_deleted = 0";
                let queryParams = [item.content, item.rrule];
                
                if (item.project_id) {
                    querySql += " AND project_id = ?";
                    queryParams.push(item.project_id);
                } else {
                    querySql += " AND project_id IS NULL";
                }

                // Add time-bound safety check: the spawned task must have been created 
                // within 5 seconds of the original task's completion time.
                if (item.completed_at) {
                    querySql += " AND abs(strftime('%s', created_at) - strftime('%s', ?)) < 5";
                    queryParams.push(item.completed_at);
                }
                
                querySql += " ORDER BY created_at DESC LIMIT 1";
                
                const spawned = await dbLocal.queryOne(querySql, queryParams);
                if (spawned) {
                    this.log(`Recurrence Undo: Removing spawned copy ${spawned.id}`);
                    await this.queueCommand('item_delete', { id: spawned.id }, options);
                }
            }
        }
        
        // --- INTERCEPT: Divergence Check (UPWARDS) ---
        if (type === 'item_update' && args.id && args.project_id !== undefined) {
            const currentItem = await dbLocal.queryOne("SELECT * FROM items WHERE id = ?", [args.id]);
            if (currentItem && args.project_id !== currentItem.project_id) {
                if (currentItem.parent_id) {
                    const parent = await dbLocal.queryOne("SELECT project_id FROM items WHERE id = ?", [currentItem.parent_id]);
                    if (parent && parent.project_id !== args.project_id) {
                        args.parent_id = null; 
                        this.log(`Divergence detected: Detaching ${args.id} from parent due to project change.`);
                    }
                }
            }
        }

        const cmdUuid = this.generateUUID();
        const entityId = args.id || this.generateUUID(); 
        
        const commandArgs = { ...args, id: entityId };

        // --- INTERCEPT: Boolean Null Coercion ---
        const boolFields = ['inbox_project', 'is_deleted', 'is_archived', 'is_shared', 'is_favorite', 'checked'];
        for (const k of boolFields) {
            if (k in commandArgs && (commandArgs[k] === null || commandArgs[k] === false || commandArgs[k] === '0')) {
                commandArgs[k] = 0;
            }
        }

        const payload = {
            type: type,
            uuid: cmdUuid,
            temp_id: entityId,
            args: commandArgs,
            created_at: new Date().toISOString()
        };

        try {
            await dbLocal.run(
                "INSERT INTO sync_queue (uuid, command_type, payload, status) VALUES (?, ?, ?, 'pending')",
                [cmdUuid, type, JSON.stringify(payload)]
            );
            
            await this._applyOptimistic(type, commandArgs);
            
            // --- INTERCEPT: Cascade Check (DOWNWARDS) ---
            if (type === 'item_update' && args.id && args.project_id !== undefined) {
                const children = await dbLocal.query("SELECT id FROM items WHERE parent_id = ?", [args.id]);
                if (children.length > 0) {
                    this.log(`Cascading project update to ${children.length} children.`);
                    for (const child of children) {
                        await this.queueCommand('item_update', {
                            id: child.id,
                            project_id: args.project_id
                        }, options); // Inherit options
                    }
                }
            }
            
            this.log(`Command queued & applied optimistically`);
            
            if (shouldEmit) {
                this.dispatchEvent(new CustomEvent('database-updated'));
                this.pushSync(); 
            }
            return entityId;
        } catch (e) {
            this.log(`ERROR Queueing: ${e.message}`);
            console.error(e);
            throw e;
        }
    }

    async _applyOptimistic(type, args) {
        try {
            const uid = localStorage.getItem('user_id');

            // --- PROJECTS ---
            if (type === 'project_add') {
                await dbLocal.run(
                    "INSERT INTO projects (id, name, color, parent_id, child_order, is_shared, inbox_project, is_deleted) VALUES (?, ?, ?, ?, ?, 0, ?, 0)",
                    [args.id, args.name, args.color, args.parent_id || null, args.child_order || 0, args.inbox_project || 0]
                );
            } else if (type === 'project_update') {
                const fields = []; const vals = [];
                for(const k of ['name','color','parent_id','child_order','is_shared','is_favorite', 'inbox_project']) {
                    if (k in args) { fields.push(`${k}=?`); vals.push(args[k]); }
                }
                if(fields.length) {
                    vals.push(args.id);
                    await dbLocal.run(`UPDATE projects SET ${fields.join(',')} WHERE id=?`, vals);
                }
            } else if (type === 'project_delete') {
                await dbLocal.run("UPDATE projects SET is_deleted=1 WHERE id=?", [args.id]);
                await dbLocal.run("UPDATE items SET is_deleted=1 WHERE project_id=?", [args.id]);
            } else if (type === 'project_share') {
                await dbLocal.run("UPDATE projects SET is_shared=1 WHERE id=?", [args.id]);
            } else if (type === 'project_reorder') {
                // Per-user personal ordering: write only MY rows locally.
                const nowIso = new Date().toISOString();
                let orders = args.orders;
                if (!orders && args.project_id && args.sort_key !== undefined) {
                    orders = [{ project_id: args.project_id, sort_key: args.sort_key }];
                }
                for (const o of (orders || [])) {
                    await dbLocal.run(
                        `INSERT INTO project_view_orders (user_id, project_id, sort_key, updated_at)
                         VALUES (?, ?, ?, ?)
                         ON CONFLICT(user_id, project_id) DO UPDATE SET sort_key = excluded.sort_key, updated_at = excluded.updated_at`,
                        [uid, o.project_id, o.sort_key, nowIso]
                    );
                }
            
            // --- LABELS ---
            } else if (type === 'label_add') {
                await dbLocal.run("INSERT INTO labels (id, name, color, is_deleted) VALUES (?, ?, ?, 0)", 
                    [args.id, args.name, args.color]);
            } else if (type === 'label_update') {
                 const fields = []; const vals = [];
                 for(const k of ['name', 'color', 'item_order']) {
                     if (k in args) { fields.push(`${k}=?`); vals.push(args[k]); }
                 }
                 if(fields.length) {
                     vals.push(args.id);
                     await dbLocal.run(`UPDATE labels SET ${fields.join(',')} WHERE id=?`, vals);
                 }
            } else if (type === 'label_delete') {
                await dbLocal.run("UPDATE labels SET is_deleted=1 WHERE id=?", [args.id]);
                await dbLocal.run("DELETE FROM item_labels WHERE label_id=?", [args.id]);

            // --- SAVED FILTERS ---
            } else if (type === 'filter_add') {
                await dbLocal.run(
                    "INSERT INTO saved_filters (id, user_id, name, query, color, item_order, is_deleted) VALUES (?, ?, ?, ?, ?, ?, 0)",
                    [args.id, uid, args.name, args.query, args.color || 48, args.item_order || 0]
                );
            } else if (type === 'filter_update') {
                const fields = []; const vals = [];
                for(const k of ['name', 'query', 'color', 'item_order']) {
                    if (k in args) { fields.push(`${k}=?`); vals.push(args[k]); }
                }
                if(fields.length) {
                    vals.push(args.id);
                    await dbLocal.run(`UPDATE saved_filters SET ${fields.join(',')} WHERE id=?`, vals);
                }
            } else if (type === 'filter_delete') {
                await dbLocal.run("UPDATE saved_filters SET is_deleted=1 WHERE id=?", [args.id]);

            // --- ITEMS ---
            } else if (type === 'item_add') {
                const now = new Date().toISOString();
                await dbLocal.run(
                    `INSERT INTO items (id, content, project_id, priority, due_date, due_string, rrule, checked, is_deleted, created_at, child_order, parent_id, is_archived) 
                     VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, 0)`,
                    [args.id, args.content, args.project_id || null, args.priority || 4, args.due_date, args.due_string, args.rrule, now, args.child_order||0, args.parent_id]
                );
                if(args.label_ids) {
                    for(const lid of args.label_ids) await dbLocal.run("INSERT INTO item_labels (item_id, label_id) VALUES (?, ?)", [args.id, lid]);
                }
            } else if (type === 'item_update') {
                const allowed = ['content', 'due_date', 'priority', 'project_id', 'parent_id', 'child_order', 'checked', 'is_deleted', 'is_archived', 'completed_at'];
                const fields = []; const vals = [];
                for(const k of Object.keys(args)) {
                    if(allowed.includes(k)) { fields.push(`${k}=?`); vals.push(args[k]); }
                }
                if(fields.length) { vals.push(args.id); await dbLocal.run(`UPDATE items SET ${fields.join(',')} WHERE id=?`, vals); }
                if(args.label_ids) {
                    await dbLocal.run("DELETE FROM item_labels WHERE item_id=?", [args.id]);
                    for(const lid of args.label_ids) await dbLocal.run("INSERT INTO item_labels (item_id, label_id) VALUES (?, ?)", [args.id, lid]);
                }
            } else if (type === 'item_delete') {
                await dbLocal.run("UPDATE items SET is_deleted=1 WHERE id=?", [args.id]);
            } else if (type === 'item_complete') {
                const now = new Date().toISOString();
                await dbLocal.run("UPDATE items SET checked=1, completed_at=? WHERE id=?", [now, args.id]);
            } else if (type === 'item_uncomplete') {
                await dbLocal.run("UPDATE items SET checked=0, completed_at=NULL WHERE id=?", [args.id]);
            } else if (type === 'item_archive') {
                await dbLocal.run("UPDATE items SET is_archived=1 WHERE id=?", [args.id]);
            }

        } catch(e) { console.error("Optimistic error", e); }
    }

    async resetAndHydrate() {
        this.log("Initiating Force Full Sync (Wipe & Hydrate)...");
        
        // Wipe local tables
        await dbLocal.run("DELETE FROM items");
        await dbLocal.run("DELETE FROM projects");
        await dbLocal.run("DELETE FROM labels");
        await dbLocal.run("DELETE FROM item_labels");
        await dbLocal.run("DELETE FROM saved_filters");
        await dbLocal.run("DELETE FROM sync_queue");
        
        // Reset Token
        this.syncToken = 0;
        try { localStorage.setItem('sync_token', '0'); } catch(e){}
        
        // Re-seed default inbox
        await dbLocal.seedData();

        // Trigger sync
        this.pushSync();
    }

    async pushSync() {
        if (this.isSyncing) {
            this.pendingPush = true; // Queue a follow-up push
            return;
        }
        if (!dbLocal.promiser) return;

        const userId = localStorage.getItem('user_id');
        if (!userId || !navigator.onLine) {
            this.dispatchEvent(new CustomEvent('status-change', { detail: { status: 'offline' } }));
            return;
        }

        const isHydrating = this.syncToken === 0;
        this.dispatchEvent(new CustomEvent('status-change', { detail: { status: isHydrating ? 'hydrating' : 'syncing' } }));

        try {
            this.isSyncing = true;

            const queue = await dbLocal.query("SELECT * FROM sync_queue WHERE status='pending' LIMIT 50");
            const commands = queue.map(r => JSON.parse(r.payload));

            if (commands.length > 0) {
                this.log(`Pushing ${commands.length} commands...`);
            }

            if (isHydrating) {
                this.dispatchEvent(new CustomEvent('sync-progress', { 
                    detail: { phase: 'fetching', message: 'Downloading data from server (this may take a moment)...' } 
                }));
            }

            const response = await fetch(CONFIG.API_SYNC, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ 
                    sync_token: this.syncToken, 
                    user_id: userId, 
                    commands: commands 
                })
            }).catch(e => {
                throw new Error(`Network Request Failed: ${e.message}`);
            });

            if (!response.ok) throw new Error(`Sync failed: ${response.status} ${response.statusText}`);
            
            const res = await response.json();

            if (res.processed && res.processed.length) {
                const holders = res.processed.map(()=>'?').join(',');
                await dbLocal.run(`DELETE FROM sync_queue WHERE uuid IN (${holders})`, res.processed);
            }

            let changed = false;
            let upsertErrors = 0;
            
            // Safer Upsert that doesn't blindly trust server schema
            const upsert = async (table, data) => {
                try {
                    // Skip upsert if we have pending local changes for this entity
                    if (data.id) {
                        const pending = await dbLocal.query("SELECT count(*) as c FROM sync_queue WHERE status='pending' AND (payload LIKE ? OR payload LIKE ?)", [`%"id":"${data.id}"%`, `%"temp_id":"${data.id}"%`]);
                        if (pending && pending.length > 0 && pending[0].c > 0) {
                            this.log(`Skipping upsert for ${data.id} - pending local changes exist.`);
                            return;
                        }
                    }

                    // Strip server-only tracking columns (but keep label ownership:
                    // labels are now per-user scoped via added_by_uid)
                    if (table !== 'labels') delete data.added_by_uid;
                    delete data.section_id;

                    // --- INTERCEPT: Boolean Null Coercion ---
                    const boolFields = ['inbox_project', 'is_deleted', 'is_archived', 'is_shared', 'is_favorite', 'checked'];
                    for (const k of boolFields) {
                        if (k in data && (data[k] === null || data[k] === false || data[k] === '0')) {
                            data[k] = 0;
                        }
                    }
                    
                    // Dynamically filter data against actual local schema to prevent crashes
                    const tableInfo = await dbLocal.query(`PRAGMA table_info(${table})`);
                    const validCols = tableInfo.map(c => c.name);
                    for (const k of Object.keys(data)) {
                        if (!validCols.includes(k)) {
                            delete data[k];
                        }
                    }
                    
                    const cols = Object.keys(data).join(',');
                    const holders = Object.keys(data).map(()=>'?').join(',');
                    await dbLocal.run(`INSERT OR REPLACE INTO ${table} (${cols}) VALUES (${holders})`, Object.values(data));
                } catch (sqlErr) {
                    upsertErrors++;
                    console.error(`Upsert Failed for ${table}. Likely schema mismatch.`, sqlErr, data);
                    // Swallow error so other items continue processing
                }
            };

            const totalOperations = (res.updates || []).length + (res.deletes || []).length;
            let processedOperations = 0;
            const reportProgress = () => {
                processedOperations++;
                // Emit progress event every 10 operations to limit UI thrashing, and on the very last item.
                if (processedOperations % 10 === 0 || processedOperations === totalOperations) {
                    this.dispatchEvent(new CustomEvent('sync-progress', { 
                        detail: { current: processedOperations, total: totalOperations } 
                    }));
                }
            };

            for (const item of (res.updates || [])) {
                reportProgress();
                changed = true;
                const type = item.type; delete item.type;
                if (type === 'item') {
                    const lids = item.label_ids || []; delete item.label_ids;
                    await upsert('items', item);
                    await dbLocal.run("DELETE FROM item_labels WHERE item_id=?", [item.id]);
                    for(const l of lids) await dbLocal.run("INSERT INTO item_labels (item_id, label_id) VALUES (?, ?)", [item.id, l]);
                } else if (type === 'project') {
                    await upsert('projects', item);
                } else if (type === 'label') {
                    await upsert('labels', item);
                } else if (type === 'saved_filter') {
                    await upsert('saved_filters', item);
                }
            }

            for (const del of (res.deletes || [])) {
                reportProgress();
                changed = true;
                
                // Safeguard against invalid server deletes of system folders
                if (del.id && typeof del.id === 'string' && del.id.startsWith('00000000-0000-0000-0000-')) {
                    this.log(`Ignoring server delete for system entity: ${del.id}`);
                    continue;
                }

                if(['items','projects','labels', 'saved_filters'].includes(del.table)) {
                    await dbLocal.run(`UPDATE ${del.table} SET is_deleted=1 WHERE id=?`, [del.id]);
                }
            }

            // --- Per-user sidebar ordering (full syncs only; server sends the
            // acting user's personal project order, never anyone else's). ---
            if (res.project_orders && res.project_orders.length > 0) {
                try {
                    const uid = localStorage.getItem('user_id');
                    const nowIso = new Date().toISOString();
                    for (const po of res.project_orders) {
                        await dbLocal.run(
                            `INSERT INTO project_view_orders (user_id, project_id, sort_key, updated_at)
                             VALUES (?, ?, ?, ?)
                             ON CONFLICT(user_id, project_id) DO UPDATE SET sort_key = excluded.sort_key, updated_at = excluded.updated_at`,
                            [uid, po.project_id, po.sort_key, nowIso]
                        );
                    }
                    this.log(`Applied ${res.project_orders.length} personal project order(s)`);
                } catch (orderErr) {
                    console.warn("Failed applying project_orders", orderErr);
                }
            }

            if (res.sync_token > this.syncToken && upsertErrors === 0) {
                this.syncToken = res.sync_token;
                try { localStorage.setItem('sync_token', this.syncToken); } catch(e){}
            } else if (upsertErrors > 0) {
                this.log(`Skipping token update due to ${upsertErrors} upsert errors.`);
            }

            if (changed || (res.project_orders && res.project_orders.length > 0)) {
                this.dispatchEvent(new CustomEvent('database-updated'));
            }

            // Parity Check (Detect high-watermark desyncs)
            let isDesynced = false;
            if (res.server_item_count !== undefined && upsertErrors === 0) {
                const pendingCheck = await dbLocal.queryOne("SELECT count(*) as c FROM sync_queue WHERE status='pending'");
                if (pendingCheck && pendingCheck.c === 0) {
                    const localCount = await dbLocal.queryOne("SELECT count(*) as c FROM items WHERE is_deleted=0 AND is_archived=0");
                    if (localCount && localCount.c !== res.server_item_count) {
                        this.log(`DESYNC DETECTED: Server has ${res.server_item_count} active items, local has ${localCount.c}`);
                        isDesynced = true;
                    }
                }
            }

            // Restore status
            if (isDesynced) {
                this.dispatchEvent(new CustomEvent('status-change', { detail: { status: 'desync' } }));
            } else if (this.eventSource && this.eventSource.readyState === 1) {
                this.dispatchEvent(new CustomEvent('status-change', { detail: { status: 'sse-connected' } }));
                this.dispatchEvent(new CustomEvent('sync-success'));
            } else {
                this.dispatchEvent(new CustomEvent('sync-success'));
            }
            
            // If we hit our 50 item batch limit, we automatically need another push
            if (commands && commands.length === 50) {
                this.pendingPush = true;
            }

        } catch (e) {
            this.log(`Sync Error: ${e.message}`);
            this.dispatchEvent(new CustomEvent('status-change', { detail: { status: 'error' } }));
        } finally {
            this.isSyncing = false;
            
            // Auto-resume if commands were queued while we were busy or we hit a batch limit
            if (this.pendingPush) {
                this.pendingPush = false;
                this.pushSync();
            }
        }
    }
}

export default new SyncEngine();