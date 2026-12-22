"""Facts HR supplies for one exception of the return rules, directly in its line.

HR does not check a whole return; she gives the one fact the rules could not
read: the rating read on the original, the person, the conversation part,
the employment, the document type or whether the conversation took place.
A choice is only noted («geklärt»); nothing is taken over here. A clarified
intake is taken over by a run of the clarified ones (sent by the intake
page a few seconds after the answer, or with its main button;
``return_decisions.apply_all_accepted(selection='clarified')``) as a
takeover of the HR person who gave the facts.

* ``options_for``        what the line of an intake asks, from its current
                         decision (after the facts noted already).
* ``store`` / ``clear``  note one fact (checked on the server against the
                         question the line offers) or take all back.
* ``clarified_decision`` the decision with HR's facts, by the same rules:
                         ``return_candidates.what_if`` for a scan,
                         ``return_rules.evaluate`` for a digital form, both
                         with ``return_rules.Given``.

The facts live in ``hr_return_rule_clarifications`` (migration 017), one row
per intake, beside the stored decision with these facts. A row counts while
file and rules version are those of the intake; otherwise it is stale,
ignored, and removed by the next ``return_decisions.refresh_open``. Audit
entries hold field codes, values and ids only, never names.
"""
from __future__ import annotations

from dataclasses import asdict, fields
import json

from . import return_candidates as candidates_module
from . import return_decisions as decisions
from . import return_rules as rules

FIELDS = ('person_number', 'assignment', 'document_type', 'answer', 'conducted', 'case_id')
RATING_LABELS = {'A': 'Vorzüglich', 'B': 'Sehr gut', 'C': 'Gut', 'D': 'Genügend', 'E': 'Ungenügend'}
DOCUMENT_CHOICES = (('review', 'Rückblick'), ('probation_review', 'Rückblick Probezeit'), ('outlook', 'Ausblick'))

# Raw reasons that stop before the person is certain: the stored person is no basis then.
PERSON_UNKNOWN = ('pn_missing', 'pn_filename_only', 'identity_conflict', 'scan_identity_unreadable',
                  'person_unknown', 'scan_no_form', 'scan_no_text', 'not_md_document', 'multiple_people',
                  'multiple_document_kinds', 'evaluation_error', 'file_missing', 'file_changed', 'file_unreadable')
ANSWER_REASONS = ('scan_rating_unreadable', 'rating_missing', 'rating_not_recognized', 'decision_missing')
# Reasons of a field left empty: on a digital form there is nothing to read on the original.
EMPTY_ON_FORM = ('rating_missing', 'decision_missing')
PERSON_REASONS = ('scan_identity_unreadable', 'pn_missing')
PART_REASONS = ('multiple_parts', 'manager_mismatch')
MASTER_DATA_TEXT = 'Nach dem nächsten Stammdaten-Import wird neu ausgewertet.'
NEW_PERSON_TEXT = 'Ist die Person neu, wird nach dem nächsten Stammdaten-Import neu ausgewertet.'
UNFIT = 'Diese Angabe passt nicht zur offenen Frage. Bitte die Seite neu laden.'
SEARCH_MIN = 2


def available(db) -> bool:
    """Migrations 015 and 017 are present."""
    if not decisions.available(db):
        return False
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='hr_return_rule_clarifications'").fetchone() is not None


# --- Stored facts --------------------------------------------------------------------------


def _decision_from_json(value: str) -> rules.Decision | None:
    try:
        stored = json.loads(value or '{}')
        names = {item.name for item in fields(rules.Decision)}
        decision = rules.Decision(**{key: stored[key] for key in names if key in stored})
        rules.REASONS[decision.reason]
    except (TypeError, ValueError, KeyError):
        return None
    return decision


