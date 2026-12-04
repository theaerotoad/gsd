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

    parse(inputText, options = {}) {
        if (!inputText) return null;

        const refDate = options.refDate || new Date();
        let content = inputText;
        let priority = 4;
        
        let projectId = null;
        let newProjectName = null;
        
        let labelIds = [];
        let newLabelNames = [];
        let orderPos = null;

        // 0. Protect standalone literal quoted text ("...") using alpha-only placeholders
        // so chrono/smartdate and metadata extractors ignore everything inside them.
        const literals = [];
        const addLiteral = (raw) => {
            const idx = literals.length;
            literals.push(raw);
            const c1 = String.fromCharCode(65 + Math.floor(idx / 26));
            const c2 = String.fromCharCode(65 + (idx % 26));
            return `__GSDLIT${c1}${c2}__`;
        };
        const restoreLiterals = (str) =>
            str.replace(/__GSDLIT([A-Z]{2})__/g, (_, code) => {
                const idx = (code.charCodeAt(0) - 65) * 26 + (code.charCodeAt(1) - 65);
                return literals[idx] !== undefined ? literals[idx] : '';
            });

        content = content.replace(/(?<![#:])"([^"]*)"/g, (_, inner) => addLiteral(inner));

        // 1. Extract Projects (#"Multi Word" or #Name, skipping pure numeric tokens like #123)
        const projRegex = /(?:^|\s)#(?:"([^"]+)"|(?![0-9]+(?![a-zA-Z_-]))(\w[\w-]*))/;
        const projMatch = content.match(projRegex);
        if (projMatch) {
            const name = projMatch[1] || projMatch[2];
            const norm = (s) => s.trim().replace(/[\s_-]+/g, ' ').toLowerCase();
            const project =
                this.projects.find(p => p.name.toLowerCase() === name.toLowerCase()) ||
                this.projects.find(p => norm(p.name) === norm(name));

            content = (content.slice(0, projMatch.index) + ' ' + content.slice(projMatch.index + projMatch[0].length)).trim();

            if (project) {
                projectId = project.id;
            } else {
                newProjectName = name;
            }
        }

        // 2. Extract Priority
        const pRegex = /(?:^|\s)p([1-4])(?:\s|$)/i;
        const pMatch = content.match(pRegex);
        if (pMatch) {
            priority = parseInt(pMatch[1], 10);
            content = content.replace(pRegex, ' ').trim();
        }

        // 3. Extract Labels (@Name) from the literal-masked content
        const labelRegex = /(?:^|\s)@(\w[\w-]*)/g;
        let lMatch;
        while ((lMatch = labelRegex.exec(content)) !== null) {
            const name = lMatch[1];
            const label = this.labels.find(l => l.name.toLowerCase() === name.toLowerCase());
            if (label) {
                if (!labelIds.includes(label.id)) labelIds.push(label.id);
            } else {
                if (!newLabelNames.includes(name)) newLabelNames.push(name);
            }
        }
        content = content.replace(/(?:^|\s)@(\w[\w-]*)/g, ' ').replace(/\s+/g, ' ').trim();

        // 4. Normalize explicit due:<value> -> "due <value>"
        content = content.replace(/(^|\s)due:(?=\S)/gi, '$1due ');

        // 5. Extract position words (only explicit pos:top/pos:bottom or trailing top/bottom)
        const posExplicit = /(?:^|\s)pos:(top|bottom)(?:\s|$)/i;
        const posTrailing = /(?:^|\s)(top|bottom)\s*$/i;
        const posMatch = content.match(posExplicit) || content.match(posTrailing);
        if (posMatch) {
            orderPos = posMatch[1].toLowerCase();
            content = (content.slice(0, posMatch.index) + ' ' + content.slice(posMatch.index + posMatch[0].length)).replace(/\s+/g, ' ').trim();
        }

        // 6. Protect mid-sentence standalone words (today/tomorrow/yesterday/tonight)
        // Only count them at start/end or right after trigger prepositions.
        const standalonePreps = new Set(['due', 'on', 'by', 'starting', 'starts', 'until', 'till']);
        content = content.replace(/\b(today|tomorrow|yesterday|tonight)\b/gi, (match, word, offset, fullStr) => {
            const beforeStr = fullStr.slice(0, offset).trim();
            const afterStr = fullStr.slice(offset + match.length).trim();
            const beforeWords = beforeStr ? beforeStr.split(/\s+/) : [];
            const prev = beforeWords.length ? beforeWords[beforeWords.length - 1].toLowerCase() : '';
            if (!beforeWords.length || !afterStr || standalonePreps.has(prev)) {
                return match;
            }
            return addLiteral(match);
        });

        // 7. Explicit "due ..." wins: search only from the last "due" onward (unless recurrence is before it)
        let dateResult;
        const dueMatches = [...content.matchAll(/\bdue\b/gi)];
        const lastDueIdx = dueMatches.length ? dueMatches[dueMatches.length - 1].index : -1;

        if (lastDueIdx !== -1 && !/\bevery\b/i.test(content.slice(0, lastDueIdx))) {
            const prefix = content.slice(0, lastDueIdx).trim();
            const suffix = content.slice(lastDueIdx);

            // Handle ISO date right after due (e.g., "due 2026-12-15") cleanly
            const isoDue = suffix.match(/^due\s+(\d{4}-\d{2}-\d{2})\b/i);
            if (isoDue) {
                const [y, m, d] = isoDue[1].split('-').map(Number);
                const parsedDate = new Date(y, m - 1, d, 12, 0, 0, 0);
                const restSuffix = suffix.slice(isoDue[0].length).trim();
                dateResult = {
                    title: [prefix, restSuffix].filter(Boolean).join(' '),
                    dueDate: parsedDate,
                    recurrence: null,
                    meta: { dateTextMatches: [isoDue[1]] }
                };
            } else {
                const subRes = parseSmartDate(suffix, {
                    forwardDate: true,
                    refDate
                });
                dateResult = {
                    ...subRes,
                    title: [prefix, subRes.title].filter(Boolean).join(' ')
                };
            }
        } else {
            // Without explicit "due", mask date ranges like "January 20-21" and "from <date>"
            // so partial dates aren't ripped out leaving orphan "-21"
            let safeContent = content.replace(
                /\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\s*-\s*\d{1,2}\b/gi,
                (m) => addLiteral(m)
            );
            dateResult = parseSmartDate(safeContent, {
                forwardDate: true,
                refDate
            });
        }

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

        const finalTitle = restoreLiterals(dateResult.title || '').replace(/\s+/g, ' ').trim();

        return {
            content: finalTitle,
            priority,
            project_id: projectId,
            new_project_name: newProjectName,
            label_ids: labelIds,
            new_label_names: newLabelNames,
            order_pos: orderPos,
            due: due
        };
    }
}

export default new NLPProcessor();