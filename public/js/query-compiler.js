import { parse as parseSmartDate } from '../vendor/smartdate.js';

/**
 * Query Compiler (Advanced)
 * Transpiles Todoist-like filter syntax into SQLite SQL.
 * Supported Syntax Updates:
 * - Sorting: asc:added, desc:due, asc:priority
 */

// Items with no links to non-deleted labels. Shared by the '@no labels'
// token form and the 'label: no labels' key-value form (mirrors Python).
const NO_LABELS_SQL =
    "(SELECT count(*) FROM item_labels il JOIN labels l " +
    "ON il.label_id = l.id WHERE il.item_id = i.id " +
    "AND IFNULL(l.is_deleted,0) = 0) = 0";

class QueryCompiler {
    constructor() {
        this.userId = null;
    }

    setContext(userId) {
        this.userId = userId;
    }

    compile(query) {
        if (!query || !query.trim()) return { sql: "1=1", params: [], orderBy: null };

        // Pre-processing
        query = query.replace(/no priority/gi, 'p4');
        // '@no labels' would otherwise lex as LABEL 'no' + KEYWORD 'labels';
        // rewrite it to the key-value form handled by compileKeyValue.
        query = query.replace(/@no\s+labels\b/gi, 'label: no labels');
        query = query.replace(/\bAND\b/gi, '&').replace(/\bOR\b/gi, '|');
        query = query.replace(/(^|\s)-(?!\d)(?=\S)/g, '$1!'); // Negative '-' to '!'

        // Extract Sort Directives
        // Regex looks for "asc:word" or "desc:word"
        // We extract them, build the orderBy string, and remove them from the query
        const sortRegex = /(asc|desc):([a-zA-Z]+)/gi;
        let orderBy = null;
        let sortMatch;
        let cleanedQuery = query;

        // Note: Currently only supporting one sort directive per query for simplicity
        if ((sortMatch = sortRegex.exec(query)) !== null) {
            const dir = sortMatch[1].toUpperCase(); // ASC or DESC
            const field = sortMatch[2].toLowerCase();
            
            // Map friendlier names to DB columns
            const fieldMap = {
                'added': 'created_at',
                'created': 'created_at',
                'due': 'due_date',
                'date': 'due_date',
                'priority': 'priority',
                'content': 'content',
                'name': 'content',
                'order': 'child_order'
            };

            if (fieldMap[field]) {
                orderBy = `i.${fieldMap[field]} ${dir}`;
                // Remove the string from query so it doesn't try to parse as text
                cleanedQuery = cleanedQuery.replace(sortMatch[0], '').trim();
            }
        }
        
        // If cleanedQuery became empty, treat as "all" (1=1)
        if (!cleanedQuery) cleanedQuery = "all"; 
        // Note: "all" isn't a special keyword in lexer yet, but tokenize handles generic words as text search.
        // We handle empty specifically:
        if (!cleanedQuery || cleanedQuery === 'all') {
            return { sql: "1=1", params: [], orderBy, fallbackTextSearch: false };
        }

        try {
            const tokens = this.tokenize(cleanedQuery);
            const ast = this.parse(tokens);
            const res = this.generateSQL(ast);
            return { ...res, orderBy, fallbackTextSearch: false };
        } catch (e) {
            console.error("Query Compile Error:", e);
            // Fallback: Text search. The fallbackTextSearch flag lets callers
            // surface a visible warning (mirrors the Python CLI).
            return {
                sql: "i.content LIKE ?",
                params: [`%${cleanedQuery}%`],
                orderBy,
                fallbackTextSearch: true
            };
        }
    }