def current(db) -> dict[int, dict]:
    """Clarifications of open intakes whose basis still holds, with their decision ('decision')."""
    if not available(db):
        return {}
    result = {}
    for row in db.execute('''SELECT c.* FROM hr_return_rule_clarifications c
            JOIN word_pdf_imports w ON w.id=c.import_id
            WHERE w.status='pending' AND c.sha256=w.sha256 AND c.rules_version=?''', (decisions.RULES_VERSION,)):
        decision = _decision_from_json(row['decision_json'])
        if decision is not None:
            result[row['import_id']] = {**dict(row), 'decision': decision}
    return result


def stale_ids(db) -> set[int]:
    """Open intakes with a clarification whose file or rules version changed since."""
    if not available(db):
        return set()
    return {row[0] for row in db.execute('''SELECT c.import_id FROM hr_return_rule_clarifications c
        JOIN word_pdf_imports w ON w.id=c.import_id
        WHERE w.status='pending' AND (c.sha256<>w.sha256 OR c.rules_version<>?)''', (decisions.RULES_VERSION,))}


def remove_stale(db) -> int:
    """Remove clarifications whose basis changed; returns their number."""
    ids = sorted(stale_ids(db))
    if not ids:
        return 0
    stamp = decisions.now()
    with db:
        for import_id in ids:
            db.execute('DELETE FROM hr_return_rule_clarifications WHERE import_id=?', (import_id,))
            decisions._audit(db, None, 'return_rules_clarification_stale', 'word_pdf_import', import_id, {}, stamp)
    return len(ids)


def given_of(row) -> rules.Given:
    return rules.Given(**{name: str(row[name] or '') for name in FIELDS})


def given_codes(clarification: dict, decision: rules.Decision) -> list[str]:
    """Codes of the facts that went into the decision (``return_review.GIVEN_BY_HR``)."""
    codes = []
    if clarification.get('document_type'):
        codes.append('document_type')
    if clarification.get('person_number'):
        codes.append('person')
    if clarification.get('assignment'):
        codes.append('assignment')
    if clarification.get('case_id') and clarification['case_id'] == decision.case_id:
        codes.append('part')
    if clarification.get('conducted') == 'nein':
        codes.append('not_conducted')
    elif clarification.get('conducted') == 'ja':
        codes.append('conducted')
    if clarification.get('answer') and clarification['answer'] == decision.answer:
        codes.append('decision' if decision.document_type == 'probation_review' else 'rating')
    return codes


def note(codes: list[str]) -> str:
    """Fixed note of a clarified takeover (``review_note`` of the intake)."""
    from .return_review import given_basis
    return 'In der Prüfliste geklärt: ' + given_basis(codes) + '.'


# --- Decision with the facts of HR ------------------------------------------------------------


def _common(parsed: dict, sha256: str) -> dict:
    return {'fingerprint': rules.content_fingerprint(parsed), 'sha256': sha256}


def _case_person(db, decision: rules.Decision, person: str) -> str:
    if decision.case_id:
        row = db.execute('SELECT employee_pn FROM dialog_cases WHERE case_id=?', (decision.case_id,)).fetchone()
        if row:
            return row['employee_pn']
    return person


def clarified_decision(db, item, record, given: rules.Given, people=None) -> tuple[rules.Decision, str]:
    """The decision of an intake with the facts HR gave, and the person it rests on. Reads only.

    Same rules as the raw decision, from the same stored analysis: a scan is
    decided by ``what_if`` for the person HR named (else the person the raw
    decision or the strict reading of the scan, R5 or R2 found), a digital
    form by ``return_rules.evaluate``; both take ``given`` for rating or
    decision, «conducted», employment, chosen part and document type.
    """
    raw = decisions.decision_of(record)
    parsed, positions = decisions._analysis_of(item, record)
    if parsed is None or record['error_code']:
        return raw, record['person_number'] or ''
    sha = item['sha256'] or ''
    filename = item['original_filename'] or ''
    if parsed.get('source_role') != 'scan':
        decision = rules.evaluate(db, parsed, sha256=sha, given=given)
        person = given.person_number or str(parsed.get('data', {}).get('pn') or '')
        return decision, _case_person(db, decision, person)
    person = given.person_number
    if not person and raw.reason not in PERSON_UNKNOWN:
        person = record['person_number'] or ''
    if not person:
        number, problem, detail = rules.scan_identity(db, parsed)
        if problem == 'identity_conflict' or parsed.get('multiple_people'):
            reason = 'multiple_people' if parsed.get('multiple_people') else problem
            document_type = given.document_type or raw.document_type
            return rules.decide(reason, document_type=document_type, source='scan_unreadable',
                                **_common(parsed, sha)), ''
        people = people or candidates_module.PersonDirectory(db)
        person = number or candidates_module.scan_person(people, str(parsed.get('text') or ''), filename)
        if not person:
            document_type = given.document_type or raw.document_type
            return rules.decide('scan_identity_unreadable', detail=detail, document_type=document_type,
                                source='scan_unreadable', **_common(parsed, sha)), ''
    decision = candidates_module.what_if(db, parsed, person, filename, sha256=sha, positions=positions,
                                         given=given).decision
    return decision, _case_person(db, decision, person)


