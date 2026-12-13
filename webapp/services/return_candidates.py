"""Candidate rules for assigning a scan to a person: measurement only.

Nothing here changes an outcome of ``return_rules``. The functions answer
"what if" questions for the dry run, and they are kept separate and free of
side effects so that a rule can later be adopted from here unchanged:

* R1  exactly one known personnel number in the file name, and the last name
      of that person in the text;
* R2  as R1, and the first name of that person in the text as well;
* R3  as R2, and first and last name on the same or on neighbouring lines;
* R4  the personnel number itself in the text (exact, or tolerant of spaces
      and typical OCR confusions), and the last name in the text; unique
      when exactly one person of the stock qualifies;
* R5  the head line of the form as the row text gives it («Name: Vorname
      Nachname 123456», often without the label «PN:»): in a line starting
      with «Name:» (not «Name VG:») stands exactly one personnel number of the
      stock, and the last name of that person stands in the same line.

``what_if`` continues the evaluation of a scan as if its person were
certain: document type, conversation part and rating or decision, by the
same functions the strict rules use.

R5 and R2 are rules for scans: ``evaluate_scan_with_r2`` is
``return_rules.evaluate`` plus R5 and R2 where the strict rules cannot read
the person or the form (``scan_person``: R5 before R2; when both name a
person and the persons differ, the person is not unique). The dry run and
the intake decisions (``return_decisions``) call it. Every result holds
codes and personnel numbers for internal comparison; reports print counts
only.

Reading by position (``PositionalReadings``): with the word positions of the
OCR (``ocr_layout``), the rating is the rating word right of «Der
Gesamteindruck ist» in the same row, else in the row directly below; the
probation decision likewise Ja or Nein at «Wird das Arbeitsverhältnis
weitergeführt?». Both count only when exactly one value is found. The
placeholder of the selection field («Bitte wählen.») in place of a value
means that nothing was selected: the value is missing (``placeholder``),
which is a request, not an unreadable scan. The file
name template printed on every form («Rückblick …_Personalnummer») is a
further source of the document type. ``evaluate_scan_with_r2`` uses all of
this when it is given ``positions``; without them it behaves as before.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence

from . import ocr_layout
from . import return_rules as rules


CANDIDATE_RULES = {
    'R1': 'Dateiname: genau eine Bestandsnummer; Familienname im Text',
    'R2': 'wie R1, zusätzlich Vorname im Text',
    'R3': 'wie R2, Vor- und Familienname in derselben oder benachbarter Zeile',
    'R4_exact': 'Bestandsnummer exakt im Text; Familienname im Text',
    'R4_tolerant': 'Bestandsnummer tolerant im Text (Leerzeichen, O/0, l/1 usw.); Familienname im Text',
}

# Why R2 is not unique, in the order the rule checks.
R2_FAILURES = {
    'filename_no_number': 'keine Bestandsnummer im Dateinamen',
    'filename_numbers_multiple': 'mehrere Bestandsnummern im Dateinamen',
    'last_name_missing': 'Familienname nicht im Text',
    'first_name_missing': 'Vorname nicht im Text',
}
# Strict reasons under which R2 takes over: the person or the form was not read.
R2_TAKES_OVER = ('scan_identity_unreadable', 'scan_no_form')

KIND_SOURCES = {
    'text': 'Formulartitel im Text',
    'title_tolerant': 'toleranter Titelabgleich im Text',
    'filename': 'Dateiname',
    'none': 'nicht bestimmbar',
}
# Sources with the file name template of the form (``resolved_document_type``
# with ``template_type``), in the order they are tried.
KIND_SOURCES_WITH_TEMPLATE = {
    'text': 'Formulartitel im Text',
    'title_tolerant': 'toleranter Titelabgleich im Text',
    'template': 'Dateinamen-Vorgabe im Formular',
    'filename': 'Dateiname',
    'conflict': 'Widerspruch: Formulartitel und Dateinamen-Vorgabe verschieden',
    'none': 'nicht bestimmbar',
}

UMLAUT_SPELLING = str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue'})
# Characters OCR typically returns instead of a digit.
CONFUSED_DIGITS = str.maketrans({'O': '0', 'o': '0', 'l': '1', 'I': '1', 'i': '1', '|': '1', '!': '1',
                                 'S': '5', 'B': '8'})
NUMBER_LIKE = re.compile(r'[0-9OolIi|!SB][0-9OolIi|!SB.\-]*')
NUMBER_SEPARATORS = re.compile(r'[\s:;,/()\[\]]+')
# At most this many neighbouring pieces form one number ("111 113").
MAX_NUMBER_PIECES = 3
PN_PATTERN = r'\b(?:PN|Personalnummer)\s*:\s*(\d+)\b'
# R5: a head line of the form, «Name:» but not «Name VG:».
HEAD_LINE = re.compile(r'^\W*Name\s*:', re.I)
R5_TEXT = 'Kopfzeile «Name: …»: genau eine Bestandsnummer und deren Familienname in derselben Zeile'
# On letters only: "Dialog", up to four letters ("md", a misread "mo"), the type.
TOLERANT_TITLE = re.compile(r'dialog[a-z]{0,4}?(r(?:u|ue|ii|i)?ckblick|ausblick|feedback)')
TOLERANT_PROBATION = re.compile(r'blickauf(?:die)?probezeit')


def name_words(value: str) -> str:
    """Lower-case words between single spaces, umlauts spelt out (ä = ae)."""
    words = re.findall(r'[^\W_]+', (value or '').casefold().translate(UMLAUT_SPELLING))
    return ' ' + ' '.join(words) + ' '


def text_lines(text: str) -> list[str]:
    """Non-empty lines of a text, soft hyphens removed."""
    lines = (line.replace('­', '').strip() for line in (text or '').splitlines())
    return [line for line in lines if line]


class PersonDirectory:
    """Personnel numbers with first and last names, read once per run."""

    def __init__(self, db):
        self.first_names: dict[str, str] = {}
        self.last_names: dict[str, str] = {}
        for row in db.execute('SELECT person_number, first_name, last_name FROM persons'):
            self.first_names[row['person_number']] = name_words(row['first_name'] or '')
            self.last_names[row['person_number']] = name_words(row['last_name'] or '')

    def known_numbers(self, value: str) -> list[str]:
        numbers = re.findall(r'(?<!\d)\d+(?!\d)', value or '')
        return list(dict.fromkeys(number for number in numbers if number in self.last_names))

    def tolerant_numbers(self, value: str) -> list[str]:
        """Known numbers also when OCR split them or confused digits and letters."""
        pieces = [_number_piece(piece) for piece in NUMBER_SEPARATORS.split(value or '')]
        found = []
        for start in range(len(pieces)):
            joined = ''
            for piece in pieces[start:start + MAX_NUMBER_PIECES]:
                if not piece:
                    break
                joined += piece
                if joined in self.last_names:
                    found.append(joined)
        return list(dict.fromkeys(found))

    @staticmethod
    def _contains(name: str, words: str) -> bool:
        return name.strip() != '' and name in words

    def last_name_in(self, number: str, words: str) -> bool:
        return self._contains(self.last_names.get(number, ' '), words)

    def first_name_in(self, number: str, words: str) -> bool:
        return self._contains(self.first_names.get(number, ' '), words)

    def names_close(self, number: str, lines: list[str]) -> bool:
        """First and last name on the same line or on two neighbouring lines."""
        for index in range(len(lines)):
            window = name_words(' '.join(lines[index:index + 2]))
            if self.first_name_in(number, window) and self.last_name_in(number, window):
                return True
        return False


def _number_piece(piece: str) -> str:
    """A piece of text read as digits, or '' when it is not number-like.

    At least half of the characters must be real digits, so that ordinary
    words never turn into numbers.
    """
    if not NUMBER_LIKE.fullmatch(piece):
        return ''
    stripped = piece.replace('.', '').replace('-', '')
    digits = sum(character.isdigit() for character in stripped)
    if not stripped or digits * 2 < len(stripped):
        return ''
    return stripped.translate(CONFUSED_DIGITS)


@dataclass(frozen=True)
class Candidates:
    """Person number each rule would choose ('' when it is not unique)."""

    r1: str = ''
    r2: str = ''
    r3: str = ''
    r4_exact: str = ''
    r4_tolerant: str = ''
    # Number of the R1 person found in the text itself.
    r1_number_exact: bool = False
    r1_number_tolerant: bool = False
    # Key of R2_FAILURES when R2 is not unique.
    r2_failure: str = ''

    def by_rule(self) -> dict[str, str]:
        return {'R1': self.r1, 'R2': self.r2, 'R3': self.r3,
                'R4_exact': self.r4_exact, 'R4_tolerant': self.r4_tolerant}


def candidates(people: PersonDirectory, text: str, filename: str) -> Candidates:
    """Apply R1 to R4 to the text of one scan and its file name."""
    words = name_words(text)
    lines = text_lines(text)
    file_numbers = people.known_numbers(filename)
    file_number = file_numbers[0] if len(file_numbers) == 1 else ''
    r1 = file_number if file_number and people.last_name_in(file_number, words) else ''
    r2 = r1 if r1 and people.first_name_in(r1, words) else ''
    r3 = r2 if r2 and people.names_close(r2, lines) else ''
    if not file_numbers:
        r2_failure = 'filename_no_number'
    elif not file_number:
        r2_failure = 'filename_numbers_multiple'
    elif not r1:
        r2_failure = 'last_name_missing'
    elif not r2:
        r2_failure = 'first_name_missing'
    else:
        r2_failure = ''
    exact_numbers = people.known_numbers(text)
    tolerant_numbers = people.tolerant_numbers(text)
    return Candidates(
        r1=r1, r2=r2, r3=r3,
        r4_exact=_unique_named(people, exact_numbers, words),
        r4_tolerant=_unique_named(people, tolerant_numbers, words),
        r1_number_exact=bool(r1) and r1 in exact_numbers,
        r1_number_tolerant=bool(r1) and r1 in tolerant_numbers,
        r2_failure=r2_failure,
    )


def head_line_person(people: PersonDirectory, text: str) -> str:
    """R5: the person of the head lines «Name: …», or '' when there is none or not one.

    A line counts when it starts with «Name:» (not «Name VG:»), holds exactly
    one known personnel number and the last name of that person. Several
    such lines must name the same person.
    """
    found = set()
    for line in text_lines(text):
        if not HEAD_LINE.match(line):
            continue
        numbers = people.known_numbers(line)
        if len(numbers) == 1 and people.last_name_in(numbers[0], name_words(line)):
            found.add(numbers[0])
    return found.pop() if len(found) == 1 else ''


def scan_person(people: PersonDirectory, text: str, filename: str) -> str:
    """The person of a scan by R5, else by R2; '' when not unique or when R5 and R2 differ."""
    by_head = head_line_person(people, text)
    by_name = candidates(people, text, filename).r2
    if by_head and by_name and by_head != by_name:
        return ''
    return by_head or by_name


def _unique_named(people: PersonDirectory, numbers: list[str], words: str) -> str:
    named = [number for number in numbers if people.last_name_in(number, words)]
    return named[0] if len(named) == 1 else ''


def filename_document_type(filename: str) -> str:
    """Document type from the names the app gives (``Rückblick_2026_…``).

    Returns '' when the name points to none or to more than one type.
    """
    name = (filename or '').replace('\\', '/').rsplit('/', 1)[-1].casefold().translate(UMLAUT_SPELLING)
    found = set()
    if 'feedback' in name:
        found.add('feedback')
    if re.search(r'r(?:ue|u)ckblick', name):
        found.add('probation_review' if 'probezeit' in name else 'review')
    if 'ausblick' in name:
        found.add('outlook')
    return found.pop() if len(found) == 1 else ''


def tolerant_title_type(text: str) -> str:
    """Document type from a form title read with OCR errors, or ''.

    Only letters count, umlauts are folded and a few characters may be
    missing or misread between "Dialog", "MD" and the type.
    """
    letters = re.sub(r'[^a-z]', '', (text or '').casefold().replace('ü', 'u'))
    kinds = set()
    for match in TOLERANT_TITLE.finditer(letters):
        word = match[1]
        if word == 'ausblick':
            kinds.add('outlook')
        elif word == 'feedback':
            kinds.add('feedback')
        else:
            kinds.add('review')
    if len(kinds) != 1:
        return ''
    kind = kinds.pop()
    if kind == 'review' and TOLERANT_PROBATION.search(letters):
        return 'probation_review'
    return kind


def text_document_type(parsed: dict) -> str:
    """Document type as the strict rules read it from the text."""
    return rules.document_type_of(parsed.get('data', {}))


# The file name the form asks for, e.g. «Rückblick 25MD Name_Vorname_Personalnummer»,
# «Rückblick Probezeit 25MD Name Vorname Personalnummer» or «Ausblick_26MD_…_Personalnummer».
# Matched on letters and digits only (underscores and spaces alike), with the
# usual OCR readings of «ü»; at most six words between type and «Personalnummer».
TEMPLATE_PATTERN = re.compile(
    r'(?<![^\W_])(r(?:ü|u|ue|ii|i)ckblick|ausblick)((?:[\s_]+[^\W_]+){0,6}?)[\s_]*personalnummer(?:\.pdf)?[\s.]*$')


def template_document_type(*texts: str) -> str:
    """Document type from the file name template printed on the form, or ''.

    A line counts when it ends with «Personalnummer» and starts (after any
    other text of the same row) with «Rückblick», «Rückblick Probezeit» or
    «Ausblick». Lines naming different types give ''.
    """
    kinds = set()
    for text in texts:
        for line in text_lines(text):
            match = TEMPLATE_PATTERN.search(line.casefold())
            if not match:
                continue
            if match[1] == 'ausblick':
                kinds.add('outlook')
            elif 'probezeit' in match[2]:
                kinds.add('probation_review')
            else:
                kinds.add('review')
    return kinds.pop() if len(kinds) == 1 else ''


def resolved_document_type(parsed: dict, filename: str, *,
                           template_type: str | None = None) -> tuple[str, str]:
    """Document type and where it came from: text, tolerant title or file name.

    With ``template_type`` (the type from the file name template on the form,
    '' when none was found) the order is: form title (strict, else tolerant),
    template, file name. Title and template are both printed on the form; when
    both are read and differ, the type is not determinable (source
    ``conflict``). A file name that differs from the form does not count as a
    contradiction: the form wins, as for the person.
    """
    from_text = text_document_type(parsed)
    from_title = '' if from_text != 'unknown' else tolerant_title_type(parsed.get('text', ''))
    if template_type is not None:
        title, source = (from_text, 'text') if from_text != 'unknown' else (from_title, 'title_tolerant')
        if title and template_type and title != template_type:
            return 'unknown', 'conflict'
        if title:
            return title, source
        if template_type:
            return template_type, 'template'
    elif from_text != 'unknown':
        return from_text, 'text'
    elif from_title:
        return from_title, 'title_tolerant'
    from_name = filename_document_type(filename)
    if from_name:
        return from_name, 'filename'
    return 'unknown', 'none'


@dataclass(frozen=True)
class WhatIf:
    """Outcome of a scan as if its person were certain."""

    decision: rules.Decision
    kind_source: str


def scan_data(parsed: dict, person_number: str, document_type: str) -> dict:
    """Form values of a scan as the rules use them for a known person and document type."""
    data = dict(parsed.get('ocr_candidates') or parsed.get('data', {}))
    # The OCR reading order is unreliable for the manager number (as in the rules).
    data.pop('manager_pn', None)
    data['pn'] = person_number
    data['document_kind'] = 'outlook' if document_type == 'outlook' else 'review'
    data['probation'] = 'ja' if document_type == 'probation_review' else 'nein'
    return data


def scan_document_type(parsed: dict, filename: str, positions: PositionalReadings | None = None) -> tuple[str, str]:
    """Document type of a scan and its source, as ``what_if`` determines it."""
    template = positions.template_type if positions is not None else None
    return resolved_document_type(parsed, filename, template_type=template)


def what_if(db, parsed: dict, person_number: str, filename: str, *, sha256: str = '',
            positions: PositionalReadings | None = None, given: rules.Given | None = None) -> WhatIf:
    """Evaluate a scan further as if ``person_number`` were its person. Reads only.

    With ``positions`` the document type may also come from the file name
    template, and rating or decision may also be read by position. ``given``
    holds facts HR supplied (``return_rules.Given``): a document type HR
    named replaces the one read; the other facts go to the same rules.
    """
    given = given or rules.NOTHING_GIVEN
    document_type, kind_source = scan_document_type(parsed, filename, positions)
    if given.document_type in ('review', 'probation_review', 'outlook'):
        document_type, kind_source = given.document_type, 'given'
    common = {'fingerprint': rules.content_fingerprint(parsed), 'sha256': sha256}
    if document_type in ('unknown', 'feedback'):
        decision = rules.decide('scan_no_form', source='scan_unreadable', **common)
        return WhatIf(decision, kind_source)
    data = scan_data(parsed, person_number, document_type)
    base = {'document_type': document_type, 'source': 'scan_unreadable', **common}
    if parsed.get('multiple_people'):
        return WhatIf(rules.decide('multiple_people', **base), kind_source)
    answer = scan_answer(parsed, data, positions)
    base['source'] = 'scan_readable' if rules.answer_read(answer) else 'scan_unreadable'
    decision = rules._decide_assigned(db, data, parsed.get('period_original', {}), answer, base, given)
    return WhatIf(decision, kind_source)


def with_r2(strict: rules.Decision, r2_result: WhatIf | None) -> rules.Decision:
    """The decision under R2 as a rule: R2 replaces only an unread person or form."""
    if r2_result is None or strict.reason not in R2_TAKES_OVER:
        return strict
    return r2_result.decision


def evaluate_scan_with_r2(db, parsed: dict, filename: str, people: PersonDirectory, *,
                          sha256: str = '', positions: PositionalReadings | None = None) -> rules.Decision:
    """``return_rules.evaluate`` with R2 for scans. Reads only.

    The file name names the person and the recognised text confirms it with
    last and first name. Everything after the person (document type, part,
    rating or decision) follows the strict rules; only a form title the
    strict pattern misses may come from the tolerant title or the file name.

    ``parsed`` may be the analysis of the row text (``ocr_layout``). With
    ``positions`` (``positional_readings`` of the same reading) the document
    type may also come from the file name template on the form, and rating
    or decision are read by text pattern and position together
    (``combined_answer``), also for a scan whose person the strict rules
    read: a value the patterns miss may come from the position, and a value
    the position shows to be ambiguous (e.g. an unmarked check list) is not
    read. A form title that contradicts the template leaves the document
    type undetermined here too, whoever read the person.
    """
    strict = rules.evaluate(db, parsed, sha256=sha256)
    if positions is not None and strict.source in SCAN_DECISION_SOURCES:
        if _template_contradicts(strict, positions):
            # As in ``what_if``: title and template of the form name different types.
            return rules.decide('scan_no_form', source='scan_unreadable', fingerprint=strict.fingerprint,
                                sha256=strict.sha256)
        if strict.reason in ANSWER_REASONS:
            return _with_positional_answer(db, parsed, strict, positions)
    if strict.reason not in R2_TAKES_OVER:
        return strict
    person = scan_person(people, str(parsed.get('text') or ''), filename)
    if not person:
        return strict
    return with_r2(strict, what_if(db, parsed, person, filename, sha256=sha256, positions=positions))


# Strict scan decisions that depend on the rating or decision read from the text.
ANSWER_REASONS = ('scan_rating_unreadable', 'accepted_rating', 'accepted_decision', 'not_conducted_contradiction',
                  'rating_missing', 'decision_missing')
SCAN_DECISION_SOURCES = ('scan_readable', 'scan_unreadable')


def _template_contradicts(strict: rules.Decision, positions: PositionalReadings) -> bool:
    """The strictly read form title and the file name template name different types."""
    return (strict.document_type in ('review', 'probation_review', 'outlook')
            and bool(positions.template_type) and positions.template_type != strict.document_type)


def _with_positional_answer(db, parsed: dict, strict: rules.Decision,
                            positions: PositionalReadings) -> rules.Decision:
    """A strict scan decision decided again with the answer of text and position together."""
    data = dict(parsed.get('ocr_candidates') or parsed.get('data', {}))
    # Same preparation as return_rules._evaluate_scan.
    data['document_kind'] = parsed['data']['document_kind']
    data['probation'] = parsed['data'].get('probation', '')
    data.pop('manager_pn', None)
    answer = scan_answer(parsed, data, positions)
    base = {'document_type': strict.document_type,
            'source': 'scan_readable' if rules.answer_read(answer) else 'scan_unreadable',
            'fingerprint': strict.fingerprint, 'sha256': strict.sha256}
    return rules._decide_assigned(db, data, parsed.get('period_original', {}), answer, base)


def scan_answer(parsed: dict, data: dict, positions: PositionalReadings | None = None) -> dict:
    """``return_rules._scan_answer``, completed by the reading by position.

    Without a value, the placeholder at the label means «nothing selected»
    (request); an ambiguous place keeps the value unreadable, also against
    a placeholder the text pattern found.
    """
    answer = rules._scan_answer(parsed, data)
    answer['value'] = combined_answer(answer['kind'], answer['value'], positions)
    if positions is None or answer['value'] or answer['kind'] not in ('review', 'probation_review'):
        return answer
    place = positions.rating_place if answer['kind'] == 'review' else positions.decision_place
    if place == 'placeholder':
        answer.update(missing_reason='rating_missing' if answer['kind'] == 'review' else 'decision_missing',
                      read_empty=True)
    elif place in AMBIGUOUS_PLACES:
        answer.update(missing_reason='scan_rating_unreadable', read_empty=False)
    return answer


# Places where the position shows that the label has no single value.
AMBIGUOUS_PLACES = ('near_several', 'all_five', 'both', 'labels_differ')


def combined_answer(kind: str, text_value: str, positions: PositionalReadings | None) -> str:
    """Rating or decision from the text pattern and the position together.

    Without positions the text value stays. The two must not contradict each
    other: different values leave the answer unread. Several values at the
    label (or all five rating words on the page: a check list) leave it
    unread as well, even when the text pattern reads one: that pattern takes
    the first rating word after the label, in row text also the first word of
    an unmarked check list.
    """
    if positions is None:
        return text_value
    if kind == 'review':
        by_position, place = positions.rating, positions.rating_place
    elif kind == 'probation_review':
        by_position, place = positions.decision, positions.decision_place
    else:
        return text_value
    if place in AMBIGUOUS_PLACES:
        return ''
    if by_position and text_value and by_position != text_value:
        return ''
    return by_position or text_value


# --- Reading by position -------------------------------------------------------------

RATING_LABEL = 'Der Gesamteindruck ist'
DECISION_LABEL = 'Wird das Arbeitsverhältnis weitergeführt'
# Near a label: case ignored, as in return_rules.SCAN_RATING_PATTERN.
NEAR_RATING = re.compile(r'(?<!\w)(vorzüglich|sehr\s+gut|ungenügend|genügend|gut)(?!\w)', re.I)
# Anywhere on the page: only as printed on the form (capital letter), so that
# «gut» in free text does not count.
PRINTED_RATING = re.compile(r'(?<!\w)(Vorzüglich|Sehr\s+[Gg]ut|Ungenügend|Genügend|Gut)(?!\w)')
YES_NO = re.compile(r'(?<!\w)(ja|nein)(?!\w)', re.I)
PLACEHOLDER = re.compile(r'(?<!\w)' + rules.PLACEHOLDER_WORDS, re.I)

RATING_PLACES = {
    'right_one': 'genau eines rechts in derselben Zeile',
    'below_one': 'genau eines in der Zeile darunter',
    'all_five': 'alle fünf Wörter auf der Seite (Hinweis auf Ankreuzliste)',
    'near_several': 'mehrere in Zeile oder Folgezeile',
    'elsewhere_one': 'keines in der Nähe, genau eines anderswo auf der Seite',
    'elsewhere_several': 'keines in der Nähe, mehrere verschiedene anderswo',
    'none_on_page': 'kein Beurteilungswort auf der Seite',
    'labels_differ': 'mehrere Fundstellen mit verschiedenen Werten',
    'placeholder': 'Platzhalter «Bitte wählen» rechts, kein Beurteilungswort (nichts ausgewählt)',
}
DECISION_PLACES = {
    'right_one': 'genau eines rechts in derselben Zeile',
    'below_one': 'genau eines in der Zeile darunter',
    'both': 'Ja und Nein',
    'none': 'keines in Zeile oder Folgezeile',
    'labels_differ': 'mehrere Fundstellen mit verschiedenen Werten',
    'placeholder': 'Platzhalter «Bitte wählen» rechts, weder Ja noch Nein (nichts ausgewählt)',
}


def _ratings(pattern: re.Pattern, text: str) -> set[str]:
    return {rules.RATING_WORDS[' '.join(word.casefold().split())] for word in pattern.findall(text)}


def _decisions(words) -> set[str]:
    return {word.casefold() for word in YES_NO.findall(ocr_layout.words_text(words))}


@dataclass(frozen=True)
class PositionalReadings:
    """Rating, decision and template type read by position. Holds codes only.

    ``rating_place``/``decision_place``: key of ``RATING_PLACES`` or
    ``DECISION_PLACES``, '' when the label is not found. With several labels
    it is the place of the value they agree on, an ambiguous place of any of
    them, or ``labels_differ`` when they give different values.
    ``ratings_on_page``: distinct rating words, as printed, on the page of
    the first label.
    """

    rating: str = ''
    rating_place: str = ''
    ratings_on_page: int = 0
    decision: str = ''
    decision_place: str = ''
    template_type: str = ''


def rating_place(layout: ocr_layout.PageLayout, match: ocr_layout.LabelMatch) -> tuple[str, str]:
    """Place class and value ('' unless exactly one) of the rating at one label."""
    right = _ratings(NEAR_RATING, ocr_layout.words_text(ocr_layout.right_of(layout, match)))
    below = _ratings(NEAR_RATING, ocr_layout.words_text(ocr_layout.below(layout, match)))
    # A single value right of the label counts only when the row below names
    # no other one: a list of options may start beside the label and go on below.
    if len(right) == 1 and below <= right:
        return 'right_one', next(iter(right))
    if not right and len(below) == 1:
        return 'below_one', next(iter(below))
    if not right and not below and PLACEHOLDER.search(ocr_layout.words_text(ocr_layout.right_of(layout, match))):
        return 'placeholder', ''
    on_page = _ratings(PRINTED_RATING, layout.text)
    if len(on_page) == len(rules.RATING_WORDS):
        return 'all_five', ''
    if right or below:
        return 'near_several', ''
    if len(on_page) == 1:
        return 'elsewhere_one', ''
    return ('elsewhere_several' if on_page else 'none_on_page'), ''


def decision_place(layout: ocr_layout.PageLayout, match: ocr_layout.LabelMatch) -> tuple[str, str]:
    right = _decisions(ocr_layout.right_of(layout, match))
    below = _decisions(ocr_layout.below(layout, match))
    # As for the rating: «Ja» beside the question and «Nein» below it are both.
    if len(right) == 1 and below <= right:
        return 'right_one', next(iter(right))
    if not right and len(below) == 1:
        return 'below_one', next(iter(below))
    if not right and not below and PLACEHOLDER.search(ocr_layout.words_text(ocr_layout.right_of(layout, match))):
        return 'placeholder', ''
    return ('both' if right or below else 'none'), ''


def _agreed(found: list[tuple[str, str]]) -> tuple[str, str]:
    """Value and place of all labels of one kind together.

    ``found`` holds ``(place, value)`` per label. Different values, or an
    ambiguous place at any label, leave the value unread and say so in the
    place, so that no other reading fills the gap. Labels without a value
    beside one clear value do not count against it.
    """
    if not found:
        return '', ''
    values = {value for _place, value in found if value}
    if len(values) > 1:
        return '', 'labels_differ'
    ambiguous = next((place for place, _value in found if place in AMBIGUOUS_PLACES), '')
    if ambiguous:
        return '', ambiguous
    if values:
        value = next(iter(values))
        return value, next(place for place, found_value in found if found_value == value)
    if any(place == 'placeholder' for place, _value in found):
        return '', 'placeholder'
    return '', found[0][0]


def positional_readings(layouts: Sequence[ocr_layout.PageLayout], lines_text: str = '') -> PositionalReadings:
    """Read rating, decision and template type from the rows of all pages.

    Several labels of one kind must agree (``_agreed``). ``lines_text`` (the
    OCR lines as delivered) is searched for the template as well: there the
    template stands on a line of its own.
    """
    ratings, decisions, on_page = [], [], 0
    for layout in layouts:
        for match in ocr_layout.find_label(layout, RATING_LABEL):
            if not ratings:
                on_page = len(_ratings(PRINTED_RATING, layout.text))
            ratings.append(rating_place(layout, match))
        for match in ocr_layout.find_label(layout, DECISION_LABEL):
            decisions.append(decision_place(layout, match))
    rating, first_rating_place = _agreed(ratings)
    decision, first_decision_place = _agreed(decisions)
    rows = '\n'.join(layout.text for layout in layouts)
    return PositionalReadings(rating=rating, rating_place=first_rating_place, ratings_on_page=on_page,
                              decision=decision, decision_place=first_decision_place,
                              template_type=template_document_type(rows, lines_text))


RATING_LINE = re.compile(r'\b(Vorzüglich|Sehr\s+gut|Ungenügend|Genügend|Gut)\b', re.I)


@dataclass(frozen=True)
class RatingReading:
    """How the overall rating appears in the text of a review scan."""

    heading: bool = False
    values: int = 0
    strict_match: bool = False


def rating_reading(text: str) -> RatingReading:
    """Rating words on lines with "Gesamteindruck" or on the line after."""
    lines = text_lines(text)
    found = set()
    heading = False
    for index, line in enumerate(lines):
        if 'gesamteindruck' not in line.casefold():
            continue
        heading = True
        window = ' '.join(lines[index:index + 2])
        found.update(' '.join(word.casefold().split()) for word in RATING_LINE.findall(window))
    flat = ' '.join((text or '').split())
    strict = {word.casefold() for word in re.findall(rules.SCAN_RATING_PATTERN, flat, re.I)}
    return RatingReading(heading=heading, values=len(found), strict_match=len(strict) == 1)


def pn_in_text(text: str) -> bool:
    """A labelled personnel number as the form pattern reads it."""
    return bool(re.search(PN_PATTERN, ' '.join((text or '').split()), re.I))
