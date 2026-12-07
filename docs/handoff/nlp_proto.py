import re
from datetime import datetime
import dateparser
from dateparser.search import search_dates
from dateutil.rrule import rrule, DAILY, WEEKLY, MONTHLY, YEARLY, MO, TU, WE, TH, FR, SA, SU

FREQ_MAP = {'DAILY': DAILY, 'WEEKLY': WEEKLY, 'MONTHLY': MONTHLY, 'YEARLY': YEARLY}
DAY_MAP = {'MO': MO, 'TU': TU, 'WE': WE, 'TH': TH, 'FR': FR, 'SA': SA, 'SU': SU}
MONTH_MAP = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12
}
ORDINAL_MAP = {
    'first': 1, '1st': 1, 'second': 2, '2nd': 2, 'third': 3, '3rd': 3,
    'fourth': 4, '4th': 4, 'fifth': 5, '5th': 5, 'last': -1
}

def extract_recurrence_intent(text):
    normalized = text.lower()
    
    m = re.search(r'every(!)?\s+(\d+)([dwmy])\b', normalized)
    if m:
        unit_map = {'d': 'DAILY', 'w': 'WEEKLY', 'm': 'MONTHLY', 'y': 'YEARLY'}
        return {
            'type': 'relative' if m.group(1) else 'absolute',
            'frequency': unit_map[m.group(3)],
            'interval': int(m.group(2)),
            'text': text[m.start():m.end()],
            'start': m.start(),
            'end': m.end()
        }

    m = re.search(r'every(!)?\s*(other)?\s*(\d+)?\s*(day|week|month|year)s?\b', normalized)
    if m:
        is_other = bool(m.group(2))
        interval = int(m.group(3)) if m.group(3) else 1
        interval = 2 if is_other else interval
        unit_str = m.group(4)
        freq = 'DAILY'
        if unit_str.startswith('week'): freq = 'WEEKLY'
        if unit_str.startswith('month'): freq = 'MONTHLY'
        if unit_str.startswith('year'): freq = 'YEARLY'
        return {
            'type': 'relative' if m.group(1) else 'absolute',
            'frequency': freq,
            'interval': interval,
            'text': text[m.start():m.end()],
            'start': m.start(),
            'end': m.end()
        }

    m = re.search(r'every(!)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+(\d{1,2})(st|nd|rd|th)?\b', normalized)
    if m:
        return {
            'type': 'relative' if m.group(1) else 'absolute',
            'frequency': 'YEARLY',
            'interval': 1,
            'by_month': MONTH_MAP[m.group(2)[:3]],
            'by_month_day': int(m.group(3)),
            'text': text[m.start():m.end()],
            'start': m.start(),
            'end': m.end()
        }

    m = re.search(r'every(!)?\s*(other)?\s*(first|second|third|fourth|fifth|last|\d+(?:st|nd|rd|th))?\s*(mon|tue|wed|thu|fri|sat|sun)[a-z]*(\s+of\s+the\s+month)?\b', normalized)
    if m:
        is_other = bool(m.group(2))
        ordinal_str = m.group(3)
        day_str = m.group(4)[:2].upper() 
        
        freq = 'WEEKLY'
        by_day = day_str
        
        if ordinal_str:
            freq = 'MONTHLY'
            ordinal = ORDINAL_MAP.get(ordinal_str)
            if ordinal is None:
                ordinal = int(re.sub(r'\D', '', ordinal_str))
            by_day = f"{ordinal}{day_str}"

        return {
            'type': 'relative' if m.group(1) else 'absolute',
            'frequency': freq,
            'interval': 2 if is_other else 1,
            'by_day': by_day,
            'text': text[m.start():m.end()],
            'start': m.start(),
            'end': m.end()
        }

    m = re.search(r'\b(daily|weekly|monthly|yearly)\b', normalized)
    if m:
        return {
            'type': 'absolute',
            'frequency': m.group(1).upper(),
            'interval': 1,
            'text': text[m.start():m.end()],
            'start': m.start(),
            'end': m.end()
        }

    return None

def generate_rrule(intent, start_date):
    freq = FREQ_MAP[intent['frequency']]
    kw = {'dtstart': start_date, 'interval': intent.get('interval', 1)}
    
    if 'by_month' in intent: kw['bymonth'] = intent['by_month']
    if 'by_month_day' in intent: kw['bymonthday'] = intent['by_month_day']
    if 'by_day' in intent:
        m = re.match(r'^(-?\d+)?([A-Z]{2})$', intent['by_day'])
        if m:
            nth = int(m.group(1)) if m.group(1) else None
            kw['byweekday'] = DAY_MAP[m.group(2)](nth) if nth else DAY_MAP[m.group(2)]
    
    rr = rrule(freq, **kw)
    r_str = str(rr)
    if "INTERVAL=1" not in r_str and kw.get('interval', 1) == 1:
        r_str += ";INTERVAL=1"
    if "RRULE:" in r_str:
        return r_str.split("RRULE:")[1]
    return r_str

