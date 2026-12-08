import calendar
import re
from datetime import datetime, timedelta
import dateparser


class QueryError(ValueError):
    pass


# Items with no links to non-deleted labels. Shared by the '@no labels'
# token form and the 'label: no labels' key-value form.
_NO_LABELS_SQL = (
    "(SELECT count(*) FROM item_labels il JOIN labels l "
    "ON il.label_id = l.id WHERE il.item_id = i.id "
    "AND IFNULL(l.is_deleted,0) = 0) = 0"
)


class QueryCompiler:
    """
    Python port of the JavaScript QueryCompiler (query-compiler.js).
    Transpiles Todoist-like filter syntax into SQLite SQL.
    """
    def __init__(self):
        self.user_id = None

    def set_context(self, user_id):
        self.user_id = user_id

    def _now(self):
        return datetime.now()

    def compile(self, query):
        if not query or not query.strip():
            return {"sql": "1=1", "params": [], "order_by": None, "fallback_text_search": False}
        
        # Pre-processing
        query = re.sub(r'(?i)no priority', 'p4', query)
        # '@no labels' would otherwise lex as LABEL 'no' + KEYWORD 'labels';
        # rewrite it to the key-value form handled by compile_key_value.
        query = re.sub(r'(?i)@no\s+labels\b', 'label: no labels', query)
        query = re.sub(r'(?i)\bAND\b', '&', query)
        query = re.sub(r'(?i)\bOR\b', '|', query)
        query = re.sub(r'(^|\s)-(?!\d)(?=\S)', r'\1!', query)

        # Extract Sort Directives
        sort_regex = re.compile(r'(?i)(asc|desc):([a-zA-Z]+)')
        order_by = None
        sort_match = sort_regex.search(query)
        cleaned_query = query

        if sort_match:
            dir_ = sort_match.group(1).upper()
            field = sort_match.group(2).lower()
            field_map = {
                'added': 'created_at', 'created': 'created_at',
                'due': 'due_date', 'date': 'due_date',
                'priority': 'priority', 'content': 'content',
                'name': 'content', 'order': 'child_order'
            }
            if field in field_map:
                order_by = f"i.{field_map[field]} {dir_}"
                cleaned_query = cleaned_query.replace(sort_match.group(0), '').strip()
        else:
            # Default to the UI's dense child_order view unless explicitly overridden
            order_by = "i.child_order ASC, i.priority ASC"

        if not cleaned_query or cleaned_query == 'all':
            return {"sql": "1=1", "params": [], "order_by": order_by, "fallback_text_search": False}

        try:
            tokens = self.tokenize(cleaned_query)
            ast = self.parse(tokens)
            res = self.generate_sql(ast)
            res["order_by"] = order_by
            res.setdefault("fallback_text_search", False)
            return res
        except QueryError:
            raise
        except Exception as e:
            # Fallback text search on parse failure. The caller (cmd_ls)
            # surfaces the fallback_text_search flag as a visible warning.
            return {
                "sql": "i.content LIKE ?",
                "params": [f"%{cleaned_query}%"],
                "order_by": order_by,
                "fallback_text_search": True
            }

    # --- 1. LEXER ---
    def tokenize(self, input_str):
        tokens = []
        cursor = 0
        def is_space(c): return re.match(r'\s', c)
        def is_operator(c): return c in ['(', ')', '&', '|', '!']

        while cursor < len(input_str):
            char = input_str[cursor]
            
            if is_space(char):
                cursor += 1
                continue
                
            if is_operator(char):
                tokens.append({'type': 'OPERATOR', 'value': char})
                cursor += 1
                continue

            substr = input_str[cursor:]
            key_match = re.match(r'(?i)^(priority:|project:|label:|context:|section:|due before:|due after:|due on:|due:|date before:|date after:|date:|created before:|created after:|created:|assigned to:|assignee:|added by:|assigned by:|assigner:|search:)', substr)
            
            if key_match:
                key = key_match.group(1).lower().replace(':', '').strip()
                cursor += len(key_match.group(0))
                value = ''
                while cursor < len(input_str) and input_str[cursor] not in ['&', '|', '!']:
                    if input_str[cursor] == ')': break
                    value += input_str[cursor]
                    cursor += 1
                tokens.append({'type': 'KEY_VALUE', 'key': key, 'value': value.strip()})
                continue

            if substr.startswith('##"'):
                end_q = input_str.find('"', cursor + 3)
                if end_q != -1:
                    tokens.append({'type': 'RECURSIVE_PROJECT', 'value': input_str[cursor + 3:end_q]})
                    cursor = end_q + 1
                    continue

            if substr.startswith('#"'):
                end_q = input_str.find('"', cursor + 2)
                if end_q != -1:
                    tokens.append({'type': 'PROJECT', 'value': input_str[cursor + 2:end_q]})
                    cursor = end_q + 1
                    continue

            word = ''
            while cursor < len(input_str) and not is_space(input_str[cursor]) and not is_operator(input_str[cursor]):
                word += input_str[cursor]
                cursor += 1

            if word:
                if word.startswith('##'): tokens.append({'type': 'RECURSIVE_PROJECT', 'value': word[2:]})
                elif word.startswith('#'): tokens.append({'type': 'PROJECT', 'value': word[1:]})
                elif word.startswith('@'): tokens.append({'type': 'LABEL', 'value': word[1:]})
                elif word.startswith('/'): tokens.append({'type': 'SECTION', 'value': word[1:]})
                elif re.match(r'(?i)^p[1-4]$', word): tokens.append({'type': 'PRIORITY', 'value': int(word[1])})
                else: tokens.append({'type': 'KEYWORD', 'value': word})
        
        return tokens

    # --- 2. PARSER ---
    def parse(self, tokens):
        current = [0]

        def peek():
            return tokens[current[0]] if current[0] < len(tokens) else None

        def consume():
            if current[0] < len(tokens):
                tok = tokens[current[0]]
                current[0] += 1
                return tok
            return None

        def parse_expression():
            left = parse_term()
            while peek() and peek()['value'] == '|':
                consume()
                right = parse_term()
                left = {'type': 'OR', 'left': left, 'right': right}
            return left

        def parse_term():
            left = parse_factor()
            while peek() and peek()['value'] not in ['|', ')']:
                if peek()['value'] == '&': consume()
                right = parse_factor()
                left = {'type': 'AND', 'left': left, 'right': right}
            return left

        def parse_factor():
            if peek() and peek()['value'] == '!':
                consume()
                return {'type': 'NOT', 'operand': parse_factor()}
            return parse_primary()

        def parse_primary():
            token = consume()
            if not token:
                raise Exception("Unexpected end")
            if token['value'] == '(':
                expr = parse_expression()
                if peek() and peek()['value'] == ')':
                    consume()
                return expr
            return {'type': 'PREDICATE', 'token': token}

        return parse_expression()

    # --- 3. SQL GENERATOR ---
    def generate_sql(self, ast):
        params = []
        
        def wild(s): return s.replace('*', '%') if s else ''

        def visit(node):
            if node['type'] == 'AND': return f"({visit(node['left'])} AND {visit(node['right'])})"
            if node['type'] == 'OR': return f"({visit(node['left'])} OR {visit(node['right'])})"
            if node['type'] == 'NOT': return f"NOT ({visit(node['operand'])})"
            if node['type'] == 'PREDICATE': return compile_predicate(node['token'])
            # Any other node shape (e.g. a dangling leading '&', where the
            # parser produced left=None) is a malformed expression. Raise a
            # plain ValueError (NOT QueryError, which compile() re-raises for
            # hard filter errors) so compile() degrades to the warned
            # text-search fallback instead of emitting invalid SQL like
            # '((None AND ...))'.
            raise ValueError("Malformed query expression")

        def build_project_subquery(val):
            parts = [p.strip() for p in val.split('/') if p.strip()]
            if '/' in val and len(parts) > 1:
                inner = "SELECT id FROM projects WHERE name LIKE ? AND is_deleted=0 AND (parent_id IS NULL OR parent_id = '')"
                inner_params = [wild(parts[0])]
                for part in parts[1:-1]:
                    inner = f"SELECT id FROM projects WHERE name LIKE ? AND is_deleted=0 AND parent_id IN ({inner})"
                    inner_params = [wild(part)] + inner_params
                sub = (
                    "SELECT id FROM projects WHERE is_deleted=0 AND "
                    f"(name LIKE ? OR (name LIKE ? AND parent_id IN ({inner})))"
                )
                return sub, [wild(val), wild(parts[-1])] + inner_params
            return "SELECT id FROM projects WHERE name LIKE ? AND is_deleted=0", [wild(val)]

        def compile_predicate(token):
            val = token.get('value', '')
            ttype = token['type']

            if ttype == 'PROJECT':
                sub, sub_params = build_project_subquery(val)
                params.extend(sub_params)
                return f"i.project_id IN ({sub})"
            
            if ttype == 'RECURSIVE_PROJECT':
                sub, sub_params = build_project_subquery(val)
                params.extend(sub_params)
                return f"""i.project_id IN (
                    WITH RECURSIVE tree AS (
                        {sub}
                        UNION ALL
                        SELECT p.id FROM projects p JOIN tree t ON p.parent_id = t.id WHERE p.is_deleted=0
                    ) SELECT id FROM tree
                )"""
                
            if ttype == 'SECTION':
                params.append(wild(val))
                return "i.section_id IN (SELECT id FROM sections WHERE name LIKE ? AND is_deleted=0)"
                
            if ttype == 'LABEL':
                if val == 'no labels':
                    return _NO_LABELS_SQL
                params.append(wild(val))
                return "i.id IN (SELECT item_id FROM item_labels il JOIN labels l ON il.label_id = l.id WHERE l.name LIKE ? AND l.is_deleted=0)"
                
            if ttype == 'PRIORITY':
                params.append(val)
                return "i.priority = ?"
                
            if ttype == 'KEY_VALUE':
                return compile_key_value(token['key'], token['value'])

            if ttype == 'KEYWORD':
                return compile_keyword(val)

            # A bare operator token reached as a predicate (e.g. a dangling
            # leading '&'). Raise a plain ValueError (NOT QueryError, which
            # compile() re-raises for hard filter errors) so compile() degrades
            # to the warned text-search fallback instead of emitting None into
            # the SQL like '((None AND ...))'.
            raise ValueError(f"Unexpected operator token '{val}' in predicate position")

        def compile_keyword(word):
            lc = word.lower()
            if lc == 'today':
                params.append(f"{self.get_date_str(0)}%")
                return "i.due_date LIKE ?"
            if lc == 'tomorrow':
                params.append(f"{self.get_date_str(1)}%")
                return "i.due_date LIKE ?"
            if lc == 'yesterday':
                params.append(f"{self.get_date_str(-1)}%")
                return "i.due_date LIKE ?"
            if lc in ['overdue', 'od']:
                params.append(self.get_date_str(0))
                return "(i.due_date < ? AND i.checked = 0)"
            if lc == 'subtask': return "i.parent_id IS NOT NULL"
            if lc in ['nodate', 'no date']: return "i.due_date IS NULL"
            if lc in ['done', 'completed']: return "i.checked = 1"
            if lc in ['uncompleted', 'active']: return "i.checked = 0"
            
            params.append(f"%{word}%")
            return "i.content LIKE ?"

        def resolve_user(u):
            if u.lower() == 'me': return self.user_id or 'NO_USER_CONTEXT'
            return u

        def parse_date_internal(d_str, forward=True):
            s = d_str.strip()
            if not s:
                raise QueryError(f"Could not understand date '{s}'")

            now = self._now()

            # 1. Relative offset: e.g. "1 week", "+7 days", "-7 days", "2 months"
            rel_match = re.match(r'(?i)^([+-]?\d+)\s*(day|week|month|year)s?$', s)
            if rel_match:
                num = int(rel_match.group(1))
                unit = rel_match.group(2).lower()
                if unit == 'day':
                    return (now + timedelta(days=num)).strftime('%Y-%m-%d')
                if unit == 'week':
                    return (now + timedelta(days=num * 7)).strftime('%Y-%m-%d')
                if unit == 'month':
                    total_months = (now.year * 12 + (now.month - 1)) + num
                    year, month_zero = divmod(total_months, 12)
                    month = month_zero + 1
                    day = min(now.day, calendar.monthrange(year, month)[1])
                    return f"{year:04d}-{month:02d}-{day:02d}"
                if unit == 'year':
                    year = now.year + num
                    day = min(now.day, calendar.monthrange(year, now.month)[1])
                    return f"{year:04d}-{now.month:02d}-{day:02d}"

            # 2. Basic relative keywords
            d_lower = s.lower()
            if d_lower == 'today': return self.get_date_str(0)
            if d_lower == 'tomorrow': return self.get_date_str(1)
            if d_lower == 'yesterday': return self.get_date_str(-1)

            # 3. ISO YYYY-MM-DD
            if re.match(r'^\d{4}-\d{2}-\d{2}$', s):
                try:
                    datetime.strptime(s, '%Y-%m-%d')
                    return s
                except ValueError:
                    raise QueryError(f"Could not understand date '{s}'")

            # 4. Natural language via dateparser
            parsed = dateparser.parse(
                s,
                languages=['en'],
                settings={'RELATIVE_BASE': now, 'PREFER_DATES_FROM': 'future'}
            )
            if parsed:
                return parsed.strftime('%Y-%m-%d')

            raise QueryError(f"Could not understand date '{s}'")

        def compile_key_value(key, val):
            if key in ('label', 'context') and val.strip().lower() == 'no labels':
                return _NO_LABELS_SQL

            if key == 'priority':
                digits = re.sub(r'\D', '', val)
                if not digits or int(digits) not in (1, 2, 3, 4):
                    raise QueryError(f"Could not understand priority '{val}'")
                p_val = int(digits)
                params.append(p_val)
                return "i.priority = ?"
            elif key == 'project':
                sub, sub_params = build_project_subquery(val)
                params.extend(sub_params)
                return f"i.project_id IN ({sub})"
            elif key in ['label', 'context']:
                params.append(wild(val))
                return "i.id IN (SELECT item_id FROM item_labels il JOIN labels l ON il.label_id = l.id WHERE l.name LIKE ? AND l.is_deleted=0)"
            elif key == 'section':
                params.append(wild(val))
                return "i.section_id IN (SELECT id FROM sections WHERE name LIKE ? AND is_deleted=0)"
            elif key == 'parent':
                if val.lower() == 'none':
                    return "i.parent_id IS NULL"
                # Simple exact match for short or long IDs
                params.append(f"{val}%")
                return "i.parent_id LIKE ?"
            elif key == 'search':
                params.append(f"%{val}%")
                return "i.content LIKE ?"
            elif key == 'assigned to':
                if val.lower() == 'me':
                    params.append(resolve_user(val))
                    return "i.responsible_uid = ?"
                elif val.lower() == 'others':
                    params.append(resolve_user('me'))
                    return "(i.responsible_uid IS NOT NULL AND i.responsible_uid != ?)"
                return "0=1"
            elif key == 'added by':
                params.append(resolve_user(val))
                return "i.added_by_uid = ?"
            elif key in ['due before', 'date before']:
                params.append(parse_date_internal(val, True))
                return "i.due_date < ?"
            elif key in ['due after', 'date after']:
                params.append(parse_date_internal(val, True) + 'T23:59:59')
                return "i.due_date > ?"
            elif key in ['due', 'due on', 'date']:
                params.append(f"{parse_date_internal(val, True)}%")
                return "i.due_date LIKE ?"
            elif key == 'created':
                params.append(f"{parse_date_internal(val, False)}%")
                return "i.created_at LIKE ?"
            elif key == 'created before':
                params.append(parse_date_internal(val, False))
                return "i.created_at < ?"
            elif key == 'created after':
                params.append(parse_date_internal(val, False))
                return "i.created_at > ?"
            raise QueryError(f"Unknown filter '{key}:'")

        sql = visit(ast)
        return {"sql": sql, "params": params}

    def get_date_str(self, offset_days=0):
        d = self._now() + timedelta(days=offset_days)
        return d.strftime('%Y-%m-%d')