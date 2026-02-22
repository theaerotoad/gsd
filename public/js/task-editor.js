import dbLocal from './db-local.js';
import syncEngine from './sync-engine.js';
import nlpProcessor from './nlp-processor.js';
import uiRenderer from './ui-renderer.js'; // Import UI Renderer for autocomplete
import CONFIG from './config.js';

class TaskEditor {
    constructor() {
        this.currentTask = null;
        this.modal = document.getElementById('edit-modal');
        this.els = {
            content: document.getElementById('edit-content'),
            project: document.getElementById('edit-project'),
            priority: document.getElementById('edit-priority'),
            dueDate: document.getElementById('edit-due-date'),
            recurrence: document.getElementById('edit-recurrence'),
            labelsList: document.getElementById('edit-labels-list'),
            labelAddSelect: document.getElementById('edit-label-add'),
            saveBtn: document.getElementById('edit-save-btn'),
            closeBtn: document.getElementById('edit-close-btn')
        };
        
        this.activeLabelIds = [];
        this.allLabels = [];
    }

    init() {
        if (!this.modal) return;
        
        // Bind Actions
        this.els.closeBtn.addEventListener('click', () => this.close());
        this.els.saveBtn.addEventListener('click', () => this.save());
        
        // Modal Background Click to Close
        this.modal.addEventListener('click', (e) => {
            if (e.target === this.modal) this.close();
        });

        // Add Label Logic (Dropdown)
        this.els.labelAddSelect.addEventListener('change', (e) => {
            const labelId = e.target.value;
            if (labelId) {
                this.addLabel(labelId);
                e.target.value = ""; // Reset dropdown
            }
        });

        // --- NEW: Autocomplete & Enter Key Logic ---
        
        // 1. Attach Autocomplete functionality to the content textarea
        uiRenderer.setupAutocomplete(this.els.content);

        // 2. Intercept Enter key to trigger Save
        this.els.content.addEventListener('keydown', (e) => {
            // Allow Shift+Enter for actual newlines, but Enter submits
            if (e.key === 'Enter' && !e.shiftKey) {
                // If the autocomplete box is open, ignore this (let autocomplete handle selection)
                if (!uiRenderer.suggestionBox.classList.contains('hidden')) return;
                
                e.preventDefault();
                this.save();
            }
        });
    }

    async open(task) {
        this.currentTask = task;
        await this.loadMetadata();
        this.populateFields();
        this.modal.classList.remove('hidden');
        
        // Focus cursor at end of text
        this.els.content.focus();
        const len = this.els.content.value.length;
        this.els.content.setSelectionRange(len, len);
    }

    close() {
        this.modal.classList.add('hidden');
        this.currentTask = null;
        uiRenderer.hideSuggestions(); // Ensure suggestion box is gone
    }

    async loadMetadata() {
        // Projects - Filter out deleted projects, but include all others including inbox implicitly or explicitly?
        // We explicitly add Inbox at the top
        this.els.project.innerHTML = `<option value="${CONFIG.INBOX_PROJECT_ID}">Inbox</option>`;
        
        // Fetch projects sorted by drag order to match Sidebar
        const projects = await dbLocal.query("SELECT * FROM projects WHERE is_deleted = 0 AND inbox_project = 0 ORDER BY child_order ASC");
        
        // Build Tree
        const projectTree = this.buildProjectTree(projects);
        
        // Render Recursively with Indentation
        this.renderProjectOptions(projectTree, 0);

        // Labels
        // Fetch labels sorted by item_order to match Sidebar
        this.allLabels = await dbLocal.query("SELECT * FROM labels WHERE is_deleted = 0 ORDER BY item_order ASC, name ASC");
        
        this.els.labelAddSelect.innerHTML = `<option value="">Add Context...</option>`;
        this.allLabels.forEach(l => {
            const opt = document.createElement('option');
            opt.value = l.id;
            opt.textContent = l.name;
            this.els.labelAddSelect.appendChild(opt);
        });
    }

