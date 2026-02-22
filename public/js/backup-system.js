import dbLocal from './db-local.js';
import syncEngine from './sync-engine.js';
import CONFIG from './config.js';
import QueryCompiler from './query-compiler.js';

class BackupSystem {
    
    async exportBackup() {
        try {
            const data = {
                timestamp: new Date().toISOString(),
                version: "1.0",
                source: "GSD-Local",
                projects: await dbLocal.query("SELECT * FROM projects WHERE is_deleted = 0"),
                items: await dbLocal.query(`
                    SELECT i.*, GROUP_CONCAT(il.label_id) as label_ids_str 
                    FROM items i 
                    LEFT JOIN item_labels il ON i.id = il.item_id 
                    WHERE i.is_deleted = 0 
                    GROUP BY i.id
                `),
                labels: await dbLocal.query("SELECT * FROM labels WHERE is_deleted = 0"),
                filters: await dbLocal.query("SELECT * FROM saved_filters WHERE is_deleted = 0")
            };

            // Process label_ids_str back into array for cleanliness
            data.items.forEach(item => {
                item.label_ids = item.label_ids_str ? item.label_ids_str.split(',') : [];
                delete item.label_ids_str;
            });

            const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
            const url = URL.createObjectURL(blob);
            
            const a = document.createElement('a');
            a.href = url;
            a.download = `gsd_backup_${new Date().toISOString().split('T')[0]}.json`;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
            
            console.log("Export complete.");

        } catch (e) {
            console.error("Export failed:", e);
            alert("Export failed: " + e.message);
        }
    }

    async importBackup(file) {
        if (!file) return;

        const reader = new FileReader();
        reader.onload = async (e) => {
            try {
                const json = JSON.parse(e.target.result);
                
                if (!json.items || !json.projects) {
                    throw new Error("Invalid backup format");
                }
                
                if(!confirm(`Importing backup from ${json.timestamp}.\nThis will merge data. Continue?`)) return;

                console.log("Starting Import...");

                // 1. Projects
                for (const p of json.projects) {
                    const exists = await dbLocal.queryOne("SELECT id FROM projects WHERE id = ?", [p.id]);
                    const cmd = exists ? 'project_update' : 'project_add';
                    // Strip internal fields not needed for command args if strict, 
                    // but queueCommand usually ignores extras or we can pass whole object.
                    // Ideally we construct clean args.
                    const args = { ...p };
                    await syncEngine.queueCommand(cmd, args);
                }

                // 2. Labels
                for (const l of json.labels) {
                    const exists = await dbLocal.queryOne("SELECT id FROM labels WHERE id = ?", [l.id]);
                    const cmd = exists ? 'label_update' : 'label_add';
                    await syncEngine.queueCommand(cmd, { ...l });
                }

                // 3. Items
                for (const item of json.items) {
                    const exists = await dbLocal.queryOne("SELECT id FROM items WHERE id = ?", [item.id]);
                    const cmd = exists ? 'item_update' : 'item_add';
                    
                    // Construct args compatible with SyncEngine
                    const args = {
                        id: item.id,
                        content: item.content,
                        description: item.description,
                        project_id: item.project_id,
                        section_id: item.section_id,
                        parent_id: item.parent_id,
                        child_order: item.child_order,
                        priority: item.priority,
                        due_date: item.due_date,
                        due_string: item.due_string,
                        rrule: item.rrule,
                        checked: item.checked,
                        label_ids: item.label_ids || []
                    };
                    
                    await syncEngine.queueCommand(cmd, args);
                    
                    // If item was checked in backup, we ensure state matches
                    if (!exists && item.checked === 1) {
                        await syncEngine.queueCommand('item_complete', { id: item.id });
                    }
                }

                // 4. Filters
                if (json.filters) {
                    for (const f of json.filters) {
                        const exists = await dbLocal.queryOne("SELECT id FROM saved_filters WHERE id = ?", [f.id]);
                        const cmd = exists ? 'filter_update' : 'filter_add';
                        await syncEngine.queueCommand(cmd, { ...f });
                    }
                }

                alert("Import Complete! Syncing changes...");

            } catch (err) {
                console.error(err);
                alert("Import failed: " + err.message);
            }
        };
        reader.readAsText(file);
    }

