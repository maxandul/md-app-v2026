"""What the intake page shows of the return rules: counts, exceptions, results.

Built only from the stored decisions (``return_decisions.resolved_decisions``);
nothing is evaluated here. Reasons come from the fixed texts of
``return_rules`` and ``return_decisions``; this module only adds the short
group labels of the page.
"""
from __future__ import annotations

from . import return_decisions as decisions
from . import return_rules as rules
from . import return_runs

# Group of an open intake on the page: the outcome of the rules, or «stopped»
# for an accepted intake an attempt could not take over.
STOPPED = 'stopped'
GROUPS = {
    # key: (tab label, count word singular, count word plural)
    rules.ACCEPTED: ('Eindeutig', 'eindeutig', 'eindeutig'),
    STOPPED: ('Übernahme nicht möglich', 'Übernahme nicht möglich', 'Übernahme nicht möglich'),
    rules.REQUEST: ('Nachfordern', 'nachfordern', 'nachfordern'),
    rules.ASSIGN: ('Zuordnen', 'zuordnen', 'zuordnen'),
    rules.SCAN_UNREADABLE: ('Scan nicht lesbar', 'Scan nicht lesbar', 'Scan nicht lesbar'),
    rules.DUPLICATE: ('Dubletten', 'Dublette', 'Dubletten'),
    rules.NOT_MD: ('Kein MD-Dokument', 'kein MD-Dokument', 'kein MD-Dokument'),
    rules.FILE_ERROR: ('Datei fehlt oder defekt', 'Datei fehlt oder defekt', 'Datei fehlt oder defekt'),
}
PER_PAGE = 50
EXCEPTIONS = 'exceptions'


def number(value: int) -> str:
    """Swiss thousands separator: 2'130."""
    return f'{int(value):,}'.replace(',', "'")


def group_of(entry: decisions.ResolvedEntry) -> str:
    if entry.decision.outcome == rules.ACCEPTED and not decisions.ready_for_takeover(entry):
        return STOPPED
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


def _rows(db, entries: list[decisions.ResolvedEntry]) -> list[dict]:
    if not entries:
        return []
    ids = [entry.import_id for entry in entries]
    marks = ','.join('?' for _ in ids)
    intakes = {row['id']: row for row in db.execute(
        f'SELECT id,original_filename,created_at FROM word_pdf_imports WHERE id IN ({marks})', ids)}
    numbers = sorted({entry.record.get('person_number') or '' for entry in entries} - {''})
    names = {}
    if numbers:
        marks = ','.join('?' for _ in numbers)
        names = {row['person_number']: f"{row['first_name']} {row['last_name']}".strip() for row in db.execute(
            f'SELECT person_number,first_name,last_name FROM persons WHERE person_number IN ({marks})', numbers)}
    rows = []
    for entry in entries:
        intake = intakes.get(entry.import_id)
        person_number = entry.record.get('person_number') or ''
        group = group_of(entry)
        rows.append({'import_id': entry.import_id, 'person_name': names.get(person_number, ''),
                     'person_number': person_number,
                     'filename': intake['original_filename'] if intake else '',
                     'received_at': intake['created_at'] if intake else '',
                     'document_type': '' if entry.decision.document_type == 'unknown'
                     else rules.DOCUMENT_TYPES.get(entry.decision.document_type, ''),
                     'group': group, 'group_label': _row_label(group),
                     'reason': reason_of(entry), 'hint': hint_of(entry)})
    return rows


