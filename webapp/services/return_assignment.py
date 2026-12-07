"""Resolve a return from its form and the saved conversation parts.

Called inside the intake transaction. A received Intranet form may create its
own part, but never a dispatch or an additional duty for the other part.
"""
from datetime import date


def candidates(db, data):
    from .word_pdf_imports import matching_cases
    return [p for p in matching_cases(db, data)
            if p['active'] and p['required'] and p['event_status'] not in ('cancelled', 'no_md')
            and (p['event_type'] == 'probation_review') == (data.get('probation') == 'ja')
            and (not data.get('ans') or p['employment_assignment'] == data['ans'])
            and all(not data.get(k) or p[k] == data[k] for k in ('period_start', 'period_end'))]


def select_part(db, data):
    from .word_pdf_imports import matching_cases
    possible = candidates(db, data)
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
    return create_received_part(db, data)


def create_received_part(db, data):
    from .dialog_events import _create_manual_event
    from .part_responsibilities import resolve
    if data.get('document_kind') != 'review':
        raise ValueError('Kein passender Gesprächsteil. Den Ausblick zunächst einem Fall zuordnen.')
    if not all(data.get(k) for k in ('pn', 'manager_pn', 'period_start', 'period_end')):
        raise ValueError('Für einen Rücklauf ohne Auftrag sind Person, Führungskraft und beide Periodengrenzen erforderlich.')
    start, end = date.fromisoformat(data['period_start']), date.fromisoformat(data['period_end'])
    if start > end:
        raise ValueError('Der Zeitraum endet vor seinem Beginn.')
    assignments = db.execute('SELECT * FROM employment_assignments WHERE person_number=?', (data['pn'],)).fetchall()
    matches = []
    for a in assignments:
        if data.get('ans') and a['assignment_number'] != data['ans']:
            continue
        if a['entry_date'] and data['period_start'] < a['entry_date']:
            continue
        if a['exit_date'] and data['period_end'] > a['exit_date']:
            continue
        if data.get('probation')=='ja' and (not a['entry_date'] or not a['probation_end'] or
                data['period_start']!=a['entry_date'] or data['period_end']!=a['probation_end']):
            continue
        # A known reporting line is evidence, unlike the mere existence of the
        # manager elsewhere in the organisation. Historical lines are retained.
        lines = db.execute('''SELECT 1 FROM manager_assignments WHERE employment_id=?
            AND manager_person_number=? AND (valid_from='' OR valid_from<=?)
            AND (valid_to='' OR valid_to>=?)''',
            (a['id'], data['manager_pn'], data['period_end'], data['period_start'])).fetchone()
        if lines:
            matches.append(a)
    if len(matches) != 1:
        raise ValueError('Anstellung und für den Zeitraum gültige Führungskraft sind ohne bestehenden Auftrag nicht eindeutig. Bitte am Original zuordnen.')
    kind = 'probation_review' if data.get('probation') == 'ja' else 'annual'
    event_id = _create_manual_event(db, employee_pn=data['pn'], assignment_number=matches[0]['assignment_number'],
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
