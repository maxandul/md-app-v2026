"""What the intake page shows of the return rules: counts, exceptions, results.

Built only from the stored decisions (``return_decisions.resolved_decisions``);
nothing is evaluated here. Reasons come from the fixed texts of
``return_rules`` and ``return_decisions``; this module only adds the short
group labels of the page.
"""
from __future__ import annotations

from . import return_clarifications as clarifications
from . import return_decisions as decisions
from . import return_requests as requests
from . import return_rules as rules
from . import return_runs

# Group of an open intake on the page: the outcome of the rules, «clarified»
# for an intake accepted with facts of HR, or «stopped» for an accepted intake
# an attempt could not take over.
STOPPED = 'stopped'
CLARIFIED = 'clarified'
# «Nachfordern» with a valid request: waits for the manager, no exception.
REQUESTED = 'requested'
GROUPS = {
    # key: (tab label, count word singular, count word plural)
    rules.ACCEPTED: ('Eindeutig', 'eindeutig', 'eindeutig'),
    CLARIFIED: ('Geklärt', 'geklärt', 'geklärt'),
    STOPPED: ('Übernahme nicht möglich', 'Übernahme nicht möglich', 'Übernahme nicht möglich'),
    rules.REQUEST: ('Nachfordern', 'nachfordern', 'nachfordern'),
    REQUESTED: ('Nachgefordert', 'nachgefordert', 'nachgefordert'),
    rules.ASSIGN: ('Zuordnen', 'zuordnen', 'zuordnen'),
    rules.SCAN_UNREADABLE: ('Scan nicht lesbar', 'Scan nicht lesbar', 'Scan nicht lesbar'),
    rules.DUPLICATE: ('Dubletten', 'Dublette', 'Dubletten'),
    rules.NOT_MD: ('Kein MD-Dokument', 'kein MD-Dokument', 'kein MD-Dokument'),
    rules.FILE_ERROR: ('Datei fehlt oder defekt', 'Datei fehlt oder defekt', 'Datei fehlt oder defekt'),
}
PER_PAGE = 50
EXCEPTIONS = 'exceptions'
# Groups that are not exceptions: they wait only for a button.
READY_GROUPS = (rules.ACCEPTED, CLARIFIED)
# Groups outside «Alle Ausnahmen»: the ready ones, and those waiting for the manager.
NOT_EXCEPTIONS = READY_GROUPS + (REQUESTED,)


def number(value: int) -> str:
    """Swiss thousands separator: 2'130."""
    return f'{int(value):,}'.replace(',', "'")


def group_of(entry: decisions.ResolvedEntry, request_states: dict | None = None) -> str:
    if entry.decision.outcome == rules.ACCEPTED and not decisions.ready_for_takeover(entry):
        return STOPPED
    if entry.decision.outcome == rules.ACCEPTED and entry.clarified:
        return CLARIFIED
    if entry.decision.outcome == rules.REQUEST and \
            (request_states or {}).get(entry.import_id, {}).get('status') in requests.VALID:
        return REQUESTED
    return entry.decision.outcome


def reason_of(entry: decisions.ResolvedEntry) -> str:
    """One short sentence: why the intake waits for HR."""
    code = entry.record.get('apply_code') or ''
    if code not in decisions.RETRY_CODES:
        return decisions.APPLY_CODES.get(code) or decisions.SETTLE_CODES.get(code) or decisions.APPLY_CODES['technical_error']
    decision = entry.decision
    return decision.detail_text or decision.reason_text


def hint_of(entry: decisions.ResolvedEntry) -> str:
    """A fact beside the reason: a notice of the rules, or why the scan was not read."""
    if entry.decision.notice:
        return entry.decision.notice_text
    ocr = entry.record.get('ocr_code') or ''
    if entry.decision.outcome == rules.SCAN_UNREADABLE and ocr not in ('', 'read'):
        return decisions.OCR_CODES.get(ocr, '')
    return ''