def _store_decision(db, import_id: int, decision: rules.Decision, person: str) -> None:
    db.execute('UPDATE hr_return_rule_clarifications SET decision_json=?,decision_person=?,updated_at=? '
               'WHERE import_id=?', (json.dumps(asdict(decision), sort_keys=True), person, decisions.now(), import_id))


def update_decision(db, import_id: int, decision: rules.Decision, person: str) -> None:
    """Keep a decision with HR's facts computed again (e.g. before a takeover)."""
    with db:
        _store_decision(db, import_id, decision, person)


def refresh(db, item, record, people=None) -> bool:
    """Compute the decision of a current clarification again; True when it changed."""
    if not available(db):
        return False
    row = db.execute('SELECT * FROM hr_return_rule_clarifications WHERE import_id=? AND sha256=? AND rules_version=?',
                     (item['id'], item['sha256'], decisions.RULES_VERSION)).fetchone()
    if not row:
        return False
    decision, person = clarified_decision(db, item, record, given_of(row), people)
    if _decision_from_json(row['decision_json']) == decision and row['decision_person'] == person:
        return False
    update_decision(db, item['id'], decision, person)
    return True


# --- What the line asks ---------------------------------------------------------------------


def _none(**values) -> dict:
    return {'kind': '', 'question': '', 'field': '', 'choices': [], 'search': False, 'search_open': False,
            'settle': '', 'settle_label': '', 'note': '', 'group_label': '', **values}


def no_question() -> dict:
    """The options of a line that asks nothing."""
    return _none()


def _person_label(db, number: str) -> str:
    row = db.execute('SELECT first_name,last_name FROM persons WHERE person_number=?', (number,)).fetchone()
    name = f"{row['first_name']} {row['last_name']}".strip() if row else ''
    return f'{name} · Personalnummer {number}' if name else f'Personalnummer {number}'


def person_name(db, number: str) -> str:
    row = db.execute('SELECT first_name,last_name FROM persons WHERE person_number=?', (number,)).fetchone()
    return f"{row['first_name']} {row['last_name']}".strip() if row else ''


def _head_line_name(db, text: str) -> str:
    """The one person of the stock whose first and last name stand in a head line «Name: …»; else ''."""
    lines = [line for line in candidates_module.text_lines(text) if candidates_module.HEAD_LINE.match(line)]
    if not lines:
        return ''
    people = candidates_module.PersonDirectory(db)
    found = [number for number in people.last_names if any(people.names_close(number, [line]) for line in lines)]
    return found[0] if len(found) == 1 else ''


def _item(db, import_id: int):
    return db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (import_id,)).fetchone()


def _rule_data(db, item, entry) -> tuple[dict, dict]:
    """Form values as the rules use them for this intake, with HR's facts."""
    parsed, _positions = decisions._analysis_of(item, entry.record)
    parsed = parsed or {'data': {}}
    given = given_of(entry.clarification) if entry.clarification else rules.NOTHING_GIVEN
    person = entry.person_number
    if parsed.get('source_role') == 'scan':
        data = candidates_module.scan_data(parsed, person, entry.decision.document_type)
    else:
        data = dict(parsed.get('data', {}))
        if given.person_number:
            data['pn'] = given.person_number
    if given.assignment:
        data['ans'] = given.assignment
    return data, parsed.get('period_original', {}) or {}


