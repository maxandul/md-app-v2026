"""Rows of a page from the positions of the words an OCR recognised.

Windows-OCR returns its lines block by block: on a form, a column of labels
comes first and the column of their values after it. This module rebuilds
the text row by row across the whole page width from the bounding boxes of
the words, so that a label and its value stand on one line again.

Pure Python without any Windows dependency. A word is any object with
``text``, ``x``, ``y``, ``width`` and ``height`` (pixels of the rendered page
image, origin top left), a page any object with ``text``, ``words``,
``width``, ``height`` and ``text_angle`` (``windows_ocr.PageReading``).

Rows are built in three steps:

1. A skewed page (``text_angle`` above ``SKEW_THRESHOLD_DEGREES``) is turned
   back around the page centre. Neither the sign convention of the angle nor
   whether the word boxes are already straightened is relied on: the words
   as given and turned in both directions are grouped, and the variant with
   the fewest rows wins (a wrong turn adds skew and splits rows); on a tie
   the words stay as given.
2. Words of ordinary height are sorted by their vertical centre. A word
   joins the row whose band (mean top to mean bottom of its words) contains
   its centre, or which it overlaps by at least half of the smaller height;
   of several such rows the one with the nearest centre. The band is a mean
   and does not grow with every word, so rows cannot creep into each other.
3. Oversized words (signatures, stamps: taller than ``OVERSIZED_FACTOR``
   times the median word height) never shape a band. Each joins the row whose
   band contains its centre, or stands as a row of its own; it can therefore
   never merge several rows into one.

Within a row the words are sorted from left to right and joined with single
spaces; rows run from top to bottom.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Iterable, Sequence

SKEW_THRESHOLD_DEGREES = 0.3
OVERSIZED_FACTOR = 2.5
MIN_OVERLAP = 0.5
# The row below a label counts up to this gap, in heights of the label row.
MAX_BELOW_GAP = 2.0
# Only label words of at least this length may differ by one character (OCR error).
NEAR_LABEL_LENGTH = 7
FOLD = str.maketrans({'ä': 'a', 'ö': 'o', 'ü': 'u', 'ß': 's'})
EDGE_PUNCTUATION = re.compile(r'^\W+|\W+$')


@dataclass(frozen=True)
class PlacedWord:
    """A word in the (deskewed) coordinates of its page."""

    text: str
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2

    @property
    def center_y(self) -> float:
        return self.y + self.height / 2


@dataclass(frozen=True)
class Row:
    words: tuple[PlacedWord, ...]
    top: float
    bottom: float

    @property
    def text(self) -> str:
        return ' '.join(word.text for word in self.words)

    @property
    def center(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass(frozen=True)
class PageLayout:
    """Rows of one page. ``has_geometry`` is False when no word had a position."""

    rows: tuple[Row, ...] = ()
    has_geometry: bool = False

    @property
    def text(self) -> str:
        return '\n'.join(row.text for row in self.rows)

    @property
    def words(self) -> tuple[PlacedWord, ...]:
        return tuple(word for row in self.rows for word in row.words)


@dataclass(frozen=True)
class LabelMatch:
    """Where a label stands: row index, first and last word index in the row."""

    row: int
    first: int
    last: int
    left: float
    right: float


class _RowBuilder:
    def __init__(self, word: PlacedWord):
        self.members = [word]
        self.extras: list[PlacedWord] = []
        self.top_sum = word.y
        self.bottom_sum = word.bottom

    @property
    def top(self) -> float:
        return self.top_sum / len(self.members)

    @property
    def bottom(self) -> float:
        return self.bottom_sum / len(self.members)

    @property
    def center(self) -> float:
        return (self.top + self.bottom) / 2

    def contains(self, value: float) -> bool:
        return self.top <= value <= self.bottom

    def accepts(self, word: PlacedWord) -> bool:
        if self.contains(word.center_y):
            return True
        overlap = min(self.bottom, word.bottom) - max(self.top, word.y)
        smaller = min(self.bottom - self.top, word.height)
        return smaller > 0 and overlap >= MIN_OVERLAP * smaller

    def add(self, word: PlacedWord) -> None:
        self.members.append(word)
        self.top_sum += word.y
        self.bottom_sum += word.bottom

    def row(self) -> Row:
        words = sorted(self.members + self.extras, key=lambda word: (word.x, word.y))
        return Row(tuple(words), self.top, self.bottom)


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def group_rows(words: Sequence[PlacedWord]) -> tuple[Row, ...]:
    """Rows of words from their vertical position (see the module text)."""
    words = [word for word in words if str(word.text).strip()]
    if not words:
        return ()
    median = _median([word.height for word in words if word.height > 0])
    limit = median * OVERSIZED_FACTOR if median > 0 else math.inf
    ordinary = sorted((word for word in words if word.height <= limit), key=lambda word: (word.center_y, word.x))
    oversized = [word for word in words if word.height > limit]
    builders: list[_RowBuilder] = []
    for word in ordinary:
        fitting = [builder for builder in builders if builder.accepts(word)]
        if fitting:
            min(fitting, key=lambda builder: abs(builder.center - word.center_y)).add(word)
        else:
            builders.append(_RowBuilder(word))
    for word in oversized:
        holding = [builder for builder in builders if builder.contains(word.center_y)]
        if holding:
            min(holding, key=lambda builder: abs(builder.center - word.center_y)).extras.append(word)
        else:
            builders.append(_RowBuilder(word))
    rows = [builder.row() for builder in builders]
    return tuple(sorted(rows, key=lambda row: (row.center, row.words[0].x)))


def _rotated(words: Sequence, angle: float, centre: tuple[float, float]) -> list[PlacedWord]:
    """Words turned by ``angle`` degrees around ``centre`` (only the position moves)."""
    radians = math.radians(angle)
    cos, sin = math.cos(radians), math.sin(radians)
    cx, cy = centre
    placed = []
    for word in words:
        mx = float(word.x) + float(word.width) / 2 - cx
        my = float(word.y) + float(word.height) / 2 - cy
        nx = mx * cos - my * sin + cx
        ny = mx * sin + my * cos + cy
        placed.append(PlacedWord(str(word.text), nx - float(word.width) / 2, ny - float(word.height) / 2,
                                 float(word.width), float(word.height)))
    return placed


def page_layout(words: Iterable, *, width: float = 0, height: float = 0,
                angle: float | None = None) -> PageLayout:
    """Rows of one page from its words; an empty layout when there are none."""
    words = list(words or ())
    if not words:
        return PageLayout()
    if angle is not None and abs(float(angle)) > SKEW_THRESHOLD_DEGREES:
        if width and height:
            centre = (float(width) / 2, float(height) / 2)
        else:
            centre = (sum(float(word.x) + float(word.width) / 2 for word in words) / len(words),
                      sum(float(word.y) + float(word.height) / 2 for word in words) / len(words))
        # As given, then undoing the documented clockwise rotation (image y
        # axis points down), then the other direction; min() keeps the first
        # of equally short variants.
        variants = [group_rows(_rotated(words, turn, centre)) for turn in (0.0, -float(angle), float(angle))]
        rows = min(variants, key=len)
    else:
        rows = group_rows([PlacedWord(str(word.text), float(word.x), float(word.y), float(word.width),
                                      float(word.height)) for word in words])
    return PageLayout(rows, has_geometry=True)


def layout_of(page) -> PageLayout:
    """Layout of a ``PageReading``-like page; empty when it has no word positions."""
    return page_layout(getattr(page, 'words', ()) or (), width=getattr(page, 'width', 0) or 0,
                       height=getattr(page, 'height', 0) or 0, angle=getattr(page, 'text_angle', None))


def page_row_text(page) -> str:
    """Row text of one page, or the OCR lines as delivered without word positions."""
    layout = layout_of(page)
    return layout.text if layout.has_geometry else str(getattr(page, 'text', '') or '')


def document_row_text(reading) -> str:
    """Row text of all read pages, pages separated like a scanner text layer.

    Falls back page by page to the delivered lines where positions are missing.
    """
    return '\n'.join(page_row_text(page) for page in reading.pages if page.error is None)


def document_layouts(reading) -> list[PageLayout]:
    """Layouts of all read pages (empty layouts where positions are missing)."""
    return [layout_of(page) for page in reading.pages if page.error is None]


# --- Reading by position ------------------------------------------------------------


def normalise_word(word: str) -> str:
    """Case folded, umlauts simplified, punctuation at both ends removed."""
    return EDGE_PUNCTUATION.sub('', str(word).casefold().translate(FOLD))


def _within_one(left: str, right: str) -> bool:
    """Levenshtein distance of at most one."""
    if left == right:
        return True
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) > len(right):
        left, right = right, left
    for index, (a, b) in enumerate(zip(left, right)):
        if a != b:
            if len(left) == len(right):
                return left[index + 1:] == right[index + 1:]
            return left[index:] == right[index + 1:]
    return True


def _same_word(word: str, wanted: str) -> bool:
    if word == wanted:
        return True
    return len(wanted) >= NEAR_LABEL_LENGTH and _within_one(word, wanted)


def find_label(layout: PageLayout, label: str) -> list[LabelMatch]:
    """Every place where the words of ``label`` follow each other in one row.

    Case, umlauts, a colon or question mark and one misread character in
    longer words are tolerated; words that are only punctuation are skipped.
    """
    wanted = [word for word in (normalise_word(part) for part in label.split()) if word]
    if not wanted:
        return []
    matches = []
    for row_index, row in enumerate(layout.rows):
        indexed = [(index, normalise_word(word.text)) for index, word in enumerate(row.words)]
        indexed = [(index, word) for index, word in indexed if word]
        for start in range(len(indexed) - len(wanted) + 1):
            window = indexed[start:start + len(wanted)]
            if all(_same_word(word, target) for (_index, word), target in zip(window, wanted)):
                first, last = window[0][0], window[-1][0]
                matches.append(LabelMatch(row_index, first, last, row.words[first].x, row.words[last].right))
    return matches


def right_of(layout: PageLayout, match: LabelMatch) -> tuple[PlacedWord, ...]:
    """Words right of a label in the same row."""
    return layout.rows[match.row].words[match.last + 1:]


def below(layout: PageLayout, match: LabelMatch) -> tuple[PlacedWord, ...]:
    """Words of the row directly below a label, from the start of the label to the right.

    The next row counts only when the gap to the label row is at most
    ``MAX_BELOW_GAP`` label row heights; a row further down is no longer the
    value of the label. A word counts when its centre lies right of the
    start of the label.
    """
    if match.row + 1 >= len(layout.rows):
        return ()
    label_row = layout.rows[match.row]
    row = layout.rows[match.row + 1]
    if row.top - label_row.bottom > MAX_BELOW_GAP * (label_row.bottom - label_row.top):
        return ()
    return tuple(word for word in row.words if word.center_x >= match.left)


def words_text(words: Iterable[PlacedWord]) -> str:
    return ' '.join(word.text for word in words)