def overview(db, *, group: str = EXCEPTIONS, page: int = 1) -> dict | None:
    """Data of the block «Ergebnis der Auswertung» and its list; None when the mode is «Aus».

    ``group`` is a key of ``GROUPS`` or ``EXCEPTIONS`` (all but the
    accepted ones that are ready for a takeover).
    """
    setting = decisions.mode(db)
    if setting == 'off' or not decisions.available(db):
        return None
    if group != EXCEPTIONS and group not in GROUPS:
        raise ValueError('Unbekannte Auswahl.')
    entries = decisions.resolved_decisions(db)
    counts: dict[str, int] = {}
    for entry in entries:
        counts[group_of(entry)] = counts.get(group_of(entry), 0) + 1
    if group == EXCEPTIONS:
        chosen = [entry for entry in entries if group_of(entry) != rules.ACCEPTED]
    else:
        chosen = [entry for entry in entries if group_of(entry) == group]
    pages = max(1, (len(chosen) + PER_PAGE - 1) // PER_PAGE)
    page = min(max(page or 1, 1), pages)
    ready = counts.get(rules.ACCEPTED, 0)
    settleable = sum(1 for entry in entries if decisions.settleable(entry))
    run = return_runs.active(db)
    unevaluated = decisions.unevaluated_count(db)
    duplicates = sum(1 for entry in entries if decisions.settleable(entry) and entry.decision.outcome == rules.DUPLICATE)
    return {
        'mode': setting,
        'count_text': count_text(counts),
        'counts': counts,
        'tabs': [(EXCEPTIONS, 'Alle Ausnahmen', len(entries) - ready)]
                + [(key, labels[0], counts[key]) for key, labels in GROUPS.items() if counts.get(key)],
        'group': group,
        'title': 'Zu prüfen' if group == EXCEPTIONS else GROUPS[group][0],
        'ready': ready,
        'ready_text': number(ready),
        'settleable': settleable,
        'settleable_text': number(settleable),
        'unevaluated': unevaluated,
        'texts': _texts(ready, settleable, duplicates, unevaluated),
        'rows': _rows(db, chosen[(page - 1) * PER_PAGE:page * PER_PAGE]),
        'total': len(chosen),
        'page': page,
        'pages': pages,
        'run': progress(run) if run else None,
    }


def _texts(ready: int, settleable: int, duplicates: int, unevaluated: int) -> dict:
    """Button and notice texts, with singular and plural."""
    others = settleable - duplicates
    if duplicates and others:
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
    }


def unevaluated_notice(count: int) -> str:
    """Notice after switching the evaluation on while older intakes wait."""
    subject = '1 offener Eingang ist' if count == 1 else f'{number(count)} offene Eingänge sind'
    return (f'{subject} noch nicht ausgewertet. Solange übernimmt das Programm nichts automatisch. '
            'Unter «Eingänge» mit «Jetzt auswerten» nachholen.')


def progress(run: dict) -> dict:
    """Text of a run going on."""
    if run['phase'] == 'evaluate':
        text = 'Eingänge werden ausgewertet …'
    else:
        text = f"{number(run['processed'])} von {number(run['total'])} bearbeitet …"
    return {'id': run['id'], 'text': text}


def run_result(run: dict) -> dict:
    """Result box of a finished run in plain language."""
    counts = run['counts']
    lines = []
    if run['applied']:
        lines.append(f"{number(run['applied'])} übernommen.")
    staged = run['handoffs'].get('staged', 0)
    if staged:
        lines.append(f"{number(staged)} im Personaldossier-Ausgang bereitgestellt.")
    for code, count in sorted(run['handoffs'].items()):
        if code != 'staged' and count:
            lines.append(f"{number(count)} {decisions.HANDOFF_CODES.get(code, code)}.")
    for code, count in sorted(counts.items()):
        if code not in ('applied',) + return_runs.UNCOUNTED and count:
            lines.append(f"{number(count)} nicht übernommen: {decisions.APPLY_CODES.get(code, code)}.")
    if run['stop_code'] and run['stop_code'] != 'replaced':
        lines.append(return_runs.STOP_CODES.get(run['stop_code'], ''))
    if not lines:
        lines.append('Es gab nichts zu übernehmen.')
    return {'lines': lines, 'backup': run['backup']}


def settle_result(counts: dict) -> list[str]:
    """Result of «Dubletten und Dokumente ohne MD-Formular erledigen»."""
    lines = []
    for code in ('settled_duplicate', 'settled_not_md'):
        if counts.get(code):
            text = decisions.SETTLE_CODES[code]
            lines.append(f"{number(counts[code])} {text[0].lower()}{text[1:]}.")
    for code, count in sorted(counts.items()):
        if code not in ('settled_duplicate', 'settled_not_md') and count:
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
