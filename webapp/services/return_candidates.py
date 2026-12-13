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
      when exactly one person of the stock qualifies.

``what_if`` continues the evaluation of a scan as if its person were
certain: document type, conversation part and rating or decision, by the
same functions the strict rules use.

R2 is prepared as a rule for scans: ``evaluate_scan_with_r2`` is
``return_rules.evaluate`` plus R2 where the strict rules cannot read the
person or the form. Adopting it means calling that function instead of
``return_rules.evaluate`` (and the rules between returns as before);
today only the dry run calls it, as a measurement. Every result holds codes and personnel
numbers for internal comparison; reports print counts only.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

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

UMLAUT_SPELLING = str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue'})
# Characters OCR typically returns instead of a digit.
CONFUSED_DIGITS = str.maketrans({'O': '0', 'o': '0', 'l': '1', 'I': '1', 'i': '1', '|': '1', '!': '1',
                                 'S': '5', 'B': '8'})
NUMBER_LIKE = re.compile(r'[0-9OolIi|!SB][0-9OolIi|!SB.\-]*')
NUMBER_SEPARATORS = re.compile(r'[\s:;,/()\[\]]+')
# At most this many neighbouring pieces form one number ("111 113").
MAX_NUMBER_PIECES = 3
PN_PATTERN = r'\b(?:PN|Personalnummer)\s*:\s*(\d+)\b'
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


def resolved_document_type(parsed: dict, filename: str) -> tuple[str, str]:
    """Document type and where it came from: text, tolerant title or file name."""
    from_text = text_document_type(parsed)
    if from_text != 'unknown':
        return from_text, 'text'
    from_title = tolerant_title_type(parsed.get('text', ''))
    if from_title:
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


def what_if(db, parsed: dict, person_number: str, filename: str, *, sha256: str = '') -> WhatIf:
    """Evaluate a scan further as if ``person_number`` were its person. Reads only."""
    document_type, kind_source = resolved_document_type(parsed, filename)
    common = {'fingerprint': rules.content_fingerprint(parsed), 'sha256': sha256}
    if document_type in ('unknown', 'feedback'):
        decision = rules.decide('scan_no_form', source='scan_unreadable', **common)
        return WhatIf(decision, kind_source)
    data = dict(parsed.get('ocr_candidates') or parsed.get('data', {}))
    # The OCR reading order is unreliable for the manager number (as in the rules).
    data.pop('manager_pn', None)
    data['pn'] = person_number
    data['document_kind'] = 'outlook' if document_type == 'outlook' else 'review'
    data['probation'] = 'ja' if document_type == 'probation_review' else 'nein'
    base = {'document_type': document_type, 'source': 'scan_unreadable', **common}
    if parsed.get('multiple_people'):
        return WhatIf(rules.decide('multiple_people', **base), kind_source)
    answer = rules._scan_answer(parsed, data)
    readable = answer['value'] or not answer['needed'] or answer['not_conducted']
    base['source'] = 'scan_readable' if readable else 'scan_unreadable'
    decision = rules._decide_assigned(db, data, parsed.get('period_original', {}), answer, base)
    return WhatIf(decision, kind_source)


def with_r2(strict: rules.Decision, r2_result: WhatIf | None) -> rules.Decision:
    """The decision under R2 as a rule: R2 replaces only an unread person or form."""
    if r2_result is None or strict.reason not in R2_TAKES_OVER:
        return strict
    return r2_result.decision


def evaluate_scan_with_r2(db, parsed: dict, filename: str, people: PersonDirectory, *,
                          sha256: str = '') -> rules.Decision:
    """``return_rules.evaluate`` with R2 for scans. Reads only.

    The file name names the person and the recognised text confirms it with
    last and first name. Everything after the person (document type, part,
    rating or decision) follows the strict rules; only a form title the
    strict pattern misses may come from the tolerant title or the file name.
    """
    strict = rules.evaluate(db, parsed, sha256=sha256)
    if strict.reason not in R2_TAKES_OVER:
        return strict
    found = candidates(people, str(parsed.get('text') or ''), filename)
    if not found.r2:
        return strict
    return with_r2(strict, what_if(db, parsed, found.r2, filename, sha256=sha256))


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
