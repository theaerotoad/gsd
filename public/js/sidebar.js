import dbLocal from './db-local.js';
import Managers from './managers.js';
import CONFIG from './config.js';

const Sidebar = {
    el: document.getElementById('sidebar-content'),
    dragState: null, // { srcId, srcType, srcEl }
    indicator: null,
    touchState: null, // touch drag state (mirrors the task-list touch drag)
    
    init() {
        this.createDropIndicator();
        this.touchState = {
            timer: null,
            isDragging: false,
            ghost: null,
            originRow: null,
            startX: 0,
            startY: 0
        };
        
        if(window.app && window.app.sync) {
            window.app.sync.addEventListener('database-updated', () => this.render());
        }
        
        document.getElementById('sidebar-add-project').onclick = () => Managers.openProjectModal();
        document.getElementById('sidebar-add-filter').onclick = () => Managers.openFilterModal();
        document.getElementById('sidebar-add-label').onclick = () => Managers.openLabelModal();
        
        document.getElementById('nav-inbox').onclick = () => this.selectFilter('inbox');
        document.getElementById('nav-today').onclick = () => this.selectFilter('today');

        // After a touch drag, the browser still fires a click for the lifted tap —
        // swallow it so the row under the finger doesn't get selected.
        document.addEventListener('click', (e) => {
            if (this.touchState && Date.now() - (this.touchLastDragEnd || 0) < 500 && this.el && this.el.contains(e.target)) {
                e.stopPropagation();
                e.preventDefault();
            }
        }, true);

        // NEW: Listen for global filter changes to update sidebar highlighting
        window.addEventListener('filter-changed', (e) => {
            this.updateHighlight(e.detail.type, e.detail.id);
        });
    },

    createDropIndicator() {
        this.indicator = document.createElement('div');
        this.indicator.id = 'sidebar-drag-indicator';
        this.indicator.className = "fixed h-1 bg-blue-500 rounded pointer-events-none z-50 hidden transition-all duration-75 shadow-lg opacity-80";
        document.body.appendChild(this.indicator);
    },

    selectFilter(type, id = null) {
        window.dispatchEvent(new CustomEvent('filter-changed', {
            detail: { type, id }
        }));
    },

    updateHighlight(type, id) {
        // Clear existing
        document.querySelectorAll('.nav-item').forEach(el => el.classList.remove('bg-gray-200', 'dark:bg-gray-700', 'font-bold'));
        
        // Determine Target ID
        let activeId;
        if (type === 'inbox' || type === 'today') {
            activeId = `nav-${type}`;
        } else if (type === 'project') {
            activeId = `project-${id}`;
        } else if (type === 'saved_filter') {
            activeId = `saved_filter-${id}`;
        } else if (type === 'label') {
            activeId = `label-${id}`;
        }

        // Apply Highlight
        if (activeId) {
            const activeEl = document.getElementById(activeId);
            if(activeEl) activeEl.classList.add('bg-gray-200', 'dark:bg-gray-700', 'font-bold');
        }
    },

    async render() {
        if(!this.el) return;

        try {
            // Hide the Inbox project from the main list by checking inbox_project flag
            const projects = await dbLocal.query("SELECT * FROM projects WHERE is_deleted=0 AND inbox_project=0");
            // Merge per-user sidebar ordering (personal view preference). Falls
            // back to the shared child_order for projects the user has never
            // arranged (e.g. brand-new projects created by someone else).
            try {
                const uid = localStorage.getItem('user_id');
                const orderRows = await dbLocal.query("SELECT project_id, sort_key FROM project_view_orders WHERE user_id=?", [uid]);
                const orderMap = {};
                orderRows.forEach(o => { orderMap[o.project_id] = o.sort_key; });
                projects.forEach(p => {
                    p._sort = (p.id in orderMap) ? orderMap[p.id] : (p.child_order || 0);
                });
            } catch(e) {
                projects.forEach(p => { p._sort = p.child_order || 0; });
            }
            projects.sort((a, b) => (a._sort - b._sort) || String(a.name).localeCompare(String(b.name)));
            
            let filters = [];
            try {
                filters = await dbLocal.query("SELECT * FROM saved_filters WHERE is_deleted=0 ORDER BY item_order ASC");
            } catch(e) { console.warn("Sidebar: Could not load filters", e); }
            
            let labels = [];
            try {
                // Now sorting by item_order primarily
                labels = await dbLocal.query("SELECT * FROM labels WHERE is_deleted=0 ORDER BY item_order ASC, name ASC");
            } catch(e) { console.warn("Sidebar: Could not load labels", e); }

            // Per-label and per-project active (non-archived) task counts —
            // drive filled vs outline icons in the sidebar
            const labelCounts = {};
            const projectCounts = {};
            try {
                const labelRows = await dbLocal.query(`
                    SELECT il.label_id, COUNT(i.id) AS c
                    FROM item_labels il
                    JOIN items i ON i.id = il.item_id
                    WHERE i.is_deleted = 0 AND i.is_archived = 0
                    GROUP BY il.label_id
                `);
                labelRows.forEach(r => { labelCounts[r.label_id] = r.c; });
                const projectRows = await dbLocal.query(`
                    SELECT project_id, COUNT(id) AS c
                    FROM items
                    WHERE is_deleted = 0 AND is_archived = 0 AND project_id IS NOT NULL
                    GROUP BY project_id
                `);
                projectRows.forEach(r => { projectCounts[r.project_id] = r.c; });
            } catch(e) { console.warn("Sidebar: Could not count tasks", e); }
            this.projectCounts = projectCounts;

            const projectList = document.getElementById('project-tree');
            const filterList = document.getElementById('filter-list');
            const labelList = document.getElementById('label-list');
            
            projectList.innerHTML = '';
            if(filterList) filterList.innerHTML = '';
            labelList.innerHTML = '';

            // --- PROJECTS ---
            const tree = this.buildTree(projects);
            tree.forEach(node => {
                projectList.appendChild(this.renderProjectNode(node));
            });

            // --- FILTERS ---
            if (filterList) {
                filters.forEach(f => {
                    const li = document.createElement('li');
                    li.id = `saved_filter-${f.id}`;
                    li.dataset.id = f.id;
                    li.dataset.type = 'filter';
                    li.className = "nav-item flex items-center justify-between px-2 py-1.5 rounded cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-800 text-sm text-gray-700 dark:text-gray-300 transition-colors border-l-2 border-transparent";
                    li.onclick = () => this.selectFilter('saved_filter', f.id);

                    const left = document.createElement('div');
                    left.className = "flex items-center gap-2 pointer-events-none";
                    left.innerHTML = `
                        <i class="ri-filter-3-line text-lg" style="color: ${this.getColor(f.color)}"></i>
                        <span>${f.name}</span>
                    `;

                    const editBtn = document.createElement('button');
                    editBtn.className = "opacity-0 hover:opacity-100 text-gray-400 hover:text-gray-600 px-1";
                    editBtn.innerHTML = `<i class="ri-more-fill"></i>`;
                    editBtn.onclick = (e) => { 
                        e.stopPropagation(); 
                        Managers.openFilterModal(f); 
                    };
                    
                    li.appendChild(left);
                    li.appendChild(editBtn);
                    
                    li.onmouseenter = () => editBtn.classList.remove('opacity-0');
                    li.onmouseleave = () => editBtn.classList.add('opacity-0');
                    
                    this.setupDrag(li, 'filter', f.id, f);
                    filterList.appendChild(li);
                });
            }

            // --- LABELS ---
            labels.forEach(lbl => {
                const li = document.createElement('li');
                li.id = `label-${lbl.id}`;
                li.dataset.id = lbl.id;
                li.dataset.type = 'label';
                li.className = "nav-item flex items-center justify-between px-2 py-1.5 rounded cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-800 text-sm text-gray-700 dark:text-gray-300 transition-colors border-l-2 border-transparent";
                li.onclick = () => this.selectFilter('label', lbl.id);
                
                const hasTasks = (labelCounts[lbl.id] || 0) > 0;
                const left = document.createElement('div');
                left.className = "flex items-center gap-2 pointer-events-none";
                left.innerHTML = `
                    <i class="${hasTasks ? 'ri-price-tag-3-fill' : 'ri-price-tag-3-line'} text-lg" style="color: ${this.getColor(lbl.color)}"></i>
                    <span>${lbl.name}</span>
                `;

                const editBtn = document.createElement('button');
                editBtn.className = "opacity-0 hover:opacity-100 text-gray-400 hover:text-gray-600 px-1";
                editBtn.innerHTML = `<i class="ri-more-fill"></i>`;
                editBtn.onclick = (e) => { 
                    e.stopPropagation(); 
                    Managers.openLabelModal(lbl); 
                };
                
                li.appendChild(left);
                li.appendChild(editBtn);
                
                li.onmouseenter = () => editBtn.classList.remove('opacity-0');
                li.onmouseleave = () => editBtn.classList.add('opacity-0');
                
                this.setupDrag(li, 'label', lbl.id, lbl);
                labelList.appendChild(li);
            });

            if (window.app && window.app.currentFilter) {
                this.updateHighlight(window.app.currentFilter.type, window.app.currentFilter.id);
            }
        } catch(e) {
            console.error("Sidebar Render Critical Failure:", e);
        }
    },

    buildTree(projects) {
        const map = {};
        const roots = [];
        projects.forEach(p => map[p.id] = { ...p, children: [] });
        projects.forEach(p => {
            if(p.parent_id && map[p.parent_id]) map[p.parent_id].children.push(map[p.id]);
            else roots.push(map[p.id]);
        });
        return roots;
    },

    renderProjectNode(node, depth = 0) {
        const li = document.createElement('li');
        
        const row = document.createElement('div');
        row.id = `project-${node.id}`;
        row.dataset.id = node.id;
        row.dataset.type = 'project';
        row.className = `nav-item flex items-center justify-between py-1.5 pr-2 rounded cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-800 text-sm text-gray-700 dark:text-gray-300 transition-colors border-l-2 border-transparent`;
        row.style.paddingLeft = `${(depth * 12) + 8}px`; 
        row.onclick = () => this.selectFilter('project', node.id);
        
        const left = document.createElement('div');
        left.className = "flex items-center gap-2 truncate pointer-events-none"; 
        
        const hasTasks = ((this.projectCounts || {})[node.id] || 0) > 0;
        // Shared folders keep their color but get the folder+share glyph so
        // they stay identifiable as folders at a glance.
        const icon = node.is_shared
            ? `<i class="ri-folder-shared-fill text-lg" style="color: ${this.getColor(node.color)}"></i>`
            : `<i class="${hasTasks ? 'ri-folder-fill' : 'ri-folder-line'} text-lg" style="color: ${this.getColor(node.color)}"></i>`;

        left.innerHTML = `${icon} <span class="truncate">${node.name}</span>`;

        const editBtn = document.createElement('button');
        editBtn.className = "opacity-0 hover:opacity-100 text-gray-400 hover:text-gray-600 px-1";
        editBtn.innerHTML = `<i class="ri-more-fill"></i>`;
        editBtn.onclick = (e) => { 
            e.stopPropagation(); 
            Managers.openProjectModal(node); 
        };

        row.appendChild(left);
        row.appendChild(editBtn);

        row.onmouseenter = () => editBtn.classList.remove('opacity-0');
        row.onmouseleave = () => editBtn.classList.add('opacity-0');
        
        this.setupDrag(row, 'project', node.id, node);

        li.appendChild(row);

        if(node.children.length > 0) {
            const ul = document.createElement('ul');
            ul.dataset.parentId = node.id;
            node.children.forEach(child => ul.appendChild(this.renderProjectNode(child, depth + 1)));
            li.appendChild(ul);
        }

        return li;
    },

    // --- DRAG AND DROP HANDLERS ---

    setupDrag(el, type, id, data) {
        el.draggable = true;
        
        el.addEventListener('dragstart', (e) => {
            e.stopPropagation();
            this.dragState = { srcEl: el, srcId: id, srcType: type };
            e.dataTransfer.effectAllowed = 'move';
            // Firefox requires data to be set to allow drag
            e.dataTransfer.setData('text/plain', id); 
            requestAnimationFrame(() => el.classList.add('opacity-40'));
        });

        el.addEventListener('dragend', (e) => {
            e.stopPropagation();
            el.classList.remove('opacity-40');
            this.clearFeedback();
            this.dragState = null;
        });

        el.addEventListener('dragover', (e) => this.handleDragOver(e, el, type));
        el.addEventListener('dragleave', () => this.clearFeedback());
        el.addEventListener('drop', (e) => this.handleDrop(e, el, type));

        this.setupTouchDrag(el);
    },

    // --- TOUCH DRAG (mirrors the task-list touch drag; reuses handleDragOver/handleDrop) ---

    setupTouchDrag(el) {
        el.addEventListener('touchstart', (e) => {
            if (e.target.closest('button')) return; // let edit buttons work
            const t = e.touches[0];
            this.touchState.startX = t.clientX;
            this.touchState.startY = t.clientY;
            this.touchState.originRow = el;
            clearTimeout(this.touchState.timer);
            // Long press starts a drag, same as the task list
            this.touchState.timer = setTimeout(() => this.startTouchDrag(t.clientX, t.clientY, el), 400);
        }, { passive: true });

        el.addEventListener('touchmove', (e) => {
            if (this.touchState.isDragging) {
                e.preventDefault(); // stop page/scroll while dragging
                this.updateTouchDrag(e);
            } else if (Math.abs(e.touches[0].clientY - this.touchState.startY) > 10 ||
                       Math.abs(e.touches[0].clientX - this.touchState.startX) > 10) {
                clearTimeout(this.touchState.timer); // real scroll/swipe, cancel pending drag
            }
        }, { passive: false });

        el.addEventListener('touchend', (e) => {
            clearTimeout(this.touchState.timer);
            if (this.touchState.isDragging) {
                e.preventDefault();
                this.endTouchDrag(e);
            }
            this.touchState.isDragging = false;
        });
        el.addEventListener('touchcancel', () => {
            clearTimeout(this.touchState.timer);
            if (this.touchState.isDragging) this.endTouchDrag(null, true);
            this.touchState.isDragging = false;
        });
    },

    startTouchDrag(x, y, el) {
        if (this.touchState.isDragging) return;
        this.touchState.isDragging = true;
        const rect = el.getBoundingClientRect();
        this.touchState.ghost = el.cloneNode(true);
        Object.assign(this.touchState.ghost.style, {
            position: 'fixed',
            left: `${x - rect.width / 2}px`,
            top: `${y - rect.height / 2}px`,
            width: `${rect.width}px`,
            zIndex: '9999',
            opacity: '0.9',
            pointerEvents: 'none',
            boxShadow: '0 10px 15px -3px rgba(0, 0, 0, 0.3)'
        });
        this.touchState.ghost.id = ''; // avoid duplicate IDs in the DOM
        document.body.appendChild(this.touchState.ghost);
        el.classList.add('opacity-40');
        // Seed dragState so the shared handleDragOver/handleDrop logic works
        this.dragState = { srcEl: el, srcId: el.dataset.id, srcType: el.dataset.type };
        if (navigator.vibrate) navigator.vibrate(50);
        this.updateTouchDrag({ touches: [{ clientX: x, clientY: y }] });
    },

    updateTouchDrag(e) {
        const t = e.touches[0];
        if (this.touchState.ghost) {
            const rect = this.touchState.ghost.getBoundingClientRect();
            this.touchState.ghost.style.top = `${t.clientY - rect.height / 2}px`;
            this.touchState.ghost.style.left = `${t.clientX - rect.width / 2}px`;
        }
        // Hide the ghost while hit-testing so it doesn't intercept elementFromPoint
        this.touchState.ghost.style.display = 'none';
        const el = document.elementFromPoint(t.clientX, t.clientY);
        this.touchState.ghost.style.display = '';
        if (!el) return;
        const row = el.closest('[data-type]');
        if (!row || !this.el.contains(row) || !row.dataset.id) return;
        if (row === this.touchState.originRow) {
            this.clearFeedback();
            delete this.dragState.targetEl;
            delete this.dragState.position;
            return;
        }
        this.handleDragOver({ clientX: t.clientX, clientY: t.clientY, preventDefault() {}, stopPropagation() {} }, row, row.dataset.type);
    },

    endTouchDrag(e, cancelled = false) {
        if (this.touchState.ghost) {
            this.touchState.ghost.remove();
            this.touchState.ghost = null;
        }
        this.touchState.originRow && this.touchState.originRow.classList.remove('opacity-40');
        this.touchState.originRow = null;
        this.clearFeedback();
        this.touchLastDragEnd = Date.now();

        if (cancelled || !this.dragState || !this.dragState.position) {
            this.dragState = null;
            return;
        }
        const { srcEl, position } = this.dragState;
        const srcLi = srcEl.dataset.type === 'project' ? srcEl.parentElement : srcEl;
        const targetLi = this.dragState.targetEl
            ? (this.dragState.targetEl.dataset.type === 'project' ? this.dragState.targetEl.parentElement : this.dragState.targetEl)
            : null;
        if (!targetLi) { this.dragState = null; return; }

        // Same DOM manipulation as handleDrop
        if (position === 'before') {
            targetLi.parentNode.insertBefore(srcLi, targetLi);
        } else if (position === 'after') {
            targetLi.parentNode.insertBefore(srcLi, targetLi.nextSibling);
        } else if (position === 'child' && srcEl.dataset.type === 'project') {
            let ul = targetLi.querySelector('ul');
            if (!ul) {
                ul = document.createElement('ul');
                ul.dataset.parentId = this.dragState.targetEl.dataset.id;
                targetLi.appendChild(ul);
            }
            ul.appendChild(srcLi);
        }

        const parentUl = srcLi.parentNode;
        const newParentId = srcEl.dataset.type === 'project' ? (parentUl.dataset.parentId || null) : null;
        this.dragState = null;
        this.finalizeReorder(srcEl.dataset.type, parentUl, newParentId);
    },

    handleDragOver(e, targetEl, targetType) {
        e.preventDefault();
        e.stopPropagation();
        
        if (!this.dragState) return;
        if (this.dragState.srcType !== targetType) return; // Prevent cross-type dragging
        if (this.dragState.srcId === targetEl.dataset.id) return; // Self drag

        const rect = targetEl.getBoundingClientRect();
        const relY = e.clientY - rect.top;
        let position = 'after';

        if (targetType === 'project') {
            // Projects support nesting
            // Top 25% -> Before
            // Bottom 25% -> After
            // Middle -> Child (Nest)
            const h = rect.height;
            if (relY < h * 0.25) position = 'before';
            else if (relY > h * 0.75) position = 'after';
            else position = 'child';
        } else {
            // Filters/Labels: Simple ordering
            if (relY < rect.height * 0.5) position = 'before';
            else position = 'after';
        }

        this.updateFeedback(targetEl, position);
        this.dragState.targetId = targetEl.dataset.id;
        this.dragState.targetEl = targetEl;
        this.dragState.position = position;
    },

    handleDrop(e, targetEl, targetType) {
        e.preventDefault();
        e.stopPropagation();
        this.clearFeedback();

        if (!this.dragState || !this.dragState.position) return;
        if (this.dragState.srcType !== targetType) return;
        
        const { srcEl, position } = this.dragState;
        const srcLi = targetType === 'project' ? srcEl.parentElement : srcEl; 
        const targetLi = targetType === 'project' ? targetEl.parentElement : targetEl;
        
        // DOM Manipulation
        if (position === 'before') {
            targetLi.parentNode.insertBefore(srcLi, targetLi);
        } else if (position === 'after') {
            targetLi.parentNode.insertBefore(srcLi, targetLi.nextSibling);
        } else if (position === 'child' && targetType === 'project') {
            let ul = targetLi.querySelector('ul');
            if (!ul) {
                ul = document.createElement('ul');
                ul.dataset.parentId = targetEl.dataset.id;
                targetLi.appendChild(ul);
            }
            ul.appendChild(srcLi);
        }

        // Finalize
        const parentUl = srcLi.parentNode;
        let newParentId = null;
        if (targetType === 'project') {
            newParentId = parentUl.dataset.parentId || null;
        }
        
        this.finalizeReorder(targetType, parentUl, newParentId);
    },

    async finalizeReorder(type, container, newParentId) {
        // Collect all siblings in new order
        const children = Array.from(container.children).filter(el => el.tagName === 'LI');

        if (type === 'project') {
            await this.finalizeProjectReorder(children, newParentId);
            return;
        }

        // Labels/filters: ordering stays global (unchanged behavior)
        const updates = [];
        children.forEach((li, idx) => {
            const id = li.dataset.id;
            if (!id) return;
            updates.push({ id, item_order: idx });
        });

        const cmdType = `${type}_update`;
        for(const u of updates) {
            await window.app.sync.queueCommand(cmdType, u, { emit: false });
        }
        window.app.sync.dispatchEvent(new CustomEvent('database-updated'));
        window.app.sync.pushSync();
    },

    async finalizeProjectReorder(childLis, newParentId) {
        // Hierarchy moves (parent_id) are SHARED and propagate to everyone.
        // Sibling ORDER is a per-user view preference (project_view_orders),
        // so one user's drag never rearranges another user's sidebar.
        const ids = childLis.map(li => {
            const div = li.querySelector('div.nav-item');
            return div ? div.dataset.id : null;
        }).filter(Boolean);
        if (!ids.length) return;

        // 1. Hierarchy: every moved sibling gets the new parent (shared row)
        for (const id of ids) {
            await window.app.sync.queueCommand('project_update', { id, parent_id: newParentId }, { emit: false });
        }

        // 2. Personal order with fractional sort keys. Seed any project that
        //    lacks a personal key from the current display order (which the
        //    sidebar computed from global child_order), then place each moved
        //    item at a midpoint. Rebalance to 1000-steps if the gap collapses.
        const uid = localStorage.getItem('user_id');
        const getSortKey = async (id) => {
            const row = await dbLocal.queryOne(
                "SELECT sort_key FROM project_view_orders WHERE user_id=? AND project_id=?", [uid, id]);
            return row ? row.sort_key : null;
        };
        for (const id of ids) {
            if (await getSortKey(id) === null) {
                const proj = await dbLocal.queryOne("SELECT child_order FROM projects WHERE id=?", [id]);
                const seed = proj && proj.child_order !== null && proj.child_order !== undefined
                    ? (proj.child_order + 1) * 1000 : 1000;
                await dbLocal.run(
                    `INSERT INTO project_view_orders (user_id, project_id, sort_key, updated_at)
                     VALUES (?, ?, ?, ?)
                     ON CONFLICT(user_id, project_id) DO UPDATE SET sort_key = excluded.sort_key, updated_at = excluded.updated_at`,
                    [uid, id, seed, new Date().toISOString()]
                );
                await window.app.sync.queueCommand('project_reorder', { project_id: id, sort_key: seed }, { emit: false });
            }
        }

        const setSortKey = async (id, key) => {
            await dbLocal.run(
                `INSERT INTO project_view_orders (user_id, project_id, sort_key, updated_at)
                 VALUES (?, ?, ?, ?)
                 ON CONFLICT(user_id, project_id) DO UPDATE SET sort_key = excluded.sort_key, updated_at = excluded.updated_at`,
                [uid, id, key, new Date().toISOString()]
            );
            await window.app.sync.queueCommand('project_reorder', { project_id: id, sort_key: key }, { emit: false });
        };

        let prev = null;
        for (const id of ids) {
            let key;
            if (prev === null) {
                key = (await getSortKey(id)) - 1000;
            } else {
                const a = await getSortKey(prev);
                const b = await getSortKey(id);
                if (b - a < 1e-6) {
                    // Neighbors share a key: rebalance this level to 1000-steps
                    const level = await dbLocal.query(
                        "SELECT project_id, sort_key FROM project_view_orders WHERE user_id=? ORDER BY sort_key", [uid]);
                    level.forEach((r, i) => { r._new = (i + 1) * 1000; });
                    for (const r of level) {
                        await dbLocal.run(
                            "UPDATE project_view_orders SET sort_key=?, updated_at=? WHERE user_id=? AND project_id=?",
                            [r._new, new Date().toISOString(), uid, r.project_id]
                        );
                        await window.app.sync.queueCommand('project_reorder', { project_id: r.project_id, sort_key: r._new }, { emit: false });
                    }
                    key = (await getSortKey(prev)) + 1000;
                } else {
                    key = (a + b) / 2;
                }
            }
            await setSortKey(id, key);
            prev = id;
        }

        window.app.sync.dispatchEvent(new CustomEvent('database-updated'));
        window.app.sync.pushSync();
    },

    updateFeedback(targetEl, position) {
        this.clearFeedback();
        const rect = targetEl.getBoundingClientRect();
        const ind = this.indicator;
        
        if (position === 'child') {
            targetEl.classList.add('parent-highlight');
            this.lastHighlighted = targetEl;
        } else {
            ind.classList.remove('hidden');
            const h = 3; 
            ind.style.height = `${h}px`;
            
            if (position === 'before') {
                ind.style.top = `${rect.top - (h/2)}px`;
                ind.style.left = `${rect.left}px`;
                ind.style.width = `${rect.width}px`;
            } else if (position === 'after') {
                ind.style.top = `${rect.bottom - (h/2)}px`;
                ind.style.left = `${rect.left}px`;
                ind.style.width = `${rect.width}px`;
            }
        }
    },

    clearFeedback() {
        if(this.indicator) this.indicator.classList.add('hidden');
        if (this.lastHighlighted) {
            this.lastHighlighted.classList.remove('parent-highlight');
            this.lastHighlighted = null;
        }
    },

    getColor(id) {
        return CONFIG.COLORS[id] || '#808080';
    }
};

export default Sidebar;
