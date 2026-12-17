"""Display formats for dates and moments (Swiss German UI).

Only for visible text. Form values, URLs, file names, exports and stored data stay ISO.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MISSING = 'Nicht hinterlegt'
DASH = '\u2013'


def _parse(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    return datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))


def _local(parsed: datetime) -> datetime:
    if parsed.tzinfo is None:
        return parsed
    try:
        return parsed.astimezone(ZoneInfo('Europe/Zurich'))
    except ZoneInfoNotFoundError:
        return parsed.astimezone()


def datum(value, empty=''):
    """ISO date or moment as ``TT.MM.JJJJ`` (moments in local time); invalid values unchanged."""
    if value is None or str(value).strip() == '':
        return empty
    try:
        return _local(_parse(value)).strftime('%d.%m.%Y')
    except (TypeError, ValueError):
        return str(value)


def zeitpunkt(value, empty=''):
    """ISO moment as ``TT.MM.JJJJ HH:MM`` in Europe/Zurich; a plain date stays a date."""
    if value is None or str(value).strip() == '':
        return empty
    text = str(value).strip()
    try:
        parsed = _parse(value)
    except (TypeError, ValueError):
        return text
    if not isinstance(value, datetime) and len(text) == 10:
        return parsed.strftime('%d.%m.%Y')
    return _local(parsed).strftime('%d.%m.%Y %H:%M')


def zeitraum(start, end, empty=''):
    """Two ISO dates as ``TT.MM.JJJJ – TT.MM.JJJJ``; a missing side is left out."""
    first, last = datum(start), datum(end)
    if first and last:
        return f'{first} {DASH} {last}'
    return first or last or empty


def date_label(value, with_time=False):
    """Former helper: an empty value reads «Nicht hinterlegt»."""
    return zeitpunkt(value, MISSING) if with_time else datum(value, MISSING)


def register(app):
    app.jinja_env.filters.update(datum=datum, zeitpunkt=zeitpunkt, zeitraum=zeitraum)
    app.jinja_env.globals.update(date_label=date_label)