def _part_label(db, part: dict) -> str:
    manager = person_name(db, part['manager_pn']) or 'Führungskraft offen'
    year = str(part.get('period_end') or '')[:4]
    return f"{year} · Führungskraft {manager} · Anstellung {part['employment_assignment']}"


def options_for(db, entry, *, item=None) -> dict:
    """What the line of an open intake asks HR, from its current decision.

    Returns ``kind`` (empty: nothing to answer in the line), the question,
    the field the buttons set (``field``) with their ``choices``
    (``value``/``label``), whether a person search is offered (``search``),
    an action that closes the intake at once (``settle``: ``duplicate`` or
    ``not_md``) and a ``note`` when only a later master data import helps.
    Accepted intakes and intakes a takeover attempt stopped ask nothing.
    """
    decision = entry.decision
    if decision.outcome == rules.ACCEPTED:
        return _none()
    if (entry.record.get('apply_code') or '') not in decisions.RETRY_CODES:
        return _none()
    reason = decision.reason
    if decision.outcome == rules.DUPLICATE:
        label = 'Erledigen' if reason == 'superseded_incomplete' else 'Als Dublette erledigen'
        return _none(kind='duplicate', settle='duplicate', settle_label=label)
    if reason in ANSWER_REASONS:
        if reason in EMPTY_ON_FORM and decision.source == 'digital':
            # The manager left the field empty: nothing to read on the original, only a request helps.
            return _none()
        if decision.document_type == 'review':
            return _none(kind='rating', question='Gesamtbeurteilung am Original ablesen:', field='answer',
                         group_label='Gesamtbeurteilung',
                         choices=[{'value': code, 'label': f'{code} · {word}'} for code, word in RATING_LABELS.items()])
        if decision.document_type == 'probation_review':
            return _none(kind='decision', question='Wird das Arbeitsverhältnis weitergeführt? Am Original ablesen:',
                         field='answer', group_label='Weiterbeschäftigung',
                         choices=[{'value': 'ja', 'label': 'Ja'}, {'value': 'nein', 'label': 'Nein'}])
        return _none()
    if reason == 'not_conducted_contradiction':
        return _none(kind='conducted', question='Wurde das Gespräch durchgeführt?', field='conducted',
                     group_label='Gespräch durchgeführt',
                     choices=[{'value': 'ja', 'label': 'Gespräch wurde durchgeführt'},
                              {'value': 'nein', 'label': 'Nicht durchgeführt'}])
    if reason == 'entry_date_missing' or (reason == 'no_matching_part' and decision.detail == 'part_no_employment'):
        return _none(kind='master_data', note=MASTER_DATA_TEXT)
    item = item or _item(db, entry.import_id)
    if item is None:
        return _none(kind='master_data', note=MASTER_DATA_TEXT) if reason == 'person_unknown' else _none()
    parsed, _positions = decisions._analysis_of(item, entry.record)
    parsed = parsed or {'data': {}}
    scan = parsed.get('source_role') == 'scan'
    if reason == 'person_unknown':
        # A mistyped number: the name in the head line may still name one person of the stock.
        number = _head_line_name(db, str(parsed.get('text') or ''))
        if not number:
            return _none(kind='person', question='Von wem ist das Dokument?', field='person_number', search=True,
                         search_open=True, note=NEW_PERSON_TEXT)
        name = person_name(db, number)
        return _none(kind='person_confirm', question=f'Ist das Dokument von {name} (Personalnummer {number})?',
                     field='person_number', group_label='Person bestätigen', search=True, note=NEW_PERSON_TEXT,
                     choices=[{'value': number, 'label': f'Ja, ist {name}'}])
    if reason == 'pn_filename_only':
        number = str(parsed.get('data', {}).get('pn') or '')
        name = person_name(db, number)
        if not name:
            return _none(kind='person', question='Von wem ist das Dokument?', field='person_number', search=True,
                         search_open=True)
        return _none(kind='person_confirm', question=f'Ist das Dokument von {name}?', field='person_number',
                     group_label='Person bestätigen', search=True,
                     choices=[{'value': number, 'label': f'Ja, ist {name}'}])
    if reason in PERSON_REASONS:
        return _none(kind='person', question='Von wem ist das Dokument?', field='person_number', search=True,
                     search_open=True)
    if reason == 'identity_conflict':
        numbers = rules.identity_candidates(db, parsed)
        return _none(kind='identity', question='Welche Person ist gemeint?', field='person_number',
                     group_label='Person wählen', search=True, search_open=not numbers,
                     choices=[{'value': number, 'label': _person_label(db, number)} for number in numbers])
    if reason in decisions.NOT_MD_REASONS:
        if not scan:
            return _none(kind='not_md', question='Ist das ein MD-Dokument?', settle='not_md',
                         settle_label='Kein MD-Dokument')
        return _none(kind='not_md', question='Ist das ein MD-Dokument?', settle='not_md',
                     settle_label='Kein MD-Dokument', field='document_type', group_label='Doch MD-Dokument',
                     choices=[{'value': key, 'label': label} for key, label in DOCUMENT_CHOICES])
    if reason in PART_REASONS:
        data, period = _rule_data(db, item, entry)
        try:
            parts = rules.part_choices(db, data, period)
        except ValueError:
            parts = []
        if not parts:
            return _none()
        return _none(kind='part', question='Zu welchem Gespräch gehört das Dokument?', field='case_id',
                     group_label='Gespräch wählen',
                     choices=[{'value': part['case_id'], 'label': _part_label(db, part)} for part in parts])
    if reason == 'no_matching_part' and decision.detail == 'part_employments_multiple':
        person = entry.person_number
        if not person:
            return _none()
        from .intake_views import employment_choices
        rows = employment_choices(db, person_number=person)
        if len(rows) < 2:
            return _none()
        return _none(kind='employment', question='Zu welcher Anstellung gehört das Dokument?', field='assignment',
                     group_label='Anstellung wählen',
                     choices=[{'value': row['assignment_number'], 'label': row['label']} for row in rows])
    return _none()