    buildProjectTree(projects) {
        const map = {};
        const roots = [];
        
        // Create map
        projects.forEach(p => map[p.id] = { ...p, children: [] });
        
        // Build hierarchy
        projects.forEach(p => {
            if (p.parent_id && map[p.parent_id]) {
                map[p.parent_id].children.push(map[p.id]);
            } else {
                roots.push(map[p.id]);
            }
        });
        
        return roots;
    }

    renderProjectOptions(nodes, depth) {
        nodes.forEach(node => {
            const opt = document.createElement('option');
            opt.value = node.id;
            
            // Visual indentation using unicode spaces
            // Using \u00A0 (non-breaking space) ensures HTML renders it
            const indent = '\u00A0\u00A0\u00A0'.repeat(depth);
            const marker = depth > 0 ? '└ ' : '';
            
            opt.textContent = `${indent}${marker}${node.name}`;
            this.els.project.appendChild(opt);

            if (node.children.length > 0) {
                this.renderProjectOptions(node.children, depth + 1);
            }
        });
    }

    populateFields() {
        const t = this.currentTask;
        
        this.els.content.value = t.content;
        this.els.project.value = t.project_id || CONFIG.INBOX_PROJECT_ID;
        this.els.priority.value = t.priority || 4;
        
        // Date
        if (t.due_date) {
            // Extract YYYY-MM-DD for input[type=date]
            this.els.dueDate.value = t.due_date.split('T')[0];
        } else {
            this.els.dueDate.value = "";
        }

        // Recurrence
        // Use either the natural string stored, or construct one from Rule if needed
        this.els.recurrence.value = t.due_string || "";

        // Labels
        this.activeLabelIds = [];
        this.fetchLabelsForTask(t.id).then(ids => {
            this.activeLabelIds = ids;
            this.renderLabels();
        });
    }

    async fetchLabelsForTask(itemId) {
        const rows = await dbLocal.query("SELECT label_id FROM item_labels WHERE item_id = ?", [itemId]);
        return rows.map(r => r.label_id);
    }

    addLabel(id) {
        if (!this.activeLabelIds.includes(id)) {
            this.activeLabelIds.push(id);
            this.renderLabels();
        }
    }

    removeLabel(id) {
        this.activeLabelIds = this.activeLabelIds.filter(lid => lid !== id);
        this.renderLabels();

        // FIX: Also remove the text representation if present to prevent re-parsing/re-adding
        const labelObj = this.allLabels.find(l => l.id === id);
        if (labelObj) {
            const val = this.els.content.value;
            // Regex to find @labelName with boundary checks (case insensitive)
            // Matches "@label" at start or preceded by whitespace, followed by whitespace or end
            const regex = new RegExp(`(?:^|\\s)@${labelObj.name}(?:\\s|$)`, 'gi');
            
            // Replace with a single space to preserve separation of surrounding words, then trim
            const newVal = val.replace(regex, ' ').replace(/\s\s+/g, ' ').trim();
            
            if (newVal !== val) {
                this.els.content.value = newVal;
            }
        }
    }

    renderLabels() {
        this.els.labelsList.innerHTML = '';
        this.activeLabelIds.forEach(id => {
            const labelObj = this.allLabels.find(l => l.id === id);
            if (!labelObj) return;

            // Resolve color
            const colorCode = labelObj.color; 
            const colorHex = CONFIG.COLORS[colorCode] || '#808080';

            const chip = document.createElement('div');
            chip.className = "flex items-center gap-1 bg-gray-100 dark:bg-gray-700 px-2 py-1 rounded text-xs border border-gray-200 dark:border-gray-600";
            
            // Icon matches sidebar style
            chip.innerHTML = `
                <i class="ri-price-tag-3-line" style="color: ${colorHex}"></i>
                <span class="dark:text-gray-200">${labelObj.name}</span>
                <button class="text-gray-400 hover:text-red-500 font-bold ml-1" data-id="${id}">×</button>
            `;
            
            // Bind Remove
            chip.querySelector('button').addEventListener('click', (e) => {
                e.stopPropagation();
                this.removeLabel(id);
            });
            
            this.els.labelsList.appendChild(chip);
        });
    }

