"""Trockenlauf: Zeilen nach Position (Abschnitte 16 bis 18, nur Messung).

Windows-OCR liefert die Zeilen eines Formulars spaltenweise. Aus den
Wortpositionen derselben Lesung entsteht hier der zeilenweise Text über die
ganze Seitenbreite (``webapp.services.ocr_layout``). Gemessen wird, was die
strengen Regeln und R2 mit dieser zweiten Textfassung ergeben, wo die
Beurteilung auf der Seite steht und wie die nicht gelesenen Zeilen aufgebaut
sind (maskiert).

Jeder Scan wird nur einmal per OCR gelesen. Erkannter Text wird nur im
Speicher verwendet; die Zusammenfassung erhält Zahlen, feste Codes und
maskierte Gerüste, die lokale Liste nur Codes.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import re

from scripts.dry_run_probe import (LINE_BREAK, NO_NEXT_LINE, R2_STATUS_FAILURES, SHORT_OUTCOMES, Masker,
                                   _masked_terms)
from webapp.adapters.windows_ocr import GEOMETRY_TEXTS, GEOMETRY_WORDS
from webapp.services import ocr_layout
from webapp.services import return_candidates as candidates_module
from webapp.services import return_rules as rules
from webapp.services.return_candidates import Candidates, PersonDirectory, PositionalReadings, text_lines
from webapp.services.word_pdf_imports import analyse_pdf

GROUPS = {'textless': 'OhneTxt+MD', 'identity': 'Person'}
SCAN_SOURCES = ('scan_readable', 'scan_unreadable')
VERSIONS = ('lines', 'rows')
VERSION_SHORT = {'lines': 'gelief.', 'rows': 'zeilenw.'}
# Same pattern as word_pdf.parse_word_pdf_text for the probation decision.
DECISION_PATTERN = r'Wird das Arbeitsverhältnis weitergeführt\?\s*(Ja|Nein)\b'
ROW_SKELETON_TOKENS = 40
ROW_SKELETON_LIMIT = 15
ROW_SKELETON_GROUPS = {
    'head': 'Zeilen mit «Name»/«PN» (Personalnummer oder Name zeilenweise nicht gefunden)',
    'rating': 'Zeile «Der Gesamteindruck ist» und Folgezeile (Beurteilung nicht gelesen)',
    'decision': 'Zeile «Wird das Arbeitsverhältnis weitergeführt» und Folgezeile (Entscheid nicht gelesen)',
    'template': 'Zeilen mit «Personalnummer» (Dateinamen-Vorgabe nicht erkannt)',
}
RATING_CLASSES = (('0 Wörter', 0, 0), ('1 Wort', 1, 1), ('2–4 Wörter', 2, 4), ('5 Wörter', 5, 5))
STATUS_TEXTS = {
    'evaluated': 'ausgewertet',
    'no_text': 'ohne Text',
    'feedback': 'Feedback (hier nicht gemessen)',
    'error': 'Messung technisch nicht möglich',
}


@dataclass(frozen=True)
class Found:
    """Which form values the patterns of today find in one text version."""

    pn: bool = False
    name: bool = False
    title: bool = False


def found_in(parsed: dict | None) -> Found:
    if not parsed:
        return Found()
    text = str(parsed.get('text') or '')
    return Found(pn=candidates_module.pn_in_text(text), name=bool(rules._printed_names(text)),
                 title=candidates_module.text_document_type(parsed) != 'unknown')


@dataclass(frozen=True)
class LayoutProbe:
    """The row text version of one OCR-read scan. Holds no recognised text.

    ``status``: ``evaluated``, ``no_text``, ``feedback`` or ``error``.
    ``geometry``: fixed code per read page (``windows_ocr.GEOMETRY_TEXTS``).
    """

    status: str
    geometry: tuple[str, ...] = ()
    lines: Found = Found()
    rows: Found = Found()
    kind: str = 'unknown'
    kind_source: str = 'none'
    filename_differs: bool = False
    candidates: Candidates = Candidates()
    # Person by R5 (head line «Name: …»), '' when not unique.
    r5: str = ''
    positions: PositionalReadings = PositionalReadings()
    raw_strict: rules.Decision | None = None
    raw_with_r2: rules.Decision | None = None
    # After the rules between returns (set once all scans are read).
    strict: rules.Decision | None = None
    with_r2: rules.Decision | None = None
    # Value read by position against the PDF of the same part and against HR:
    # '' (not compared), 'same' or 'differs'.
    pdf_answer: str = ''
    hr_answer: str = ''
    # Skeleton group -> read with the row text; groups that do not apply are absent.
    read: dict[str, bool] = field(default_factory=dict)
    skeletons: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def has_geometry(self) -> bool:
        return GEOMETRY_WORDS in self.geometry


def _flat(text: str) -> str:
    return ' '.join((text or '').replace('­', '').split())


def _text_ratings(text: str) -> set[str]:
    return {rules.RATING_WORDS[' '.join(word.casefold().split())]
            for word in re.findall(rules.SCAN_RATING_PATTERN, _flat(text), re.I)}


def _text_decisions(text: str) -> set[str]:
    return {value.casefold() for value in re.findall(DECISION_PATTERN, _flat(text), re.I)}


def _read(kind: str, from_text: set[str], positions: PositionalReadings) -> bool:
    """Rating or decision readable from row text and position (as ``evaluate_scan_with_r2``)."""
    text_value = next(iter(from_text)) if len(from_text) == 1 else ''
    return bool(candidates_module.combined_answer(kind, text_value, positions))


def row_skeletons(masker: Masker, row_text: str, groups: list[str]) -> dict[str, tuple[str, ...]]:
    """Distinct masked row skeletons of one row text for the requested groups."""
    masked = masker.mask_rows(text_lines(row_text), max_tokens=ROW_SKELETON_TOKENS)
    terms = [_masked_terms(row) for row in masked]
    result = {}
    for group in groups:
        found = []
        for index, row in enumerate(masked):
            row_terms = terms[index]
            following = masked[index + 1] if index + 1 < len(masked) else NO_NEXT_LINE
            template_like = 'personalnummer' in row_terms and row_terms & {'rückblick', 'ausblick'}
            if group == 'head' and row_terms & {'name', 'pn'} and not template_like:
                found.append(row)
            elif group == 'rating' and {'der', 'gesamteindruck', 'ist'} <= row_terms:
                found.append(f'{row} {LINE_BREAK} {following}')
            elif group == 'decision' and {'arbeitsverhältnis', 'weitergeführt'} <= row_terms:
                found.append(f'{row} {LINE_BREAK} {following}')
            elif group == 'template' and 'personalnummer' in row_terms:
                found.append(row)
        result[group] = tuple(dict.fromkeys(found))
    return result


class LayoutProber:
    """Measures the row text version of one OCR reading; created once per run."""

    def __init__(self, db, people: PersonDirectory, masker: Masker):
        self.db = db
        self.people = people
        self.masker = masker

    def probe(self, reading, path, filename: str, sha256: str, parsed_lines: dict | None) -> LayoutProbe:
        geometry = tuple(page.geometry for page in reading.pages if page.error is None)
        try:
            return self._probe(reading, path, filename, sha256, parsed_lines, geometry)
        except Exception:
            # The message may contain names; the status says enough here.
            return LayoutProbe('error', geometry=geometry)

    def _probe(self, reading, path, filename, sha256, parsed_lines, geometry) -> LayoutProbe:
        layouts = ocr_layout.document_layouts(reading)
        row_text = ocr_layout.document_row_text(reading)
        parsed = analyse_pdf(self.db, path, filename=filename, recognised_text=row_text)
        positions = candidates_module.positional_readings(layouts, reading.text)
        facts = {
            'geometry': geometry,
            'lines': found_in(parsed_lines),
            'rows': found_in(parsed),
            'positions': positions,
            'raw_strict': rules.evaluate(self.db, parsed, sha256=sha256),
            'raw_with_r2': candidates_module.evaluate_scan_with_r2(self.db, parsed, filename, self.people,
                                                                  sha256=sha256, positions=positions),
        }
        text_type = candidates_module.text_document_type(parsed)
        if text_type == 'feedback' or parsed.get('data', {}).get('document_kind') == 'feedback':
            return LayoutProbe('feedback', **facts)
        if not _flat(row_text):
            return LayoutProbe('no_text', **facts)
        kind, kind_source = candidates_module.resolved_document_type(parsed, filename,
                                                                    template_type=positions.template_type)
        if kind == 'feedback':
            return LayoutProbe('feedback', **facts)
        from_name = candidates_module.filename_document_type(filename)
        read = {'head': facts['rows'].pn and facts['rows'].name,
                'template': bool(positions.template_type)}
        if kind == 'review':
            read['rating'] = _read(kind, _text_ratings(row_text), positions)
        if kind == 'probation_review':
            read['decision'] = _read(kind, _text_decisions(row_text), positions)
        targeted = [group for group, value in read.items() if not value]
        return LayoutProbe(
            'evaluated', kind=kind, kind_source=kind_source,
            filename_differs=bool(from_name) and kind != 'unknown' and kind_source != 'filename' and from_name != kind,
            candidates=candidates_module.candidates(self.people, str(parsed.get('text') or ''), filename),
            r5=candidates_module.head_line_person(self.people, str(parsed.get('text') or '')),
            read=read, skeletons=row_skeletons(self.masker, row_text, targeted), **facts)


# --- Resolution over all returns ---------------------------------------------------------


def attach_layout(entries: list, raw_decisions: list[rules.Decision], existing) -> list:
    """Resolve the row text decisions with the rules between returns.

    Scans the OCR read with a row text version get their row decisions; all
    other returns keep the decisions of the delivered lines, so that the
    batch context (pairs, versions) is the same in both versions.
    """
    strict_raw = list(raw_decisions)
    r2_raw = list(raw_decisions)
    probes: dict[int, LayoutProbe] = {}
    for index, entry in enumerate(entries):
        measurement = entry.ocr
        read = measurement is not None and measurement.status == 'read' and measurement.raw_decision is not None
        lines_strict = measurement.raw_decision if read else raw_decisions[index]
        lines_r2 = entry.probe.raw_with_r2 if entry.probe is not None and entry.probe.raw_with_r2 else lines_strict
        probe = measurement.layout if read else None
        if probe is not None and probe.raw_strict is not None and probe.raw_with_r2 is not None:
            strict_raw[index], r2_raw[index] = probe.raw_strict, probe.raw_with_r2
            probes[index] = probe
        else:
            strict_raw[index], r2_raw[index] = lines_strict, lines_r2
    strict, _pairs = rules.resolve_batch(strict_raw, existing)
    with_r2, _pairs = rules.resolve_batch(r2_raw, existing)
    digital = {(document.case_id, document.part_kind): document.answer for document in existing
               if document.source == 'digital' and document.answer}
    digital.update({(decision.case_id, decision.part_kind): decision.answer for decision in raw_decisions
                    if decision.source == 'digital' and decision.case_id and decision.answer})
    updated = []
    for index, entry in enumerate(entries):
        entry = replace(entry, rows_strict=strict[index], rows_r2=with_r2[index])
        if index in probes:
            probe = replace(probes[index], strict=strict[index], with_r2=with_r2[index])
            probe = replace(probe, pdf_answer=_pdf_answer(probe, digital), hr_answer=_hr_answer(probe, entry))
            entry = replace(entry, ocr=replace(entry.ocr, layout=probe))
        updated.append(entry)
    return updated


def positional_value(probe: LayoutProbe) -> str:
    if probe.kind == 'review':
        return probe.positions.rating
    if probe.kind == 'probation_review':
        return probe.positions.decision
    return ''


def _pdf_answer(probe: LayoutProbe, digital: dict) -> str:
    value = positional_value(probe)
    decision = probe.with_r2
    if not value or decision is None or not decision.case_id:
        return ''
    other = digital.get((decision.case_id, decision.part_kind), '')
    if not other:
        return ''
    return 'same' if other == value else 'differs'


def _hr_answer(probe: LayoutProbe, entry) -> str:
    value = positional_value(probe)
    if not value or entry.hr_state != 'imported' or not entry.hr_answer or entry.hr_document_type != probe.kind:
        return ''
    return 'same' if value == entry.hr_answer else 'differs'


# --- Summary -------------------------------------------------------------------------------


def _share(part: int, total: int) -> str:
    return f'{part / total * 100:5.1f} %' if total else '    – '


def _measured(entries: list) -> list:
    return [entry for entry in entries
            if entry.ocr is not None and entry.ocr.status == 'read' and entry.ocr.layout is not None]


def _by_group(entries: list) -> dict[str, list]:
    return {group: [entry for entry in entries if entry.ocr.group == group] for group in GROUPS}


def _strict(entry, version: str) -> rules.Decision:
    if version == 'rows' and entry.ocr.layout.strict is not None:
        return entry.ocr.layout.strict
    return entry.ocr.decision


def _with_r2(entry, version: str) -> rules.Decision:
    if version == 'rows' and entry.ocr.layout.with_r2 is not None:
        return entry.ocr.layout.with_r2
    if entry.probe is not None and entry.probe.with_r2 is not None:
        return entry.probe.with_r2
    return entry.ocr.decision


def _found(entry, version: str) -> Found:
    return getattr(entry.ocr.layout, version)


def _pair_header(label_width: int = 44) -> list[str]:
    top = f"{'':<{label_width}}" + ''.join(f'{title:>18}' for title in (*GROUPS.values(), 'Total'))
    bottom = f"{'':<{label_width}}" + ''.join(f"{VERSION_SHORT['lines']:>9}{VERSION_SHORT['rows']:>9}"
                                              for _title in (*GROUPS, 'Total'))
    return [top, bottom]


def _pair_row(label: str, groups: dict[str, list], value, label_width: int = 44) -> str:
    """One count per group and text version; ``value(members, version)``."""
    members = [*groups.values()]
    cells = []
    for group_members in (*members, [entry for group in members for entry in group]):
        cells += [value(group_members, version) for version in VERSIONS]
    return f'{label:<{label_width}}' + ''.join(f'{cell:>9d}' for cell in cells)


def _group_header(label_width: int = 66) -> str:
    return f"{'':<{label_width}}" + ''.join(f'{title:>11}' for title in (*GROUPS.values(), 'Total'))


def _group_row(label: str, groups: dict[str, list], value, label_width: int = 66) -> str:
    counts = [value(groups[group]) for group in GROUPS]
    return f'{label:<{label_width}}' + ''.join(f'{count:>11d}' for count in counts) + f'{sum(counts):>11d}'


def _scan_entries(entries: list) -> list:
    return [entry for entry in entries if entry.decision.source in SCAN_SOURCES]


def _lines_r2_overall(entry) -> rules.Decision:
    if entry.probe is not None and entry.probe.with_r2 is not None:
        return entry.probe.with_r2
    if entry.ocr is not None and entry.ocr.decision is not None:
        return entry.ocr.decision
    return entry.decision


def core_lines(entries: list, scans_accepted_with_ocr: int) -> list[str]:
    scans = _scan_entries(entries)
    counts = (
        ('ohne OCR', sum(entry.decision.outcome == rules.ACCEPTED for entry in scans)),
        ('mit OCR, strenge Regeln', scans_accepted_with_ocr),
        ('mit OCR und R2', sum(_lines_r2_overall(entry).outcome == rules.ACCEPTED for entry in scans)),
        ('mit OCR, R2 und zeilenweisem Text', sum(
            (entry.rows_r2 or _lines_r2_overall(entry)).outcome == rules.ACCEPTED for entry in scans)),
    )
    lines = ['Kernzahl: Scans angenommen (alle Scans, nach den Regeln zwischen den Eingängen)']
    for label, count in counts:
        lines.append(f"{'  ' + label:<48} {count:6d} von {len(scans)}  {_share(count, len(scans))}")
    return lines


def _reason_pairs(label_prefix: str, groups: dict[str, list], decide, decisions: list[rules.Decision]) -> list[str]:
    """Reason and sub-code rows for both versions; ``decide(entry, version)``."""
    reasons = Counter(decision.reason for decision in decisions)
    details = Counter(decision.detail for decision in decisions if decision.detail)
    lines = []
    for reason, (outcome, _text) in rules.REASONS.items():
        if not reasons[reason]:
            continue
        lines.append(_pair_row(f'{label_prefix}{SHORT_OUTCOMES[outcome]:<7}[{reason}]', groups,
                               lambda members, version, reason=reason: sum(
                                   decide(entry, version).reason == reason for entry in members)))
        for detail, (parent, _detail_text) in rules.DETAILS.items():
            if parent == reason and details[detail]:
                lines.append(_pair_row(f'{label_prefix}  davon [{detail}]', groups,
                                       lambda members, version, detail=detail: sum(
                                           decide(entry, version).detail == detail for entry in members)))
    if not reasons:
        lines.append('  –  keine')
    return lines


def _outcome_pairs(groups: dict[str, list], decide) -> list[str]:
    lines = []
    for outcome, label in rules.OUTCOMES.items():
        lines.append(_pair_row(label, groups, lambda members, version, outcome=outcome: sum(
            decide(entry, version).outcome == outcome for entry in members)))
    return lines


def _changes(groups: dict[str, list], decide) -> list[str]:
    def accepted(entry, version):
        return decide(entry, version).outcome == rules.ACCEPTED

    return [_group_row('  verbessert (vorher nicht angenommen, jetzt ja)', groups, lambda members: sum(
                not accepted(entry, 'lines') and accepted(entry, 'rows') for entry in members)),
            _group_row('  verschlechtert (vorher angenommen, jetzt nicht)', groups, lambda members: sum(
                accepted(entry, 'lines') and not accepted(entry, 'rows') for entry in members))]


def _r2_failure(entry, version: str) -> str:
    """Why R2 is not unique for this scan and text version ('' when it is)."""
    if version == 'rows':
        probe = entry.ocr.layout
        if probe.status != 'evaluated':
            return probe.status
        return probe.candidates.r2_failure
    probe = entry.probe.probe if entry.probe is not None else None
    if probe is None:
        return 'no_text'
    if probe.status != 'evaluated':
        return probe.status
    return probe.candidates.r2_failure


def layout_section(entries: list, scans_accepted_with_ocr: int) -> list[str]:
    """16: the two text versions of the same OCR reading side by side."""
    measured = _measured(entries)
    groups = _by_group(measured)
    pages = Counter(code for entry in measured for code in entry.ocr.layout.geometry)
    lines = ['', '16. Zeilenweiser Text (nach Position)', '-' * 37,
             'Messung. Aus derselben OCR-Lesung entstehen zwei Textfassungen: «geliefert» = die',
             'OCR-Zeilen in der Reihenfolge der Texterkennung (Abschnitte 11 bis 15), «zeilenw.» =',
             'die Wörter nach ihrer Lage zu Zeilen über die ganze Seitenbreite zusammengesetzt.',
             'Seiten ohne Wortgeometrie gehen in beiden Fassungen gleich ein. Mit R2 gilt in der',
             'zeilenweisen Fassung zusätzlich: Beurteilung bzw. Entscheid auch nach Position',
             '(Abschnitt 17), Dokumentart auch aus der Dateinamen-Vorgabe im Formular.',
             '']
    lines += core_lines(entries, scans_accepted_with_ocr)
    status = Counter(entry.ocr.layout.status for entry in measured)
    with_words = sum(entry.ocr.layout.has_geometry for entry in measured)
    lines += ['', 'Wortgeometrie (gelesene Seiten)']
    for code, text in GEOMETRY_TEXTS.items():
        lines.append(f"{'  ' + text + ' [' + code + ']':<64} {pages[code]:6d}")
    lines += [f"{'Gelesene Scans in der Messung':<64} {len(measured):6d}",
              f"{'  mit Wortgeometrie auf mindestens einer Seite':<64} {with_words:6d}",
              f"{'  ohne Wortgeometrie (zeilenweise = geliefert)':<64} {len(measured) - with_words:6d}"]
    for code, text in STATUS_TEXTS.items():
        lines.append(f"{'  ' + text:<64} {status[code]:6d}")

    lines += ['', 'Angaben nach heutigem Muster gefunden', *_pair_header(),
              _pair_row('Gelesene Scans', groups, lambda members, version: len(members))]
    for attribute, label in (('pn', 'Personalnummer'), ('name', 'Name'), ('title', 'Formulartitel')):
        lines.append(_pair_row(label, groups, lambda members, version, attribute=attribute: sum(
            getattr(_found(entry, version), attribute) for entry in members)))

    strict_decisions = [_strict(entry, version) for entry in measured for version in VERSIONS]
    lines += ['', 'Ausgang nach strengen Regeln', *_pair_header()]
    lines += _outcome_pairs(groups, _strict)
    lines += ['', 'Grund nach strengen Regeln (wie Abschnitt 11, Grund nach OCR)', *_pair_header()]
    lines += _reason_pairs('', groups, _strict, strict_decisions)
    lines += ['', 'Veränderung zeilenweise gegenüber geliefert, strenge Regeln', _group_header()]
    lines += _changes(groups, _strict)

    r2_decisions = [_with_r2(entry, version) for entry in measured for version in VERSIONS]
    lines += ['', 'Ausgang mit R2 als Regel (wie Abschnitt 13)', *_pair_header()]
    lines += _outcome_pairs(groups, _with_r2)
    others = [decision for decision in r2_decisions if decision.outcome != rules.ACCEPTED]
    lines += ['', 'Woran die übrigen mit R2 als Regel scheitern', *_pair_header(),
              _pair_row('Nicht angenommen', groups, lambda members, version: sum(
                  _with_r2(entry, version).outcome != rules.ACCEPTED for entry in members))]
    lines += _reason_pairs('', groups, _with_r2, others)
    lines.append(_pair_row('R2 nicht eindeutig', groups, lambda members, version: sum(
        bool(_r2_failure(entry, version)) for entry in members)))
    for key, label in {**R2_STATUS_FAILURES, **candidates_module.R2_FAILURES}.items():
        lines.append(_pair_row('  ' + label, groups, lambda members, version, key=key: sum(
            _r2_failure(entry, version) == key for entry in members)))
    lines += ['', 'Veränderung zeilenweise gegenüber geliefert, mit R2 als Regel', _group_header()]
    lines += _changes(groups, _with_r2)
    lines += ['', 'R5: ' + candidates_module.R5_TEXT + ' (zeilenweise; gilt vor R2)', _group_header(),
              _group_row('R5 eindeutig', evaluated_of(groups), lambda members: sum(
                  bool(entry.ocr.layout.r5) for entry in members)),
              _group_row('  davon R2 nicht eindeutig', evaluated_of(groups), lambda members: sum(
                  bool(entry.ocr.layout.r5) and not entry.ocr.layout.candidates.r2 for entry in members)),
              _group_row('R5 und R2 eindeutig, aber verschiedene Personen (nicht eindeutig)', evaluated_of(groups),
                         lambda members: sum(_r5_differs(entry.ocr.layout) for entry in members))]

    evaluated = {group: [entry for entry in members if entry.ocr.layout.status == 'evaluated']
                 for group, members in groups.items()}
    lines += ['', 'Dokumentart zeilenweise (Quellen in dieser Reihenfolge; ausgewertete Scans)', _group_header()]
    for source, label in candidates_module.KIND_SOURCES_WITH_TEMPLATE.items():
        lines.append(_group_row('  ' + label, evaluated, lambda members, source=source: sum(
            entry.ocr.layout.kind_source == source for entry in members)))
    lines += [_group_row('Dateinamen-Vorgabe im Formular erkannt', evaluated, lambda members: sum(
                  bool(entry.ocr.layout.positions.template_type) for entry in members)),
              _group_row('Formular und Dateiname nennen andere Dokumentart', evaluated, lambda members: sum(
                  entry.ocr.layout.filename_differs for entry in members)),
              'Reihenfolge: Formulartitel (streng, sonst tolerant), Dateinamen-Vorgabe, Dateiname.',
              'Nennen Formulartitel und Dateinamen-Vorgabe verschiedene Dokumentarten, ist sie',
              'nicht bestimmbar (Widerspruch). Ein abweichender Dateiname gilt nicht als',
              'Widerspruch; das Formular geht vor.']
    return lines


def evaluated_of(groups: dict[str, list]) -> dict[str, list]:
    return {group: [entry for entry in members if entry.ocr.layout.status == 'evaluated']
            for group, members in groups.items()}


def _r5_differs(probe: LayoutProbe) -> bool:
    return bool(probe.r5 and probe.candidates.r2 and probe.r5 != probe.candidates.r2)


def _with_geometry(entries: list) -> dict[str, list]:
    measured = [entry for entry in _measured(entries)
                if entry.ocr.layout.status == 'evaluated' and entry.ocr.layout.has_geometry]
    return _by_group(measured)


def _comparison_line(label: str, members: list, attribute: str) -> str:
    values = Counter(getattr(entry.ocr.layout, attribute) for entry in members)
    compared = values['same'] + values['differs']
    return f'{label}: verglichen {compared}, gleich {values["same"]}, abweichend {values["differs"]}'


def rating_place_section(entries: list) -> list[str]:
    """17: where the rating and the probation decision stand on the page."""
    groups = _with_geometry(entries)
    reviews = {group: [entry for entry in members if entry.ocr.layout.kind == 'review']
               for group, members in groups.items()}
    labelled = {group: [entry for entry in members if entry.ocr.layout.positions.rating_place]
                for group, members in reviews.items()}
    lines = ['', '17. Wo steht die Beurteilung?', '-' * 29,
             'Gelesene Scans mit Wortgeometrie; Dokumentart zeilenweise bestimmt (Abschnitt 16).',
             'Lage an der ersten Fundstelle von «Der Gesamteindruck ist»: rechts davon in derselben',
             'Zeile, sonst in der Zeile direkt darunter (ab Beginn der Beschriftung). In der Nähe',
             'zählt jedes Beurteilungswort, anderswo auf der Seite nur wie gedruckt (gross',
             'geschrieben), damit «gut» im Freitext nicht zählt.',
             _group_header(),
             _group_row('Rückblick-Scans (ohne Probezeit)', reviews, len),
             _group_row('  «Der Gesamteindruck ist» gefunden', labelled, len)]
    for place, label in candidates_module.RATING_PLACES.items():
        lines.append(_group_row('    ' + label, labelled, lambda members, place=place: sum(
            entry.ocr.layout.positions.rating_place == place for entry in members)))
    lines.append('  Verschiedene Beurteilungswörter auf dieser Seite')
    for label, smallest, largest in RATING_CLASSES:
        lines.append(_group_row(f'    {label}', labelled, lambda members, smallest=smallest, largest=largest: sum(
            smallest <= entry.ocr.layout.positions.ratings_on_page <= largest for entry in members)))
    lines.append(_group_row('  Beurteilung nach Position gelesen (genau eine)', reviews, lambda members: sum(
        bool(entry.ocr.layout.positions.rating) for entry in members)))
    lines.append(_group_row('    davon alle fünf Wörter auf dieser Seite', reviews, lambda members: sum(
        bool(entry.ocr.layout.positions.rating) and entry.ocr.layout.positions.ratings_on_page >= 5
        for entry in members)))
    all_reviews = [entry for members in reviews.values() for entry in members]
    lines += [_comparison_line('Gegen das PDF desselben Gesprächsteils', all_reviews, 'pdf_answer'),
              _comparison_line('Gegen den Handentscheid von HR', all_reviews, 'hr_answer')]

    probation = {group: [entry for entry in members if entry.ocr.layout.kind == 'probation_review']
                 for group, members in groups.items()}
    asked = {group: [entry for entry in members if entry.ocr.layout.positions.decision_place]
             for group, members in probation.items()}
    lines += ['', 'Entscheid der Probezeit: Ja/Nein bei «Wird das Arbeitsverhältnis weitergeführt?»',
              _group_header(),
              _group_row('Probezeitrückblick-Scans', probation, len),
              _group_row('  Frage gefunden', asked, len)]
    for place, label in candidates_module.DECISION_PLACES.items():
        lines.append(_group_row('    ' + label, asked, lambda members, place=place: sum(
            entry.ocr.layout.positions.decision_place == place for entry in members)))
    all_probation = [entry for members in probation.values() for entry in members]
    lines += [_comparison_line('Gegen das PDF desselben Gesprächsteils', all_probation, 'pdf_answer'),
              _comparison_line('Gegen den Handentscheid von HR', all_probation, 'hr_answer')]
    return lines


def row_skeleton_section(entries: list) -> list[str]:
    """18: masked row skeletons where the row text still does not give the value."""
    probes = [entry.ocr.layout for members in _with_geometry(entries).values() for entry in members]
    lines = ['', '18. Maskiertes Zeilengerüst nach Position', '-' * 41,
             'Zeilen des zeilenweisen Texts, maskiert wie in Abschnitt 15. «Ja» und «Nein» bleiben',
             'nur in der Zeile der Frage und in der Zeile danach stehen. Gerüste nur von Scans,',
             'bei denen die Angabe zeilenweise weiterhin nicht gelesen wird; gelesene Scans mit',
             f'Wortgeometrie: {len(probes)}. Je Gruppe die {ROW_SKELETON_LIMIT} häufigsten Gerüste; '
             'Zahl = Anzahl Scans.']
    for group, label in ROW_SKELETON_GROUPS.items():
        concerned = [probe for probe in probes if group in probe.read]
        unread = [probe for probe in concerned if not probe.read[group]]
        without_row = sum(not probe.skeletons.get(group) for probe in unread)
        counts = Counter(skeleton for probe in unread for skeleton in probe.skeletons.get(group, ()))
        lines += ['', label,
                  f'  gelesen {len(concerned) - len(unread)}, nicht gelesen {len(unread)}, '
                  f'davon ohne passende Zeile {without_row}, verschiedene Gerüste {len(counts)}']
        for skeleton, count in counts.most_common(ROW_SKELETON_LIMIT):
            lines.append(f'{count:6d}  {skeleton}')
        if len(counts) > ROW_SKELETON_LIMIT:
            rest = sum(count for _skeleton, count in counts.most_common()[ROW_SKELETON_LIMIT:])
            lines.append(f'     …  weitere {len(counts) - ROW_SKELETON_LIMIT} Gerüste mit zusammen {rest} Vorkommen')
    return lines


def layout_sections(entries: list, scans_accepted_with_ocr: int) -> list[str]:
    return (layout_section(entries, scans_accepted_with_ocr) + rating_place_section(entries)
            + row_skeleton_section(entries))


# --- Local detail list ------------------------------------------------------------------------

DETAIL_COLUMNS = ['Zeilenweise: Wortgeometrie', 'Zeilenweise streng: Ausgang', 'Zeilenweise streng: Grundcode',
                  'Zeilenweise streng: Untercode', 'Zeilenweise mit R2: Ausgang', 'Zeilenweise mit R2: Grundcode',
                  'Zeilenweise mit R2: Untercode', 'Zeilenweise mit R2: Beurteilung/Entscheid',
                  'Zeilenweise: Dokumentart aus', 'Lage der Beurteilung', 'Lage des Entscheids']


def detail_values(entry) -> list:
    """Codes of the row text version; never text or skeletons."""
    measurement = entry.ocr
    probe = measurement.layout if measurement is not None else None
    if probe is None:
        return [''] * len(DETAIL_COLUMNS)
    values = ['|'.join(dict.fromkeys(probe.geometry))]
    for decision in (probe.strict, probe.with_r2):
        values += [decision.outcome_text, decision.reason, decision.detail] if decision else ['', '', '']
    values.append(probe.with_r2.answer if probe.with_r2 else '')
    values += [probe.kind_source if probe.status == 'evaluated' else '', probe.positions.rating_place,
               probe.positions.decision_place]
    return values