def search_people(db, query: str) -> list[dict]:
    """Persons for the search in a line (the name search of the review page), one entry per person."""
    query = (query or '').strip()
    if len(query) < SEARCH_MIN:
        return []
    from .intake_views import employment_choices
    people: dict[str, dict] = {}
    for row in employment_choices(db, q=query):
        entry = people.setdefault(row['person_number'], {'value': row['person_number'], 'units': []})
        entry['name'] = f"{row['first_name']} {row['last_name']}".strip()
        if row['org_unit'] and row['org_unit'] not in entry['units']:
            entry['units'].append(row['org_unit'])
    return [{'value': number, 'label': ' · '.join(filter(None, [entry['name'], f'Personalnummer {number}',
                                                                  ', '.join(entry['units'])]))}
            for number, entry in people.items()]


def describe(db, clarification: dict) -> list[str]:
    """Short texts of the facts HR noted, for the line."""
    texts = []
    if clarification.get('document_type'):
        texts.append('Dokumentart: ' + dict(DOCUMENT_CHOICES).get(clarification['document_type'], ''))
    if clarification.get('person_number'):
        texts.append('Person: ' + (person_name(db, clarification['person_number'])
                                   or 'Personalnummer ' + clarification['person_number']))
    if clarification.get('assignment'):
        texts.append('Anstellung ' + clarification['assignment'])
    if clarification.get('case_id'):
        texts.append('Gespräch gewählt')
    if clarification.get('conducted'):
        texts.append('Gespräch durchgeführt' if clarification['conducted'] == 'ja' else 'Nicht durchgeführt')
    answer = clarification.get('answer') or ''
    if answer in RATING_LABELS:
        texts.append(f'Gesamtbeurteilung {answer} · {RATING_LABELS[answer]}')
    elif answer:
        texts.append('Weiterbeschäftigung: ' + ('Ja' if answer == 'ja' else 'Nein'))
    return texts