    async save() {
        if (!this.currentTask) return;

        const rawText = this.els.content.value.trim();
        if (!rawText) return alert("Task name cannot be empty");
        
        // --- 1. NLP PARSING ---
        // We parse the text box. If the user typed "#Work", we move it to Work.
        // If they typed "@urgent", we ADD urgent.
        const parsed = nlpProcessor.parse(rawText);

        // --- 2. Resolve Project ---
        // Logic: If NLP found a project token (e.g. #Work), use it.
        // If not, stick with what was in the dropdown (which might be the original, or manually changed).
        let finalProjectId = this.els.project.value || CONFIG.INBOX_PROJECT_ID;
        
        // Handle Auto-Create Project
        if (parsed.new_project_name) {
            finalProjectId = await syncEngine.queueCommand('project_add', {
                name: parsed.new_project_name,
                color: 48
            });
        } else if (parsed.project_id) {
            // If user explicitly typed #Project, that overrides the dropdown
            finalProjectId = parsed.project_id;
        }

        // --- 3. Resolve Priority ---
        let finalPriority = parseInt(this.els.priority.value);
        if (parsed.priority !== 4) { 
            if (rawText.match(/(?:^|\s)p[1-4](?:\s|$)/i)) {
                finalPriority = parsed.priority;
            }
        }

        // --- 4. Resolve Date ---
        let finalDue = null;
        let finalString = null;
        let finalRrule = null;

        if (parsed.due) {
            finalDue = parsed.due.date;
            finalString = parsed.due.string;
            finalRrule = parsed.due.rrule;
        } else {
            // Fallback to manual picker/recurrence field
            const pickerVal = this.els.dueDate.value;
            const recurVal = this.els.recurrence.value;

            if (recurVal) {
                // If manual recurrence field has data, parse it (simple pass)
                const recurParsed = nlpProcessor.parse("Task " + recurVal);
                if (recurParsed.due) {
                    finalDue = pickerVal ? new Date(pickerVal).toISOString() : recurParsed.due.date;
                    finalString = recurParsed.due.string || recurVal;
                    finalRrule = recurParsed.due.rrule;
                } else {
                    finalString = recurVal;
                    if (pickerVal) finalDue = new Date(pickerVal).toISOString();
                }
            } else if (pickerVal) {
                finalDue = new Date(pickerVal).toISOString();
            }
        }

        // --- 5. Resolve Labels (Additive) ---
        // We start with existing active labels
        let finalLabelIds = [...this.activeLabelIds];

        // Add IDs found in text
        parsed.label_ids.forEach(id => {
            if (!finalLabelIds.includes(id)) finalLabelIds.push(id);
        });

        // Create and Add NEW labels found in text
        if (parsed.new_label_names && parsed.new_label_names.length > 0) {
            for (const name of parsed.new_label_names) {
                const newId = await syncEngine.queueCommand('label_add', {
                    name: name,
                    color: 30
                });
                finalLabelIds.push(newId);
            }
        }

        // --- 6. Queue Update ---
        const updateArgs = {
            id: this.currentTask.id,
            content: parsed.content, // Use cleaned content (no # @ p1)
            project_id: finalProjectId,
            priority: finalPriority,
            due_date: finalDue,
            due_string: finalString,
            rrule: finalRrule,
            label_ids: finalLabelIds // Send label_ids in payload
        };

        await syncEngine.queueCommand('item_update', updateArgs);

        // Notify System
        syncEngine.dispatchEvent(new CustomEvent('database-updated'));

        this.close();
    }
}

export default new TaskEditor();