def count_text(counts: dict) -> str:
    """«214 eindeutig · 9 nachfordern · 4 Dubletten»; groups without intakes are left out."""
    parts = []
    for key, (_tab, singular, plural) in GROUPS.items():
        value = counts.get(key, 0)
        if value:
            parts.append(f'{number(value)} {singular if value == 1 else plural}')
    return ' · '.join(parts)


def _row_label(group: str) -> str:
    word = GROUPS[group][1]
    return word[0].upper() + word[1:]


def _date(value: str) -> str:
    from .intake_views import date_label
    return date_label(value)


def _request_reason(state: dict) -> str:
    return f"Nachgefordert am {_date(state['at'])} ({requests.STATUS_TEXTS[state['status']]})"


def _excluded_hints(request_plan: dict | None) -> dict:
    """Why a return to ask for is left out of the mails, shown in its own row."""
    if not request_plan:
        return {}
    return {item['import_id']: f"Nicht nachgefordert: {item['reason_text']}" for item in request_plan['excluded']}


def _rows(db, entries: list[decisions.ResolvedEntry], *, search: dict | None = None,
          request_states: dict | None = None, excluded: dict | None = None,
          everything: list[decisions.ResolvedEntry] | None = None) -> list[dict]:
    """Rows of the list for ``entries``; ``everything``: all open intakes (for the pairs of PDF and scan)."""
    if not entries:
        return []
    request_states = request_states or {}
    excluded = excluded or {}
    ids = [entry.import_id for entry in entries]
    marks = ','.join('?' for _ in ids)
    intakes = {row['id']: row for row in db.execute(
        f'SELECT * FROM word_pdf_imports WHERE id IN ({marks})', ids)}
    stale = clarifications.stale_ids(db)
    asking = clarifications.available(db)
    numbers = sorted({entry.person_number for entry in entries} - {''})
    names = {}
    if numbers:
        marks = ','.join('?' for _ in numbers)
        names = {row['person_number']: f"{row['first_name']} {row['last_name']}".strip() for row in db.execute(
            f'SELECT person_number,first_name,last_name FROM persons WHERE person_number IN ({marks})', numbers)}
    rows = []
    for entry in entries:
        intake = intakes.get(entry.import_id)
        person_number = entry.person_number
        group = group_of(entry, request_states)
        request = request_states.get(entry.import_id) if entry.decision.outcome == rules.REQUEST else None
        unclear = request if request and request['status'] == 'processing' else None
        if group == REQUESTED:
            reason = _request_reason(request)
        elif unclear:
            reason = requests.UNCLEAR_TEXT
        elif group == CLARIFIED:
            reason = 'Durch Angaben von HR eindeutig'
        else:
            reason = reason_of(entry)
        options = clarifications.options_for(db, entry, item=intake) if intake and asking \
            else clarifications.no_question()
        searching = bool(search) and search.get('import_id') == entry.import_id and options['search']
        rows.append({'import_id': entry.import_id, 'person_name': names.get(person_number, ''),
                     'person_number': person_number,
                     'filename': intake['original_filename'] if intake else '',
                     'received_at': intake['created_at'] if intake else '',
                     'document_type': '' if entry.decision.document_type == 'unknown'
                     else rules.DOCUMENT_TYPES.get(entry.decision.document_type, ''),
                     'group': group, 'group_label': _row_label(group),
                     'reason': reason,
                     'requested': group == REQUESTED,
                     'unclear_message': unclear['message_id'] if unclear else None,
                     'unclear_documents': unclear['documents'] if unclear else 0,
                     'unclear_draft': bool(unclear) and unclear['mode'] == 'draft',
                     'hint': hint_of(entry) or (decisions.pair_hint(db, entry, everything or entries)
                                                if group == rules.ACCEPTED else '')
                     or excluded.get(entry.import_id, ''),
                     'options': options,
                     'given': clarifications.describe(db, entry.clarification) if entry.clarified else [],
                     'stale': entry.import_id in stale,
                     'search_open': options['search_open'] or searching,
                     'search_query': search.get('q', '') if searching else '',
                     'search_results': clarifications.search_people(db, search.get('q', '')) if searching else []})
    return rows


