"""The page «Heute»: what HR decides, what waits for managers, what one batch step settles,
and apart what only the SAP data can settle.

Every number is taken from the function or query of the page its line links to
(``hr_views.task_counts`` for /arbeit, ``return_overview.group_of`` for the
intake page, ``sap_overview.counts`` for the comparison page, ``inspect_sap_upload``
for the SAP export page, the reminder query for the reminder page,
``dispatch_summary`` for the page «Versand» and the cycle page, ``goal_delivery.open_count``
for the updated reviews). The cycle page takes its numbers from here. Nothing is
stored; the facts live for one request.
"""
from datetime import date

from . import hr_views
from .return_overview import number

MASTER_DATA = 'Stammdaten'
# Kinds of the task list shown as one line «Zu entscheiden» (open tasks, linked to /arbeit).
# PDF intakes, the master data comparison (``MASTER_DATA``) and the SAP file have lines of
# their own, from the pages where HR settles them.
DECIDE_KINDS = (
    ('Rücklauf', ('Rücklauf: Ablage im Personaldossier oder Nachweis klären',
                  'Rückläufe: Ablage im Personaldossier oder Nachweis klären')),
    ('Postfach', ('Mailanliegen im Postfach prüfen', 'Mailanliegen im Postfach prüfen')),
    ('Ziele', ('Ausblick mit Vorjahreszielen bearbeiten', 'Ausblicke mit Vorjahreszielen bearbeiten')),
    ('Versand', None),
    ('Gesprächsteil', ('Ausblick nach der Probezeit entscheiden', 'Ausblicke nach der Probezeit entscheiden')),
    ('Feedback', ('Feedbacksammlung bündeln oder Ablage fortsetzen',
                  'Feedbacksammlungen bündeln oder Ablage fortsetzen')),
    (MASTER_DATA, None),
    ('Zuordnung', ('Gespräch einem Durchlauf zuordnen', 'Gespräche einem Durchlauf zuordnen')),
)
DISPATCH_CONTINUE = ('Angefangener Versand fortsetzen', 'Angefangene Versände fortsetzen')
EMPTY = {'decide': 'Nichts zu entscheiden.', 'waiting': 'Keine ausstehenden Rückmeldungen.',
         'ready': 'Nichts bereit für einen Sammelschritt.', 'outside': ''}
# Held back parts only the SAP data can release (``dispatch_runs.OUTSIDE``): what to do there, what it is.
OUTSIDE = {
    'no_email': ('Im SAP nachtragen:', ('Unterlage angehalten, Mailadresse der Führungskraft fehlt',
                                        'Unterlagen angehalten, Mailadresse der Führungskraft fehlt')),
    'conflict': ('Im SAP korrigieren:', ('Unterlage angehalten, Widerspruch in den Stammdaten',
                                         'Unterlagen angehalten, Widerspruch in den Stammdaten')),
}


def line(key, count, texts, endpoint, sub=False, note='', prefix='', **args):
    """One line: number, what (``texts``: one text or singular and plural), page where HR settles it.

    ``prefix``: a word before the number («Versand:»).
    """
    text = texts if isinstance(texts, str) else texts[0] if count == 1 else texts[1]
    return {'key': key, 'count': count, 'count_text': number(count), 'text': text, 'endpoint': endpoint,
            'args': args, 'sub': sub, 'note': note, 'prefix': prefix}