def simple_search_dates(text, ref_date):
    matches = []
    # 1. Standalone
    m = None
    for cand in re.finditer(r'\b(today|tomorrow|yesterday|tonight)\b', text, re.IGNORECASE):
        before = text[:cand.start()].split()
        after = text[cand.end():].strip()
        prev = before[-1].lower() if before else ''
        if not before or not after or prev in ('due', 'on', 'by', 'starting', 'starts', 'until', 'till'):
            m = cand
            break
    if m:
        from datetime import timedelta
        d = ref_date
        word = m.group(1).lower()
        if word == 'tomorrow': d += timedelta(days=1)
        elif word == 'yesterday': d -= timedelta(days=1)
        matches.append((m.group(0), d))
        
    # 2. Next/This/Last Day
    days = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
    m = re.search(r'\b(next|this|last)\s+(' + '|'.join(days) + r')\b', text, re.IGNORECASE)
    if m:
        from datetime import timedelta
        dir_word = m.group(1).lower()
        day_word = m.group(2).lower()
        target_weekday = days.index(day_word)
        current_weekday = ref_date.weekday()
        days_ahead = target_weekday - current_weekday
        if days_ahead <= 0:
            days_ahead += 7
        d = ref_date + timedelta(days=days_ahead)
        if dir_word == 'last':
            d -= timedelta(days=7)
        matches.append((m.group(0), d))
        
    # 3. Month Day
    months = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec']
    m = re.search(r'\b(' + '|'.join(months) + r')[a-z]*\s+(\d{1,2})(st|nd|rd|th)?\b', text, re.IGNORECASE)
    if m:
        month_idx = months.index(m.group(1).lower()) + 1
        day = int(m.group(2))
        try:
            d = ref_date.replace(month=month_idx, day=day)
            if d < ref_date:
                d = d.replace(year=d.year + 1)
            matches.append((m.group(0), d))
        except ValueError:
            pass
            
    # 4. Bare Day (e.g. "Friday")
    m = re.search(r'\b(' + '|'.join(days) + r')\b', text, re.IGNORECASE)
    if m and not any(m.group(0).lower() in x[0].lower() for x in matches):
        from datetime import timedelta
        day_word = m.group(1).lower()
        target_weekday = days.index(day_word)
        current_weekday = ref_date.weekday()
        days_ahead = target_weekday - current_weekday
        if days_ahead <= 0:
            days_ahead += 7
        d = ref_date + timedelta(days=days_ahead)
        matches.append((m.group(0), d))

    return matches

