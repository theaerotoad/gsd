import dbLocal from './db-local.js';
import syncEngine from './sync-engine.js';
import nlpProcessor from './nlp-processor.js';
import Managers from './managers.js';
import CONFIG from './config.js';

class UIRenderer {
    constructor() {
        this.listEl = document.getElementById('task-list');
        this.suggestionBox = null;
        this.activeInput = null;
        
        // Drag State
        this.dragState = null; 
        this.lastHighlightedRow = null;
        this.createDropIndicator();
        this.setupHeaderActions();

        // Touch Drag State
        this.touchState = {
            timer: null,
            isDragging: false,
            srcId: null,
            ghost: null,
            originRow: null,
            startX: 0,
            startY: 0,
            currentTargetRow: null,
            dropPos: null
        };
    }

    createDropIndicator() {
        this.indicator = document.createElement('div');
        this.indicator.id = 'drag-indicator';
        this.indicator.className = "fixed h-1 bg-blue-500 rounded pointer-events-none z-50 hidden transition-all duration-75 shadow-lg opacity-80";
        document.body.appendChild(this.indicator);
    }

    // Reuse the app-wide toast for consistent in-app feedback
    showToast(message) {
        const toast = document.getElementById('toast-notification');
        const msgEl = document.getElementById('toast-message');
        if (!toast || !msgEl) return;

        msgEl.textContent = message;
        toast.classList.remove('opacity-0');
        toast.classList.add('opacity-100');

        if (this.toastTimer) clearTimeout(this.toastTimer);
        this.toastTimer = setTimeout(() => {
            toast.classList.remove('opacity-100');
            toast.classList.add('opacity-0');
        }, 3000);
    }
    
    // Setup Header Actions (Filter and Archive)
    setupHeaderActions() {
        const headerRight = document.querySelector('header .relative.z-10');
        if (!headerRight) return;

        // Container to group buttons
        const actionContainer = document.createElement('div');
        actionContainer.className = "flex items-center ml-4 gap-1";

        // Filter Button
        const filterBtn = document.createElement('button');
        filterBtn.className = "text-gray-400 hover:text-blue-500 transition-colors flex items-center justify-center w-8 h-8 rounded hover:bg-gray-100 dark:hover:bg-gray-800";
        filterBtn.innerHTML = `<i class="ri-filter-line text-lg"></i>`;
        filterBtn.title = "Search / Filter";
        filterBtn.onclick = () => {
             if (window.app && typeof window.app.toggleSearch === 'function') {
                 const input = document.getElementById('search-view-input');
                 const isHidden = input.classList.contains('hidden');
                 window.app.toggleSearch(isHidden);
             }
        };

        // Archive Button
        const archiveBtn = document.createElement('button');
        archiveBtn.className = "text-gray-400 hover:text-gtd-red transition-colors flex items-center justify-center w-8 h-8 rounded hover:bg-gray-100 dark:hover:bg-gray-800";
        archiveBtn.innerHTML = `<i class="ri-archive-line text-lg"></i>`;
        archiveBtn.title = "Archive completed tasks";
        archiveBtn.onclick = async () => {
            this.handleArchive();
        };

        actionContainer.appendChild(filterBtn);
        actionContainer.appendChild(archiveBtn);
        headerRight.prepend(actionContainer);
    }

    async handleArchive() {
        const tasks = await dbLocal.query("SELECT id FROM items WHERE checked = 1 AND IFNULL(is_deleted, 0) = 0 AND IFNULL(is_archived, 0) = 0");
        
        if(tasks.length === 0) return this.showToast("No completed tasks to archive");
        
        Managers.showConfirm(`Archive ${tasks.length} completed tasks?`, async () => {
             for(const t of tasks) {
                await syncEngine.queueCommand('item_archive', { id: t.id }, { emit: false });
            }
            syncEngine.dispatchEvent(new CustomEvent('database-updated'));
            syncEngine.pushSync();
        });
    }