def dispatch_lines(db, facts, continued: int) -> dict:
    """Lines of the page «Versand» and the cycle page for the current cycle (``dispatch_summary``).

    ``continued``: open dispatch tasks of the task list besides the lines of the current
    cycle (packages in Outlook, failed or prepared); a run still going on or held counts
    once when nothing else is open.
    """
    from . import dispatch_runs, dispatch_summary
    if not continued and dispatch_runs.active(db):
        continued = 1
    result = {'decide': [line('open:Versand', continued, DISPATCH_CONTINUE, 'dispatch_stages.entry')],
              'ready': [], 'outside': []}
    if not facts:
        return result
    cycle = facts['cycle_id']
    prefix = 'Nachversand:' if facts['after_first'] else 'Versand:'
    documents = number(facts['documents'])
    unit = 'Unterlage' if facts['documents'] == 1 else 'Unterlagen'
    result['ready'].append(line('dispatch_ready', facts['managers'],
                                (f'Führungskraft, {documents} {unit} bereit', f'Führungskräfte, {documents} {unit} bereit'),
                                'dispatch_stages.index', prefix=prefix, cycle_id=cycle))
    # Only what HR can release in the app is to decide; the rest is a note what to change in SAP.
    result['outside'] = [line(f'dispatch_held:{reason}', count, OUTSIDE[reason][1], 'dispatch_stages.index',
                              prefix=OUTSIDE[reason][0], cycle_id=cycle, _anchor=f'angehalten-{reason}')
                         for reason, count in dispatch_summary.held_outside(facts).items()]
    result['decide'] += [
        line('dispatch_held', dispatch_summary.held_in_app(facts), ('Unterlage angehalten', 'Unterlagen angehalten'),
             'dispatch_stages.index', prefix=prefix, cycle_id=cycle),
        line('cycle_additions', facts['new_people'], ('neue Person für den Durchlauf', 'neue Personen für den Durchlauf'),
             'hr.cycle_plan', cycle_id=cycle, _anchor='neue-personen')]
    return result


def master_data_lines(counts) -> list:
    """Lines of the comparison page: decisions over all groups, a file awaiting confirmation.

    The notice of people without a responsible manager is no decision and has no line here.
    """
    page = 'sap_work.index'
    return [line('sap_decisions', counts['decisions'], ('Entscheid im Stammdaten-Abgleich', 'Entscheide im Stammdaten-Abgleich'),
                 page, _anchor='zu-entscheiden'),
            line('sap_waiting', 1 if counts['waiting'] else 0, 'Stammdaten-Datei wartet auf deine Bestätigung', page)]


def reminder_counts(db, cycles, today=None) -> dict:
    """Per cycle: managers the page «Erinnern» would remind now (``reminder_batches.plan``)."""
    from . import reminder_batches
    if not reminder_batches.available(db):
        return {}
    # Only cycles with an overdue part need the plan.
    overdue = {row[0] for row in db.execute('''SELECT DISTINCT o.cycle_id FROM hr_resolved_obligations o
        WHERE o.required=1 AND o.active=1 AND o.document_kind IN ('review','outlook')
        AND o.status IN ('open','rejected','scan_pending') AND o.event_status<>'cancelled'
        AND o.due_date<>'' AND o.due_date<?''', ((today or date.today()).isoformat(),))}
    return {cycle_id: reminder_batches.plan(db, cycle_id, today=today)['messages']
            for cycle_id in cycles if cycle_id in overdue}


def mailbox_line(db) -> dict:
    """The mailbox was not read (``mail_schedule.read_failed``): no intake arrives by itself until HR acts.

    One line without a number. It counts as nothing when the last reading went through.
    """
    from .mail_schedule import schedule_state
    try:
        failed = schedule_state(db)['read_failed']
    except Exception:
        failed = False
    item = line('mailbox_unread', int(failed), 'Starte Outlook und wähle «Postfach jetzt lesen»',
                'main.returns_overview', prefix='Postfach nicht gelesen:', tab='mail', _anchor='postfach-stand')
    item['count_text'] = ''
    return item


