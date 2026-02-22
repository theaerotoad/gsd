import dbLocal from './db-local.js';
import Managers from './managers.js';
import CONFIG from './config.js';

const Sidebar = {
    el: document.getElementById('sidebar-content'),
    dragState: null, // { srcId, srcType, srcEl }
    indicator: null,
    
    init() {
        this.createDropIndicator();
        
        if(window.app && window.app.sync) {
            window.app.sync.addEventListener('database-updated', () => this.render());
        }
        
        document.getElementById('sidebar-add-project').onclick = () => Managers.openProjectModal();
        document.getElementById('sidebar-add-filter').onclick = () => Managers.openFilterModal();
        document.getElementById('sidebar-add-label').onclick = () => Managers.openLabelModal();
        
        document.getElementById('nav-inbox').onclick = () => this.selectFilter('inbox');
        document.getElementById('nav-today').onclick = () => this.selectFilter('today');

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
            const projects = await dbLocal.query("SELECT * FROM projects WHERE is_deleted=0 AND inbox_project=0 ORDER BY child_order ASC");
            
            let filters = [];
            try {
                filters = await dbLocal.query("SELECT * FROM saved_filters WHERE is_deleted=0 ORDER BY item_order ASC");
            } catch(e) { console.warn("Sidebar: Could not load filters", e); }
            
            let labels = [];
            try {
                // Now sorting by item_order primarily
                labels = await dbLocal.query("SELECT * FROM labels WHERE is_deleted=0 ORDER BY item_order ASC, name ASC");
            } catch(e) { console.warn("Sidebar: Could not load labels", e); }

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
                
                const left = document.createElement('div');
                left.className = "flex items-center gap-2 pointer-events-none";
                left.innerHTML = `
                    <i class="ri-price-tag-3-line text-lg" style="color: ${this.getColor(lbl.color)}"></i>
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
        
        const icon = node.is_shared 
            ? `<i class="ri-user-shared-line text-lg text-gray-500"></i>`
            : `<i class="ri-folder-fill text-lg" style="color: ${this.getColor(node.color)}"></i>`;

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
        const updates = [];

        children.forEach((li, idx) => {
            // For projects, the ID is on the div inside the li
            let id;
            if (type === 'project') {
                const div = li.querySelector('div.nav-item');
                id = div ? div.dataset.id : null;
            } else {
                id = li.dataset.id;
            }

            if (!id) return;

            if (type === 'project') {
                updates.push({ id, child_order: idx, parent_id: newParentId });
            } else {
                updates.push({ id, item_order: idx });
            }
        });

        const cmdType = `${type}_update`;
        // Optimization: Queue all updates silently, then trigger one sync
        for(const u of updates) {
            await window.app.sync.queueCommand(cmdType, u, { emit: false });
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