    // --- 1. LEXER ---
    tokenize(input) {
        const tokens = [];
        let cursor = 0;
        
        const isSpace = (char) => /\s/.test(char);
        const isOperator = (char) => ['(', ')', '&', '|', '!'].includes(char);
        
        while (cursor < input.length) {
            let char = input[cursor];

            // Skip whitespace
            if (isSpace(char)) {
                cursor++;
                continue;
            }

            // Boolean Operators
            if (isOperator(char)) {
                tokens.push({ type: 'OPERATOR', value: char });
                cursor++;
                continue;
            }

            // Key:Value pairs (e.g., "due before: today")
            const substr = input.slice(cursor);
            const keyMatch = substr.match(/^(priority:|project:|label:|context:|section:|due before:|due after:|due on:|due:|date before:|date after:|date:|created before:|created after:|created:|assigned to:|assignee:|added by:|assigned by:|assigner:|search:)/i);
            
            if (keyMatch) {
                const key = keyMatch[1].toLowerCase().replace(':', '');
                cursor += keyMatch[0].length;
                
                // Extract value (until next operator or end)
                let value = '';
                while (cursor < input.length && !['&', '|', '!'].includes(input[cursor])) {
                    if (input[cursor] === ')') break;
                    value += input[cursor];
                    cursor++;
                }
                tokens.push({ type: 'KEY_VALUE', key, value: value.trim() });
                continue;
            }

            // Quoted multi-word project tokens: #"Multi Word" or ##"Multi Word"
            if (substr.startsWith('##"')) {
                const endQ = input.indexOf('"', cursor + 3);
                if (endQ !== -1) {
                    tokens.push({ type: 'RECURSIVE_PROJECT', value: input.slice(cursor + 3, endQ) });
                    cursor = endQ + 1;
                    continue;
                }
            }
            if (substr.startsWith('#"')) {
                const endQ = input.indexOf('"', cursor + 2);
                if (endQ !== -1) {
                    tokens.push({ type: 'PROJECT', value: input.slice(cursor + 2, endQ) });
                    cursor = endQ + 1;
                    continue;
                }
            }

            // Standard Tokens
            let word = '';
            while (cursor < input.length && !isSpace(input[cursor]) && !isOperator(input[cursor])) {
                word += input[cursor];
                cursor++;
            }

            if (word) {
                if (word.startsWith('##')) tokens.push({ type: 'RECURSIVE_PROJECT', value: word.substring(2) });
                else if (word.startsWith('#')) tokens.push({ type: 'PROJECT', value: word.substring(1) });
                else if (word.startsWith('@')) tokens.push({ type: 'LABEL', value: word.substring(1) });
                else if (word.startsWith('/')) tokens.push({ type: 'SECTION', value: word.substring(1) });
                else if (/^p[1-4]$/i.test(word)) tokens.push({ type: 'PRIORITY', value: parseInt(word[1]) });
                else tokens.push({ type: 'KEYWORD', value: word });
            }
        }
        return tokens;
    }

    // --- 2. PARSER ---
    parse(tokens) {
        let current = 0;
        const peek = () => tokens[current];
        const consume = () => tokens[current++];

        const parseExpression = () => {
            let left = parseTerm();
            while (peek() && peek().value === '|') {
                consume();
                const right = parseTerm();
                left = { type: 'OR', left, right };
            }
            return left;
        };

        const parseTerm = () => {
            let left = parseFactor();
            // Implicit AND when next token is not an OR ('|') and not a closing paren
            while (peek() && peek().value !== '|' && peek().value !== ')') {
                if (peek().value === '&') consume();
                const right = parseFactor();
                left = { type: 'AND', left, right };
            }
            return left;
        };

        const parseFactor = () => {
            if (peek() && peek().value === '!') {
                consume();
                return { type: 'NOT', operand: parseFactor() };
            }
            return parsePrimary();
        };

        const parsePrimary = () => {
            const token = consume();
            if (!token) throw new Error("Unexpected end");

            if (token.value === '(') {
                const expr = parseExpression();
                if (peek() && peek().value === ')') consume();
                return expr;
            }

            return { type: 'PREDICATE', token };
        };

        return parseExpression();
    }