def overview(db, *, group: str = EXCEPTIONS, page: int = 1, search: dict | None = None) -> dict | None:
    """Data of the block «Ergebnis der Auswertung» and its list; None when the mode is «Aus».

    ``group`` is a key of ``GROUPS`` or ``EXCEPTIONS`` (all but the
    accepted ones that are ready for a takeover, with or without facts of
    HR). ``search``: ``{'import_id': …, 'q': …}`` of a person search opened
    in one line.
    """
    setting = decisions.mode(db)
    if setting == 'off' or not decisions.available(db):
        return None
    if group != EXCEPTIONS and group not in GROUPS:
        raise ValueError('Unbekannte Auswahl.')
    entries = decisions.resolved_decisions(db)
    request_states = requests.request_state(db)
    counts: dict[str, int] = {}
    groups = {entry.import_id: group_of(entry, request_states) for entry in entries}
    for value in groups.values():
        counts[value] = counts.get(value, 0) + 1
    if group == EXCEPTIONS:
        chosen = [entry for entry in entries if groups[entry.import_id] not in NOT_EXCEPTIONS]
    else:
        chosen = [entry for entry in entries if groups[entry.import_id] == group]
    pages = max(1, (len(chosen) + PER_PAGE - 1) // PER_PAGE)
    page = min(max(page or 1, 1), pages)
    ready = counts.get(rules.ACCEPTED, 0)
    clarified = counts.get(CLARIFIED, 0)
    settleable = sum(1 for entry in entries if decisions.settleable(entry))
    run = return_runs.active(db)
    unfiled = decisions.pending_count(db, by_hand=True)
    unevaluated = decisions.unevaluated_count(db)
    duplicates = sum(1 for entry in entries if decisions.settleable(entry) and entry.decision.outcome == rules.DUPLICATE
                     and entry.decision.reason != 'superseded_incomplete')
    superseded = sum(1 for entry in entries if decisions.settleable(entry)
                     and entry.decision.reason == 'superseded_incomplete')
    request_batch = requests.active(db) if requests.available(db) else None
    request_plan = requests.plan(db, entries) if requests.available(db) and not request_batch else None
    texts = _texts(ready, settleable, duplicates, unevaluated, clarified, superseded)
    texts['unfiled'] = unfiled_text(unfiled)
    if request_plan and request_plan['messages']:
        texts.update(_request_texts(request_plan['documents'], request_plan['messages']))
    return {
        'mode': setting,
        'count_text': count_text(counts),
        'counts': counts,
        'tabs': [(EXCEPTIONS, 'Alle Ausnahmen', sum(1 for value in groups.values() if value not in NOT_EXCEPTIONS))]
                + [(key, labels[0], counts[key]) for key, labels in GROUPS.items() if counts.get(key)],
        'group': group,
        'title': 'Zu prüfen' if group == EXCEPTIONS else GROUPS[group][0],
        'ready': ready,
        'ready_text': number(ready),
        'clarified': clarified,
        'clarifications': clarifications.available(db),
        'takeover_seconds': TAKEOVER_DELAY_SECONDS,
        'refresh_pending': decisions.refresh_pending(db),
        'settleable': settleable,
        'settleable_text': number(settleable),
        'unevaluated': unevaluated,
        'texts': texts,
        'rows': _rows(db, chosen[(page - 1) * PER_PAGE:page * PER_PAGE], search=search,
                      request_states=request_states, excluded=_excluded_hints(request_plan), everything=entries),
        'requests': requests.available(db),
        'request_plan': request_plan,
        'request_batch': request_progress(request_batch) if request_batch else None,
        'total': len(chosen),
        'page': page,
        'pages': pages,
        'run': progress(run, decisions.pending_count(db, by_hand=False)) if run else None,
        # Taken over, but not filed yet (an intake process was interrupted); not while a run files them.
        'unfiled': 0 if run else unfiled,
    }


def _texts(ready: int, settleable: int, duplicates: int, unevaluated: int, clarified: int = 0,
           superseded: int = 0) -> dict:
    """Button and notice texts, with singular and plural."""
    others = settleable - duplicates - superseded
    if superseded and (duplicates or others):
        settle = f'{number(settleable)} Eingänge erledigen'
    elif superseded:
        settle = (f"{number(superseded)} {'unvollständige Version' if superseded == 1 else 'unvollständige Versionen'}"
                  ' erledigen')
    elif duplicates and others:
        settle = f'{number(settleable)} Dubletten und Dokumente ohne MD-Formular erledigen'
    elif duplicates:
        settle = f"{number(duplicates)} {'Dublette' if duplicates == 1 else 'Dubletten'} erledigen"
    else:
        settle = f"{number(others)} {'Dokument' if others == 1 else 'Dokumente'} ohne MD-Formular erledigen"
    return {
        'apply': 'Den eindeutigen Rücklauf übernehmen' if ready == 1 else f'Alle {number(ready)} eindeutigen übernehmen',
        'confirm': ('1 Rücklauf wird übernommen.' if ready == 1 else f'{number(ready)} Rückläufe werden übernommen.')
                   + ' Vorher wird eine Datensicherung erstellt.',
        'show_ready': f'{number(ready)} eindeutige anzeigen' if ready != 1 else '1 eindeutigen anzeigen',
        'settle': settle,
        'unevaluated': ('1 Eingang noch nicht ausgewertet.' if unevaluated == 1
                        else f'{number(unevaluated)} Eingänge noch nicht ausgewertet.'),
        'apply_clarified': apply_clarified_text(clarified),
        'show_clarified': '1 geklärten anzeigen' if clarified == 1 else f'{number(clarified)} geklärte anzeigen',
    }


def apply_clarified_text(clarified: int) -> str:
    """Label of the button that takes the clarified intakes over."""
    return 'Den geklärten Rücklauf übernehmen' if clarified == 1 else f'{number(clarified)} geklärte übernehmen'


def clarified_button(db) -> str:
    """The label of that button as the intake page shows it now; '' when there is none."""
    clarified = sum(1 for entry in decisions.resolved_decisions(db) if group_of(entry) == CLARIFIED)
    return apply_clarified_text(clarified) if clarified else ''


# Seconds the intake page waits after an answer that cleared an intake before it sends the
# takeover of the clarified ones itself; the time HR has to take the answer back.
TAKEOVER_DELAY_SECONDS = 8


def _part_year(db, decision) -> str:
    """Year of the conversation part the decision names ('' when there is none)."""
    if not decision.case_id or decision.document_type not in ('review', 'outlook'):
        return ''
    row = db.execute('''SELECT c.review_year,c.outlook_year FROM dialog_cases d JOIN cycles c ON c.id=d.cycle_id
        WHERE d.case_id=?''', (decision.case_id,)).fetchone()
    if not row:
        return ''
    return str(row['outlook_year'] if decision.document_type == 'outlook' else row['review_year'])


def clarified_subject(db, entry: decisions.ResolvedEntry) -> str:
    """«Rückblick 2026 von Alex Huber», as far as the stored decision knows document, year and person."""
    kind = entry.decision.document_type
    document = ' '.join(filter(None, (rules.DOCUMENT_TYPES.get(kind, '') if kind != 'unknown' else 'Rücklauf',
                                      _part_year(db, entry.decision))))
    name = clarifications.person_name(db, entry.person_number) if entry.person_number else ''
    return f'{document} von {name}' if name else document


def takeover_notice(db, import_id: int) -> dict | None:
    """The notice after HR's answer cleared ``import_id``; None when it is not a clarified intake ready for a takeover.

    ``title`` names what was clarified (the live sentence of the notice). ``countdown``
    is the sentence while the page counts down (``{sekunden}`` stands for «8 Sekunden»);
    ``waiting`` the sentence when nothing counts (without JavaScript, or stopped).
    """
    clarified = [entry for entry in decisions.resolved_decisions(db) if group_of(entry) == CLARIFIED]
    entry = next((value for value in clarified if value.import_id == import_id), None)
    if entry is None:
        return None
    count = len(clarified)
    if count == 1:
        countdown, waiting = 'Wird in {sekunden} übernommen.', 'Übernommen wird mit «Jetzt übernehmen».'
    else:
        subject = f'Die {number(count)} geklärten Rückläufe werden'
        countdown, waiting = f'{subject} in {{sekunden}} übernommen.', f'{subject} mit «Jetzt übernehmen» übernommen.'
    return {'import_id': import_id, 'clarified': count, 'seconds': TAKEOVER_DELAY_SECONDS,
            'title': f'Geklärt: {clarified_subject(db, entry)}.', 'countdown': countdown, 'waiting': waiting}


def _request_texts(documents: int, managers: int) -> dict:
    """«3 Nachforderungen an 2 Führungskräfte vorbereiten» and the counts of the confirmation."""
    subject = '1 Nachforderung' if documents == 1 else f'{number(documents)} Nachforderungen'
    target = '1 Führungskraft' if managers == 1 else f'{number(managers)} Führungskräfte'
    mails = '1 Mail' if managers == 1 else f'{number(managers)} Mails'
    return {'request': f'{subject} an {target} vorbereiten',
            'request_count': f"{mails} mit {'1 Unterlage' if documents == 1 else number(documents) + ' Unterlagen'}"}


def request_progress(batch: dict) -> dict:
    """Text of a request batch going on."""
    done = batch['messages']
    return {'id': batch['id'], 'text': f"Nachforderungen werden erstellt … {number(done)} "
                                      f"{'Mail' if done == 1 else 'Mails'} bisher"}


def unevaluated_notice(count: int) -> str:
    """Notice after switching the evaluation on while older intakes wait."""
    subject = '1 offener Eingang ist' if count == 1 else f'{number(count)} offene Eingänge sind'
    return (f'{subject} noch nicht ausgewertet. Solange übernimmt das Programm nichts automatisch. '
            'Unter «Eingänge» mit «Jetzt auswerten» nachholen.')


def unfiled_text(count: int) -> str:
    """Line of the documents taken over that are not in the dossier outbox yet."""
    if count == 1:
        return '1 übernommenes Dokument ist noch nicht im Personaldossier-Ausgang.'
    return f'{number(count)} übernommene Dokumente sind noch nicht im Personaldossier-Ausgang.'


def scan_required_text(count: int) -> list[str]:
    """Part of a summary: how many documents filed carry the note «Scan erforderlich» (none when 0)."""
    if not count:
        return []
    return [f"Davon {'trägt 1' if count == 1 else 'tragen ' + number(count)} den Vermerk «Scan erforderlich»."]


def filing_result(counts: dict) -> list[str]:
    """Result of «Jetzt ablegen» (sums of ``return_decisions.file_pending``)."""
    lines = []
    if counts.get('staged'):
        lines.append(f"{number(counts['staged'])} im Personaldossier-Ausgang bereitgestellt.")
        lines.extend(scan_required_text(counts.get('scan_required', 0)))
    for code in ('handoff_failed',):
        if counts.get(code):
            lines.append(f"{number(counts[code])} {decisions.HANDOFF_CODES[code]}.")
    if counts.get('interrupted'):
        lines.append('Der Personaldossier-Ausgang ist nicht erreichbar. Bitte später nochmals «Jetzt ablegen» wählen.')
    if counts.get('technical'):
        lines.append('Technischer Fehler bei der Ablage. Bitte später nochmals «Jetzt ablegen» wählen.')
    return lines or ['Es gab nichts abzulegen.']


def progress(run: dict, unfiled: int = 0) -> dict:
    """Text of a run going on."""
    if run['phase'] == 'apply' and unfiled and run['processed'] >= run['total']:
        text = 'Die übernommenen Dokumente werden im Personaldossier-Ausgang abgelegt …'
    elif run['phase'] == 'evaluate' and run.get('selection') == 'clarified':
        text = 'Eingänge werden ausgewertet, danach werden die geklärten übernommen …'
    elif run['phase'] == 'evaluate':
        text = 'Eingänge werden ausgewertet …'
    else:
        text = f"{number(run['processed'])} von {number(run['total'])} bearbeitet …"
    return {'id': run['id'], 'text': text}


# Lines of a summary for a PDF and a scan of the same part closed without HR (singular, plural).
PAIR_LINES = {
    'settled_scan_attached': ('Scan als Nachweis an das PDF desselben Gesprächs angehängt.',
                              'Scans als Nachweis an das PDF desselben Gesprächs angehängt.'),
    'settled_pdf_beside_scan': ('PDF zu einem bereits übernommenen Scan erledigt; nicht übergeben.',
                                'PDF zu bereits übernommenen Scans erledigt; nicht übergeben.'),
}


def pair_lines(counts: dict) -> list[str]:
    """Part of a summary: scans attached and PDFs closed beside a scan (none when 0)."""
    lines = []
    for code in decisions.PAIR_CODES:
        count = counts.get(code, 0)
        if count:
            singular, plural = PAIR_LINES[code]
            lines.append(f"{number(count)} {singular if count == 1 else plural}")
    return lines


def run_result(run: dict) -> dict:
    """Result box of a finished run in plain language."""
    counts = run['counts']
    lines = []
    if run['applied']:
        lines.append(f"{number(run['applied'])} übernommen.")
    staged = run['handoffs'].get('staged', 0)
    if staged:
        lines.append(f"{number(staged)} im Personaldossier-Ausgang bereitgestellt.")
        lines.extend(scan_required_text(run['handoffs'].get('scan_required', 0)))
    for code, count in sorted(run['handoffs'].items()):
        if code not in ('staged', 'scan_required') and count:
            lines.append(f"{number(count)} {decisions.HANDOFF_CODES.get(code, code)}.")
    lines.extend(pair_lines(counts))
    for code, count in sorted(counts.items()):
        if code not in ('applied',) + return_runs.UNCOUNTED + decisions.PAIR_CODES and count:
            lines.append(f"{number(count)} nicht übernommen: {decisions.APPLY_CODES.get(code, code)}.")
    if run['stop_code'] and run['stop_code'] != 'replaced':
        lines.append(return_runs.STOP_CODES.get(run['stop_code'], ''))
    if not lines:
        lines.append('Es gab nichts zu übernehmen.')
    return {'lines': lines, 'backup': run['backup']}


def settle_result(counts: dict) -> list[str]:
    """Result of «Dubletten und Dokumente ohne MD-Formular erledigen»."""
    lines = []
    settled = ('settled_duplicate', 'settled_not_md', 'settled_superseded')
    for code in settled:
        if counts.get(code):
            text = decisions.SETTLE_CODES[code]
            lines.append(f"{number(counts[code])} {text[0].lower()}{text[1:]}.")
    for code, count in sorted(counts.items()):
        if code not in settled and count:
            text = decisions.SETTLE_CODES.get(code) or decisions.APPLY_CODES.get(code, code)
            lines.append(f'{number(count)} nicht erledigt: {text}.')
    return lines or ['Es gab nichts zu erledigen.']


def setup_state(db, ocr_reader) -> dict:
    """What the setup page shows: mode, whether OCR is there, what is not evaluated yet."""
    ready = decisions.available(db)
    unevaluated = decisions.unevaluated_count(db) if ready else 0
    setting = decisions.mode(db)
    return {'available': ready, 'mode': setting, 'modes': MODE_TEXTS, 'ocr': ocr_reader is not None,
            'unevaluated': unevaluated,
            'notice': unevaluated_notice(unevaluated) if unevaluated and setting != 'off' else ''}


# Label and one sentence per mode, for the setup page.
MODE_TEXTS = {
    'off': ('Aus', 'Wie bisher: Jede Datei wird von Hand geprüft.'),
    'propose': ('Vorschlag', 'Das Programm wertet jeden Eingang aus und zeigt das Ergebnis. '
                             'Übernommen wird erst mit dem Sammelknopf unter «Eingänge».'),
    'apply': ('Automatik', 'Eindeutige Rückläufe werden beim Einlesen sofort übernommen. '
                           'Nur Ausnahmen bleiben zur Prüfung.'),
}
