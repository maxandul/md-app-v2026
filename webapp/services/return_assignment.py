"""Resolve a return from its form and the saved conversation parts.

Called inside the intake transaction. A received Intranet form may create its
own part, but never a dispatch or an additional duty for the other part.
"""
from datetime import date


class EmploymentNotUnique(ValueError):
    """No or several employments fit a return without an existing part.

    Same message as before; ``count`` only lets a read-only caller tell the
    two cases apart without inspecting the text.
    """

    def __init__(self, message: str, count: int):
        super().__init__(message)
        self.count = count


def candidates(db, data, *, normalize_review=False):
    from .word_pdf_imports import matching_cases
    if normalize_review:
        from .import_periods import normalize
        result = []
        for part in matching_cases(db, data):
            if (not part['active'] or not part['required'] or part['event_status'] in ('cancelled','no_md')
                or part['event_type']=='probation_review'
                or (data.get('ans') and part['employment_assignment']!=data['ans'])):
                continue
            employment = db.execute('SELECT * FROM employment_assignments WHERE person_number=? AND assignment_number=?',
                                    (data['pn'],part['employment_assignment'])).fetchone()
            if not employment['entry_date'] and (not data.get('manager_pn') or part['manager_pn']==data['manager_pn']):
                raise ValueError('Eintrittsdatum einer möglichen Anstellung fehlt. Zuordnung und Zeitraum zuerst prüfen.')
            try:
                period = normalize(data, employment, int(data['period_end'][:4]))
            except ValueError:
                continue
            if part['period_start'] <= period['period_start'] <= period['period_end'] <= part['period_end']:
                result.append(part)
        return result
    return [p for p in matching_cases(db, data)
            if p['active'] and p['required'] and p['event_status'] not in ('cancelled', 'no_md')
            and (p['event_type'] == 'probation_review') == (data.get('probation') == 'ja')
            and (not data.get('ans') or p['employment_assignment'] == data['ans'])
            and all(not data.get(k) or p[k] == data[k] for k in ('period_start', 'period_end'))]


def select_part(db, data, *, normalize_review=False):
    from .word_pdf_imports import matching_cases
    possible = candidates(db, data, normalize_review=normalize_review)
    exact = [p for p in possible if not data.get('manager_pn') or p['manager_pn'] == data['manager_pn']]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise ValueError('Mehrere Gesprächsteile passen. Bitte Anstellung und Zeitraum am Original vergleichen.')
    if possible:
        names = ', '.join(dict.fromkeys(p['manager_name'] for p in possible))
        sender = db.execute('SELECT first_name,last_name FROM persons WHERE person_number=?',
                            (data.get('manager_pn', ''),)).fetchone()
        name = ' '.join(sender) if sender else data.get('manager_pn', '')
        raise ValueError(f'Eingereicht von {name}; für diesen Gesprächsteil zuständig: {names}. '
                         'HR entscheidet, ob die eingereichte Fassung die Pflicht erfüllt oder die aktuelle Fassung weiter erwartet wird.')
    # Never create around an existing, waived, cancelled or differently dated
    # part. A competing version remains a decision on that existing case.
    if any((p['event_type']=='probation_review') == (data.get('probation')=='ja')
           for p in matching_cases(db, data)):
        raise ValueError('Ein Gesprächsteil für dieses Jahr besteht bereits. Abweichenden Zeitraum oder aufgehobenen Auftrag am Original klären.')
    return create_received_part(db, data, normalize_review=normalize_review)


