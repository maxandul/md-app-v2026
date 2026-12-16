"""The page «Heute»: what HR decides, what waits for managers, what one batch step settles.

Every number is taken from the function or query of the page its line links to
(``hr_views.task_counts`` for /arbeit, ``return_overview.group_of`` for the
intake page, ``inspect_sap_upload`` for the SAP page, the reminder query for the
reminder page). Nothing is stored; the facts live for one request.
"""
from datetime import date

from . import hr_views
from .return_overview import number

# Kinds of the task list shown as one line «Zu entscheiden» (open tasks, linked to /arbeit).
# PDF intakes and the SAP file have lines of their own, from the pages where HR settles them.
DECIDE_KINDS = (
    ('Rücklauf', ('Rücklauf: Ablage im Personaldossier oder Nachweis klären',
                  'Rückläufe: Ablage im Personaldossier oder Nachweis klären')),
    ('Postfach', ('Mailanliegen im Postfach prüfen', 'Mailanliegen im Postfach prüfen')),
    ('Ziele', ('Ziel-Aufgabe bearbeiten', 'Ziel-Aufgaben bearbeiten')),
    ('Versand', ('Angefangener Versand fortsetzen', 'Angefangene Versände fortsetzen')),
    ('Gesprächsteil', ('Ausblick nach der Probezeit entscheiden', 'Ausblicke nach der Probezeit entscheiden')),
    ('Feedback', ('Feedbacksammlung bündeln oder Übergabe fortsetzen',
                  'Feedbacksammlungen bündeln oder Übergabe fortsetzen')),
    ('Stammdaten', ('SAP-Abgleich mit offenen Änderungen prüfen', 'SAP-Abgleiche mit offenen Änderungen prüfen')),
    ('Zuordnung', ('Gespräch einem Durchlauf zuordnen', 'Gespräche einem Durchlauf zuordnen')),
)
EMPTY = {'decide': 'Nichts zu entscheiden.', 'waiting': 'Keine ausstehenden Rückmeldungen.',
         'ready': 'Nichts bereit für einen Sammelschritt.'}


def line(key, count, texts, endpoint, sub=False, note='', **args):
    """One line: number, what (``texts``: one text or singular and plural), page where HR settles it."""
    text = texts if isinstance(texts, str) else texts[0] if count == 1 else texts[1]
    return {'key': key, 'count': count, 'count_text': number(count), 'text': text, 'endpoint': endpoint,
            'args': args, 'sub': sub, 'note': note}


def overdue_managers(db, cycles, today=None) -> dict:
    """Per cycle: managers its reminder page lists (``reminders.reminder_candidates``), counted only."""
    from webapp.migrations import available
    if not available(db):
        from .reminders import reminder_candidates
        return {cycle_id: len(reminder_candidates(db, cycle_id=cycle_id, today=today)) for cycle_id in cycles}
    # The selection of ``reminders._part_candidates`` without a manual choice, for all cycles at once.
    return {row[0]: row[1] for row in db.execute('''SELECT o.cycle_id,COUNT(DISTINCT o.manager_pn)
        FROM hr_resolved_obligations o WHERE o.required=1 AND o.active=1
        AND o.document_kind IN ('review','outlook') AND o.status IN ('open','rejected','scan_pending')
        AND o.event_status<>'cancelled' AND o.due_date<>'' AND o.due_date<? GROUP BY o.cycle_id''',
                                             ((today or date.today()).isoformat(),))}


def intake_lines(db, intakes) -> dict:
    """Lines of the PDF intakes: exceptions, asked for again, ready for the batch button."""
    from . import return_decisions as decisions
    from . import return_overview as overview
    from . import return_rules as rules
    from .intake_views import counts
    page = 'main.returns_overview'
    if intakes is None:
        # Stage «Aus»: every open intake is checked by hand, as before.
        return {'decide': [line('pdf', counts(db)['pdf'], ('Eingang am Original prüfen', 'Eingänge am Original prüfen'), page,
                                     tab='documents')],
                'waiting': [], 'ready': []}
    groups = intakes['groups']
    tally = {}
    for value in groups.values():
        tally[value] = tally.get(value, 0) + 1
    requests = intakes['requests']
    to_request = [entry for entry in intakes['entries'] if groups[entry.import_id] == rules.REQUEST]
    unclear = sum(1 for entry in to_request if entry.import_id in requests)
    anchor = dict(tab='documents', cycle_id='', _anchor='ergebnis')
    return {
        'decide': [
            line('exceptions', sum(n for key, n in tally.items() if key not in overview.NOT_EXCEPTIONS),
                 ('Rücklauf mit Ausnahme prüfen', 'Rückläufe mit Ausnahme prüfen'), page,
                 ausgang=overview.EXCEPTIONS, **anchor),
            line('request_new', len(to_request) - unclear, 'davon nachfordern (noch keine Nachforderung)', page,
                 sub=True, ausgang=rules.REQUEST, **anchor),
            line('request_unclear', unclear, 'davon Nachforderung mit unklarem Sendestand', page, sub=True,
                 ausgang=rules.REQUEST, **anchor),
            line('unevaluated', decisions.unevaluated_count(db),
                 ('Eingang noch nicht ausgewertet', 'Eingänge noch nicht ausgewertet'), page, **anchor),
        ],
        'waiting': [line('requested', tally.get(overview.REQUESTED, 0), ('Rücklauf nachgefordert', 'Rückläufe nachgefordert'),
                         page, ausgang=overview.REQUESTED, **anchor)],
        'ready': [
            line('accepted', tally.get(rules.ACCEPTED, 0),
                 ('Eindeutiger Rücklauf zum Übernehmen', 'Eindeutige Rückläufe zum Übernehmen'), page,
                 ausgang=rules.ACCEPTED, **anchor),
            line('clarified', tally.get(overview.CLARIFIED, 0),
                 ('Geklärter Rücklauf zum Übernehmen', 'Geklärte Rückläufe zum Übernehmen'), page,
                 ausgang=overview.CLARIFIED, **anchor),
        ],
    }