    parseMarkdown(text) {
        if (!text) return "";
        let clean = text
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");

        clean = clean.replace(/`([^`]+)`/g, '<code class="bg-gray-100 dark:bg-gray-700 px-1 rounded font-mono text-sm text-pink-500">$1</code>');
        clean = clean.replace(/\*\*([^*]+)\*\*/g, '<strong class="font-bold text-gray-900 dark:text-white">$1</strong>');
        clean = clean.replace(/__([^_]+)__/g, '<u class="underline decoration-2 decoration-gray-400">$1</u>');
        clean = clean.replace(/\*([^*]+)\*/g, '<em class="italic">$1</em>');
        clean = clean.replace(/_([^_]+)_/g, '<em class="italic">$1</em>');
        clean = clean.replace(/~([^~]+)~/g, '<s class="line-through opacity-70">$1</s>');

        return clean;
    }

    renderMultiList(groups) {
        if (!this.listEl) return;
        this.listEl.innerHTML = '';
        this.listEl.removeAttribute('data-project-id');

        if (groups.length === 0) {
            this.renderEmptyState();
            return;
        }

        groups.forEach((group, index) => {
            const header = document.createElement('h3');
            header.className = "text-sm font-bold text-gtd-red uppercase tracking-wider mb-2 mt-6 border-b border-gray-100 dark:border-gray-700 pb-1";
            if (index === 0) header.className = header.className.replace('mt-6', 'mt-0');
            header.textContent = group.title;
            this.listEl.appendChild(header);

            const container = document.createElement('div');
            this.renderTasksIntoContainer(container, group.tasks, null);
            this.listEl.appendChild(container);
        });
    }

    renderList(tasks, projectHierarchy = null, scrollToId = null) {
        if (!this.listEl) return;
        this.listEl.innerHTML = '';
        this.renderTasksIntoContainer(this.listEl, tasks, projectHierarchy);
        
        const fType = window.app?.currentFilter?.type;
        if(fType === 'inbox') this.listEl.dataset.projectId = CONFIG.INBOX_PROJECT_ID; 
        else if (fType === 'project') this.listEl.dataset.projectId = window.app.currentFilter.id;
        else this.listEl.removeAttribute('data-project-id');

        // Handle Scroll to Item
        if (scrollToId) {
            // Use timeout to ensure DOM is ready
            setTimeout(() => {
                const row = document.querySelector(`.task-row[data-id="${scrollToId}"]`);
                if (row) {
                    row.scrollIntoView({ behavior: 'smooth', block: 'center' });
                    // Add a temporary flash effect
                    row.classList.add('bg-blue-100', 'dark:bg-blue-900/30');
                    setTimeout(() => {
                        row.classList.remove('bg-blue-100', 'dark:bg-blue-900/30');
                    }, 2000);
                }
            }, 100);
        }
    }

    renderTasksIntoContainer(container, tasks, projectHierarchy) {
        if (tasks.length === 0) {
            this.renderEmptyState();
            return;
        }

        if (!projectHierarchy) {
            const tree = this.buildTree(tasks);
            const ul = document.createElement('ul');
            ul.className = "flex flex-col min-h-[50px]"; 
            tree.forEach(node => {
                ul.appendChild(this.renderTaskNode(node));
            });
            container.appendChild(ul);
            return;
        }

        projectHierarchy.forEach((proj, index) => {
            const projTasks = tasks.filter(t => t.project_id === proj.id);
            const isMain = index === 0;
            
            const section = document.createElement('div');
            section.className = "mb-8";

            // For a single-project view the top header bar already shows the
            // project name, so skip the duplicate section header.
            if (projectHierarchy.length > 1) {
                const header = document.createElement('h2');
                header.className = `font-bold text-gray-700 dark:text-gray-200 mb-2 flex items-center gap-2 ${isMain ? 'text-xl' : 'text-lg'}`;
                header.innerHTML = `${proj.name}`;
                section.appendChild(header);
            }

            const ul = document.createElement('ul');
            ul.dataset.projectId = proj.id;
            ul.className = "flex flex-col min-h-[50px]"; 
            
            ul.addEventListener('dragover', (e) => {
                e.preventDefault();
                if(ul.children.length === 0 || (ul.children.length === 1 && ul.children[0].classList.contains('list-placeholder'))) {
                    this.handleEmptyListDragOver(e, ul);
                }
            });
            ul.addEventListener('drop', (e) => {
                if(ul.children.length === 0 || (ul.children.length === 1 && ul.children[0].classList.contains('list-placeholder'))) {
                    this.handleEmptyListDrop(e, ul);
                }
            });

            if (projTasks.length > 0) {
                const tree = this.buildTree(projTasks);
                tree.forEach(node => {
                    ul.appendChild(this.renderTaskNode(node));
                });
            } else {
                const empty = document.createElement('li');
                empty.className = "text-xs text-gray-300 italic py-2 list-placeholder pointer-events-none";
                empty.textContent = "No tasks. Drag here.";
                ul.appendChild(empty);
            }

            section.appendChild(ul);
            container.appendChild(section);
        });
    }

    renderEmptyState() {
        this.listEl.innerHTML = `
            <li class="text-center text-gray-300 dark:text-gray-600 py-12 text-sm flex flex-col items-center gap-2">
                <i class="ri-check-double-line text-4xl opacity-30"></i>
                <span class="italic">All clear.</span>
            </li>`;
    }

    buildTree(tasks) {
        const map = {};
        const roots = [];
        
        // Do not sort globally here to avoid destroying custom order or cross-parent interleaving.
        // The DB already provides a sorted list.
        tasks.forEach(t => { map[t.id] = { ...t, children: [] }; });
        tasks.forEach(t => {
            if (t.parent_id && map[t.parent_id]) {
                map[t.parent_id].children.push(map[t.id]);
            } else {
                roots.push(map[t.id]);
            }
        });
        return roots;
    }

    formatRelativeDate(dateStr, isChecked, completedDateStr = null) {
        const targetDateStr = isChecked && completedDateStr ? completedDateStr : dateStr;
        if (!targetDateStr) return null;

        const parts = targetDateStr.split('T')[0].split('-');
        const targetDate = new Date(parts[0], parts[1] - 1, parts[2]); 
        
        const today = new Date();
        today.setHours(0, 0, 0, 0); 
        
        const diffMs = targetDate - today;
        const diffDays = Math.round(diffMs / (1000 * 60 * 60 * 24));
        const absDays = Math.abs(diffDays);

        if (isChecked) {
            let text = targetDateStr.split('T')[0];
            if (diffDays === 0) text = "Today";
            else if (diffDays === -1) text = "Yesterday";
            else if (diffDays > -7 && diffDays < 0) text = targetDate.toLocaleDateString('en-US', { weekday: 'short' });
            
            text = "Done " + text;
            
            // Calculate early/late difference if the task originally had a due date
            if (dateStr && completedDateStr) {
                const dueParts = dateStr.split('T')[0].split('-');
                const dueDate = new Date(dueParts[0], dueParts[1] - 1, dueParts[2]);
                const dueDiffMs = dueDate - targetDate;
                const dueDiffDays = Math.round(dueDiffMs / (1000 * 60 * 60 * 24));
                
                if (dueDiffDays < 0) {
                    text += ` (${dueDiffDays})`; // e.g. (-3) for 3 days late
                } else if (dueDiffDays > 0) {
                    text += ` (+${dueDiffDays})`; // e.g. (+3) for 3 days early
                }
            }
            
            return { text: text, color: 'text-gray-400' };
        }

        if (diffDays < 0) return { text: `Overdue ${absDays}d`, color: 'text-gtd-red font-bold' };
        if (diffDays === 0) return { text: 'Today', color: 'text-green-600 font-medium' };
        if (diffDays === 1) return { text: 'Tomorrow', color: 'text-amber-500 font-medium' };
        return { text: targetDateStr.split('T')[0], color: 'text-gray-500' };
    }

    formatRRule(rruleStr) {
        if (!rruleStr) return null;
        
        const params = {};
        rruleStr.split(';').forEach(part => {
            const [key, value] = part.split('=');
            if (key && value) params[key] = value;
        });

        const freq = params.FREQ;
        const interval = params.INTERVAL ? parseInt(params.INTERVAL, 10) : 1;

        if (!freq) return 'Recurring';

        if (interval === 1) {
            switch (freq) {
                case 'DAILY': return 'Daily';
                case 'WEEKLY': return 'Weekly';
                case 'MONTHLY': return 'Monthly';
                case 'YEARLY': return 'Yearly';
                default: return 'Recurring';
            }
        }

        switch (freq) {
            case 'DAILY': return `Every ${interval}d`;
            case 'WEEKLY': return `Every ${interval}w`;
            case 'MONTHLY': return `Every ${interval}mo`;
            case 'YEARLY': return `Every ${interval}y`;
            default: return 'Recurring';
        }
    }

    renderTaskNode(task) {
        const li = document.createElement('li');
        // Reduced vertical margin to cluster tasks closer (my-0.5 -> my-0)
        li.className = "flex flex-col group relative my-0";
        li.dataset.id = task.id;
        li.dataset.parentId = task.parent_id || "";

        const row = document.createElement('div');
        // Reduced padding (py-2 -> py-1)
        row.className = "task-row flex items-start gap-3 py-1 border-b border-gray-50 dark:border-gray-800 hover:bg-gray-50 dark:hover:bg-gray-800/50 px-2 outline-none transition-colors duration-150 rounded select-none touch-manipulation";
        row.dataset.id = task.id;
        row.dataset.projectId = task.project_id || ""; 

        const isChecked = task.checked === 1;
        const priority = task.priority || 4;
        let priorityBorder = 'border-gray-300 dark:border-gray-600'; 
        if (priority === 1) priorityBorder = 'border-red-500';      
        else if (priority === 2) priorityBorder = 'border-orange-500'; 
        else if (priority === 3) priorityBorder = 'border-amber-500';  

        const checkBtn = document.createElement('button');
        checkBtn.className = `checkbox-area w-6 h-6 -mt-0.5 rounded-full border flex items-center justify-center transition-colors shrink-0 z-10 ${isChecked ? 'bg-gtd-red border-gtd-red text-white' : `${priorityBorder} hover:border-gtd-red`}`;
        checkBtn.innerHTML = isChecked ? `<i class="ri-check-line"></i>` : ``; 
        
        checkBtn.onclick = (e) => {
            e.stopPropagation();
            syncEngine.queueCommand(isChecked ? 'item_uncomplete' : 'item_complete', { id: task.id });
        };
        checkBtn.ontouchend = (e) => { e.preventDefault(); e.stopPropagation(); checkBtn.click(); };

        const contentDiv = document.createElement('div');
        contentDiv.className = "flex-1 min-w-0 flex flex-col gap-0.5 items-start"; 
        
        const textSpan = document.createElement('span');
        textSpan.className = `${isChecked ? 'line-through text-gray-400' : 'text-gray-800 dark:text-gray-200'} cursor-pointer w-fit hover:underline decoration-transparent hover:decoration-gray-300 transition-all`;
        
        textSpan.innerHTML = this.parseMarkdown(task.content);
        textSpan.onclick = () => { if (!this.touchState.isDragging) window.app.editor.open(task); };
        
        contentDiv.appendChild(textSpan);

        const meta = document.createElement('div');
        // min-h-[16px] matches standard line-height for text-xs, preserving layout without excess space
        meta.className = "flex flex-wrap gap-3 text-xs mt-0.5 pointer-events-none items-center min-h-[16px]"; 
        
        const dateSource = isChecked ? task.completed_at : task.due_date;
        if (dateSource) {
            const dateInfo = this.formatRelativeDate(task.due_date, isChecked, task.completed_at);
            if (dateInfo) {
                const icon = isChecked ? 'ri-checkbox-circle-line' : 'ri-calendar-line';
                meta.innerHTML += `<span class="${dateInfo.color} flex items-center gap-1"><i class="${icon}"></i> ${dateInfo.text}</span>`;
            }
        }

        if (task.rrule && !isChecked) {
            const rruleText = this.formatRRule(task.rrule);
            if (rruleText) meta.innerHTML += `<span class="text-gray-400 flex items-center gap-1"><i class="ri-repeat-line"></i> ${rruleText}</span>`;
        }
        
        if (task.project_name) {
            const currentFilterType = window.app?.currentFilter?.type || 'inbox';
            const isInboxProject = task.project_id === CONFIG.INBOX_PROJECT_ID;
            let showTag = true;

            if (currentFilterType === 'project' && window.app.currentFilter.id === task.project_id) {
                showTag = false;
            } else if (currentFilterType === 'inbox' && isInboxProject) {
                showTag = false;
            }

            if (showTag) {
                const pColor = CONFIG.COLORS[task.project_color] || '#808080';
                const projSpan = document.createElement('span');
                projSpan.className = "text-gray-400 flex items-center gap-1 hover:text-blue-500 hover:underline cursor-pointer pointer-events-auto";
                projSpan.innerHTML = `<i class="ri-folder-fill" style="color: ${pColor}"></i> ${task.project_name}`;
                projSpan.onclick = (e) => {
                    e.stopPropagation();
                    if (isInboxProject) {
                        window.dispatchEvent(new CustomEvent('filter-changed', { detail: { type: 'inbox' } }));
                    } else {
                        window.dispatchEvent(new CustomEvent('filter-changed', { detail: { type: 'project', id: task.project_id } }));
                    }
                };
                meta.appendChild(projSpan);
            }
        }
        
        if (task.label_info) {
            const labels = task.label_info.split(',').map(s => {
                const [id, name, color] = s.split(':::');
                return { id, name, color };
            }).filter(l => l.name);

            labels.forEach(l => {
                const lColor = CONFIG.COLORS[l.color] || '#808080';
                const labelSpan = document.createElement('span');
                // Removed hardcoded red classes to match system text color[cite: 1]
                labelSpan.className = "text-gray-500 bg-gray-100 dark:text-gray-400 dark:bg-gray-800/50 px-1 rounded flex items-center gap-1 hover:bg-gray-200 dark:hover:bg-gray-800 cursor-pointer pointer-events-auto";
                labelSpan.innerHTML = `<i class="ri-price-tag-3-line" style="color: ${lColor}"></i> ${l.name}`;
                labelSpan.onclick = (e) => {
                    e.stopPropagation();
                    window.dispatchEvent(new CustomEvent('filter-changed', { detail: { type: 'label', id: l.id } }));
                };
                meta.appendChild(labelSpan);
            });
        }
        
        // Always append meta to preserve height
        contentDiv.appendChild(meta);

        const actions = document.createElement('div');
        actions.className = "opacity-0 group-hover:opacity-100 flex gap-1 transition-opacity";
        const delBtn = document.createElement('button');
        delBtn.innerHTML = `<i class="ri-close-line"></i>`;
        delBtn.className = "text-gray-400 hover:text-red-500 px-2 font-bold text-lg leading-none";
        delBtn.onclick = (e) => { e.stopPropagation(); if(confirm("Delete?")) syncEngine.queueCommand('item_delete', { id: task.id }); };
        actions.appendChild(delBtn);

        row.appendChild(checkBtn);
        row.appendChild(contentDiv);
        row.appendChild(actions);

        this.attachDesktopDragHandlers(row, task, li);
        this.attachTouchHandlers(row, task, li);

        li.appendChild(row);

        if (task.children.length > 0) {
            const ul = document.createElement('ul');
            ul.className = "pl-8 border-l-2 border-gray-100 dark:border-gray-800 ml-3.5 flex flex-col";
            ul.dataset.parentId = task.id;
            ul.dataset.projectId = task.project_id || ""; 
            
            task.children.forEach(c => ul.appendChild(this.renderTaskNode(c)));
            li.appendChild(ul);
        }

        return li;
    }

    clearFeedback() {
        this.indicator.classList.add('hidden');
        if (this.lastHighlightedRow) {
            this.lastHighlightedRow.classList.remove('parent-highlight');
            this.lastHighlightedRow = null;
        }
    }

    updateFeedback(targetRow, position) {
        this.clearFeedback();
        const rect = targetRow.getBoundingClientRect();

        if (position === 'child') {
            targetRow.classList.add('parent-highlight');
            this.lastHighlightedRow = targetRow;
        } else {
            this.indicator.classList.remove('hidden');
            const h = 3; 
            this.indicator.style.height = `${h}px`;
            
            if (position === 'before') {
                this.indicator.style.top = `${rect.top - (h/2)}px`;
                this.indicator.style.left = `${rect.left}px`;
                this.indicator.style.width = `${rect.width}px`;
            } else if (position === 'after') {
                this.indicator.style.top = `${rect.bottom - (h/2)}px`;
                this.indicator.style.left = `${rect.left}px`;
                this.indicator.style.width = `${rect.width}px`;
            }
        }
    }

    attachDesktopDragHandlers(row, task, li) {
        row.draggable = true;
        row.addEventListener('dragstart', (e) => {
            e.stopPropagation();
            this.dragState = { srcEl: li, srcId: task.id };
            e.dataTransfer.effectAllowed = 'move';
            e.dataTransfer.setData('text/plain', task.id);
            requestAnimationFrame(() => li.classList.add('opacity-40'));
        });
        row.addEventListener('dragend', (e) => {
            e.stopPropagation();
            li.classList.remove('opacity-40');
            this.clearFeedback();
            this.dragState = null;
        });
        row.addEventListener('dragover', (e) => this.handleDragOver(e, row, task, li));
        row.addEventListener('dragleave', () => this.clearFeedback());
        row.addEventListener('drop', (e) => this.handleDrop(e, row, task, li));
    }

    handleDragOver(e, targetRow, targetTask, targetLi) {
        e.preventDefault();
        e.stopPropagation();
        if (!this.dragState || this.dragState.srcId === targetTask.id) return;
        if (this.dragState.srcEl.contains(targetLi)) return;

        const rect = targetRow.getBoundingClientRect();
        const relY = e.clientY - rect.top;
        const relX = e.clientX - rect.left;
        
        let position = 'after';
        const INDENT_THRESHOLD = 40;

        if (relY < rect.height / 3) {
            position = 'before';
        } else if (relY > rect.height * 0.66) {
            position = 'after';
        } else {
            if (relX > INDENT_THRESHOLD) position = 'child';
            else position = 'after';
        }

        this.updateFeedback(targetRow, position);
        this.dragState.targetId = targetTask.id;
        this.dragState.position = position;
    }

    handleEmptyListDragOver(e, ul) {
        e.preventDefault();
        if(!this.dragState) return;
        this.clearFeedback();
        const rect = ul.getBoundingClientRect();
        this.indicator.classList.remove('hidden');
        this.indicator.style.top = `${rect.bottom - 2}px`;
        this.indicator.style.left = `${rect.left}px`;
        this.indicator.style.width = `${rect.width}px`;
        this.dragState.targetId = null; 
        this.dragState.position = 'empty_list'; 
    }

    handleEmptyListDrop(e, ul) {
        e.preventDefault();
        if(!this.dragState || this.dragState.position !== 'empty_list') return;
        const { srcEl } = this.dragState;
        const placeholder = ul.querySelector('.list-placeholder');
        if(placeholder) placeholder.remove();
        ul.appendChild(srcEl);
        this.clearFeedback();
        
        let projContainer = ul.closest('[data-project-id]');
        let projId = projContainer ? projContainer.dataset.projectId : null;
        this.finalizeMove(this.dragState.srcId, ul.dataset.parentId || null, 0, projId, ul);
    }

    async handleDrop(e, targetRow, targetTask, targetLi) {
        e.preventDefault();
        e.stopPropagation();
        this.clearFeedback();
        
        // Abort if dropped on an invalid target (e.g. itself, its own child, or outside a valid drop zone)
        if (!this.dragState || this.dragState.targetId !== targetTask.id || !this.dragState.position) {
            return;
        }
        
        const { srcEl, position } = this.dragState;

        let newParentId = null;
        let newProjectId = null;

        if (position === 'before') {
            targetLi.parentNode.insertBefore(srcEl, targetLi);
            newParentId = targetTask.parent_id || null;
            newProjectId = targetTask.project_id || null;
        } else if (position === 'after') {
            targetLi.parentNode.insertBefore(srcEl, targetLi.nextSibling);
            newParentId = targetTask.parent_id || null;
            newProjectId = targetTask.project_id || null;
        } else if (position === 'child') {
            let ul = targetLi.querySelector('ul');
            if (!ul) {
                ul = document.createElement('ul');
                ul.className = "pl-8 border-l-2 border-gray-100 dark:border-gray-800 ml-3.5 flex flex-col";
                targetLi.appendChild(ul);
            }
            ul.appendChild(srcEl);
            newParentId = targetTask.id;
            newProjectId = targetTask.project_id || null;
        }

        const newParentUl = srcEl.parentNode;
        await this.finalizeMove(this.dragState.srcId, newParentId, 0, newProjectId, newParentUl);
    }

    async finalizeMove(srcId, newParentId, orderIgnored, newProjectId, ul) {
        const siblings = Array.from(ul.children).filter(n => n.tagName === 'LI' && !n.classList.contains('list-placeholder'));
        const updates = [];
        const cleanProjectId = (newProjectId === 'null' || newProjectId === 'undefined' || newProjectId === '') ? null : newProjectId;
        const cleanParentId = (newParentId === 'null' || newParentId === 'undefined' || newParentId === '') ? null : newParentId;

        siblings.forEach((el, idx) => {
            const elId = el.dataset.id;
            if (elId === srcId) {
                const payload = { id: srcId, child_order: idx, parent_id: cleanParentId };
                if (newProjectId !== undefined) payload.project_id = cleanProjectId;
                updates.push(payload);
            } else {
                updates.push({ id: elId, child_order: idx });
            }
        });

        // Optimization: Queue commands silently, then update once.
        for(const u of updates) await syncEngine.queueCommand('item_update', u, { emit: false });
        syncEngine.dispatchEvent(new CustomEvent('database-updated'));
        syncEngine.pushSync();
    }

    attachTouchHandlers(row, task, li) {
        row.ontouchstart = (e) => {
             if(e.target.closest('button')) return;
             const t = e.touches[0];
             this.touchState.startX = t.clientX;
             this.touchState.startY = t.clientY;
             this.touchState.srcId = task.id;
             this.touchState.originRow = li;
             this.touchState.timer = setTimeout(() => this.startTouchDrag(t.clientX, t.clientY, row), 400);
        };
        row.ontouchmove = (e) => {
            if(this.touchState.isDragging) { e.preventDefault(); this.updateTouchDrag(e); }
            else if(Math.abs(e.touches[0].clientY - this.touchState.startY) > 10) clearTimeout(this.touchState.timer);
        };
        row.ontouchend = (e) => {
            clearTimeout(this.touchState.timer);
            if(this.touchState.isDragging) { e.preventDefault(); this.endTouchDrag(e); }
            this.touchState.isDragging = false;
        };
    }

    startTouchDrag(x, y, row) {
        this.touchState.isDragging = true;
        const rect = row.getBoundingClientRect();
        this.touchState.ghost = row.cloneNode(true);
        Object.assign(this.touchState.ghost.style, {
            position: 'fixed', left: `${rect.left}px`, top: `${rect.top}px`, width: `${rect.width}px`, 
            zIndex: '9999', opacity: '0.9', pointerEvents: 'none', background: 'var(--bg-color, white)',
            boxShadow: '0 10px 15px -3px rgba(0, 0, 0, 0.1)'
        });
        document.body.appendChild(this.touchState.ghost);
        this.touchState.originRow.classList.add('opacity-40');
        if(navigator.vibrate) navigator.vibrate(50);
    }

    updateTouchDrag(e) {
        const t = e.touches[0];
        if(this.touchState.ghost) {
            this.touchState.ghost.style.top = `${t.clientY - 20}px`;
            this.touchState.ghost.style.left = `${t.clientX - (parseFloat(this.touchState.ghost.style.width)/2)}px`;
        }
        const el = document.elementFromPoint(t.clientX, t.clientY);
        if(!el) return;
        
        const targetRow = el.closest('.task-row');
        if(targetRow && targetRow.dataset.id !== this.touchState.srcId) {
             const rect = targetRow.getBoundingClientRect();
             const relY = t.clientY - rect.top;
             const relX = t.clientX - rect.left;
             let pos = 'after';
             if (relY < rect.height / 3) pos = 'before';
             else if (relY > rect.height * 0.66) pos = 'after';
             else {
                 if (relX > 60) pos = 'child'; 
                 else pos = 'after';
             }
             this.updateFeedback(targetRow, pos);
             this.touchState.currentTargetRow = targetRow;
             this.touchState.dropPos = pos;
        } else {
            this.clearFeedback();
            this.touchState.currentTargetRow = null;
        }
    }

    async endTouchDrag(e) {
        this.clearFeedback();
        if(this.touchState.ghost) this.touchState.ghost.remove();
        if(this.touchState.originRow) this.touchState.originRow.classList.remove('opacity-40');
        
        if(this.touchState.currentTargetRow && this.touchState.dropPos) {
             const targetRow = this.touchState.currentTargetRow;
             const targetLi = targetRow.parentElement;
             const srcLi = this.touchState.originRow;
             const pos = this.touchState.dropPos;
             
             let newParentId = null;
             let newProjectId = null;

             if (pos === 'before') {
                 targetLi.parentNode.insertBefore(srcLi, targetLi);
                 newParentId = targetLi.dataset.parentId || null;
                 newProjectId = targetRow.dataset.projectId || null;
             } else if (pos === 'after') {
                 targetLi.parentNode.insertBefore(srcLi, targetLi.nextSibling);
                 newParentId = targetLi.dataset.parentId || null;
                 newProjectId = targetRow.dataset.projectId || null;
             } else if (pos === 'child') {
                 let ul = targetLi.querySelector('ul');
                 if (!ul) {
                     ul = document.createElement('ul');
                     ul.className = "pl-8 border-l-2 border-gray-100 dark:border-gray-800 ml-3.5 flex flex-col";
                     targetLi.appendChild(ul);
                 }
                 ul.appendChild(srcLi);
                 newParentId = targetRow.dataset.id;
                 newProjectId = targetRow.dataset.projectId || null;
             }
             
             const finalUl = srcLi.parentNode;
             await this.finalizeMove(this.touchState.srcId, newParentId, 0, newProjectId, finalUl);
        }
        this.touchState.isDragging = false;
        this.touchState.currentTargetRow = null;
    }

    setupAutocomplete(input) {
        if (!this.suggestionBox) {
            this.suggestionBox = document.createElement('ul');
            this.suggestionBox.className = "fixed hidden bg-white dark:bg-dark-surface border border-gray-200 dark:border-gray-700 shadow-xl rounded-lg z-50 w-48 max-h-48 overflow-y-auto text-sm";
            document.body.appendChild(this.suggestionBox);
        }
        input.addEventListener('input', (e) => {
            this.activeInput = input;
            const val = input.value;
            const cursor = input.selectionStart;
            const match = val.slice(0, cursor).match(/([@#])(\w*)$/);
            if(match) {
                const char = match[1];
                const query = match[2].toLowerCase();
                const list = char === '#' ? nlpProcessor.projects : nlpProcessor.labels;
                const items = list.filter(i => i.name.toLowerCase().includes(query));
                this.showSuggestions(items);
            } else this.hideSuggestions();
        });
        input.addEventListener('keydown', (e) => {
            if(!this.suggestionBox.classList.contains('hidden') && (e.key === 'Enter' || e.key === 'Tab')) {
                e.preventDefault();
                const active = this.suggestionBox.querySelector('.active-suggestion');
                if(active) {
                    const txt = active.textContent;
                    const cursor = this.activeInput.selectionStart;
                    const val = this.activeInput.value;
                    const match = val.slice(0, cursor).match(/([@#])(\w*)$/);
                    if(match) {
                        this.activeInput.value = val.slice(0, match.index + 1) + txt + " " + val.slice(cursor);
                        this.hideSuggestions();
                    }
                }
            }
        });
        input.addEventListener('blur', () => setTimeout(() => this.hideSuggestions(), 200));
    }

    showSuggestions(items) {
        if(items.length === 0) { this.hideSuggestions(); return; }
        this.suggestionBox.innerHTML = '';
        items.forEach((i, idx) => {
            const li = document.createElement('li');
            li.className = `px-3 py-2 cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-700 dark:text-gray-200 ${idx===0?'bg-blue-100 dark:bg-blue-900 active-suggestion':''}`;
            li.textContent = i.name;
            li.onmousedown = (e) => e.preventDefault(); 
            li.onclick = () => {
                const txt = i.name;
                const cursor = this.activeInput.selectionStart;
                const val = this.activeInput.value;
                const match = val.slice(0, cursor).match(/([@#])(\w*)$/);
                if(match) {
                    this.activeInput.value = val.slice(0, match.index + 1) + txt + " " + val.slice(cursor);
                    this.hideSuggestions();
                }
            };
            this.suggestionBox.appendChild(li);
        });
        const rect = this.activeInput.getBoundingClientRect();
        this.suggestionBox.style.left = `${rect.left}px`;
        this.suggestionBox.style.top = `${rect.bottom + 5}px`;
        this.suggestionBox.classList.remove('hidden');
    }

    hideSuggestions() { if(this.suggestionBox) this.suggestionBox.classList.add('hidden'); }
}

export default new UIRenderer();