def received_part_match(db, data, *, normalize_review=False):
    """Read-only: the single employment a return without an existing part fits.

    Returns ``(employment, data)``; raises ValueError when it is not unique.
    """
    if data.get('document_kind') != 'review':
        raise ValueError('Kein passender Gesprächsteil. Den Ausblick zunächst einem Fall zuordnen.')
    required = ('pn','manager_pn','period_end') if normalize_review else ('pn','manager_pn','period_start','period_end')
    if not all(data.get(k) for k in required):
        raise ValueError('Für einen Rücklauf ohne Auftrag sind Person, Führungskraft und beide Periodengrenzen erforderlich.')
    if not normalize_review and date.fromisoformat(data['period_start']) > date.fromisoformat(data['period_end']):
        raise ValueError('Der Zeitraum endet vor seinem Beginn.')
    assignments = db.execute('SELECT * FROM employment_assignments WHERE person_number=?', (data['pn'],)).fetchall()
    matches = []
    for a in assignments:
        if data.get('ans') and a['assignment_number'] != data['ans']:
            continue
        candidate = data
        if normalize_review:
            from .import_periods import normalize
            if not a['entry_date']:
                year=data['period_end'][:4]
                line=db.execute('''SELECT 1 FROM manager_assignments WHERE employment_id=?
                    AND manager_person_number=? AND (valid_from='' OR valid_from<=?)
                    AND (valid_to='' OR valid_to>=?)''',
                    (a['id'],data['manager_pn'],year+'-12-31',year+'-01-01')).fetchone()
                if line and (not a['exit_date'] or a['exit_date']>=year+'-01-01'):
                    raise ValueError('Eintrittsdatum einer möglichen Anstellung fehlt. Zuordnung und Zeitraum zuerst prüfen.')
                continue
            try:
                candidate = {**data, **normalize(data,a,int(data['period_end'][:4]))}
            except ValueError:
                continue
        if a['entry_date'] and candidate['period_start'] < a['entry_date']:
            continue
        if a['exit_date'] and candidate['period_end'] > a['exit_date']:
            continue
        if data.get('probation')=='ja' and (not a['entry_date'] or not a['probation_end'] or
                data['period_start']!=a['entry_date'] or data['period_end']!=a['probation_end']):
            continue
        # A known reporting line is evidence, unlike the mere existence of the
        # manager elsewhere in the organisation. Historical lines are retained.
        lines = db.execute('''SELECT 1 FROM manager_assignments WHERE employment_id=?
            AND manager_person_number=? AND (valid_from='' OR valid_from<=?)
            AND (valid_to='' OR valid_to>=?)''',
            (a['id'], data['manager_pn'], candidate['period_end'], candidate['period_start'])).fetchone()
        if lines:
            matches.append((a,candidate))
    if len(matches) != 1:
        raise EmploymentNotUnique('Anstellung und für den Zeitraum gültige Führungskraft sind ohne bestehenden Auftrag nicht eindeutig. Bitte am Original zuordnen.',
                                  len(matches))
    return matches[0]


def create_received_part(db, data, *, normalize_review=False):
    from .dialog_events import _create_manual_event
    from .part_responsibilities import resolve
    employment,data = received_part_match(db, data, normalize_review=normalize_review)
    end = date.fromisoformat(data['period_end'])
    kind = 'probation_review' if data.get('probation') == 'ja' else 'annual'
    event_id = _create_manual_event(db, employee_pn=data['pn'], assignment_number=employment['assignment_number'],
        manager_pn=data['manager_pn'], event_type=kind, required_scope='review_only', review_year=end.year,
        period_start=data['period_start'], period_end=data['period_end'],
        reason='Eindeutiger PDF-Rücklauf ohne vorherigen Gesprächsauftrag (Intranet).', commit=False)
    event = db.execute('SELECT * FROM dialog_events WHERE event_id=?',(event_id,)).fetchone()
    # An event-specific line must not change the current reporting line.
    db.execute('UPDATE manager_assignments SET active=0 WHERE id=?',(event['manager_assignment_id'],))
    if not db.execute('SELECT 1 FROM dialog_events WHERE employment_id=? AND review_year=? AND sap_leading=1',(event['employment_id'],end.year)).fetchone():
        db.execute('UPDATE dialog_events SET sap_leading=1 WHERE event_id=?',(event_id,))
    db.execute("UPDATE dialog_events SET source='rule' WHERE event_id=?",(event_id,))
    return resolve(db, event_id, 'review')