def _parse_core(text, ref_date=None, **kwargs):
    if ref_date is None:
        ref_date = datetime.now()
        
    original_text = text

    priority = None
    p_match = re.search(r'(?:^|\s)p([1-4])(?:\s|$)', text, re.IGNORECASE)
    if p_match:
        priority = int(p_match.group(1))
        text = text[:p_match.start()] + ' ' + text[p_match.end():]
        text = text.strip()

    project_name = None
    proj_match = re.search(r'(?:^|\s)\+?#(\w[\w/-]*)', text)
    if proj_match:
        project_name = proj_match.group(1)
        text = text[:proj_match.start()] + ' ' + text[proj_match.end():]
        text = text.strip()

    label_add = []
    label_remove = []
    for l_match in re.finditer(r'(?:^|\s)([+-])?@(\w[\w-]*)', text):
        action = l_match.group(1)
        lname = l_match.group(2)
        if action == '-':
            if lname not in label_remove: label_remove.append(lname)
        else:
            if lname not in label_add: label_add.append(lname)
    text = re.sub(r'(?:^|\s)[+-]?@(\w[\w-]*)', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    
    clear_due_date = False
    clear_match = re.search(r'\b(no due date|remove due date|clear due date)\b', text, re.IGNORECASE)
    if clear_match:
        clear_due_date = True
        text = text[:clear_match.start()] + ' ' + text[clear_match.end():]
        text = text.strip()

    parent_id = None
    clear_parent = False
    parent_match = re.search(r'(?:^|\s)parent:([a-zA-Z0-9\-/#_@]+|none|clear)(?:\s|$)', text, re.IGNORECASE)
    if parent_match:
        val = parent_match.group(1).lower()
        if val in ['none', 'clear']:
            clear_parent = True
        else:
            parent_id = parent_match.group(1)
        text = text[:parent_match.start()] + ' ' + text[parent_match.end():]
        text = text.strip()

    order_pos = None
    order_match = re.search(r'(?:^|\s)pos:(top|bottom)(?:\s|$)', text, re.IGNORECASE) or re.search(r'(?:^|\s)(top|bottom)\s*$', text, re.IGNORECASE)
    if order_match:
        order_pos = order_match.group(1).lower()
        text = text[:order_match.start()] + ' ' + text[order_match.end():]
        text = text.strip()

    order_before = None
    order_after = None
    order_rel_match = re.search(r'(?:^|\s)(before|after):([a-zA-Z0-9\-/#_@]+)(?:\s|$)', text, re.IGNORECASE)
    if order_rel_match:
        dir_ = order_rel_match.group(1).lower()
        if dir_ == 'before':
            order_before = order_rel_match.group(2)
        else:
            order_after = order_rel_match.group(2)
        text = text[:order_rel_match.start()] + ' ' + text[order_rel_match.end():]
        text = text.strip()

    trigger_match = re.search(r'\b(on|due|every|today|tomorrow|next|starting|starts|this|last)\b', text, re.IGNORECASE)
    if not trigger_match and not clear_due_date and not parent_match and not order_match and not order_rel_match:
        return {
            'title': text,
            'due_date': None,
            'recurrence': None,
            'priority': priority,
            'project_name': project_name,
            'label_add': label_add,
            'label_remove': label_remove,
            'parent_id': parent_id,
            'clear_parent': clear_parent,
            'order_pos': order_pos,
            'order_before': order_before,
            'order_after': order_after,
            'clear_due_date': clear_due_date,
            'meta': {'original': original_text, 'date_text_matches': []}
        }

    recurrence = extract_recurrence_intent(text)
    text_to_parse_for_date = text
    
    if recurrence:
        text_to_parse_for_date = text[:recurrence['start']] + text[recurrence['end']:]
        
    due_scope = [m.start() for m in re.finditer(r'\bdue\b', text_to_parse_for_date, re.IGNORECASE)]
    if due_scope:
        text_to_parse_for_date = text_to_parse_for_date[due_scope[-1]:]
    dates_found = simple_search_dates(text_to_parse_for_date, ref_date)
    if not dates_found:
        settings = {'RELATIVE_BASE': ref_date, 'PREFER_DATES_FROM': 'future'}
        dates_found = search_dates(text_to_parse_for_date, settings=settings, languages=['en']) or []
    
    valid_matches = []
    prepositions = ['on', 'due', 'by', 'starting', 'starts', 'in', 'until', 'till']
    standalone = ['today', 'tomorrow', 'tonight', 'yesterday', 'next', 'last', 'this']
    triggers = prepositions + standalone
    
    for match_text, parsed_date in dates_found:
        first_word = match_text.lower().split()[0]
        if first_word in triggers:
            valid_matches.append({'text': match_text, 'date': parsed_date})
            continue
            
        idx = text_to_parse_for_date.find(match_text)
        if idx > 0:
            prefix_text = text_to_parse_for_date[:idx].strip()
            if prefix_text:
                prev_word = prefix_text.split()[-1].lower()
                if prev_word in triggers:
                    start_idx = text_to_parse_for_date.find(prev_word, max(0, idx - len(prev_word) - 5))
                    full_match = text_to_parse_for_date[start_idx : idx + len(match_text)]
                    valid_matches.append({'text': full_match, 'date': parsed_date})
                    continue

    date_token = valid_matches[0] if valid_matches else None
    if date_token:
        rng = re.match(r'\s*-\s*\d{1,2}\b', text_to_parse_for_date[text_to_parse_for_date.find(date_token['text']) + len(date_token['text']):])
        if rng:
            date_token = {'text': date_token['text'] + rng.group(0), 'date': date_token['date']}
    
    anchor_date = date_token['date'] if date_token else ref_date
    due_date = None
    rec_obj = None
    
    if recurrence:
        freq = FREQ_MAP[recurrence['frequency']]
        kw = {'dtstart': anchor_date, 'interval': recurrence.get('interval', 1)}
        if 'by_month' in recurrence: kw['bymonth'] = recurrence['by_month']
        if 'by_month_day' in recurrence: kw['bymonthday'] = recurrence['by_month_day']
        if 'by_day' in recurrence:
            m = re.match(r'^(-?\d+)?([A-Z]{2})$', recurrence['by_day'])
            if m:
                nth = int(m.group(1)) if m.group(1) else None
                kw['byweekday'] = DAY_MAP[m.group(2)](nth) if nth else DAY_MAP[m.group(2)]
        
        rr = rrule(freq, **kw)
        first_inst = rr.after(anchor_date, inc=True)
        due_date = first_inst if first_inst else anchor_date
        
        rec_obj = {
            'type': recurrence['type'],
            'text': recurrence['text'],
            'rrule_string': generate_rrule(recurrence, due_date),
            'frequency': recurrence['frequency'], 
        }
        for k in ['interval', 'by_month', 'by_month_day', 'by_day']:
            if k in recurrence: rec_obj[k] = recurrence[k]
    else:
        due_date = date_token['date'] if date_token else None
        
    matches_to_remove = []
    if date_token:
        idx = text.find(date_token['text'])
        if idx != -1:
            pre = re.search(r'\b(due|on|by)\s+$', text[:idx], re.IGNORECASE)
            if pre:
                idx = pre.start()
            end = text.find(date_token['text'], idx) + len(date_token['text'])
            matches_to_remove.append((idx, end, text[idx:end]))
    if recurrence:
        matches_to_remove.append((recurrence['start'], recurrence['end'], recurrence['text']))
        
    matches_to_remove.sort(key=lambda x: x[0], reverse=True)
    clean_title = text
    for start, end, t in matches_to_remove:
        clean_title = clean_title[:start] + " " + clean_title[end:]
        
    clean_title = re.sub(r'\s+', ' ', clean_title).strip()
    
    connectors = ['starting', 'starts', 'start', 'from', 'at', 'on', 'of', 'by', 'due', 'every']
    pattern = re.compile(r'\s+(' + '|'.join(connectors) + r')$', re.IGNORECASE)
    prev = None
    while clean_title != prev:
        prev = clean_title
        clean_title = pattern.sub('', clean_title).strip()
        
    return {
        'title': clean_title,
        'due_date': due_date,
        'recurrence': rec_obj,
        'priority': priority,
        'project_name': project_name,
        'label_add': label_add,
        'label_remove': label_remove,
        'parent_id': parent_id,
        'clear_parent': clear_parent,
        'order_pos': order_pos,
        'order_before': order_before,
        'order_after': order_after,
        'clear_due_date': clear_due_date,
        'meta': {
            'original': original_text,
            'date_text_matches': [m[2] for m in matches_to_remove]
        }
    }

LITERAL_RE = re.compile(r'"([^"]*)"')
PROJECT_RE = re.compile(r'(?:^|\s)\+?#(?:"([^"]+)"|(\w[\w/-]*))')

def _norm(name):
    return re.sub(r'[\s_\-]+', ' ', name).strip().lower()

def parse(text, ref_date=None, project_exists=None, **kwargs):
    original = text
    # A. project tokens (all of them)
    cands = []
    for m in PROJECT_RE.finditer(text):
        cands.append({'name': m.group(1) or m.group(2), 'start': m.start(), 'end': m.end()})
    chosen = None
    if cands:
        if project_exists is None:
            chosen = cands[0]
        else:
            resolving = [c for c in cands if project_exists(c['name'])]
            if resolving:
                chosen = resolving[-1]
            else:
                non_numeric = [c for c in cands if not c['name'].isdigit()]
                chosen = non_numeric[-1] if non_numeric else None
    if chosen:
        text = text[:chosen['start']] + ' ' + text[chosen['end']:]
    # B. literal segments -> placeholders (also protect leftover #tokens from the core's project regex)
    literals = []
    def _lit(m):
        literals.append(m.group(1)); return f"\x00{len(literals)-1}\x00"
    text = LITERAL_RE.sub(_lit, text)
    def _hash(m):
        literals.append(m.group(0).strip()); return (' ' if m.group(0)[0].isspace() else '') + f"\x00{len(literals)-1}\x00"
    text = re.sub(r'(?:^|\s)\+?#\S+', _hash, text)
    # C. due: normalisation and due none
    clear = False
    m = re.search(r'(?<!\S)due[:\s]\s*(none|clear)\b', text, re.IGNORECASE)
    if m:
        clear = True; text = text[:m.start()] + ' ' + text[m.end():]
    text = re.sub(r'(?i)(?<!\S)due:(?=\S)', 'due ', text)
    res = _parse_core(text.strip(), ref_date=ref_date, **kwargs)
    res['project_name'] = chosen['name'] if chosen else None
    res['project_candidates'] = [c['name'] for c in cands]
    if clear: res['clear_due_date'] = True
    def _restore(t):
        return re.sub(r'\x00(\d+)\x00', lambda mm: literals[int(mm.group(1))], t)
    res['title'] = re.sub(r'\s+', ' ', _restore(res['title'])).strip()
    res['meta']['original'] = original
    res['meta']['unparsed'] = res['title']
    return res