def intake_lines(db, intakes) -> dict:
    """Lines of the PDF intakes: exceptions, asked for again, ready for the batch button."""
    from . import return_decisions as decisions
    from . import return_overview as overview
    from . import return_rules as rules
    from .intake_views import counts
    page = 'main.returns_overview'
    if intakes is None:
        # Stage «Aus»: every open intake is checked by hand, as before.
        return {'decide': [line('pdf', counts(db, None)['pdf'], ('Eingang am Original prüfen', 'Eingänge am Original prüfen'), page,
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

    dispatch = dispatch_lines(db, facts['dispatch'],
                              task('Versand', 'open') - hr_views.dispatch_task_count(facts['dispatch']))
    decide = [mailbox_line(db), *intakes['decide']]
    for kind, texts in DECIDE_KINDS:
        if kind == MASTER_DATA:
            decide += master_data_lines(facts['master_data'])
        elif kind == 'Versand':
            decide += dispatch['decide']
        else:
            decide.append(line('open:' + kind, task(kind, 'open'), texts, 'hr.work', state='open', kind=kind))
    from . import goal_delivery, reminder_batches
    decide.append(line('goal_dispatches', goal_delivery.open_count(db),
                       ('Mail mit aktualisierten Rückblicken versenden', 'Mails mit aktualisierten Rückblicken versenden'),
                       'goal_work.dispatches'))
    decide.append(line('reminders_unclear', len(reminder_batches.unclear(db)),
                       ('Erinnerung mit unklarem Sendestand klären', 'Erinnerungen mit unklarem Sendestand klären'),
                       'reminder_batches.index', _anchor='unklar'))
    decide += [line(f'sap_attention:{c}', sap[c]['attention'],
                    (f'Rückblick für die SAP-Datei zuerst klären (Durchlauf {cycles[c]})',
                     f'Rückblicke für die SAP-Datei zuerst klären (Durchlauf {cycles[c]})'),
                    'export_work.export', cycle_id=c, state='attention') for c in order]

    waiting = [
        line('parts', task('Gesprächsteil', 'waiting'),
             ('Rückblick oder Ausblick versandt, noch nicht zurück', 'Rückblicke und Ausblicke versandt, noch nicht zurück'),
             'hr.work', state='waiting', kind='Gesprächsteil'),
        line('parts_overdue', task('Gesprächsteil', 'waiting', 'overdue'), 'davon überfällig', 'hr.work', sub=True,
             state='waiting', kind='Gesprächsteil', due='overdue'),
        *intakes['waiting'],
        line('scan', task('Rücklauf', 'waiting'),
             ('Dokument mit Vermerk «Scan erforderlich»', 'Dokumente mit Vermerk «Scan erforderlich»'), 'hr.work',
             state='waiting', kind='Rücklauf'),
        line('feedback_waiting', task('Feedback', 'waiting'),
             ('Feedbacksammlung noch unvollständig', 'Feedbacksammlungen noch unvollständig'), 'hr.work',
             state='waiting', kind='Feedback'),
        line('goals', task('Ziele', 'waiting'),
             ('Ziel-Aufgabe wartet auf Rückmeldung', 'Ziel-Aufgaben warten auf Rückmeldung'), 'hr.work',
             state='waiting', kind='Ziele'),
    ]

    ready = dispatch['ready'] + list(intakes['ready'])
    ready.append(line('unfiled', decisions.pending_count(db, by_hand=True),
                      ('Übernommenes Dokument noch nicht im Personaldossier-Ausgang',
                       'Übernommene Dokumente noch nicht im Personaldossier-Ausgang'), 'main.returns_overview',
                      tab='documents', cycle_id='', _anchor='ergebnis'))
    reminders = reminder_counts(db, order, today)
    ready += [line(f'reminders:{c}', reminders.get(c, 0),
                   (f'Führungskraft mit überfälligen Unterlagen erinnern (Durchlauf {cycles[c]})',
                    f'Führungskräfte mit überfälligen Unterlagen erinnern (Durchlauf {cycles[c]})'),
                   'reminder_batches.index', cycle_id=c) for c in order]
    ready += [line(f'sap_ready:{c}', sap[c]['ready'], (f'Rückblick bereit für die SAP-Datei (Durchlauf {cycles[c]})',
                                                      f'Rückblicke bereit für die SAP-Datei (Durchlauf {cycles[c]})'),
                   'export_work.export', cycle_id=c, state='ready') for c in order]

    blocks = []
    for key, title, lines in (('decide', 'Zu entscheiden', decide), ('waiting', 'Wir warten auf Führungskräfte', waiting),
                              ('ready', 'Bereit', ready), ('outside', 'Ausserhalb der App', dispatch['outside'])):
        shown = [item for item in lines if item['count']]
        blocks.append({'key': key, 'title': title, 'lines': shown, 'empty': EMPTY[key]})
    return {'blocks': blocks, 'facts': facts}
