import dbLocal from './db-local.js';
import { parse as parseSmartDate } from '../vendor/smartdate.js';

class NLPProcessor {
    constructor() {
        this.projects = [];
        this.labels = [];
        this.initialized = false;
    }

    async loadMetadata() {
        try {
            this.projects = await dbLocal.query("SELECT id, name FROM projects WHERE is_deleted = 0");
            this.labels = await dbLocal.query("SELECT id, name FROM labels WHERE is_deleted = 0");
            this.initialized = true;
        } catch (e) {
            console.error("NLP: Failed to load metadata", e);
        }
    }
    
    // Alias for loadMetadata to clear cache
    async refresh() {
        return this.loadMetadata();
    }

    parse(inputText) {
        if (!inputText) return null;

        let content = inputText;
        let priority = 4;
        
        let projectId = null;
        let newProjectName = null;
        
        let labelIds = [];
        let newLabelNames = [];

        // 1. Extract Priority
        const pRegex = /(?:^|\s)p([1-4])(?:\s|$)/i;
        const pMatch = content.match(pRegex);
        if (pMatch) {
            priority = parseInt(pMatch[1], 10);
            content = content.replace(pRegex, ' ').trim();
        }

        // 2. Extract Projects (#Name)
        // We match all #words. If it matches DB, we set ID. If not, we set newProjectName.
        const projRegex = /(?:^|\s)#(\w[\w-]*)/g;
        let match;
        // We only support ONE project per task in this model, so first win.
        while ((match = projRegex.exec(inputText)) !== null) {
            const name = match[1];
            const project = this.projects.find(p => p.name.toLowerCase() === name.toLowerCase());
            
            content = content.replace(match[0], ' ').trim();
            
            if (project) {
                projectId = project.id;
            } else {
                newProjectName = name; // Will create new project
            }
            // Once we found one project token, we stop looking for projects 
            // (Todoist style: last one wins, or first one. Let's do first one found).
            break; 
        }

        // 3. Extract Labels (@Name)
        const labelRegex = /(?:^|\s)@(\w[\w-]*)/g;
        // Reset lastIndex on content scan? No, regex is on inputText or content?
        // It's safer to re-scan content, but content is shrinking. 
        // Let's scan original `inputText` for tokens, but remove them from `content`.
        
        let lMatch;
        // We need a fresh regex object or loop carefully if modifying string
        while ((lMatch = labelRegex.exec(inputText)) !== null) {
            const name = lMatch[1];
            // Remove from content regardless of whether it exists or is new
            // We use a specific replace for just this instance to avoid nuking duplicate words
            // Actually, replace(string) only replaces first occurrence.
            // We need to be careful. The regex match index tells us where it is in inputText.
            
            // Simpler approach: Remove the matched string from 'content'
            // This might fail if user types "@call @call", but that's edge case.
            content = content.replace(lMatch[0], ' ').trim();

            const label = this.labels.find(l => l.name.toLowerCase() === name.toLowerCase());
            if (label) {
                if (!labelIds.includes(label.id)) labelIds.push(label.id);
            } else {
                if (!newLabelNames.includes(name)) newLabelNames.push(name);
            }
        }

        // 4. SmartDate Processing
        const dateResult = parseSmartDate(content, { 
            forwardDate: true,
            refDate: new Date() 
        });

        let due = null;
        if (dateResult.dueDate) {
            let dueString = null;
            let rrule = null;
            
            if (dateResult.recurrence) {
                dueString = dateResult.recurrence.text;
                rrule = dateResult.recurrence.rruleString || null;
            } else if (dateResult.meta && dateResult.meta.dateTextMatches && dateResult.meta.dateTextMatches.length > 0) {
                dueString = dateResult.meta.dateTextMatches[0];
            }

            due = {
                date: dateResult.dueDate.toISOString(),
                string: dueString,
                rrule: rrule
            };
        }

        return {
            content: dateResult.title,
            priority,
            project_id: projectId,
            new_project_name: newProjectName,
            label_ids: labelIds,
            new_label_names: newLabelNames,
            due: due
        };
    }
}

export default new NLPProcessor();