"""Normalise a regular return only within its explicit year and employment."""
from datetime import date
import re

from .form_data import bounded_review_period


def review_year(data, original):
    years = {value[:4] for key in ('period_start','period_end') if (value := data.get(key))}
    # A legible year in an invalid date is still explicit evidence of the year.
    years.update(m[1] for value in original.values()
                 if (m := re.fullmatch(r'\d{2}\.\d{2}\.(\d{4})', value)))
    if len(years) != 1:
        raise ValueError('Beurteilungsjahr ist nicht eindeutig lesbar. Zeitraum am Original zuordnen.')
    return int(years.pop())


def normalize(data, employment, year):
    if not employment['entry_date']:
        raise ValueError('Eintrittsdatum fehlt; Zeitraum kann nicht sicher ergänzt werden.')
    lower, upper = bounded_review_period(year, employment['entry_date'], employment['exit_date'])
    values = {}
    for key, fallback in (('period_start', lower), ('period_end', upper)):
        try:
            raw = date.fromisoformat(data.get(key, '')).isoformat()
        except (ValueError, TypeError):
            raw = fallback
        values[key] = min(upper, max(lower, raw))
    if values['period_start'] > values['period_end'] or (
        data.get('period_start') and data.get('period_end') and data['period_start'] > data['period_end']
    ):
        values = {'period_start':lower, 'period_end':upper}
    return values