# --- Noting and taking back -------------------------------------------------------------------


def _open_entry(db, import_id: int):
    if not available(db):
        raise ValueError('Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    if decisions.mode(db) == 'off':
        raise ValueError('Die automatische Auswertung ist ausgeschaltet.')
    item = _item(db, import_id)
    if not item or item['status'] != 'pending':
        raise ValueError('Dieser Eingang ist nicht mehr offen.')
    entry = decisions._resolved_one(db, import_id)
    if entry is None or entry.record['rules_version'] != decisions.RULES_VERSION:
        raise ValueError('Dieser Eingang ist noch nicht ausgewertet oder zurückgestellt.')
    return item, entry


def _allowed(db, options: dict, field: str, value: str) -> bool:
    if field != options['field'] and not (field == 'person_number' and options['search']):
        return False
    if any(choice['value'] == value for choice in options['choices']) and field == options['field']:
        return True
    if field == 'person_number' and options['search']:
        return db.execute('SELECT 1 FROM persons WHERE person_number=?', (value,)).fetchone() is not None
    return False


def store(db, import_id: int, field: str, value: str, *, user_id=None) -> rules.Decision:
    """Note one fact HR gave in the line; returns the decision with all facts noted.

    The fact must answer the question the line offers now (``options_for``):
    a value of its buttons, or a person of the stock for a person search.
    Anything else raises ValueError with a text for HR. A new person drops
    an employment and a part chosen before. The decision with the facts is
    computed and stored at once; an earlier result of a takeover attempt is
    cleared.
    """
    value = str(value or '').strip()
    if field not in FIELDS or not value:
        raise ValueError(UNFIT)
    item, entry = _open_entry(db, import_id)
    if not _allowed(db, options_for(db, entry, item=item), field, value):
        raise ValueError(UNFIT)
    previous = entry.clarification or {}
    values = {name: str(previous.get(name) or '') for name in FIELDS}
    if field == 'person_number':
        values.update(assignment='', case_id='')
    values[field] = value
    given = rules.Given(**values)
    record = decisions._record(db, import_id)
    decision, person = clarified_decision(db, item, record, given)
    stamp = decisions.now()
    with db:
        db.execute('''INSERT OR REPLACE INTO hr_return_rule_clarifications(import_id,person_number,assignment,
            document_type,answer,conducted,case_id,decision_json,decision_person,sha256,rules_version,user_id,
            created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                   (import_id, *(values[name] for name in FIELDS), json.dumps(asdict(decision), sort_keys=True),
                    person, item['sha256'], decisions.RULES_VERSION, user_id, previous.get('created_at') or stamp,
                    stamp))
        db.execute("UPDATE hr_return_rule_outcomes SET apply_code='' WHERE import_id=? AND applied=0", (import_id,))
        decisions._audit(db, user_id, 'return_rules_clarified', 'word_pdf_import', import_id,
                         {'field': field, 'value': value, 'reason': decision.reason,
                          'rules_version': decisions.RULES_VERSION}, stamp)
    return decision


def clear(db, import_id: int, *, user_id=None) -> bool:
    """Take back all facts noted for an open intake; False when there were none."""
    if not available(db):
        return False
    item = _item(db, import_id)
    if not item or item['status'] != 'pending':
        raise ValueError('Dieser Eingang ist nicht mehr offen.')
    stamp = decisions.now()
    with db:
        removed = db.execute('DELETE FROM hr_return_rule_clarifications WHERE import_id=?', (import_id,)).rowcount
        if removed:
            db.execute("UPDATE hr_return_rule_outcomes SET apply_code='' WHERE import_id=? AND applied=0",
                       (import_id,))
            decisions._audit(db, user_id, 'return_rules_clarification_cleared', 'word_pdf_import', import_id, {},
                             stamp)
    return bool(removed)