    async exportMarkdownReport() {
        try {
            console.log("Generating Markdown Report...");
            const d = new Date();
            const dateStr = d.toLocaleDateString(undefined, { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' });
            let md = `# Task Report - ${dateStr}\n\n`;

            const activeCondition = `i.is_deleted = 0 AND i.is_archived = 0 AND (i.checked = 0 OR (i.checked = 1 AND (i.completed_at IS NULL OR i.completed_at > datetime('now', '-1 day'))))`;
            const baseSelect = `
                SELECT i.*, p.name as project_name, GROUP_CONCAT(l.name) as label_names
                FROM items i
                LEFT JOIN projects p ON i.project_id = p.id
                LEFT JOIN item_labels il ON i.id = il.item_id
                LEFT JOIN labels l ON il.label_id = l.id
            `;

            const formatTask = (t) => {
                const checkbox = t.checked ? '- [x]' : '- [ ]';
                let text = `${checkbox} ${t.content}`;
                if (t.project_name && t.project_id !== CONFIG.INBOX_PROJECT_ID) {
                    text += ` \`#${t.project_name}\``;
                }
                if (t.label_names) {
                    t.label_names.split(',').forEach(l => text += ` \`@${l}\``);
                }
                if (t.priority && t.priority < 4) {
                    text += ` \`p${t.priority}\``;
                }
                if (t.due_string) {
                    text += ` \`Due: ${t.due_string}\``;
                }
                return text;
            };

            const buildAndFormatTasks = (tasks) => {
                if (!tasks || tasks.length === 0) return "*No tasks*\n\n";
                const map = {};
                const roots = [];
                
                // Map tasks by id
                tasks.forEach(t => { map[t.id] = { ...t, children: [] }; });
                
                // Build tree
                tasks.forEach(t => {
                    if (t.parent_id && map[t.parent_id]) {
                        map[t.parent_id].children.push(map[t.id]);
                    } else {
                        roots.push(map[t.id]);
                    }
                });
                
                let out = '';
                const formatNode = (node, depth) => {
                    const indent = '     '.repeat(depth);
                    out += `${indent}${formatTask(node)}\n`;
                    node.children.forEach(c => formatNode(c, depth + 1));
                };
                
                roots.forEach(r => formatNode(r, 0));
                return out + '\n';
            };

            const fetchTasks = async (where, params = [], orderBy = 'i.child_order ASC, i.priority ASC') => {
                const sql = `${baseSelect} WHERE ${activeCondition} AND ${where} GROUP BY i.id ORDER BY ${orderBy}`;
                return await dbLocal.query(sql, params);
            };

            // 1. Inbox
            const inbox = await fetchTasks(`i.project_id = ?`, [CONFIG.INBOX_PROJECT_ID]);
            md += `## Inbox\n\n`;
            md += buildAndFormatTasks(inbox);

            // 2. Today
            const todayStrLocal = d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
            const today = await fetchTasks(`i.due_date LIKE ?`, [`${todayStrLocal}%`]);
            md += `## Today\n\n`;
            md += buildAndFormatTasks(today);

            // 3. Projects
            const projects = await dbLocal.query("SELECT * FROM projects WHERE is_deleted=0 AND inbox_project=0 ORDER BY child_order ASC");
            const pMap = {};
            const pRoots = [];
            projects.forEach(p => { pMap[p.id] = { ...p, children: [] }; });
            projects.forEach(p => {
                if (p.parent_id && pMap[p.parent_id]) {
                    pMap[p.parent_id].children.push(pMap[p.id]);
                } else {
                    pRoots.push(pMap[p.id]);
                }
            });

            const orderedProjects = [];
            const traverseProjects = (node, depth) => {
                node.depth = depth;
                orderedProjects.push(node);
                node.children.forEach(c => traverseProjects(c, depth + 1));
            };
            pRoots.forEach(r => traverseProjects(r, 0));

            md += `## Projects\n\n`;
            for (const p of orderedProjects) {
                const pTasks = await fetchTasks(`i.project_id = ?`, [p.id]);
                if (pTasks.length > 0) {
                    md += `### ${p.name}\n\n`;
                    md += buildAndFormatTasks(pTasks);
                }
            }

            // 4. Filters
            const filters = await dbLocal.query("SELECT * FROM saved_filters WHERE is_deleted=0 ORDER BY item_order ASC");
            if (filters.length > 0) {
                let filterSectionAdded = false;
                for (const f of filters) {
                    try {
                        const compiled = QueryCompiler.compile(f.query);
                        const fTasks = await fetchTasks(compiled.sql, compiled.params, compiled.orderBy || 'i.child_order ASC, i.priority ASC');
                        if (fTasks.length > 0) {
                            if (!filterSectionAdded) { md += `## Filters\n\n`; filterSectionAdded = true; }
                            md += `### ${f.name}\n\n`;
                            md += buildAndFormatTasks(fTasks);
                        }
                    } catch(e) { console.warn("Failed to compile filter for report:", f.name, e); }
                }
            }

            // 5. Labels
            const labels = await dbLocal.query("SELECT * FROM labels WHERE is_deleted=0 ORDER BY item_order ASC, name ASC");
            if (labels.length > 0) {
                let labelSectionAdded = false;
                for (const l of labels) {
                    const lTasks = await fetchTasks(`i.id IN (SELECT item_id FROM item_labels WHERE label_id = ?)`, [l.id]);
                    if (lTasks.length > 0) {
                        if (!labelSectionAdded) { md += `## Labels\n\n`; labelSectionAdded = true; }
                        md += `### @${l.name}\n\n`;
                        md += buildAndFormatTasks(lTasks);
                    }
                }
            }

            // Download
            const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `gsd_report_${d.toISOString().split('T')[0]}.md`;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);

            console.log("Markdown Export complete.");

        } catch (e) {
            console.error("Markdown Export failed:", e);
            alert("Markdown Export failed: " + e.message);
        }
    }
}

export default new BackupSystem();