    // --- 3. SQL GENERATOR ---
    generateSQL(ast) {
        let params = [];
        
        const wild = (str) => str ? str.replace(/\*/g, '%') : '';

        const visit = (node) => {
            if (node.type === 'AND') return `(${visit(node.left)} AND ${visit(node.right)})`;
            if (node.type === 'OR') return `(${visit(node.left)} OR ${visit(node.right)})`;
            if (node.type === 'NOT') return `NOT (${visit(node.operand)})`;
            if (node.type === 'PREDICATE') return compilePredicate(node.token);
            // Any other node shape (e.g. a dangling leading '&', where the
            // parser produced left=null) is a malformed expression; throw so
            // compile() degrades to the warned text-search fallback instead
            // of emitting invalid SQL like '(NULL AND ...)'.
            throw new Error('Malformed query expression');
        };

        const buildProjectSubquery = (val) => {
            const parts = val.split('/').map(p => p.trim()).filter(Boolean);
            if (val.includes('/') && parts.length > 1) {
                let inner = `SELECT id FROM projects WHERE name LIKE ? AND is_deleted=0 AND (parent_id IS NULL OR parent_id = '')`;
                let innerParams = [wild(parts[0])];
                for (const part of parts.slice(1, -1)) {
                    inner = `SELECT id FROM projects WHERE name LIKE ? AND is_deleted=0 AND parent_id IN (${inner})`;
                    innerParams = [wild(part), ...innerParams];
                }
                const sub = `SELECT id FROM projects WHERE is_deleted=0 AND (name LIKE ? OR (name LIKE ? AND parent_id IN (${inner})))`;
                return { sub, subParams: [wild(val), wild(parts[parts.length - 1]), ...innerParams] };
            }
            return { sub: `SELECT id FROM projects WHERE name LIKE ? AND is_deleted=0`, subParams: [wild(val)] };
        };

        const compilePredicate = (token) => {
            const val = token.value;

            switch (token.type) {
                case 'PROJECT': {
                    const { sub, subParams } = buildProjectSubquery(val);
                    params.push(...subParams);
                    return `i.project_id IN (${sub})`;
                }
                
                case 'RECURSIVE_PROJECT': {
                    const { sub, subParams } = buildProjectSubquery(val);
                    params.push(...subParams);
                    return `i.project_id IN (
                        WITH RECURSIVE tree AS (
                            ${sub}
                            UNION ALL
                            SELECT p.id FROM projects p JOIN tree t ON p.parent_id = t.id WHERE p.is_deleted=0
                        ) SELECT id FROM tree
                    )`;
                }

                case 'SECTION':
                    params.push(wild(val));
                    return `i.section_id IN (SELECT id FROM sections WHERE name LIKE ? AND is_deleted=0)`;

                case 'LABEL':
                    if (val === 'no labels') return NO_LABELS_SQL;
                    params.push(wild(val));
                    return `i.id IN (SELECT item_id FROM item_labels il JOIN labels l ON il.label_id = l.id WHERE l.name LIKE ? AND l.is_deleted=0)`;

                case 'PRIORITY':
                    params.push(val);
                    return `i.priority = ?`;

                case 'KEY_VALUE':
                    return compileKeyValue(token.key, token.value);

                case 'KEYWORD':
                    return compileKeyword(val);

                default:
                    // A bare operator token reached as a predicate (e.g. a
                    // dangling leading '&'). Throw so compile() degrades to the
                    // warned text-search fallback instead of emitting null into
                    // the SQL like '((null AND ...))'.
                    throw new Error(`Unexpected operator token '${val}' in predicate position`);
            }
        };

        const compileKeyword = (word) => {
            const lc = word.toLowerCase();
            if (lc === 'today') {
                params.push(`${this.getDateStr(0)}%`);
                return `i.due_date LIKE ?`;
            }
            if (lc === 'tomorrow') {
                params.push(`${this.getDateStr(1)}%`);
                return `i.due_date LIKE ?`;
            }
            if (lc === 'yesterday') {
                params.push(`${this.getDateStr(-1)}%`);
                return `i.due_date LIKE ?`;
            }
            if (lc === 'overdue' || lc === 'od') {
                params.push(this.getDateStr(0));
                return `(i.due_date < ? AND i.checked = 0)`;
            }
            if (lc === 'subtask') return `i.parent_id IS NOT NULL`;
            if (lc === 'nodate' || lc === 'no date') return `i.due_date IS NULL`;
            if (lc === 'done' || lc === 'completed') return `i.checked = 1`;
            if (lc === 'uncompleted' || lc === 'active') return `i.checked = 0`;
            
            params.push(`%${word}%`);
            return `i.content LIKE ?`;
        };

        const compileKeyValue = (key, val) => {
            const resolveUser = (u) => {
                if (u.toLowerCase() === 'me') return this.userId || 'NO_USER_CONTEXT';
                return u; 
            };

            const parseDate = (dStr, forward = true) => {
                const relMatch = dStr.match(/^([+-]?\d+)\s*(day|week|month|year)s?$/i);
                if (relMatch) {
                    const num = parseInt(relMatch[1]);
                    const unit = relMatch[2].toLowerCase();
                    const d = new Date();
                    if (unit.startsWith('day')) d.setDate(d.getDate() + num);
                    if (unit.startsWith('week')) d.setDate(d.getDate() + (num * 7));
                    if (unit.startsWith('month')) d.setMonth(d.getMonth() + num);
                    if (unit.startsWith('year')) d.setFullYear(d.getFullYear() + num);
                    return this.formatLocal(d);
                }
                const dLower = dStr.toLowerCase();
                if (dLower === 'today') return this.getDateStr(0);
                if (dLower === 'tomorrow') return this.getDateStr(1);
                if (dLower === 'yesterday') return this.getDateStr(-1);

                try {
                    const parsed = parseSmartDate(dStr, { forwardDate: forward, refDate: new Date() });
                    if (parsed && parsed.dueDate) return this.formatLocal(parsed.dueDate);
                } catch (e) {}

                const ts = Date.parse(dStr);
                if (!isNaN(ts)) return this.formatLocal(new Date(ts));
                return this.getDateStr(0);
            };

            switch (key) {
                case 'priority':
                    const pVal = parseInt(val.replace(/\D/g, ''));
                    params.push(pVal || 4);
                    return `i.priority = ?`;
                case 'project': {
                    const { sub, subParams } = buildProjectSubquery(val);
                    params.push(...subParams);
                    return `i.project_id IN (${sub})`;
                }
                case 'label':
                    if (val.trim().toLowerCase() === 'no labels') return NO_LABELS_SQL;
                    params.push(wild(val));
                    return `i.id IN (SELECT item_id FROM item_labels il JOIN labels l ON il.label_id = l.id WHERE l.name LIKE ? AND l.is_deleted=0)`;
                case 'section':
                    params.push(wild(val));
                    return `i.section_id IN (SELECT id FROM sections WHERE name LIKE ? AND is_deleted=0)`;
                case 'search':
                    params.push(`%${val}%`);
                    return `i.content LIKE ?`;
                case 'assigned to':
                    if (val.toLowerCase() === 'me') {
                        params.push(resolveUser(val));
                        return `i.responsible_uid = ?`;
                    } else if (val.toLowerCase() === 'others') {
                        params.push(resolveUser('me'));
                        return `(i.responsible_uid IS NOT NULL AND i.responsible_uid != ?)`;
                    }
                    return `0=1`;
                case 'added by':
                    params.push(resolveUser(val));
                    return `i.added_by_uid = ?`;
                case 'due before': case 'date before':
                    params.push(parseDate(val, true));
                    return `i.due_date < ?`;
                case 'due after': case 'date after':
                    params.push(parseDate(val, true) + 'T23:59:59');
                    return `i.due_date > ?`;
                case 'due': case 'due on': case 'date':
                    params.push(`${parseDate(val, true)}%`);
                    return `i.due_date LIKE ?`;
                case 'created':
                    params.push(`${parseDate(val, false)}%`);
                    return `i.created_at LIKE ?`;
                case 'created before':
                    params.push(parseDate(val, false));
                    return `i.created_at < ?`;
                case 'created after':
                    params.push(parseDate(val, false));
                    return `i.created_at > ?`;
            }
            // Unknown filter keys are a hard error: silently matching
            // everything (the old "1=1" fallback) is indefensible.
            throw new Error(`Unknown filter '${key}:'`);
        };

        const sql = visit(ast);
        return { sql, params };
    }

    formatLocal(d) {
        return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    }

    getDateStr(offsetDays = 0) {
        const d = new Date();
        d.setDate(d.getDate() + offsetDays);
        return this.formatLocal(d);
    }
}

export default new QueryCompiler();