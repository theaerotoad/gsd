import dbLocal from './db-local.js';
import syncEngine from './sync-engine.js';
import CONFIG from './config.js';

const Managers = {
    // Project Modal State
    activeProject: null,
    // Label Modal State
    activeLabel: null,
    // Filter Modal State
    activeFilter: null,
    
    // Quick Nav State
    quickNavItems: [],
    quickNavSelectedIndex: 0,

    init() {
        this.bindProjectModal();
        this.bindLabelModal();
        this.bindFilterModal();
        this.bindQuickNavModal();
        this.bindConfirmationModal();
    },

    // Replaces standard <select> with a graphical 5-column grid picker
    setupColorPicker(selectId) {
        const select = document.getElementById(selectId);
        if (!select) return;

        // 1. Hide the original select
        select.style.display = 'none';

        // 2. Populate original select options (for form submission logic)
        select.innerHTML = '';
        Object.entries(CONFIG.COLORS).forEach(([id, hex]) => {
            const opt = document.createElement('option');
            opt.value = id;
            opt.textContent = id; 
            select.appendChild(opt);
        });

        // 3. Create or Clear Picker Container
        let pickerContainer = select.nextElementSibling;
        if (!pickerContainer || !pickerContainer.classList.contains('color-picker-grid')) {
            pickerContainer = document.createElement('div');
            pickerContainer.className = "color-picker-grid grid grid-cols-5 gap-2 mt-2";
            select.parentNode.insertBefore(pickerContainer, select.nextSibling);
        } else {
            pickerContainer.innerHTML = ''; // Reset
        }

        // 4. Render Swatches
        Object.entries(CONFIG.COLORS).forEach(([id, hex]) => {
            const swatch = document.createElement('button');
            swatch.type = "button"; // Prevent form submit
            swatch.className = "w-8 h-8 rounded-full border-2 border-transparent hover:scale-110 transition-transform focus:outline-none";
            swatch.style.backgroundColor = hex;
            swatch.dataset.value = id;
            
            // Selection Logic
            swatch.onclick = () => {
                // Update hidden select
                select.value = id;
                
                // Update Visuals
                Array.from(pickerContainer.children).forEach(child => {
                    child.classList.remove('ring-2', 'ring-offset-2', 'ring-gray-400', 'dark:ring-offset-gray-800');
                    child.classList.add('border-transparent');
                });
                
                swatch.classList.remove('border-transparent');
                swatch.classList.add('ring-2', 'ring-offset-2', 'ring-gray-400', 'dark:ring-offset-gray-800');
            };

            pickerContainer.appendChild(swatch);
        });

        // 5. Initial Selection Visual State
        const currentVal = select.value || "48";
        const activeSwatch = pickerContainer.querySelector(`button[data-value="${currentVal}"]`);
        if (activeSwatch) activeSwatch.click();
    },

    // --- PROJECT MODAL ---
    bindProjectModal() {
        const modal = document.getElementById('project-modal');
        const form = document.getElementById('project-form');
        if(!modal || !form) return;

        // Close
        document.getElementById('project-close-btn').onclick = () => modal.classList.add('hidden');
        
        // Share Action
        document.getElementById('btn-share-project').onclick = (e) => {
            e.preventDefault();
            this.handleShare();
        };

        // Delete Action
        document.getElementById('btn-delete-project').onclick = (e) => {
            e.preventDefault();
            this.showConfirm("Delete project and ALL tasks within it?", () => {
                syncEngine.queueCommand('project_delete', { id: this.activeProject.id });
                modal.classList.add('hidden');
            });
        };

        form.onsubmit = async (e) => {
            e.preventDefault();
            const name = document.getElementById('proj-name').value;
            const color = parseInt(document.getElementById('proj-color').value);
            const parentId = document.getElementById('proj-parent').value || null;

            if (this.activeProject) {
                await syncEngine.queueCommand('project_update', {
                    id: this.activeProject.id,
                    name, color, parent_id: parentId
                });
            } else {
                await syncEngine.queueCommand('project_add', {
                    name, color, parent_id: parentId
                });
            }
            modal.classList.add('hidden');
        };
    },

    async openProjectModal(project = null) {
        this.activeProject = project;
        const modal = document.getElementById('project-modal');
        const title = document.getElementById('proj-modal-title');
        const nameInput = document.getElementById('proj-name');
        const colorInput = document.getElementById('proj-color');
        const parentSelect = document.getElementById('proj-parent');
        const shareSection = document.getElementById('proj-share-section');
        const delBtn = document.getElementById('btn-delete-project');

        // Reset
        nameInput.value = "";
        colorInput.value = "48";
        parentSelect.innerHTML = '<option value="">(No Parent)</option>';
        
        // Setup Picker
        this.setupColorPicker('proj-color');
        
        // Populate Parents
        const allProjs = await dbLocal.query("SELECT id, name FROM projects WHERE is_deleted=0 ORDER BY name");
        allProjs.forEach(p => {
            if (project && p.id === project.id) return; // Can't be own parent
            const opt = document.createElement('option');
            opt.value = p.id;
            opt.textContent = p.name;
            parentSelect.appendChild(opt);
        });

        if (project) {
            title.textContent = "Edit Project";
            nameInput.value = project.name;
            colorInput.value = project.color;
            // Force Picker Update
            const picker = document.querySelector('#proj-color').nextElementSibling;
            if(picker) {
                const swatch = picker.querySelector(`button[data-value="${project.color}"]`);
                if(swatch) swatch.click();
            }

            parentSelect.value = project.parent_id || "";
            shareSection.classList.remove('hidden');
            delBtn.classList.remove('hidden');
            this.renderShareList();
        } else {
            title.textContent = "Add Project";
            shareSection.classList.add('hidden');
            delBtn.classList.add('hidden');
        }

        modal.classList.remove('hidden');
        nameInput.focus();
    },

    async renderShareList() {
        const listEl = document.getElementById('proj-share-list');
        if (!listEl || !this.activeProject) return;
        listEl.innerHTML = '<div class="text-xs text-gray-400 italic">Loading…</div>';

        const username = localStorage.getItem('username') || '';
        try {
            const res = await fetch(`${CONFIG.API_SHARES}?username=${encodeURIComponent(username)}&project_id=${encodeURIComponent(this.activeProject.id)}`);
            if (!res.ok) {
                const err = await res.json().catch(() => ({}));
                listEl.innerHTML = `<div class="text-xs text-red-400">${err.error || 'Could not load collaborators.'}</div>`;
                return;
            }
            const shares = await res.json();
            listEl.innerHTML = '';
            shares.forEach(s => {
                const row = document.createElement('div');
                row.className = 'flex items-center justify-between text-sm';
                const nameSpan = document.createElement('span');
                nameSpan.className = 'text-gray-700 dark:text-gray-200';
                nameSpan.textContent = s.is_owner ? `${s.username} (owner)` : s.username;
                row.appendChild(nameSpan);
                if (!s.is_owner) {
                    const rmBtn = document.createElement('button');
                    rmBtn.type = 'button';
                    rmBtn.className = 'text-xs text-red-500 hover:underline';
                    rmBtn.textContent = 'Remove';
                    rmBtn.onclick = () => this.handleUnshare(s.username);
                    row.appendChild(rmBtn);
                }
                listEl.appendChild(row);
            });
            if (!shares.length) {
                listEl.innerHTML = '<div class="text-xs text-gray-400 italic">Not shared yet.</div>';
            }
        } catch (e) {
            listEl.innerHTML = `<div class="text-xs text-red-400">Error: ${e.message}</div>`;
        }
    },

    async handleShare() {
        if (!this.activeProject) return;
        const username = prompt("Enter username to share with:");
        if (!username) return;

        const currentUser = localStorage.getItem('username') || '';
        try {
            const res = await fetch(CONFIG.API_SHARES, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    username: currentUser,
                    project_id: this.activeProject.id,
                    target_username: username
                })
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                alert(data.error || 'Share failed');
                return;
            }
            // Optimistic local flag (server-side delta confirms/corrects)
            await syncEngine.queueCommand('project_update', { id: this.activeProject.id, is_shared: 1 });
            const cascadeMsg = data.cascaded ? ` (incl. ${data.cascaded} sub-folder(s))` : '';
            alert(`Shared with ${data.shared_with || username}${cascadeMsg}`);
            this.renderShareList();
        } catch (e) {
            alert(`Share failed: ${e.message}`);
        }
    },

    handleUnshare(targetUsername) {
        if (!this.activeProject) return;
        this.showConfirm(`Remove ${targetUsername}'s access to this project (and its sub-folders)?`, async () => {
            const currentUser = localStorage.getItem('username') || '';
            try {
                const res = await fetch(CONFIG.API_SHARES, {
                    method: 'DELETE',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        username: currentUser,
                        project_id: this.activeProject.id,
                        target_username: targetUsername
                    })
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    alert(data.error || 'Unshare failed');
                    return;
                }
                alert(`Removed ${targetUsername}${data.revoked > 1 ? ` from ${data.revoked} project(s)` : ''}.`);
                this.renderShareList();
            } catch (e) {
                alert(`Unshare failed: ${e.message}`);
            }
        });
    },

    // --- FILTER MODAL ---
    bindFilterModal() {
        const modal = document.getElementById('filter-modal');
        const form = document.getElementById('filter-form');
        if(!modal) return;

        document.getElementById('filter-close-btn').onclick = () => modal.classList.add('hidden');

        document.getElementById('btn-delete-filter').onclick = (e) => {
            e.preventDefault();
            this.showConfirm("Delete this filter?", () => {
                syncEngine.queueCommand('filter_delete', { id: this.activeFilter.id });
                modal.classList.add('hidden');
            });
        };

        form.onsubmit = async (e) => {
            e.preventDefault();
            const name = document.getElementById('filter-name').value;
            const query = document.getElementById('filter-query').value;
            const color = parseInt(document.getElementById('filter-color').value);

            if (this.activeFilter) {
                await syncEngine.queueCommand('filter_update', { 
                    id: this.activeFilter.id, name, query, color 
                });
            } else {
                await syncEngine.queueCommand('filter_add', { 
                    name, query, color 
                });
            }
            modal.classList.add('hidden');
        };
    },

    openFilterModal(filter = null) {
        this.activeFilter = filter;
        const modal = document.getElementById('filter-modal');
        const title = document.getElementById('filter-modal-title');
        const nameInput = document.getElementById('filter-name');
        const queryInput = document.getElementById('filter-query');
        const colorInput = document.getElementById('filter-color');
        const delBtn = document.getElementById('btn-delete-filter');

        this.setupColorPicker('filter-color');

        if (filter) {
            title.textContent = "Edit Filter";
            nameInput.value = filter.name;
            queryInput.value = filter.query;
            colorInput.value = filter.color;
             // Force Picker Update
            const picker = document.querySelector('#filter-color').nextElementSibling;
            if(picker) {
                const swatch = picker.querySelector(`button[data-value="${filter.color}"]`);
                if(swatch) swatch.click();
            }
            delBtn.classList.remove('hidden');
        } else {
            title.textContent = "Add Filter";
            nameInput.value = "";
            queryInput.value = "";
            colorInput.value = "48";
            delBtn.classList.add('hidden');
        }
        modal.classList.remove('hidden');
        nameInput.focus();
    },

    // --- LABEL MODAL ---
    bindLabelModal() {
        const modal = document.getElementById('label-modal');
        const form = document.getElementById('label-form');
        if(!modal) return;

        document.getElementById('label-close-btn').onclick = () => modal.classList.add('hidden');
        
        document.getElementById('btn-delete-label').onclick = (e) => {
            e.preventDefault();
            this.showConfirm("Delete this label?", () => {
                syncEngine.queueCommand('label_delete', { id: this.activeLabel.id });
                modal.classList.add('hidden');
            });
        };

        form.onsubmit = async (e) => {
            e.preventDefault();
            const name = document.getElementById('lbl-name').value;
            const color = parseInt(document.getElementById('lbl-color').value);

            if (this.activeLabel) {
                await syncEngine.queueCommand('label_update', { id: this.activeLabel.id, name, color });
            } else {
                await syncEngine.queueCommand('label_add', { name, color });
            }
            modal.classList.add('hidden');
        };
    },

    openLabelModal(label = null) {
        this.activeLabel = label;
        const modal = document.getElementById('label-modal');
        const title = document.getElementById('lbl-modal-title');
        const nameInput = document.getElementById('lbl-name');
        const colorInput = document.getElementById('lbl-color');
        const delBtn = document.getElementById('btn-delete-label');

        this.setupColorPicker('lbl-color');

        if (label) {
            title.textContent = "Edit Label";
            nameInput.value = label.name;
            colorInput.value = label.color;
            // Force Picker Update
            const picker = document.querySelector('#lbl-color').nextElementSibling;
            if(picker) {
                const swatch = picker.querySelector(`button[data-value="${label.color}"]`);
                if(swatch) swatch.click();
            }
            delBtn.classList.remove('hidden');
        } else {
            title.textContent = "Add Label";
            nameInput.value = "";
            colorInput.value = "30";
            delBtn.classList.add('hidden');
        }
        modal.classList.remove('hidden');
        nameInput.focus();
    },
    
    // --- CONFIRMATION MODAL ---
    bindConfirmationModal() {
        this.confirmModal = document.getElementById('confirmation-modal');
        this.confirmMsg = document.getElementById('confirmation-msg');
        this.confirmOk = document.getElementById('confirm-ok-btn');
        this.confirmCancel = document.getElementById('confirm-cancel-btn');
        
        if(!this.confirmModal) return;

        this.confirmCancel.onclick = () => {
            this.confirmModal.classList.add('hidden');
            if (this.onConfirmCancel) this.onConfirmCancel();
        };

        this.confirmOk.onclick = () => {
            this.confirmModal.classList.add('hidden');
            if (this.onConfirmAction) this.onConfirmAction();
        };
    },

    showConfirm(msg, onConfirm, onCancel = null) {
        if (!this.confirmModal) {
            // Fallback if modal missing for some reason
            if (confirm(msg)) onConfirm();
            return;
        }
        
        this.confirmMsg.textContent = msg;
        this.onConfirmAction = onConfirm;
        this.onConfirmCancel = onCancel;
        this.confirmModal.classList.remove('hidden');
        this.confirmOk.focus();
    },

    // --- QUICK NAV MODAL (g g) ---
    bindQuickNavModal() {
        this.quickNavModal = document.getElementById('quick-nav-modal');
        this.quickNavInput = document.getElementById('quick-nav-input');
        this.quickNavList = document.getElementById('quick-nav-list');
        
        if (!this.quickNavModal) return;

        this.quickNavModal.addEventListener('click', (e) => {
            if (e.target === this.quickNavModal) this.closeQuickNav();
        });

        this.quickNavInput.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') this.closeQuickNav();
            else if (e.key === 'ArrowDown') {
                e.preventDefault();
                this.moveQuickNavSelection(1);
            }
            else if (e.key === 'ArrowUp') {
                e.preventDefault();
                this.moveQuickNavSelection(-1);
            }
            else if (e.key === 'Enter') {
                e.preventDefault();
                this.executeQuickNavSelection();
            }
        });

        this.quickNavInput.addEventListener('input', () => {
            this.renderQuickNavList(this.quickNavInput.value);
        });
    },

    async openQuickNav() {
        if (!this.quickNavModal) return;
        
        // 1. Fetch Data
        const projects = await dbLocal.query("SELECT id, name FROM projects WHERE is_deleted=0 AND inbox_project=0");
        const labels = await dbLocal.query("SELECT id, name FROM labels WHERE is_deleted=0");
        const filters = await dbLocal.query("SELECT id, name FROM saved_filters WHERE is_deleted=0");

        // 2. Build List
        this.quickNavItems = [
            { id: 'inbox', name: 'Inbox', type: 'inbox', icon: 'ri-inbox-line', color: 'text-blue-500' },
            { id: 'today', name: 'Today', type: 'today', icon: 'ri-calendar-event-line', color: 'text-green-500' },
            // UPDATE: Using folder icon
            ...projects.map(p => ({ ...p, type: 'project', icon: 'ri-folder-fill', color: 'text-gray-500' })),
            ...labels.map(l => ({ ...l, type: 'label', icon: 'ri-price-tag-3-line', color: 'text-gray-500' })),
            ...filters.map(f => ({ ...f, type: 'saved_filter', icon: 'ri-filter-3-line', color: 'text-gray-500' }))
        ];

        // 3. Render
        this.quickNavInput.value = '';
        this.renderQuickNavList('');
        this.quickNavModal.classList.remove('hidden');
        this.quickNavInput.focus();
    },

    closeQuickNav() {
        if (this.quickNavModal) this.quickNavModal.classList.add('hidden');
    },

    renderQuickNavList(query) {
        this.quickNavList.innerHTML = '';
        const q = query.toLowerCase();
        
        const filtered = this.quickNavItems.filter(item => item.name.toLowerCase().includes(q));
        this.currentVisibleItems = filtered;
        this.quickNavSelectedIndex = 0;

        if (filtered.length === 0) {
            this.quickNavList.innerHTML = `<li class="p-4 text-center text-gray-400 text-sm italic">No matches found</li>`;
            return;
        }

        filtered.forEach((item, idx) => {
            const li = document.createElement('li');
            li.className = `flex items-center gap-3 p-2 rounded cursor-pointer ${idx === 0 ? 'bg-blue-100 dark:bg-blue-900' : 'hover:bg-gray-100 dark:hover:bg-gray-800'}`;
            li.innerHTML = `
                <i class="${item.icon} ${item.color} text-lg"></i>
                <span class="text-sm font-medium text-gray-700 dark:text-gray-200">${item.name}</span>
                <span class="ml-auto text-xs text-gray-400 uppercase">${item.type.replace('saved_', '')}</span>
            `;
            li.onclick = () => this.selectQuickNavItem(item);
            this.quickNavList.appendChild(li);
        });
    },

    moveQuickNavSelection(dir) {
        if (!this.currentVisibleItems || this.currentVisibleItems.length === 0) return;
        
        const prevIndex = this.quickNavSelectedIndex;
        this.quickNavSelectedIndex += dir;
        
        if (this.quickNavSelectedIndex < 0) this.quickNavSelectedIndex = this.currentVisibleItems.length - 1;
        if (this.quickNavSelectedIndex >= this.currentVisibleItems.length) this.quickNavSelectedIndex = 0;

        this.updateQuickNavHighlight(prevIndex);
    },

    updateQuickNavHighlight(prevIndex) {
        const items = this.quickNavList.children;
        if (items[prevIndex]) items[prevIndex].className = items[prevIndex].className.replace('bg-blue-100 dark:bg-blue-900', 'hover:bg-gray-100 dark:hover:bg-gray-800');
        
        const curr = items[this.quickNavSelectedIndex];
        if (curr) curr.className = curr.className.replace('hover:bg-gray-100 dark:hover:bg-gray-800', 'bg-blue-100 dark:bg-blue-900');
        
        if (curr) curr.scrollIntoView({ block: 'nearest' });
    },

    executeQuickNavSelection() {
        if (this.currentVisibleItems && this.currentVisibleItems[this.quickNavSelectedIndex]) {
            this.selectQuickNavItem(this.currentVisibleItems[this.quickNavSelectedIndex]);
        }
    },

    selectQuickNavItem(item) {
        window.dispatchEvent(new CustomEvent('filter-changed', {
            detail: { type: item.type, id: item.id }
        }));
        this.closeQuickNav();
    }
};

export default Managers;
