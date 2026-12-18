"""Exception-based rules for incoming returns: one outcome per document.

The rules only read. They never create parts, import data, move files or
record a decision, so the same functions serve a dry run against real data
and, later, the live automation.

Every result carries a fixed reason code with a fixed German text, and for
some reasons a fixed sub-code (``detail``) that says more precisely where the
rule stopped. Messages of underlying exceptions are never passed on: some of
them contain names or personnel numbers.

Outcomes:

* ``accepted``        clearly assigned; the rating (regular review), the
                      employment decision (probation review) or an explicit
                      "not conducted" is present. Outlook and feedback only
                      need the clear assignment.
* ``request``         clearly assigned, but rating or decision is missing.
* ``assign``          not clearly assignable or contradictory.
* ``scan_unreadable`` image PDF whose text does not allow a safe reading.
* ``duplicate``       same file or same content as another return.
* ``not_md``          no MD form recognised.
* ``file_error``      stored original missing, changed or unreadable.

Deliberately *not* a reason to stop: missing, implausible or contradictory
review period; missing or implausible conversation date; unreadable optional
answers, goals and free text; rating D or E; an unvalidated form layout; a
misleading file name when the form itself identifies the person; a manager
other than the one of the stock when the part is unique anyway (the decision
then carries the notice ``manager_differs``); the year on an outlook form when
the person has exactly one open outlook part.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import re

from .return_assignment import EmploymentNotUnique, candidates, received_part_match
from .word_pdf_imports import matching_cases


ACCEPTED = 'accepted'
REQUEST = 'request'
ASSIGN = 'assign'
SCAN_UNREADABLE = 'scan_unreadable'
DUPLICATE = 'duplicate'
NOT_MD = 'not_md'
FILE_ERROR = 'file_error'

OUTCOMES = {
    ACCEPTED: 'Angenommen',
    REQUEST: 'Nachfordern',
    ASSIGN: 'Zuordnen',
    SCAN_UNREADABLE: 'Scan nicht lesbar',
    DUPLICATE: 'Dublette',
    NOT_MD: 'Kein MD-Dokument / nicht einzuordnen',
    FILE_ERROR: 'Datei fehlt oder defekt',
}

DOCUMENT_TYPES = {
    'review': 'Rückblick',
    'probation_review': 'Probezeitrückblick',
    'outlook': 'Ausblick',
    'feedback': 'Feedback',
    'unknown': 'unbekannt',
}

SOURCES = {
    'digital': 'digitales PDF',
    'scan_readable': 'Scan lesbar',
    'scan_unreadable': 'Scan nicht lesbar',
    'none': 'nicht bestimmbar',
}

# Fixed reason codes. The text never contains data from a document.
REASONS = {
    # Angenommen
    'accepted_rating': (ACCEPTED, 'Eindeutig zugeordnet, Gesamtbeurteilung vorhanden'),
    'accepted_decision': (ACCEPTED, 'Eindeutig zugeordnet, Entscheid zur Weiterbeschäftigung vorhanden'),
    'accepted_not_conducted': (ACCEPTED, 'Eindeutig zugeordnet, Gespräch ausdrücklich nicht durchgeführt'),
    'accepted_outlook': (ACCEPTED, 'Ausblick eindeutig zugeordnet'),
    'accepted_feedback': (ACCEPTED, 'Feedback eindeutig einer Führungskraft und einem Durchlauf zugeordnet'),
    'accepted_rating_from_pdf': (ACCEPTED, 'Scan ohne lesbare Beurteilung; Angaben aus dem PDF desselben Gesprächsteils'),
    'accepted_rating_from_scan': (ACCEPTED, 'PDF ohne Beurteilung; Angaben aus dem lesbaren Scan desselben Gesprächsteils'),
    # Nachfordern
    'rating_missing': (REQUEST, 'Gesamtbeurteilung nicht ausgefüllt'),
    'rating_not_recognized': (REQUEST, 'Gesamtbeurteilung im Formular nicht gefunden oder unbekannter Wert'),
    'decision_missing': (REQUEST, 'Entscheid zur Weiterbeschäftigung fehlt oder ist nicht eindeutig'),
    # Zuordnen
    'identity_conflict': (ASSIGN, 'Name und Personalnummer verweisen auf verschiedene Personen'),
    'multiple_people': (ASSIGN, 'Dokument enthält Unterlagen mehrerer Personen'),
    'multiple_document_kinds': (ASSIGN, 'Rückblick und Ausblick im selben Dokument'),
    'pn_missing': (ASSIGN, 'Personalnummer nicht lesbar und Name nicht eindeutig'),
    'pn_filename_only': (ASSIGN, 'Personalnummer nur aus dem Dateinamen, vom Formular nicht bestätigt'),
    'person_unknown': (ASSIGN, 'Personalnummer nicht im Bestand'),
    'multiple_parts': (ASSIGN, 'Mehrere passende Gesprächsteile oder Anstellungen'),
    'manager_mismatch': (ASSIGN, 'Passender Gesprächsteil, aber eingereicht von einer anderen Führungskraft'),
    'part_not_open': (ASSIGN, 'Gesprächsteil besteht, ist aber entfallen, aufgehoben oder nicht aktiv'),
    'no_matching_part': (ASSIGN, 'Kein passender Gesprächsteil und keine eindeutige Anstellung'),
    'entry_date_missing': (ASSIGN, 'Eintrittsdatum einer möglichen Anstellung fehlt'),
    'not_conducted_contradiction': (ASSIGN, 'Als nicht durchgeführt markiert, aber Beurteilung oder Entscheid ausgefüllt'),
    'competing_version': (ASSIGN, 'Weitere, inhaltlich abweichende Version für denselben Rückblick oder Ausblick'),
    'rating_conflict': (ASSIGN, 'PDF und Scan desselben Gesprächsteils weichen in Beurteilung oder Entscheid ab'),
    'feedback_manager_unclear': (ASSIGN, 'Führungskraft des Feedbacks fehlt, ist unbekannt oder widersprüchlich'),
    'feedback_cycle_unclear': (ASSIGN, 'Durchlauf des Feedbacks nicht eindeutig'),
    'evaluation_error': (ASSIGN, 'Automatische Auswertung nicht möglich'),
    # Scan nicht lesbar
    'scan_no_text': (SCAN_UNREADABLE, 'Scan ohne lesbaren Text'),
    'scan_no_form': (SCAN_UNREADABLE, 'Scan lesbar, aber kein MD-Formular darin erkannt'),
    'scan_identity_unreadable': (SCAN_UNREADABLE, 'Scan: Person nicht sicher lesbar (Personalnummer und Name)'),
    'scan_rating_unreadable': (SCAN_UNREADABLE, 'Scan: Gesamtbeurteilung bzw. Entscheid nicht lesbar'),
    # Dublette
    'duplicate_file': (DUPLICATE, 'Identische Datei bereits vorhanden'),
    'duplicate_content': (DUPLICATE, 'Inhaltlich identisch mit einem anderen Eingang'),
    'superseded_incomplete': (DUPLICATE, 'Unvollständige Version; die vollständige ist übernommen'),
    # Kein MD-Dokument
    'not_md_document': (NOT_MD, 'Kein MD-Formular erkannt'),
    # Datei fehlt oder defekt
    'file_missing': (FILE_ERROR, 'Original fehlt und keine gespeicherte Auswertung vorhanden'),
    'file_changed': (FILE_ERROR, 'Original wurde nach dem Eingang verändert'),
    'file_unreadable': (FILE_ERROR, 'Datei ist kein lesbares PDF, verschlüsselt oder beschädigt'),
}

# Fixed notices: true facts beside the reason that a takeover or a later
# page must show, without changing the outcome.
NOTICES = {
    'manager_differs': 'Eingereicht von einer anderen Führungskraft als im Bestand',
}

# Fixed sub-codes: reason they refine and fixed German text. The outcome
# stays the one of the reason.
DETAILS = {
    # Scan: Person nicht sicher lesbar
    'scan_pn_missing': ('scan_identity_unreadable', 'Keine Personalnummer im Scan gelesen'),
    'scan_pn_unknown': ('scan_identity_unreadable', 'Im Scan gelesene Personalnummer nicht im Bestand'),
    'scan_name_missing': ('scan_identity_unreadable', 'Kein gedruckter Name nach dem Formularmuster gefunden'),
    'scan_names_multiple': ('scan_identity_unreadable', 'Mehrere gedruckte Namen gefunden'),
    'scan_name_mismatch': ('scan_identity_unreadable', 'Gedruckter Name passt nicht zur Personalnummer'),
    # Kein passender Gesprächsteil
    'part_year_missing': ('no_matching_part', 'Kein Jahr lesbar'),
    'part_years_multiple': ('no_matching_part', 'Mehrere Jahre im Zeitraum'),
    'part_no_employment': ('no_matching_part', 'Keine passende Anstellung'),
    'part_employments_multiple': ('no_matching_part', 'Mehrere passende Anstellungen'),
    'part_data_missing': ('no_matching_part', 'Pflichtangabe für die Neuanlage fehlt (Führungskraft oder Zeitraum)'),
    'part_period_reversed': ('no_matching_part', 'Zeitraum endet vor seinem Beginn'),
    'part_outlook': ('no_matching_part', 'Ausblick ohne bestehenden Gesprächsteil (keine Neuanlage vorgesehen)'),
}

RATING_WORDS = {
    'vorzüglich': 'A',
    'sehr gut': 'B',
    'gut': 'C',
    'genügend': 'D',
    'ungenügend': 'E',
}
PLACEHOLDERS = ('klicken sie', 'klicken oder tippen', 'bitte wählen')
KIND_PATTERN = r'Mitarbeitenden[-–]Dialog\s*\(MD\)\s*[-–]\s*(Rückblick|Ausblick)'
NAME_PATTERN = r'(?<!\w)Name:\s*([^\n]+?)\s+(?:PN|Personalnummer)\s*:'
SCAN_RATING_PATTERN = r'Der Gesamteindruck ist\s*:?\s*(Vorzüglich|Sehr gut|Ungenügend|Genügend|Gut)\b'
# The placeholder of the selection field («Bitte wählen.»): nothing was selected.
PLACEHOLDER_WORDS = r'Bitte\s+w(?:ä|a|ae)hlen(?!\w)'
SCAN_RATING_PLACEHOLDER = r'Der Gesamteindruck ist\s*:?\s*' + PLACEHOLDER_WORDS
SCAN_DECISION_PLACEHOLDER = r'Wird das Arbeitsverhältnis weitergeführt\s*\??\s*' + PLACEHOLDER_WORDS


@dataclass(frozen=True)
class Decision:
    """Outcome of one return. Holds no names or file names.

    Case, cycle and manager number are kept for internal comparisons only;
    reports print codes and counts, never these values.
    """

    outcome: str
    reason: str
    detail: str = ''
    document_type: str = 'unknown'
    source: str = 'none'
    case_id: str = ''
    part_kind: str = ''
    rating: str = ''
    employment_decision: str = ''
    layout_validated: bool = False
    creates_part: bool = False
    fingerprint: str = ''
    sha256: str = ''
    feedback_manager_pn: str = ''
    feedback_cycle_id: int | None = None
    # Key of NOTICES or ''.
    notice: str = ''

    @property
    def outcome_text(self) -> str:
        return OUTCOMES[self.outcome]

    @property
    def reason_text(self) -> str:
        return REASONS[self.reason][1]

    @property
    def detail_text(self) -> str:
        return DETAILS[self.detail][1] if self.detail else ''

    @property
    def notice_text(self) -> str:
        return NOTICES[self.notice] if self.notice else ''

    @property
    def answer(self) -> str:
        """The value that decides acceptance: rating or employment decision."""
        return self.rating or self.employment_decision


@dataclass(frozen=True)
class ExistingDocument:
    """A current official document that does not stem from the evaluated batch."""

    case_id: str
    part_kind: str
    source: str
    answer: str
    sha256: str
    # Content fingerprint of the file it was taken over from, '' when unknown.
    fingerprint: str = ''
    # Intake (``word_pdf_imports.id``) it was taken over from, 0 when unknown: says which arrived first.
    import_id: int = 0


@dataclass(frozen=True)
class Given:
    """Facts HR supplied for one return; empty fields are not given.

    ``answer`` is a rating A-E (review) or ja/nein (probation review);
    ``conducted`` is ja/nein; ``assignment`` narrows the employment and
    ``case_id`` chooses one of the open parts in question (``part_choices``).
    The rules use them in place of what they read and decide the rest as
    always; a chosen part that does not fit is ignored.
    """

    person_number: str = ''
    assignment: str = ''
    document_type: str = ''
    answer: str = ''
    conducted: str = ''
    case_id: str = ''


NOTHING_GIVEN = Given()


def decide(reason: str, **values) -> Decision:
    detail = values.get('detail', '')
    if detail and DETAILS[detail][0] != reason:
        raise ValueError('Untercode passt nicht zum Grund.')
    return Decision(outcome=REASONS[reason][0], reason=reason, **values)


def _normalise_name(value: str) -> str:
    return ' '.join(re.findall(r'\w+', value.casefold()))


def _printed_names(text: str) -> set[str]:
    return {_normalise_name(name) for name in re.findall(NAME_PATTERN, text or '', re.I)}


def _person_names(row) -> tuple[str, str]:
    first = row['first_name']
    last = row['last_name']
    return _normalise_name(first + ' ' + last), _normalise_name(last + ' ' + first)


def _person(db, person_number: str):
    return db.execute('SELECT person_number,first_name,last_name FROM persons WHERE person_number=?',
                      (person_number,)).fetchone()


def _people_named(db, name: str) -> list[str]:
    return [row['person_number'] for row in db.execute('SELECT person_number,first_name,last_name FROM persons')
            if name in _person_names(row)]


def document_type_of(data: dict) -> str:
    kind = data.get('document_kind')
    if kind == 'feedback':
        return 'feedback'
    if kind == 'outlook':
        return 'outlook'
    if kind == 'review':
        return 'probation_review' if data.get('probation') == 'ja' else 'review'
    return 'unknown'


def _flat(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').replace('\u00ad', '')).strip()


def content_fingerprint(parsed: dict) -> str:
    """Stable hash of the extracted content, to recognise re-sent copies.

    Empty for a scan without readable text: two different scans nobody could
    read are not the same content.
    """
    if parsed.get('source_role') == 'scan':
        text = _flat(parsed.get('text', ''))
        if not text:
            # Nothing was read: there is no content to compare, only the file itself (sha256).
            return ''
        basis = {'text': text}
    else:
        goals = {key: [{k: v for k, v in goal.items() if k != 'evidence'} for goal in parsed.get(key, [])]
                 for key in ('performance_goals', 'development_goals')}
        basis = {'data': parsed.get('data', {}), 'narratives': parsed.get('narratives', {}),
                 'assessments': parsed.get('assessments', {}), 'feedback': parsed.get('feedback_fields', {}),
                 **goals}
    encoded = json.dumps(basis, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def evaluate(db, parsed: dict, *, sha256: str = '', given: Given | None = None) -> Decision:
    """Decide outcome and reason for one analysed return. Reads only.

    ``parsed`` is the result of ``word_pdf_imports.analyse_pdf`` (or the same
    structure stored in ``word_pdf_imports.parsed_json``). ``given`` (facts
    HR supplied) is used for digital forms only; a scan with facts of HR is
    decided by ``return_candidates.what_if``.
    """
    common = {'fingerprint': content_fingerprint(parsed), 'sha256': sha256}
    data = parsed.get('data', {})
    if data.get('document_kind') == 'feedback':
        return _evaluate_feedback(db, parsed, common)
    scan = parsed.get('source_role') == 'scan'
    text = _flat(parsed.get('text', ''))
    kinds = {kind.casefold() for kind in re.findall(KIND_PATTERN, text, re.I)}
    if scan and data.get('document_kind') not in ('review', 'outlook'):
        if not kinds:
            reason = 'scan_no_form' if text else 'scan_no_text'
            return decide(reason, source='scan_unreadable', **common)
    if not text:
        return decide('scan_no_text', source='scan_unreadable', **common)
    if len(kinds) > 1 and not data.get('document_kind'):
        return decide('multiple_document_kinds', source='scan_unreadable' if scan else 'digital', **common)
    if data.get('document_kind') not in ('review', 'outlook'):
        return decide('not_md_document', source='scan_unreadable' if scan else 'digital', **common)
    if scan:
        return _evaluate_scan(db, parsed, common)
    return _evaluate_digital(db, parsed, common, given or NOTHING_GIVEN)


def _evaluate_digital(db, parsed: dict, common: dict, given: Given = NOTHING_GIVEN) -> Decision:
    data = dict(parsed['data'])
    base = {'document_type': document_type_of(data), 'source': 'digital',
            'layout_validated': bool(parsed.get('validation', {}).get('profile')), **common}
    if parsed.get('multiple_people'):
        return decide('multiple_people', **base)
    if given.person_number:
        # HR named the person: the identity checks of the form are answered.
        data['pn'] = given.person_number
        if not _person(db, data['pn']):
            return decide('person_unknown', **base)
        return _decide_assigned(db, data, parsed.get('period_original', {}), _digital_answer(parsed, data), base,
                                given)
    if parsed.get('identity_conflicts') or parsed.get('form_name_pn_conflict'):
        return decide('identity_conflict', **base)
    if not data.get('pn'):
        return decide('pn_missing', **base)
    person = _person(db, data['pn'])
    if not person:
        return decide('person_unknown', **base)
    from_filename = parsed.get('identity_hints', {}).get('pn', {}).get('origin') == 'filename'
    if from_filename and not (_printed_names(parsed.get('text', '')) & set(_person_names(person))):
        return decide('pn_filename_only', **base)
    answer = _digital_answer(parsed, data)
    return _decide_assigned(db, data, parsed.get('period_original', {}), answer, base, given)


def _evaluate_scan(db, parsed: dict, common: dict) -> Decision:
    """OCR of a scan is only used when its PN and printed name agree."""
    ocr = dict(parsed.get('ocr_candidates') or parsed.get('data', {}))
    ocr['document_kind'] = parsed['data']['document_kind']
    ocr['probation'] = parsed['data'].get('probation', '')
    # The OCR reading order is unreliable for the manager number.
    ocr.pop('manager_pn', None)
    base = {'document_type': document_type_of(ocr), 'source': 'scan_unreadable', **common}
    if parsed.get('multiple_people'):
        return decide('multiple_people', **base)
    _number, problem, detail = scan_identity(db, parsed)
    if problem:
        return decide(problem, detail=detail, **base)
    answer = _scan_answer(parsed, ocr)
    base['source'] = 'scan_readable' if answer_read(answer) else 'scan_unreadable'
    return _decide_assigned(db, ocr, parsed.get('period_original', {}), answer, base)


def scan_identity(db, parsed: dict) -> tuple[str, str, str]:
    """Person of a scan by its PN and printed name: ``(person number, problem, detail)``.

    The person number only when PN and the single printed name agree; else
    the reason ``scan_identity_unreadable`` (with its sub-code) or
    ``identity_conflict``.
    """
    ocr = parsed.get('ocr_candidates') or parsed.get('data', {})
    number = ocr.get('pn', '')
    names = _printed_names(parsed.get('text', ''))
    person = _person(db, number) if number else None
    problem = _scan_identity_problem(number, person, names)
    if problem:
        return '', 'scan_identity_unreadable', problem
    name = next(iter(names))
    if name not in _person_names(person):
        if any(other != number for other in _people_named(db, name)):
            return '', 'identity_conflict', ''
        return '', 'scan_identity_unreadable', 'scan_name_mismatch'
    return number, '', ''


def identity_candidates(db, parsed: dict) -> list[str]:
    """Persons of the stock a contradictory identity points to (PN first, then the printed name)."""
    if parsed.get('source_role') == 'scan':
        number = str((parsed.get('ocr_candidates') or parsed.get('data', {})).get('pn') or '')
        names = _printed_names(parsed.get('text', ''))
        named = _people_named(db, next(iter(names))) if len(names) == 1 else []
    else:
        conflict = parsed.get('form_name_pn_conflict') or {}
        number = str(conflict.get('pn') or parsed.get('data', {}).get('pn') or '')
        named = [str(row.get('person_number') or '') for row in conflict.get('name_candidates', [])
                 if isinstance(row, dict)]
    found = [value for value in dict.fromkeys([number, *named]) if value and _person(db, value)]
    return found


def _scan_identity_problem(number: str, person, names: set[str]) -> str:
    """First missing piece of a scan identity, as a fixed sub-code."""
    if not number:
        return 'scan_pn_missing'
    if not person:
        return 'scan_pn_unknown'
    if not names:
        return 'scan_name_missing'
    if len(names) > 1:
        return 'scan_names_multiple'
    return ''


def _digital_answer(parsed: dict, data: dict) -> dict:
    kind = document_type_of(data)
    answer = {'needed': kind in ('review', 'probation_review'), 'value': '', 'missing_reason': '',
              'not_conducted': data.get('conducted') == 'nein', 'kind': kind}
    if kind == 'review':
        answer['value'] = data.get('rating', '') if data.get('rating', '') in tuple('ABCDE') else ''
        evidence = parsed.get('field_evidence', {}).get('rating')
        empty = evidence is not None and (not evidence.get('text', '').strip()
                                          or evidence['text'].strip().lower().startswith(PLACEHOLDERS))
        answer['missing_reason'] = 'rating_missing' if empty else 'rating_not_recognized'
    elif kind == 'probation_review':
        value = data.get('employment_continues', '')
        answer['value'] = value if value in ('ja', 'nein') else ''
        answer['missing_reason'] = 'decision_missing'
    return answer


def answer_read(answer: dict) -> bool:
    """The scan was read far enough: a value, nothing needed, a waiver or an empty selection."""
    return bool(answer['value'] or not answer['needed'] or answer['not_conducted'] or answer.get('read_empty'))


def _scan_answer(parsed: dict, ocr: dict) -> dict:
    """Rating or decision of a scan from its text.

    The placeholder of the selection field right after the label, without a
    value, means that nothing was selected: the value is missing (request),
    not unreadable (``read_empty``).
    """
    kind = document_type_of(ocr)
    answer = {'needed': kind in ('review', 'probation_review'), 'value': '', 'missing_reason': 'scan_rating_unreadable',
              'not_conducted': ocr.get('conducted') == 'nein', 'kind': kind, 'read_empty': False}
    text = _flat(parsed.get('text', ''))
    if kind == 'review':
        found = {RATING_WORDS[word.casefold()] for word in re.findall(SCAN_RATING_PATTERN, text, re.I)}
        answer['value'] = found.pop() if len(found) == 1 else ''
        if not answer['value'] and not found and re.search(SCAN_RATING_PLACEHOLDER, text, re.I):
            answer.update(missing_reason='rating_missing', read_empty=True)
    elif kind == 'probation_review':
        value = ocr.get('employment_continues', '')
        answer['value'] = value if value in ('ja', 'nein') else ''
        if not answer['value'] and re.search(SCAN_DECISION_PLACEHOLDER, text, re.I):
            answer.update(missing_reason='decision_missing', read_empty=True)
    return answer


def with_given(answer: dict, given: Given) -> dict:
    """The answer of a form with the facts HR supplied in place of what was read."""
    answer = dict(answer)
    if given.answer and answer['needed']:
        valid = tuple('ABCDE') if answer['kind'] == 'review' else ('ja', 'nein')
        if given.answer in valid:
            answer['value'] = given.answer
    if given.conducted == 'nein':
        answer.update(not_conducted=True, value='')
    elif given.conducted == 'ja':
        answer['not_conducted'] = False
    return answer


def _decide_assigned(db, data: dict, period_original: dict, answer: dict, base: dict,
                     given: Given | None = None) -> Decision:
    given = given or NOTHING_GIVEN
    if given.assignment:
        data = {**data, 'ans': given.assignment}
    answer = with_given(answer, given)
    try:
        chosen = [part for part in part_choices(db, data, period_original) if part['case_id'] == given.case_id] \
            if given.case_id else []
        if chosen:
            part, creates, problem, detail = chosen[0], False, '', ''
        else:
            part, creates, problem, detail = find_part(db, data, period_original)
    except ValueError:
        # E.g. a part without a unique obligation or without its manager.
        return decide('evaluation_error', **base)
    if problem:
        return decide(problem, detail=detail, **base)
    kind = answer['kind']
    values = dict(base, case_id=part['case_id'] if part else '', part_kind=data['document_kind'], creates_part=creates)
    if part and data.get('manager_pn') and data['manager_pn'] != part['manager_pn']:
        values['notice'] = 'manager_differs'
    if kind == 'review':
        values['rating'] = answer['value']
    elif kind == 'probation_review':
        values['employment_decision'] = answer['value']
    if answer['not_conducted']:
        if answer['value']:
            return decide('not_conducted_contradiction', **values)
        return decide('accepted_not_conducted', **values)
    if kind == 'outlook':
        return decide('accepted_outlook', **values)
    if answer['value']:
        return decide('accepted_rating' if kind == 'review' else 'accepted_decision', **values)
    return decide(answer['missing_reason'], **values)


def _years(data: dict, period_original: dict) -> set[str]:
    years = {value[:4] for key in ('period_start', 'period_end') if (value := data.get(key, ''))}
    years.update(match[1] for value in (period_original or {}).values()
                 if (match := re.fullmatch(r'\d{2}\.\d{2}\.(\d{4})', value or '')))
    return years


def _open_parts(db, data: dict, year: str) -> list[dict]:
    """Active, required parts of the person and document kind, by year only."""
    query = {**data, 'period_end': f'{year}-12-31' if year else ''}
    probation = data.get('probation') == 'ja'
    return [part for part in matching_cases(db, query)
            if part['active'] and part['required'] and part['event_status'] not in ('cancelled', 'no_md')
            and (part['event_type'] == 'probation_review') == probation
            and (not data.get('ans') or part['employment_assignment'] == data['ans'])]


def _possible_parts(db, data: dict, period_original: dict | None):
    """Open parts a return could belong to: ``(parts, years read, widened to all years)``.

    The first steps of ``find_part``: by year, narrowed by the period within
    one year, and for an outlook without a part in the year read the open
    outlook parts of all years.
    """
    probation = data.get('probation') == 'ja'
    years = [] if probation else sorted(_years(data, period_original or {}))
    parts = {}
    for year in years or ['']:
        for part in _open_parts(db, data, year):
            parts[part['case_id']] = part
    possible = list(parts.values())
    regular_review = data.get('document_kind') == 'review' and data.get('probation') != 'ja'
    if len(possible) > 1 and regular_review and len(years) == 1:
        # Existing period logic separates several parts within one year.
        selection = {**data, 'period_end': data.get('period_end') or f'{years[0]}-12-31'}
        try:
            narrowed = candidates(db, selection, normalize_review=True)
        except ValueError:
            narrowed = []
        if narrowed:
            possible = narrowed
    if not possible and data.get('document_kind') == 'outlook' and years:
        # The year on an outlook form is minor: the only open outlook part counts.
        return _open_parts(db, data, ''), years, True
    return possible, years, False


def part_choices(db, data: dict, period_original: dict | None = None) -> list[dict]:
    """The open parts in question for a return, before the manager decides; reads only.

    These are the parts HR may choose from for «Mehrere passende
    Gesprächsteile» and «andere Führungskraft».
    """
    if data.get('document_kind') not in ('review', 'outlook') or not data.get('pn'):
        return []
    return _possible_parts(db, data, period_original)[0]


def find_part(db, data: dict, period_original: dict | None = None):
    """Return ``(part, creates_part, problem_code, detail_code)``; writes nothing.

    The stated period only narrows by year. An unreadable or contradictory
    period widens the search to all years and is accepted only when exactly
    one open part remains.

    The manager on the form only decides between several parts or
    employments. With exactly one open part and no further employment in
    question, that part is taken whoever submitted the form; the decision
    then carries the notice ``manager_differs``. An outlook that finds no
    open part in the year read is searched in all years and takes the only
    open outlook part of the person; the year on an outlook form is minor.

    Without an existing part, a regular review may only create one when
    exactly one year is readable.

    A probation review ignores the period on the form: managers sometimes
    enter anything there. Person and manager decide, both for an existing
    part (searched in all years) and for a new one (see
    ``_probation_employment``); the period of a new part comes from the
    stock (see ``probation_period``).
    """
    probation = data.get('probation') == 'ja'
    regular_review = data.get('document_kind') == 'review' and data.get('probation') != 'ja'
    possible, years, widened = _possible_parts(db, data, period_original)
    if widened:
        if len(possible) > 1:
            return None, False, 'multiple_parts', ''
        years_in_question = []
    else:
        years_in_question = years
    manager = data.get('manager_pn')
    exact = [part for part in possible if not manager or part['manager_pn'] == manager]
    if len(exact) == 1:
        return exact[0], False, '', ''
    if len(exact) > 1:
        return None, False, 'multiple_parts', ''
    if len(possible) == 1 and _employments_in_question(db, data, years_in_question) <= 1:
        # Unique without the manager: the submitting manager does not decide.
        return possible[0], False, '', ''
    if possible:
        return None, False, 'manager_mismatch', ''
    any_year = {**data, 'period_end': ''}
    if probation and data.get('document_kind') == 'review':
        return _find_new_probation_part(db, data, matching_cases(db, any_year))
    known = [part for part in matching_cases(db, any_year)
             if (not years or part['period_end'][:4] in years)
             and (part['event_type'] == 'probation_review') == probation]
    if known:
        return None, False, 'part_not_open', ''
    if data.get('document_kind') != 'review':
        return None, False, 'no_matching_part', 'part_outlook'
    if not years:
        return None, False, 'no_matching_part', 'part_year_missing'
    if regular_review and len(years) > 1:
        return None, False, 'no_matching_part', 'part_years_multiple'
    if regular_review:
        selection = {**data, 'period_end': data.get('period_end') or f'{years[0]}-12-31'}
    else:
        selection = data
    try:
        received_part_match(db, selection, normalize_review=regular_review)
    except EmploymentNotUnique as exc:
        detail = 'part_employments_multiple' if exc.count > 1 else 'part_no_employment'
        return None, False, 'no_matching_part', detail
    except ValueError as exc:
        # Only the fixed message is inspected; it is never passed on.
        message = str(exc)
        if 'Eintrittsdatum' in message:
            return None, False, 'entry_date_missing', ''
        if 'endet vor' in message:
            return None, False, 'no_matching_part', 'part_period_reversed'
        return None, False, 'no_matching_part', 'part_data_missing'
    return None, True, '', ''


def _employments_in_question(db, data: dict, years: list[str]) -> int:
    """Employments of the person a return could belong to, ignoring the manager.

    Restricted to the assignment on the form when there is one. A probation
    review counts the employments with an end of probation; any other
    return the employments not outside all years read (a missing entry or
    exit date never excludes).
    """
    rows = db.execute('SELECT * FROM employment_assignments WHERE person_number=?', (data.get('pn', ''),)).fetchall()
    rows = [row for row in rows if not data.get('ans') or row['assignment_number'] == data['ans']]
    if data.get('probation') == 'ja' and data.get('document_kind') == 'review':
        return sum(bool(row['probation_end']) for row in rows)
    if not years:
        return len(rows)
    first, last = min(years) + '-01-01', max(years) + '-12-31'
    return sum((not row['entry_date'] or row['entry_date'] <= last) and (not row['exit_date'] or row['exit_date'] >= first)
               for row in rows)


def _find_new_probation_part(db, data: dict, parts: list[dict]):
    """``find_part`` for a probation review without an open part."""
    employment, problem, detail = _probation_employment(db, data)
    if problem:
        return None, False, problem, detail
    known = [part for part in parts if part['event_type'] == 'probation_review'
             and part['employment_assignment'] == employment['assignment_number']]
    if known:
        return None, False, 'part_not_open', ''
    return None, True, '', ''


def probation_period(employment) -> tuple[str, str]:
    """Period of a new probation part, taken from the stock only.

    Entry date to end of probation, cut at the exit date when the person
    leaves earlier. An exit during probation is the very case «continued
    employment: no», so the review is accepted; the writing path must use
    this period, as it rejects one that ends after the exit.
    """
    end = employment['probation_end']
    exit_date = employment['exit_date']
    if exit_date and exit_date < end:
        end = exit_date
    return employment['entry_date'], end


def _probation_employment(db, data: dict):
    """The single employment a probation review belongs to; the form period is ignored.

    Returns ``(employment, problem_code, detail_code)``. Only employments
    with an end of probation in the stock come into question. With a manager
    on the form, it must have a reporting line for that employment during
    probation (the same source ``received_part_match`` uses); a manager that
    fits none is a contradiction. Without a manager, the person must have
    exactly one employment in question. An exit date before the entry date
    leaves no period to create a part for.
    """
    rows = db.execute('SELECT * FROM employment_assignments WHERE person_number=? ORDER BY id',
                      (data['pn'],)).fetchall()
    possible = [row for row in rows if row['probation_end']
                and (not data.get('ans') or row['assignment_number'] == data['ans'])]
    manager = data.get('manager_pn')
    if manager:
        possible = [row for row in possible if _manager_line_during_probation(db, row, manager)]
    if not possible:
        return None, 'no_matching_part', 'part_no_employment'
    if len(possible) > 1:
        return None, 'no_matching_part', 'part_employments_multiple'
    if not possible[0]['entry_date']:
        return None, 'entry_date_missing', ''
    start, end = probation_period(possible[0])
    if end < start:
        return None, 'no_matching_part', 'part_period_reversed'
    return possible[0], '', ''


def _manager_line_during_probation(db, employment, manager: str) -> bool:
    start, end = probation_period(employment)
    line = db.execute('''SELECT 1 FROM manager_assignments WHERE employment_id=?
        AND manager_person_number=? AND (valid_from='' OR valid_from<=?)
        AND (valid_to='' OR valid_to>=?)''',
                      (employment['id'], manager, end, start)).fetchone()
    return line is not None


def _evaluate_feedback(db, parsed: dict, common: dict) -> Decision:
    base = {'document_type': 'feedback', 'source': 'digital', **common}
    if not _flat(parsed.get('text', '')):
        return decide('scan_no_text', **{**base, 'source': 'scan_unreadable'})
    manager = parsed.get('data', {}).get('manager_pn', '')
    if not manager or not db.execute('SELECT 1 FROM employees WHERE pn=?', (manager,)).fetchone():
        return decide('feedback_manager_unclear', **base)
    cycles = db.execute("""SELECT c.id,c.status,c.review_year FROM cycles c WHERE
        EXISTS(SELECT 1 FROM dialog_cases dc WHERE dc.cycle_id=c.id AND dc.manager_pn=:pn) OR
        EXISTS(SELECT 1 FROM reporting_lines r WHERE r.sap_import_id=c.sap_import_id AND r.manager_pn=:pn)""",
                        {'pn': manager}).fetchall()
    year = str(parsed.get('data', {}).get('year', '')).strip()
    if year.isdigit():
        cycles = [cycle for cycle in cycles if str(cycle['review_year']) == year]
    open_cycles = [cycle for cycle in cycles if cycle['status'] != 'abgeschlossen']
    if len(open_cycles) == 1:
        chosen = open_cycles[0]
    elif len(cycles) == 1:
        chosen = cycles[0]
    else:
        return decide('feedback_cycle_unclear', **base)
    return decide('accepted_feedback', feedback_manager_pn=manager, feedback_cycle_id=chosen['id'], **base)


def resolve_batch(decisions: list[Decision], existing: list[ExistingDocument] = (),
                  import_ids: list[int] | None = None) -> tuple[list[Decision], int]:
    """Apply the rules between returns of one intake run (or the dry run).

    Order matters only for which copy counts as the first one. Returns the
    adjusted decisions and the number of parts with both a PDF and a scan.

    ``import_ids`` (the intake of each decision, same order) lets the rules
    see which of an open return and a document taken over arrived first: a
    return that still needed a request and arrived *before* a complete
    version of the same part and source that is taken over now is settled
    (``superseded_incomplete``). Without them, or when it arrived later, it
    stays a competing version for HR.
    """
    existing_hashes = {document.sha256 for document in existing}
    result = list(decisions)
    for index, decision in enumerate(result):
        if decision.sha256 and decision.sha256 in existing_hashes:
            result[index] = replace(decision, outcome=DUPLICATE, reason='duplicate_file', detail='')
    groups: dict[tuple[str, str], list] = {}
    for document in existing:
        groups.setdefault((document.case_id, document.part_kind), []).append(document)
    for index, decision in enumerate(result):
        if decision.case_id and decision.outcome in (ACCEPTED, REQUEST, SCAN_UNREADABLE):
            groups.setdefault((decision.case_id, decision.part_kind), []).append(index)
    # Feedback is a duplicate only as the same file. Several employees give
    # feedback to one manager, possibly with equal answers, and the extracted
    # fields of a scan are empty: equal content does not mean a re-sent copy.
    seen_feedback_files = set()
    for index, decision in enumerate(result):
        if decision.document_type == 'feedback' and decision.outcome == ACCEPTED and decision.sha256:
            if decision.sha256 in seen_feedback_files:
                result[index] = replace(decision, outcome=DUPLICATE, reason='duplicate_file', detail='')
            seen_feedback_files.add(decision.sha256)
    pairs = 0
    for members in groups.values():
        primaries = {}
        # Fingerprints of the documents already taken over for this part, per role.
        taken_over: dict[str, set] = {}
        # Latest intake a document of this part was taken over from, per role.
        taken_over_from: dict[str, int] = {}
        for member in members:
            if isinstance(member, ExistingDocument):
                role = 'scan' if member.source != 'digital' else 'digital'
                primaries.setdefault(role, ('existing', member.answer))
                if member.fingerprint:
                    taken_over.setdefault(role, set()).add(member.fingerprint)
                if member.import_id:
                    taken_over_from[role] = max(taken_over_from.get(role, 0), member.import_id)
                continue
            decision = result[member]
            role = 'digital' if decision.source == 'digital' else 'scan'
            first = primaries.get(role, (None, ''))[0]
            if first is None:
                primaries[role] = (member, decision.answer)
                continue
            if first == 'existing' and decision.fingerprint and decision.fingerprint in taken_over.get(role, ()):
                # A copy of what was taken over already, sent again.
                result[member] = replace(decision, outcome=DUPLICATE, reason='duplicate_content', detail='')
                continue
            if first != 'existing' and decision.fingerprint and decision.fingerprint == result[first].fingerprint:
                result[member] = replace(decision, outcome=DUPLICATE, reason='duplicate_content', detail='')
                continue
            own = import_ids[member] if import_ids else 0
            if first == 'existing' and decision.outcome == REQUEST and own and taken_over_from.get(role, 0) > own:
                # Incomplete, and a complete version that arrived later is taken over: nothing left to decide.
                result[member] = replace(decision, outcome=DUPLICATE, reason='superseded_incomplete', detail='')
                continue
            if first != 'existing' and result[first].outcome != ACCEPTED:
                # A later version may complete one that still needed a request.
                primaries[role] = (member, decision.answer)
                continue
            result[member] = replace(decision, outcome=ASSIGN, reason='competing_version', detail='')
        if len(primaries) < 2:
            continue
        pairs += 1
        (digital, digital_answer), (scan, scan_answer) = primaries['digital'], primaries['scan']
        batch_members = [member for member in (digital, scan) if member != 'existing']
        if digital_answer and scan_answer and digital_answer != scan_answer:
            for member in batch_members:
                result[member] = replace(result[member], outcome=ASSIGN, reason='rating_conflict', detail='')
            continue
        if scan != 'existing' and digital_answer and \
                (result[scan].reason == 'scan_rating_unreadable' or result[scan].outcome == REQUEST):
            # Not readable, or nothing selected on the scan: the PDF of the same part supplies it.
            result[scan] = _with_answer(replace(result[scan], outcome=ACCEPTED, reason='accepted_rating_from_pdf',
                                                detail=''), digital_answer)
        if digital != 'existing' and result[digital].outcome == REQUEST and scan_answer:
            result[digital] = _with_answer(replace(result[digital], outcome=ACCEPTED,
                                                   reason='accepted_rating_from_scan', detail=''), scan_answer)
    return result, pairs


def _with_answer(decision: Decision, answer: str) -> Decision:
    """The decision with the rating or employment decision the other file of the same part supplies."""
    if decision.document_type == 'review':
        return replace(decision, rating=answer)
    if decision.document_type == 'probation_review':
        return replace(decision, employment_decision=answer)
    return decision


def existing_documents(db, exclude_ids=(), fingerprints=None) -> list[ExistingDocument]:
    """Current returned documents outside the batch, with source and answer.

    ``fingerprints`` maps document ids to the content fingerprint of the
    file they were taken over from, where the caller knows it; a copy sent
    again is then a duplicate instead of a competing version.
    """
    excluded = set(exclude_ids)
    fingerprints = fingerprints or {}
    documents = []
    for row in db.execute("""SELECT d.id,d.case_id,d.document_kind,d.variant,d.sha256,
            c.overall_rating_code,r.source_role,
            (SELECT MAX(w.id) FROM word_pdf_imports w WHERE w.official_document_id=d.id AND w.sha256=d.sha256)
                AS import_id
            FROM official_documents d JOIN dialog_cases c ON c.case_id=d.case_id
            LEFT JOIN hr_return_reviews r ON r.document_id=d.id
            WHERE d.is_current=1 AND d.document_kind IN ('review','outlook') AND d.variant<>'administrative'"""):
        if row['id'] in excluded:
            continue
        source = row['source_role'] or row['variant']
        answer = row['overall_rating_code'] if row['document_kind'] == 'review' else ''
        documents.append(ExistingDocument(case_id=row['case_id'], part_kind=row['document_kind'],
                                          source='digital' if source == 'digital' else 'scan_readable',
                                          answer=answer or '', sha256=row['sha256'],
                                          fingerprint=fingerprints.get(row['id'], ''),
                                          import_id=row['import_id'] or 0))
    return documents
