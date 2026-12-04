import re
import uuid
from datetime import date, datetime, timedelta


def parse_rrule(rrule_str):
    result = {}
    if not rrule_str:
        return result
    clean = re.sub(r'^RRULE:', '', rrule_str.strip(), flags=re.IGNORECASE)
    for part in clean.split(';'):
        if '=' in part:
            key, value = part.split('=', 1)
            if key and value:
                result[key] = value
    return result


def _to_local_date(value):
    if value is None:
        return datetime.now().date()
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone().date()
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return datetime.now().date()
        # Try full ISO timestamp first so timezone-aware strings convert to local date
        try:
            iso = s[:-1] + '+00:00' if s.endswith('Z') else s
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is not None:
                return dt.astimezone().date()
            return dt.date()
        except ValueError:
            pass
        date_part = s.split('T')[0]
        y, m, d = [int(x) for x in date_part.split('-')]
        return date(y, m, d)
    raise ValueError(f"Unsupported date value: {value!r}")


def next_occurrence(rrule, due_string, due_date_iso, now=None):
    """
    Calculate the next due date (YYYY-MM-DD) matching public/js/recurrence.js exactly.
    """
    if not rrule or not due_date_iso:
        return None

    is_relative = bool(due_string and '!' in due_string)

    if is_relative:
        try:
            basis = _to_local_date(now)
        except (ValueError, TypeError):
            return None
    else:
        try:
            date_part = str(due_date_iso).split('T')[0]
            y, m, d = [int(num) for num in date_part.split('-')]
            basis = date(y, m, d)
        except (ValueError, TypeError):
            return None

    params = parse_rrule(rrule)
    freq = params.get('FREQ')
    if not freq:
        return None

    try:
        interval = int(params['INTERVAL']) if 'INTERVAL' in params else 1
    except ValueError:
        return None

    if freq == 'DAILY':
        nxt = basis + timedelta(days=interval)
    elif freq == 'WEEKLY':
        nxt = basis + timedelta(days=interval * 7)
    elif freq == 'MONTHLY':
        # JS Date.setMonth overflow semantics (do not clamp)
        total_months = (basis.year * 12 + (basis.month - 1)) + interval
        target_year, target_month_zero = divmod(total_months, 12)
        target_month = target_month_zero + 1
        nxt = date(target_year, target_month, 1) + timedelta(days=basis.day - 1)
    elif freq == 'YEARLY':
        # JS Date.setFullYear overflow semantics (do not clamp)
        target_year = basis.year + interval
        nxt = date(target_year, basis.month, 1) + timedelta(days=basis.day - 1)
    else:
        return None

    return nxt.strftime('%Y-%m-%d')


def spawned_item_id(item_id, next_date):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"gsd-spawn:{item_id}|{next_date}"))