def overview(db, *, template_paths=None, today=None) -> dict:
    """The three blocks of «Heute» and the facts for the task list below them."""
    from . import return_decisions as decisions
    facts = hr_views.task_facts(db, template_paths)
    tasks = hr_views.task_counts(db, template_paths=template_paths, facts=facts, today=today)

    def task(kind, state, key='count'):
        return tasks.get((kind, state), {}).get(key, 0)

    intakes = intake_lines(db, facts['intakes'])
    cycles = {row['id']: row['review_year'] for row in db.execute('SELECT id,review_year FROM cycles')}
    order = sorted(cycles, key=lambda cycle_id: (-(cycles[cycle_id] or 0), cycle_id))
    sap = {cycle_id: {state: sum(r['state'] == state for r in facts['sap'].get(cycle_id, []))
                      for state in ('ready', 'attention')} for cycle_id in order}

    decide = list(intakes['decide'])
    decide += [line('open:' + kind, task(kind, 'open'), texts, 'hr.work', state='open', kind=kind)
               for kind, texts in DECIDE_KINDS]
    decide += [line(f'sap_attention:{c}', sap[c]['attention'],
                    (f'Rückblick für die SAP-Datei zuerst klären (Durchlauf {cycles[c]})',
                     f'Rückblicke für die SAP-Datei zuerst klären (Durchlauf {cycles[c]})'),
                    'export_work.export', cycle_id=c, state='attention') for c in order]

    waiting = [
        line('parts', task('Gesprächsteil', 'waiting'),
             ('Rückblick oder Ausblick noch nicht zurück', 'Rückblicke und Ausblicke noch nicht zurück'), 'hr.work',
             state='waiting', kind='Gesprächsteil'),
        line('parts_overdue', task('Gesprächsteil', 'waiting', 'overdue'), 'davon überfällig', 'hr.work', sub=True,
             state='waiting', kind='Gesprächsteil', due='overdue'),
        *intakes['waiting'],
        line('scan', task('Rücklauf', 'waiting'),
             ('Dokument mit Vermerk «Scan erforderlich»', 'Dokumente mit Vermerk «Scan erforderlich»'), 'hr.work',
             state='waiting', kind='Rücklauf'),
        line('goals', task('Ziele', 'waiting'),
             ('Ziel-Aufgabe wartet auf Rückmeldung', 'Ziel-Aufgaben warten auf Rückmeldung'), 'hr.work',
             state='waiting', kind='Ziele'),
    ]

    ready = list(intakes['ready'])
    ready.append(line('unfiled', decisions.pending_count(db, by_hand=True),
                      ('Übernommenes Dokument noch nicht im Personaldossier-Ausgang',
                       'Übernommene Dokumente noch nicht im Personaldossier-Ausgang'), 'main.returns_overview',
                      tab='documents', cycle_id='', _anchor='ergebnis'))
    paused = ''
    overdue = overdue_managers(db, order, today)
    reminders = [(c, overdue.get(c, 0)) for c in order]
    if any(n for _c, n in reminders):
        from .reminders import blocking_pdfs
        if blocking_pdfs(db):
            paused = 'Erinnern ist möglich, sobald die offenen Eingänge geprüft sind.'
    ready += [line(f'reminders:{c}', n, (f'Führungskraft mit überfälligen Unterlagen erinnern (Durchlauf {cycles[c]})',
                                         f'Führungskräfte mit überfälligen Unterlagen erinnern (Durchlauf {cycles[c]})'),
                   'main.dialogs', note=paused, cycle_id=c, _anchor='reminders-title') for c, n in reminders]
    ready += [line(f'sap_ready:{c}', sap[c]['ready'], (f'Rückblick bereit für die SAP-Datei (Durchlauf {cycles[c]})',
                                                      f'Rückblicke bereit für die SAP-Datei (Durchlauf {cycles[c]})'),
                   'export_work.export', cycle_id=c, state='ready') for c in order]

    blocks = []
    for key, title, lines in (('decide', 'Zu entscheiden', decide), ('waiting', 'Wir warten auf Führungskräfte', waiting),
                              ('ready', 'Bereit', ready)):
        shown = [item for item in lines if item['count']]
        blocks.append({'key': key, 'title': title, 'lines': shown, 'empty': EMPTY[key]})
    return {'blocks': blocks, 'facts': facts}
