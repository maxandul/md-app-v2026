"""Trockenlauf: Struktur des Scantexts und Kandidatenregeln (nur Messung).

Ergänzt die OCR-Messung von ``dry_run_returns`` um

* ein maskiertes Textgerüst: Aufbau der Zeilen mit Personalnummer, Name,
  Formulartitel und Gesamteindruck, ohne Inhalte;
* die Kandidatenregeln R1 bis R4 (``webapp.services.return_candidates``)
  und eine Auswertung «Was wäre, wenn die Person feststünde»;
* eine Zählung, wie die Gesamtbeurteilung im Scantext steht.

Erkannter Text wird nur im Speicher gelesen und nie gespeichert. Die
Zusammenfassung erhält nur Zahlen, feste Codes und maskierte Gerüste.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re

from webapp.services import return_candidates as candidates_module
from webapp.services import return_rules as rules
from webapp.services.return_candidates import (Candidates, PersonDirectory, RatingReading, WhatIf,
                                               text_lines)

# --- Masking ----------------------------------------------------------------

# Form terms that stay readable in a skeleton. Every term occurs in the form
# patterns of word_pdf.py, word_feedback.py, return_rules.py, return_identity.py,
# the competency names of legacy_forms.py or the test forms (tests/e2_pdf_factory.py,
# tests/test_word_feedback.py); a test checks this.
FORM_TERMS = (
    # Title, identity and period
    'Kanton', 'Zürich', 'Mitarbeitenden', 'Mitarbeitende', 'Dialog', 'MD', 'Rückblick', 'Ausblick',
    'Feedback', 'Probezeit', 'Name', 'PN', 'VG', 'Personalnummer', 'Vorgesetzte', 'vorgesetzten', 'Person', 'auf', 'die', 'bis', 'Gespräch', 'vom',
    # Questions and headings of the review and outlook
    'Wird', 'der', 'durchgeführt', 'Ja', 'Nein', 'Falls', 'hier', 'Begründung', 'Gibt', 'es',
    'allgemeine', 'Bemerkungen', 'Leistungsziele', 'aus', 'dem', 'Vorjahr', 'Zielvereinbarung', 'Leistung',
    'Optionales', 'Freitext', 'Feld', 'Wie', 'wird', 'bisherige', 'eingeschätzt', 'des', 'zum', 'mit',
    'nächsthöheren', 'Ist', 'ein', 'gewünscht', 'Gesamteindruck', 'ist', 'Aktuell', 'bewilligte',
    'und', 'als', 'derzeit', 'ausgeübt', 'erfasste', 'Nebenbeschäftigungen', 'Sind', 'oben',
    'aufgeführten', 'Bewilligungen', 'vollständig', 'aktuell', 'nicht', 'oder', 'bitte', 'präzisieren',
    'Anstellungsentscheid', 'das', 'Arbeitsverhältnis', 'weitergeführt', 'Besteht', 'Wunsch', 'bezüglich',
    'laufbahnorientierter', 'Laufbahnorientierte', 'Entwicklung', 'Entwicklungsperspektiven', 'Laufbahn',
    'Gesamt', 'Weitere', 'Unterschriften', 'Unterschrift', 'Bestätigung', 'Administratives',
    'Einschätzung', 'Klicken', 'Sie', 'tippen', 'wählen',
    # Feedback questions and competencies
    'Was', 'soll', 'mein', 'unbedingt', 'beibehalten', 'wünsche', 'ich', 'mir', 'von', 'meiner',
    'meinem', 'zukünftig', 'Welche', 'Veränderungen', 'seit', 'letzten', 'festzustellen',
    'Entwicklungsfähigkeit', 'Werteorientierung', 'Selbstmanagement', 'Fach', 'Spezialwissen',
    'Problemlösefähigkeit', 'Planungs', 'Organisationsfähigkeit', 'Ergebnisorientiertes', 'Handeln',
    'Leistungskonstanz', 'Leistungsorientierung', 'Gestaltungsfähigkeit', 'Kommunikationsfähigkeit',
    'Beziehungsmanagement', 'Konfliktmanagement', 'Eigenverantwortung', 'Resilienz',
)
# Rating words stay readable only on a line with "Gesamteindruck" or the line after.
RATING_TERMS = ('Vorzüglich', 'Sehr', 'Gut', 'Genügend', 'Ungenügend')
# In row skeletons (``Masker.mask_rows``) «Ja»/«Nein» stay readable only on a
# row with one of these questions or the row after it.
YES_NO_TERMS = ('Ja', 'Nein')
YES_NO_QUESTIONS = ('weitergeführt', 'durchgeführt')
MASKED_WORD = 'w'
LINE_BREAK = '⏎'
NO_NEXT_LINE = '∅'
NEAR_MARK = '~'
ELLIPSIS = '…'
MAX_TOKENS_PER_LINE = 24
# Only longer terms may be recognised with OCR errors (marked with NEAR_MARK).
NEAR_MIN_LENGTH = 6
TOKEN = re.compile(r'[^\W\d_]+|\d+|\s+|.', re.S)
FOLD = str.maketrans({'ä': 'a', 'ö': 'o', 'ü': 'u', 'ß': 's'})
UMLAUT_SPELLING = str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue'})
TITLE_LINES = 4
SKELETON_LIMIT = 25


def _fold(word: str) -> str:
    return word.casefold().translate(FOLD)


def _within_distance(left: str, right: str, limit: int) -> bool:
    """Levenshtein distance of two words is at most ``limit``."""
    if abs(len(left) - len(right)) > limit:
        return False
    previous = list(range(len(right) + 1))
    for row, left_char in enumerate(left, 1):
        current = [row]
        for column, right_char in enumerate(right, 1):
            cost = 0 if left_char == right_char else 1
            current.append(min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + cost))
        if min(current) > limit:
            return False
        previous = current
    return previous[-1] <= limit


class Masker:
    """Turn text lines into skeletons that keep only form terms.

    A word that is a form term (case ignored) stays as written; a longer word
    that is a form term with an OCR error becomes the term with ``~``. Every
    other word becomes ``w``, every digit run ``9{n}`` with its length,
    punctuation stays. A word that is a first or last name in the stock is
    always masked, also when it is a form term.
    """

    def __init__(self, db):
        self.terms = {term.casefold(): term for term in (*FORM_TERMS, *RATING_TERMS)}
        self.rating_terms = {term.casefold() for term in RATING_TERMS}
        self.near_terms = {_fold(term): term for term in self.terms.values() if len(term) >= NEAR_MIN_LENGTH}
        self.names = set()
        for row in db.execute('SELECT first_name, last_name FROM persons'):
            for value in (row['first_name'] or '', row['last_name'] or ''):
                for word in re.findall(r'[^\W\d_]+', value.casefold()):
                    self.names.update({word, word.translate(UMLAUT_SPELLING), _fold(word)})

    def is_name(self, word: str) -> bool:
        key = word.casefold()
        return bool({key, key.translate(UMLAUT_SPELLING), _fold(key)} & self.names)

    def term_of(self, word: str) -> str:
        """The form term a word stands for, '' for none."""
        key = word.casefold()
        if key in self.terms:
            return self.terms[key]
        folded = _fold(key)
        if len(folded) < NEAR_MIN_LENGTH:
            return ''
        limit = 1 if len(folded) <= 9 else 2
        for near, term in self.near_terms.items():
            if _within_distance(folded, near, limit):
                return term + NEAR_MARK
        return ''

    def mask_word(self, word: str, rating_context: bool, yes_no_context: bool = True) -> str:
        if self.is_name(word):
            return MASKED_WORD
        term = self.term_of(word)
        if not term:
            return MASKED_WORD
        if term.rstrip(NEAR_MARK).casefold() in self.rating_terms and not rating_context:
            return MASKED_WORD
        if term.casefold() in {value.casefold() for value in YES_NO_TERMS} and not yes_no_context:
            return MASKED_WORD
        if word.casefold() in self.terms:
            return word
        return term

    def mask_line(self, line: str, rating_context: bool, yes_no_context: bool = True,
                  max_tokens: int = MAX_TOKENS_PER_LINE) -> str:
        parts = []
        tokens = 0
        for token in TOKEN.findall(line):
            if token.isspace():
                if parts and parts[-1] != ' ':
                    parts.append(' ')
                continue
            tokens += 1
            if tokens > max_tokens:
                parts.append(ELLIPSIS)
                break
            if token.isdigit():
                parts.append('9{' + str(len(token)) + '}')
            elif token[0].isalpha():
                parts.append(self.mask_word(token, rating_context, yes_no_context))
            elif token.isprintable():
                parts.append(token)
            else:
                parts.append('?')
        return ''.join(parts).strip()

    def mask_lines(self, lines: list[str]) -> list[str]:
        """Masked lines; rating words only near a line with "Gesamteindruck"."""
        headed = [self._has_term(line, 'Gesamteindruck') for line in lines]
        masked = []
        for index, line in enumerate(lines):
            rating_context = headed[index] or (index > 0 and headed[index - 1])
            masked.append(self.mask_line(line, rating_context))
        return masked

    def mask_rows(self, rows: list[str], max_tokens: int = MAX_TOKENS_PER_LINE) -> list[str]:
        """Like ``mask_lines``; «Ja»/«Nein» in addition only near their question."""
        headed = [self._has_term(row, 'Gesamteindruck') for row in rows]
        asked = [any(self._has_term(row, term) for term in YES_NO_QUESTIONS) for row in rows]
        masked = []
        for index, row in enumerate(rows):
            rating_context = headed[index] or (index > 0 and headed[index - 1])
            yes_no_context = asked[index] or (index > 0 and asked[index - 1])
            masked.append(self.mask_line(row, rating_context, yes_no_context, max_tokens))
        return masked

    def _has_term(self, line: str, term: str) -> bool:
        words = re.findall(r'[^\W\d_]+', line)
        return any(not self.is_name(word) and self.term_of(word).rstrip(NEAR_MARK) == term for word in words)


# --- Skeleton groups ----------------------------------------------------------

SKELETON_GROUPS = {
    'pn': 'Zeilen mit «PN»/«Personalnummer» und Folgezeile (Personalnummer nicht gefunden)',
    'name': 'Zeilen mit «Name» und Folgezeile (gedruckter Name nicht gefunden)',
    'title': f'Die ersten {TITLE_LINES} Zeilen (Formulartitel nicht erkannt)',
    'rating': 'Zeilen mit «Gesamteindruck» bzw. zum Entscheid und Folgezeile (Beurteilung/Entscheid nicht gelesen)',
}
GROUP_TERMS = {
    'pn': ('PN', 'Personalnummer'),
    'name': ('Name',),
    'rating': ('Gesamteindruck', 'Arbeitsverhältnis', 'weitergeführt', 'Anstellungsentscheid'),
}


def _masked_terms(masked_line: str) -> set[str]:
    """Form terms of a masked line, case folded, with or without reading error."""
    words = re.findall(r'[^\W\d_]+' + re.escape(NEAR_MARK) + '?', masked_line)
    return {word.rstrip(NEAR_MARK).casefold() for word in words}


def _pairs(masked: list[str], terms: tuple[str, ...]) -> list[str]:
    """Each line holding one of the terms, with the line after it."""
    found = []
    for index, line in enumerate(masked):
        if not _masked_terms(line) & {term.casefold() for term in terms}:
            continue
        following = masked[index + 1] if index + 1 < len(masked) else NO_NEXT_LINE
        found.append(f'{line} {LINE_BREAK} {following}')
    return found


def skeletons(masker: Masker, text: str, groups: list[str]) -> dict[str, tuple[str, ...]]:
    """Distinct skeletons of one text for the requested groups (empty: no such line)."""
    masked = masker.mask_lines(text_lines(text))
    result = {}
    for group in groups:
        if group == 'title':
            found = [f' {LINE_BREAK} '.join(masked[:TITLE_LINES])] if masked else []
        else:
            found = _pairs(masked, GROUP_TERMS[group])
        result[group] = tuple(dict.fromkeys(found))
    return result


# --- One scan -------------------------------------------------------------------

@dataclass(frozen=True)
class TextProbe:
    """Structure facts of one scan text. Holds no recognised text.

    ``status``: ``evaluated``, ``no_text``, ``feedback`` (not measured here)
    or ``error`` (technical failure of the measurement).
    """

    status: str
    text_type: str = 'unknown'
    kind: str = 'unknown'
    kind_source: str = 'none'
    filename_kind: str = ''
    title_kind: str = ''
    pn_found: bool = False
    name_found: bool = False
    answer_found: bool = False
    candidates: Candidates = Candidates()
    rating: RatingReading = RatingReading()
    what_if: WhatIf | None = None
    skeletons: dict[str, tuple[str, ...]] = field(default_factory=dict)


class Prober:
    """Measures one scan text; created once per run."""

    def __init__(self, db):
        self.db = db
        self.people = PersonDirectory(db)
        self.masker = Masker(db)

    def probe(self, parsed: dict | None, filename: str, sha256: str = '') -> TextProbe:
        """Measure one scan text; a technical failure only marks the probe."""
        try:
            return self._probe(parsed or {}, filename, sha256)
        except Exception:
            # The message may contain names; the status says enough here.
            return TextProbe('error')

    def _probe(self, parsed: dict, filename: str, sha256: str) -> TextProbe:
        text = str(parsed.get('text') or '')
        text_type = candidates_module.text_document_type(parsed)
        if text_type == 'feedback' or parsed.get('data', {}).get('document_kind') == 'feedback':
            return TextProbe('feedback', text_type='feedback')
        if not ' '.join(text.split()):
            return TextProbe('no_text')
        kind, kind_source = candidates_module.resolved_document_type(parsed, filename)
        if kind == 'feedback':
            return TextProbe('feedback', text_type=text_type)
        found = candidates_module.candidates(self.people, text, filename)
        rating = candidates_module.rating_reading(text)
        facts = {
            'pn_found': candidates_module.pn_in_text(text),
            'name_found': bool(rules._printed_names(text)),
            'answer_found': _answer_found(parsed, kind, rating),
        }
        targeted = [group for group, missing in (
            ('pn', not facts['pn_found']),
            ('name', not facts['name_found']),
            ('title', text_type == 'unknown'),
            ('rating', kind in ('review', 'probation_review', 'unknown') and not facts['answer_found']),
        ) if missing]
        what_if = None
        if found.r2:
            what_if = candidates_module.what_if(self.db, parsed, found.r2, filename, sha256=sha256)
        return TextProbe(
            'evaluated', text_type=text_type, kind=kind, kind_source=kind_source,
            filename_kind=candidates_module.filename_document_type(filename),
            title_kind=candidates_module.tolerant_title_type(text),
            candidates=found, rating=rating, what_if=what_if,
            skeletons=skeletons(self.masker, text, targeted), **facts)


def _answer_found(parsed: dict, kind: str, rating: RatingReading) -> bool:
    data = parsed.get('ocr_candidates') or parsed.get('data', {})
    if data.get('conducted') == 'nein':
        return True
    if kind == 'review':
        return rating.strict_match
    if kind == 'probation_review':
        return data.get('employment_continues') in ('ja', 'nein')
    return kind == 'outlook'


# --- Rows of the run --------------------------------------------------------------

@dataclass(frozen=True)
class ProbeRow:
    """Probes of one scan with the what-if result after the rules between returns."""

    layer: TextProbe | None
    ocr: TextProbe | None
    ocr_read: bool
    strict: rules.Decision
    # Decision with R2 as a rule, after the rules between returns.
    with_r2: rules.Decision | None = None
    # The same, only for scans with R2 unique.
    what_if: rules.Decision | None = None
    # Comparison with HR: '' (not compared), 'same', 'other', 'none'.
    hr_part: str = ''
    # Rating or decision against HR: '' (not compared), 'same', 'differs', 'missing'.
    hr_answer: str = ''
    # Decision with R2 as a rule before the rules between returns.
    raw_with_r2: rules.Decision | None = None

    @property
    def probe(self) -> TextProbe | None:
        return self.ocr if self.ocr_read else self.layer

    @property
    def text_source(self) -> str:
        return 'ocr' if self.ocr_read else 'layer'


TEXT_SOURCES = {'ocr': 'OCR-Text', 'layer': 'Textebene'}
SHORT_OUTCOMES = {rules.ACCEPTED: 'Angen.', rules.REQUEST: 'Nachf.', rules.ASSIGN: 'Zuord.',
                  rules.SCAN_UNREADABLE: 'ScanNL', rules.DUPLICATE: 'Dubl.', rules.NOT_MD: 'KeinMD',
                  rules.FILE_ERROR: 'Datei'}
KIND_SOURCE_SHORT = {'text': 'Formulartitel', 'title_tolerant': 'tolerantem Titel', 'filename': 'Dateiname'}
RULE_LABELS = {'R1': 'R1', 'R2': 'R2', 'R3': 'R3', 'R4_exact': 'R4 exakt', 'R4_tolerant': 'R4 tolerant'}


def _evaluated(rows: list[ProbeRow]) -> list[ProbeRow]:
    return [row for row in rows if row.probe is not None and row.probe.status == 'evaluated']


def _by_source(label: str, rows: list[ProbeRow], value) -> str:
    counts = [value([row for row in rows if row.text_source == source]) for source in TEXT_SOURCES]
    return f'{label:<52}' + ''.join(f'{count:>11d}' for count in counts) + f'{sum(counts):>8d}'


def _source_header() -> str:
    return f"{'':<52}" + ''.join(f'{label:>11}' for label in TEXT_SOURCES.values()) + f"{'Total':>8}"


def _share(part: int, total: int) -> str:
    return f'{part / total * 100:5.1f} %' if total else '    – '


def candidate_section(rows: list[ProbeRow]) -> list[str]:
    """12: how many scans the candidate rules R1 to R4 would assign uniquely."""
    status = Counter(row.probe.status if row.probe else 'no_text' for row in rows)
    evaluated = _evaluated(rows)
    lines = ['', '12. Kandidatenregeln: Zuordnung über Dateiname und Bestätigung im Text', '-' * 70,
             'Nur Messung; Ausgang und Regeln bleiben streng. Grundlage je Scan ist der OCR-Text,',
             'wenn die OCR den Scan gelesen hat, sonst die Textebene des Scanners.',
             f"{'Scans':<52} {len(rows):6d}",
             f"{'  ohne Text (weder OCR-Text noch Textebene)':<52} {status['no_text']:6d}",
             f"{'  Feedback (Zuordnung zur Führungskraft, hier nicht)':<52} {status['feedback']:6d}",
             f"{'  Messung technisch nicht möglich':<52} {status['error']:6d}",
             f"{'  ausgewertet':<52} {len(evaluated):6d}",
             '', 'Eindeutig nach Regel', _source_header(),
             _by_source('ausgewertete Scans', evaluated, len)]
    for code, label in RULE_LABELS.items():
        lines.append(_by_source(f'{label:<12} eindeutig', evaluated, lambda members, code=code: sum(
            bool(row.probe.candidates.by_rule()[code]) for row in members)))
    lines += [_by_source('Nummer der R1-Person exakt im Text', evaluated, lambda members: sum(
                  row.probe.candidates.r1_number_exact for row in members)),
              _by_source('Nummer der R1-Person tolerant im Text', evaluated, lambda members: sum(
                  row.probe.candidates.r1_number_tolerant for row in members))]
    lines += ['Regeln:']
    for code, text in candidates_module.CANDIDATE_RULES.items():
        lines.append(f'  {RULE_LABELS[code]:<12} {text}')
    lines += ['  Namen werden als ganze Wörter verglichen (Gross-/Kleinschreibung egal, ä = ae).',
              '', 'Zwei Regeln eindeutig, aber verschiedene Personen',
              f"{'Regelpaar':<30}{'beide eindeutig':>16}{'verschieden':>13}"]
    codes = list(RULE_LABELS)
    for first_index, first in enumerate(codes):
        for second in codes[first_index + 1:]:
            both = [row for row in evaluated
                    if row.probe.candidates.by_rule()[first] and row.probe.candidates.by_rule()[second]]
            differ = sum(row.probe.candidates.by_rule()[first] != row.probe.candidates.by_rule()[second]
                         for row in both)
            pair = f'{RULE_LABELS[first]} / {RULE_LABELS[second]}'
            lines.append(f'{pair:<30}{len(both):>16d}{differ:>13d}')
    strict_accepted = sum(row.strict.outcome == rules.ACCEPTED for row in evaluated if row.probe.candidates.r2)
    lines.append(f"{'R2 eindeutig und heute (mit OCR) schon angenommen':<52} {strict_accepted:6d}")
    return lines


def _outcome_table(decisions: list[rules.Decision]) -> list[str]:
    counts = Counter(decision.outcome for decision in decisions)
    lines = []
    for outcome, label in rules.OUTCOMES.items():
        lines.append(f'{label:<44} {counts[outcome]:6d}  {_share(counts[outcome], len(decisions))}')
    lines.append('Gründe:')
    lines += _reason_lines(decisions)
    if not decisions:
        lines.append('     –  keine')
    return lines


def what_if_section(rows: list[ProbeRow]) -> list[str]:
    """13: outcomes of the R2 scans as if their person were certain."""
    evaluated = _evaluated(rows)
    assigned = [row for row in evaluated if row.what_if is not None]
    lines = ['', '13. Was wäre, wenn: R2 als Regel für Scans', '-' * 42,
             'Messung. Wo die strengen Regeln Person oder Formular nicht lesen (Gründe',
             '«Person nicht sicher lesbar» und «kein MD-Formular erkannt»), gilt die Person',
             'nach R2 als feststehend: Der Dateiname nennt sie, der Text bestätigt Familien-',
             'und Vorname. Danach wie streng: Dokumentart, Gesprächsteil, Beurteilung bzw.',
             'Entscheid und die Regeln zwischen den Eingängen. Dokumentart aus dem',
             'Formulartitel; wo er nicht erkannt wird, aus dem toleranten Titelabgleich,',
             'sonst aus dem Dateinamen. Andere strenge Ausgänge bleiben unverändert.']
    lines += r2_result_lines(rows)
    lines += ['', 'Scans mit R2 eindeutig', _source_header(), _by_source('Scans mit R2 eindeutig', assigned, len)]
    for source, label in candidates_module.KIND_SOURCES.items():
        lines.append(_by_source(f'  Dokumentart aus: {label}', assigned, lambda members, source=source: sum(
            row.probe.kind_source == source for row in members)))
    lines += ['', 'Ausgang der Scans mit R2 eindeutig']
    lines += _outcome_table([row.what_if for row in assigned])
    accepted = [row for row in assigned if row.what_if.outcome == rules.ACCEPTED]
    already = sum(row.strict.outcome == rules.ACCEPTED for row in accepted)
    lines += [f"{'Angenommen':<44} {len(accepted):6d}",
              f"{'  davon heute (mit OCR) schon angenommen':<44} {already:6d}",
              f"{'  davon neu angenommen':<44} {len(accepted) - already:6d}"]
    for source, label in KIND_SOURCE_SHORT.items():
        count = sum(row.probe.kind_source == source for row in accepted)
        lines.append(f"{'  davon Dokumentart aus ' + label:<44} {count:6d}")

    compared = [row for row in assigned if row.hr_part]
    parts = Counter(row.hr_part for row in compared)
    lines += ['', 'Vergleich mit HR (Scans mit R2 eindeutig, von HR bereits übernommen)',
              f"{'Verglichene Scans':<44} {len(compared):6d}"]
    for key, label in (('same', 'gleichen Gesprächsteil'), ('other', 'anderen Gesprächsteil'),
                       ('none', 'keinen Gesprächsteil')):
        lines.append(f"{'wählt ' + label:<44} {parts[key]:6d}  {_share(parts[key], len(compared))}")
    answers = Counter(row.hr_answer for row in compared if row.hr_answer)
    lines.append(f'Beurteilung bzw. Entscheid: verglichen {sum(answers.values())}, gleich {answers["same"]}, '
                 f'abweichend {answers["differs"]}, nicht gelesen {answers["missing"]}')

    without_title = [row for row in evaluated if row.probe.text_type == 'unknown']
    by_name = [row for row in without_title if row.probe.filename_kind]
    by_title = [row for row in without_title if row.probe.title_kind]
    lines += ['', 'Formulartitel nach heutigem Muster nicht erkannt (alle ausgewerteten Scans)',
              _source_header(),
              _by_source('Scans ohne erkannten Formulartitel', without_title, len),
              _by_source('  Dokumentart aus dem Dateinamen bestimmbar', by_name, len),
              _by_source('  Dokumentart mit tolerantem Titelabgleich', by_title, len),
              _by_source('  beides, und beides gleich', without_title, lambda members: sum(
                  bool(row.probe.filename_kind) and row.probe.filename_kind == row.probe.title_kind
                  for row in members)),
              _by_source('  beides, aber verschieden', without_title, lambda members: sum(
                  bool(row.probe.filename_kind and row.probe.title_kind)
                  and row.probe.filename_kind != row.probe.title_kind for row in members)),
              _by_source('  keines von beiden', without_title, lambda members: sum(
                  not row.probe.filename_kind and not row.probe.title_kind for row in members)),
              _by_source('Titel erkannt, Dateiname nennt andere Dokumentart', evaluated, lambda members: sum(
                  row.probe.text_type != 'unknown' and bool(row.probe.filename_kind)
                  and row.probe.filename_kind != row.probe.text_type for row in members)),
              'Toleranter Titelabgleich: nur Buchstaben, Umlaute vereinfacht, nach «Dialog»',
              'bis vier beliebige Buchstaben (z. B. «MD»), dann Rückblick, Ausblick oder Feedback.']
    return lines


def r2_result_lines(rows: list[ProbeRow]) -> list[str]:
    """End result with R2 as a rule: accepted scans and why the others fail."""
    decided = [row for row in rows if row.with_r2 is not None]
    strict_accepted = sum(row.strict.outcome == rules.ACCEPTED for row in decided)
    accepted = [row for row in decided if row.with_r2.outcome == rules.ACCEPTED]
    new = [row for row in accepted if row.strict.outcome != rules.ACCEPTED]
    reasons = Counter(row.with_r2.reason for row in new)
    lines = ['', 'Ergebnis mit R2 als Regel (alle Scans)',
             f"{'Scans':<56} {len(decided):6d}",
             f"{'Angenommen heute (strenge Regeln, mit OCR)':<56} {strict_accepted:6d}  "
             f"{_share(strict_accepted, len(decided))}",
             f"{'Angenommen mit R2 als Regel':<56} {len(accepted):6d}  {_share(len(accepted), len(decided))}",
             f"{'  davon durch R2 neu angenommen':<56} {len(new):6d}",
             f"{'    bestehender Gesprächsteil':<56} {sum(not row.with_r2.creates_part for row in new):6d}",
             f"{'    Gesprächsteil neu anzulegen':<56} {sum(row.with_r2.creates_part for row in new):6d}"]
    for reason in ('accepted_rating', 'accepted_decision', 'accepted_outlook', 'accepted_not_conducted',
                   'accepted_rating_from_pdf', 'accepted_rating_from_scan'):
        label = '    ' + ACCEPTED_LABELS[reason]
        lines.append(f'{label:<56} {reasons[reason]:6d}')
    lines += ['', 'Woran die übrigen Scans mit R2 als Regel scheitern']
    others = [row for row in decided if row.with_r2.outcome != rules.ACCEPTED]
    lines.append(f"{'Nicht angenommen':<56} {len(others):6d}")
    lines += _reason_lines([row.with_r2 for row in others])
    after_r2 = sum(row.what_if is not None for row in others)
    failures = Counter(_r2_failure(row) for row in others if row.what_if is None)
    lines += [f"{'  R2 eindeutig, Scheitern danach (Gründe oben)':<56} {after_r2:6d}",
              f"{'  R2 nicht eindeutig':<56} {sum(failures.values()):6d}"]
    for key, label in {**R2_STATUS_FAILURES, **candidates_module.R2_FAILURES}.items():
        lines.append(f"{'    ' + label:<56} {failures[key]:6d}")
    return lines


ACCEPTED_LABELS = {
    'accepted_rating': 'mit Gesamtbeurteilung',
    'accepted_decision': 'mit Entscheid (Probezeit)',
    'accepted_outlook': 'Ausblick',
    'accepted_not_conducted': 'ausdrücklich nicht durchgeführt',
    'accepted_rating_from_pdf': 'Beurteilung aus dem PDF desselben Teils',
    'accepted_rating_from_scan': 'Beurteilung aus dem Scan (für das PDF)',
}
R2_STATUS_FAILURES = {
    'no_text': 'kein Text (weder OCR-Text noch Textebene)',
    'feedback': 'Feedback',
    'error': 'Messung technisch nicht möglich',
}


def _r2_failure(row: ProbeRow) -> str:
    if row.probe is None:
        return 'no_text'
    if row.probe.status != 'evaluated':
        return row.probe.status
    return row.probe.candidates.r2_failure


def _reason_lines(decisions: list[rules.Decision]) -> list[str]:
    reasons = Counter(decision.reason for decision in decisions)
    details = Counter(decision.detail for decision in decisions if decision.detail)
    lines = []
    for reason, (outcome, _text) in rules.REASONS.items():
        if not reasons[reason]:
            continue
        lines.append(f'{reasons[reason]:6d}  {SHORT_OUTCOMES[outcome]:<7}[{reason}]')
        for detail, (parent, _detail_text) in rules.DETAILS.items():
            if parent == reason and details[detail]:
                lines.append(f'        davon {details[detail]:4d}  [{detail}]')
    return lines


def rating_section(rows: list[ProbeRow]) -> list[str]:
    """14: how the overall rating appears in review scans."""
    evaluated = _evaluated(rows)
    reviews = [row for row in evaluated if row.probe.kind == 'review']
    headed = [row for row in reviews if row.probe.rating.heading]
    probation = [row for row in evaluated if row.probe.kind == 'probation_review']
    lines = ['', '14. Beurteilung im Scan', '-' * 23,
             'Rückblick-Scans (ohne Probezeit; Dokumentart wie in Abschnitt 13 bestimmt).',
             'Beurteilungswörter: Vorzüglich, Sehr gut, Gut, Genügend, Ungenügend.',
             _source_header(),
             _by_source('Rückblick-Scans', reviews, len),
             _by_source('  «Gesamteindruck» im Text', headed, len),
             _by_source('    genau ein Beurteilungswort (gleiche/Folgezeile)', headed, lambda members: sum(
                 row.probe.rating.values == 1 for row in members)),
             _by_source('    mehrere Beurteilungswörter', headed, lambda members: sum(
                 row.probe.rating.values > 1 for row in members)),
             _by_source('    kein Beurteilungswort', headed, lambda members: sum(
                 row.probe.rating.values == 0 for row in members)),
             _by_source('  ohne «Gesamteindruck» im Text', reviews, lambda members: sum(
                 not row.probe.rating.heading for row in members)),
             _by_source('Beurteilung nach heutigem Muster gelesen', reviews, lambda members: sum(
                 row.probe.rating.strict_match for row in members)),
             _by_source('Probezeitrückblick-Scans', probation, len),
             _by_source('  Entscheid zur Weiterbeschäftigung gelesen', probation, lambda members: sum(
                 row.probe.answer_found for row in members)),
             'Heutiges Muster: «Der Gesamteindruck ist» und genau ein Beurteilungswort danach.']
    return lines


def _skeleton_block(probes: list[TextProbe], title: str) -> list[str]:
    lines = ['', title]
    for group, label in SKELETON_GROUPS.items():
        targeted = [probe for probe in probes if group in probe.skeletons]
        without_line = sum(not probe.skeletons[group] for probe in targeted)
        counts = Counter(skeleton for probe in targeted for skeleton in probe.skeletons[group])
        lines += ['', f'{label}',
                  f'  betroffene Scans {len(targeted)}, davon ohne passende Zeile {without_line}, '
                  f'verschiedene Gerüste {len(counts)}']
        for skeleton, count in counts.most_common(SKELETON_LIMIT):
            lines.append(f'{count:6d}  {skeleton}')
        if len(counts) > SKELETON_LIMIT:
            rest = sum(count for _skeleton, count in counts.most_common()[SKELETON_LIMIT:])
            lines.append(f'     …  weitere {len(counts) - SKELETON_LIMIT} Gerüste mit zusammen {rest} Vorkommen')
    return lines


def skeleton_section(rows: list[ProbeRow]) -> list[str]:
    """15: masked structure of the lines the rules could not read."""
    ocr = [row.ocr for row in rows if row.ocr_read and row.ocr is not None and row.ocr.status == 'evaluated']
    layer = [row.layer for row in rows if row.layer is not None and row.layer.status == 'evaluated']
    lines = ['', '15. Maskiertes Textgerüst', '-' * 25,
             'Aufbau der Zeilen, in denen die Regeln Personalnummer, Name, Formulartitel oder',
             'Beurteilung nicht fanden. Je Gruppe nur Scans, denen genau diese Angabe fehlt.',
             'Lesehilfe: Formularbegriffe bleiben stehen, jedes andere Wort wird zu «w», jede',
             'Ziffernfolge zu «9{n}» (n = Anzahl Ziffern), Satzzeichen bleiben. «⏎» trennt die',
             'Zeilen, «∅» = keine Folgezeile, «~» = Formularbegriff mit Lesefehler erkannt,',
             '«…» = Zeile gekürzt. Namen aus dem Bestand werden immer zu «w»; Beurteilungswörter',
             'bleiben nur in einer Zeile mit «Gesamteindruck» oder in der Zeile danach.',
             f'Je Gruppe die {SKELETON_LIMIT} häufigsten Gerüste; Zahl = Anzahl Scans mit diesem Gerüst.',
             f'Feedback-Scans sind nicht enthalten.']
    lines += _skeleton_block(ocr, f'A) OCR-Text (gelesene Scans: {len(ocr)})')
    lines += _skeleton_block(layer, f'B) Textebene des Scanners (Scans mit Textebene: {len(layer)})')
    return lines


def probe_sections(rows: list[ProbeRow]) -> list[str]:
    return candidate_section(rows) + what_if_section(rows) + rating_section(rows) + skeleton_section(rows)


# --- Local detail list -------------------------------------------------------------

DETAIL_COLUMNS = ['Kandidaten: Textquelle', 'R1 eindeutig', 'R2 eindeutig', 'R3 eindeutig', 'R4 exakt eindeutig',
                  'R4 tolerant eindeutig', 'R2: Dokumentart aus', 'Mit R2 als Regel: Ausgang',
                  'Mit R2 als Regel: Grundcode', 'Mit R2 als Regel: Untercode',
                  'Mit R2 als Regel: Beurteilung/Entscheid']


def detail_values(row: ProbeRow | None) -> list:
    """Yes/no per rule and the outcome with R2 as a rule; never text or skeletons."""
    if row is None:
        return [''] * len(DETAIL_COLUMNS)
    values = [TEXT_SOURCES[row.text_source]]
    if row.probe is not None and row.probe.status == 'evaluated':
        found = row.probe.candidates.by_rule()
        values += ['ja' if found[code] else 'nein' for code in RULE_LABELS]
    else:
        values += [''] * len(RULE_LABELS)
    if row.what_if is not None:
        values.append(candidates_module.KIND_SOURCES[row.probe.kind_source])
    else:
        values.append('')
    decision = row.with_r2
    if decision is None:
        return values + ['', '', '', '']
    return values + [decision.outcome_text, decision.reason, decision.detail, decision.answer]
