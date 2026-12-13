"""Lokale Texterkennung mit der in Windows eingebauten OCR (``Windows.Media.Ocr``).

Die Anbindung läuft über PyWinRT (Pakete ``winrt-*``, siehe
``requirements-ocr.txt``). Sie arbeitet offline: Die PDF-Seiten werden mit
``Windows.Data.Pdf`` im Speicher als Bild gerendert, mit
``Windows.Graphics.Imaging`` decodiert und mit ``Windows.Media.Ocr`` gelesen.
Es entstehen keine Dateien auf der Platte, und es verlässt nichts den Rechner.

Wie beim Outlook-Adapter werden die Windows-Module erst beim Aufruf geladen.
Auf anderen Systemen oder ohne die Pakete meldet ``availability()`` einen
festen Grundcode, statt beim Import zu scheitern.

Synchrones Warten: ``wait(timeout)`` und ``get_results()`` der WinRT-Operationen
(PyWinRT ab 3.2). Beides ist in einem Single-Threaded Apartment (GUI-Thread,
oder nach ``import pythoncom``) nicht erlaubt und löst dort ``RuntimeError`` aus;
der Trockenlauf läuft ohne GUI und ohne pywin32 im Multithreaded Apartment.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import io
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
from typing import Any

AVAILABLE = 'available'
NOT_WINDOWS = 'not_windows'
PACKAGES_MISSING = 'packages_missing'
NO_LANGUAGE = 'no_ocr_language'
ENGINE_FAILED = 'engine_failed'

AVAILABILITY_TEXTS = {
    AVAILABLE: 'Windows-OCR verfügbar',
    NOT_WINDOWS: 'Kein Windows: Windows-OCR gibt es nur unter Windows',
    PACKAGES_MISSING: 'Python-Pakete für Windows-OCR fehlen (requirements-ocr.txt)',
    NO_LANGUAGE: 'Keine OCR-Sprache in Windows installiert',
    ENGINE_FAILED: 'Windows-OCR liess sich nicht starten',
}

# A4 at about 300 dpi on the long side: enough for small form print and below
# the usual OCR limit. The actual limit (OcrEngine.MaxImageDimension) wins.
TARGET_LONG_SIDE = 3508
DEFAULT_MAX_PAGES = 10
OPERATION_TIMEOUT_SECONDS = 120.0

# Windows.Foundation.AsyncStatus (values as in the projection's type hints).
_ASYNC_STARTED = 0
_ASYNC_COMPLETED = 1

# Invented probe text for the self test, laid out like the printed form head.
SELF_TEST_LINES = (
    (14, 'Mitarbeitenden-Dialog (MD) - Rückblick'),
    (10, 'Name: Erika Beispiel PN: 4711'),
    (10, 'Rückblick auf: 01.01.2025 bis 31.12.2025 Gespräch vom: 15.01.2026'),
    (10, 'Der Gesamteindruck ist: Sehr gut'),
    (8, 'Kleiner Druck: Zielvereinbarung, Entwicklungsperspektiven und Bemerkungen'),
)
SELF_TEST_MIN_WORD_SHARE = 0.9
# Second page of the self test: a two-column form head with labels far from
# their values and a rating far right of its label (invented values). Each
# entry is (font size, row, x position in points, text); rows are 40 points
# apart. A reading block by block puts labels and values on separate lines;
# the row text rebuilt from the word positions joins them again.
SELF_TEST_LAYOUT_CELLS = (
    (10, 0, 56, 'Name VG:'), (10, 0, 200, 'Max Muster'), (10, 0, 360, 'PN VG:'), (10, 0, 470, '4712'),
    (10, 1, 56, 'Ort:'), (10, 1, 200, 'Musterstadt'), (10, 1, 360, 'Datum:'), (10, 1, 470, '20.01.2026'),
    (10, 3, 56, 'Der Gesamteindruck ist:'), (10, 3, 480, 'Gut'),
)
SELF_TEST_LAYOUT_TOP = 120
SELF_TEST_LAYOUT_ROW_HEIGHT = 40

# Word geometry of a page (fixed codes).
GEOMETRY_WORDS = 'words'
GEOMETRY_NO_WORDS = 'no_words'
GEOMETRY_MISSING = 'missing'
GEOMETRY_FAILED = 'failed'
GEOMETRY_TEXTS = {
    GEOMETRY_WORDS: 'Wortgeometrie vorhanden',
    GEOMETRY_NO_WORDS: 'keine Wörter erkannt (leere Seite)',
    GEOMETRY_MISSING: 'Wortgeometrie fehlt (nicht geliefert)',
    GEOMETRY_FAILED: 'Wortgeometrie nicht lesbar (Fehler beim Auslesen)',
}


class OcrUnavailableError(RuntimeError):
    """Windows-OCR steht nicht zur Verfügung; der Grundcode steht in ``code``."""

    def __init__(self, code: str):
        super().__init__(AVAILABILITY_TEXTS.get(code, code))
        self.code = code


class OcrTimeoutError(TimeoutError):
    """Eine WinRT-Operation wurde nicht rechtzeitig fertig und wurde abgebrochen."""


@dataclass(frozen=True)
class Availability:
    code: str
    language_tag: str = ''
    installed_languages: tuple[str, ...] = ()
    max_image_dimension: int = 0
    error: BaseException | None = None

    @property
    def available(self) -> bool:
        return self.code == AVAILABLE

    @property
    def text(self) -> str:
        return AVAILABILITY_TEXTS.get(self.code, self.code)


@dataclass(frozen=True)
class OcrWord:
    """One recognised word with its bounding box in pixels of the rendered page."""

    text: str
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class PageReading:
    """Recognised text of one page, or the error that stopped it.

    ``text`` holds the OCR lines as delivered. ``words`` holds the words with
    their positions, ``width`` and ``height`` the size of the rendered page
    image in pixels; ``geometry`` says with a fixed code whether the words
    came with positions. Without them the page still counts as read.
    """

    index: int
    text: str = ''
    seconds: float = 0.0
    error: BaseException | None = None
    # Step that failed (fixed code), e.g. 'render' or 'recognize'.
    stage: str = ''
    text_angle: float | None = None
    words: tuple[OcrWord, ...] = ()
    width: int = 0
    height: int = 0
    geometry: str = GEOMETRY_MISSING


@dataclass(frozen=True)
class DocumentReading:
    page_count: int = 0
    pages: tuple[PageReading, ...] = ()
    seconds: float = 0.0
    # Set when the document as a whole could not be opened.
    error: BaseException | None = None
    stage: str = ''

    @property
    def text(self) -> str:
        """Lines of all read pages, pages separated like a scanner text layer."""
        return '\n'.join(page.text for page in self.pages if page.error is None)

    @property
    def pages_read(self) -> int:
        return sum(page.error is None for page in self.pages)

    @property
    def pages_failed(self) -> int:
        return sum(page.error is not None for page in self.pages)

    @property
    def pages_skipped(self) -> int:
        return max(self.page_count - len(self.pages), 0)


@dataclass(frozen=True)
class SelfTestResult:
    passed: bool
    expected_words: int = 0
    found_words: int = 0
    checks: dict[str, bool] = field(default_factory=dict)
    seconds: float = 0.0
    error: BaseException | None = None
    unavailable_code: str = ''
    stage: str = ''
    # Named checks on the second (layout) page; they do not decide "passed".
    layout_checks: dict[str, bool] = field(default_factory=dict)


def self_test_pdf() -> bytes:
    """A two-page A4 PDF with the invented probe text, built in memory.

    Page 1 is the probe text line by line (unchanged since the first OCR
    measurement), page 2 the layout probe of ``SELF_TEST_LAYOUT_CELLS``.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    page = canvas.Canvas(buffer, pagesize=A4)
    top = A4[1] - 72
    for size, line in SELF_TEST_LINES:
        page.setFont('Helvetica', size)
        page.drawString(56, top, line)
        top -= size * 2.2
    page.showPage()
    for size, row, x, text in SELF_TEST_LAYOUT_CELLS:
        page.setFont('Helvetica', size)
        page.drawString(x, A4[1] - SELF_TEST_LAYOUT_TOP - row * SELF_TEST_LAYOUT_ROW_HEIGHT, text)
    page.save()
    return buffer.getvalue()


def self_test_layout_page(long_side: int = TARGET_LONG_SIDE) -> PageReading:
    """The layout page as a perfect OCR would read it, block by block.

    Words carry their positions in pixels of a page rendered with
    ``long_side`` pixels; the lines come column by column (labels first),
    like Windows-OCR delivered them at the workplace.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase.pdfmetrics import stringWidth

    scale = long_side / max(A4)
    words = []
    by_column: dict[float, list[str]] = {}
    for size, row, x, text in SELF_TEST_LAYOUT_CELLS:
        baseline = SELF_TEST_LAYOUT_TOP + row * SELF_TEST_LAYOUT_ROW_HEIGHT
        left = x
        for part in text.split():
            width = stringWidth(part, 'Helvetica', size)
            words.append((x, row, OcrWord(part, left * scale, (baseline - size * 0.75) * scale, width * scale,
                                          size * scale)))
            left += width + stringWidth(' ', 'Helvetica', size)
        by_column.setdefault(x, []).append(text)
    words.sort(key=lambda item: (item[0], item[1]))
    lines = [line for _x, column in sorted(by_column.items()) for line in column]
    return PageReading(1, text='\n'.join(lines), words=tuple(word for _x, _row, word in words),
                       width=round(A4[0] * scale), height=round(A4[1] * scale), geometry=GEOMETRY_WORDS)


def self_test_text() -> str:
    """The probe text as a perfect OCR would return it (one line per line)."""
    return '\n'.join(line for _size, line in SELF_TEST_LINES)


def _words(text: str) -> set[str]:
    return set(re.findall(r'[^\W_]+', text.casefold()))


def page_words(lines) -> tuple[tuple[OcrWord, ...], str]:
    """Words with positions of the OCR lines of one page, and a fixed code.

    PyWinRT projection (winrt-Windows.Media.Ocr 4.x): ``OcrLine.words`` is a
    sequence of ``OcrWord`` with ``text`` and ``bounding_rect``, a
    ``Windows.Foundation.Rect`` with ``x``, ``y``, ``width`` and ``height`` in
    pixels of the recognised bitmap. Read defensively: a missing attribute or
    a failure gives no words and a code, never an exception.
    """
    words = []
    try:
        for line in lines:
            line_words = getattr(line, 'words', None)
            if line_words is None:
                return (), GEOMETRY_MISSING
            for word in line_words:
                rect = getattr(word, 'bounding_rect', None)
                if rect is None:
                    return (), GEOMETRY_MISSING
                words.append(OcrWord(str(word.text), float(rect.x), float(rect.y), float(rect.width),
                                     float(rect.height)))
    except Exception:
        return (), GEOMETRY_FAILED
    if not words:
        return (), GEOMETRY_NO_WORDS
    return tuple(words), GEOMETRY_WORDS


def _wait(operation, timeout: float):
    """Block until a WinRT async operation has finished and return its result.

    ``wait`` returns the AsyncStatus; on a timeout the operation is cancelled.
    ``get_results`` raises ``OSError`` when the operation failed.
    """
    status = operation.wait(timeout)
    if int(status) == _ASYNC_STARTED:
        operation.cancel()
        raise OcrTimeoutError('WinRT-Operation nicht rechtzeitig beendet.')
    return operation.get_results()


def _load_winrt() -> SimpleNamespace:
    """Import the projection modules; raises ImportError when one is missing."""
    from winrt.windows.data.pdf import PdfDocument, PdfPageRenderOptions
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import InMemoryRandomAccessStream
    import winrt.windows.foundation  # noqa: F401  (async types, Size)
    import winrt.windows.foundation.collections  # noqa: F401  (language list)
    import winrt.windows.globalization  # noqa: F401  (Language)

    return SimpleNamespace(
        PdfDocument=PdfDocument,
        PdfPageRenderOptions=PdfPageRenderOptions,
        BitmapAlphaMode=BitmapAlphaMode,
        BitmapDecoder=BitmapDecoder,
        BitmapPixelFormat=BitmapPixelFormat,
        OcrEngine=OcrEngine,
        InMemoryRandomAccessStream=InMemoryRandomAccessStream,
    )


def _preferred_language(languages: list) -> object | None:
    """Swiss German, then German (Germany), then any German recogniser."""
    tags = [str(language.language_tag).casefold() for language in languages]
    for wanted in ('de-ch', 'de-de'):
        if wanted in tags:
            return languages[tags.index(wanted)]
    for language, tag in zip(languages, tags):
        if tag == 'de' or tag.startswith('de-'):
            return language
    return None


class WindowsOcr:
    """Reads image-only PDFs with the OCR built into Windows."""

    def __init__(self, *, max_pages: int = DEFAULT_MAX_PAGES, timeout: float = OPERATION_TIMEOUT_SECONDS,
                 target_long_side: int = TARGET_LONG_SIDE):
        self.max_pages = max_pages
        self.timeout = timeout
        self.target_long_side = target_long_side
        self._availability: Availability | None = None
        # Set together by a successful availability check.
        self._winrt: Any = None
        self._engine: Any = None

    def availability(self) -> Availability:
        if self._availability is None:
            self._availability = self._probe()
        return self._availability

    def _probe(self) -> Availability:
        if sys.platform != 'win32':
            return Availability(NOT_WINDOWS)
        try:
            winrt = _load_winrt()
        except ImportError as error:
            return Availability(PACKAGES_MISSING, error=error)
        try:
            engine_class = winrt.OcrEngine
            languages = list(engine_class.available_recognizer_languages)
            installed = tuple(str(language.language_tag) for language in languages)
            max_dimension = int(engine_class.max_image_dimension)
            german = _preferred_language(languages)
            if german is not None:
                engine = engine_class.try_create_from_language(german)
            else:
                engine = engine_class.try_create_from_user_profile_languages()
        except Exception as error:
            return Availability(ENGINE_FAILED, error=error)
        if engine is None:
            return Availability(NO_LANGUAGE, installed_languages=installed, max_image_dimension=max_dimension)
        self._winrt = winrt
        self._engine = engine
        try:
            tag = str(engine.recognizer_language.language_tag)
        except Exception:
            tag = 'unbekannt'
        return Availability(AVAILABLE, language_tag=tag, installed_languages=installed,
                            max_image_dimension=max_dimension)

    def _require(self) -> None:
        state = self.availability()
        if not state.available:
            raise OcrUnavailableError(state.code)

    def long_side(self) -> int:
        """Rendered pixels on the long side of a page, within the OCR limit."""
        limit = self.availability().max_image_dimension
        return min(self.target_long_side, limit) if limit > 0 else self.target_long_side

    def read_pdf(self, path: Path) -> DocumentReading:
        """Recognised text per page of a PDF file (at most ``max_pages`` pages)."""
        return self.read_pdf_bytes(Path(path).read_bytes())

    def read_pdf_bytes(self, content: bytes) -> DocumentReading:
        """Recognised text per page; a failing page does not stop the others."""
        self._require()
        started = time.monotonic()
        winrt = self._winrt
        with winrt.InMemoryRandomAccessStream() as source:
            stage = 'copy'
            try:
                _wait(source.write_async(content), self.timeout)
                source.seek(0)
                stage = 'load'
                document = _wait(winrt.PdfDocument.load_from_stream_async(source), self.timeout)
                page_count = int(document.page_count)
            except Exception as error:
                return DocumentReading(seconds=time.monotonic() - started, error=error, stage=stage)
            pages = []
            for index in range(min(page_count, self.max_pages)):
                pages.append(self._read_page(document, index))
        return DocumentReading(page_count=page_count, pages=tuple(pages), seconds=time.monotonic() - started)

    def _read_page(self, document, index: int) -> PageReading:
        started = time.monotonic()
        winrt = self._winrt
        stage = 'page'
        width = height = 0
        try:
            with document.get_page(index) as page:
                size = page.size
                scale = self.long_side() / max(float(size.width), float(size.height))
                options = winrt.PdfPageRenderOptions()
                width = max(1, round(float(size.width) * scale))
                height = max(1, round(float(size.height) * scale))
                options.destination_width = width
                options.destination_height = height
                with winrt.InMemoryRandomAccessStream() as image:
                    stage = 'render'
                    _wait(page.render_to_stream_async(image, options), self.timeout)
                    image.seek(0)
                    stage = 'decode'
                    decoder = _wait(winrt.BitmapDecoder.create_async(image), self.timeout)
                    bitmap = _wait(decoder.get_software_bitmap_async(winrt.BitmapPixelFormat.BGRA8,
                                                                     winrt.BitmapAlphaMode.PREMULTIPLIED),
                                   self.timeout)
                    with bitmap:
                        stage = 'recognize'
                        result = _wait(self._engine.recognize_async(bitmap), self.timeout)
            stage = 'result'
            ocr_lines = list(result.lines)
            lines = [str(line.text) for line in ocr_lines]
            angle = result.text_angle
        except Exception as error:
            return PageReading(index, seconds=time.monotonic() - started, error=error, stage=stage)
        # Never stops the page: without positions the words stay empty.
        words, geometry = page_words(ocr_lines)
        return PageReading(index, text='\n'.join(lines), seconds=time.monotonic() - started,
                           text_angle=float(angle) if angle is not None else None,
                           words=words, width=width, height=height, geometry=geometry)

    def self_test(self, checks: Mapping[str, Callable[[str], bool]] | None = None,
                  layout_checks: Mapping[str, Callable[[PageReading | None], bool]] | None = None
                  ) -> SelfTestResult:
        """Render and read an in-memory PDF with known printed text.

        Passed when at least 90 % of the probe words of page 1 are recognised.
        ``checks`` are further named tests on the recognised text of page 1
        (e.g. form patterns), ``layout_checks`` named tests on the reading of
        page 2 (word positions, rows); their results are reported but do not
        decide "passed". The text itself is never returned.
        """
        state = self.availability()
        if not state.available:
            return SelfTestResult(False, unavailable_code=state.code)
        started = time.monotonic()
        expected = _words(self_test_text())
        try:
            reading = self.read_pdf_bytes(self_test_pdf())
        except Exception as error:
            return SelfTestResult(False, len(expected), seconds=time.monotonic() - started, error=error)
        # Page 1 decides as before; page 2 only feeds the layout checks.
        first = reading.pages[0] if reading.pages else None
        failed_page = first if first is not None and first.error is not None else None
        failure = reading.error or (failed_page.error if failed_page else None)
        stage = reading.stage or (failed_page.stage if failed_page else '')
        recognised = first.text if first is not None and first.error is None else ''
        found = len(expected & _words(recognised))
        results = {}
        for name, check in (checks or {}).items():
            try:
                results[name] = bool(check(recognised))
            except Exception:
                results[name] = False
        layout_page = reading.pages[1] if len(reading.pages) > 1 and reading.pages[1].error is None else None
        layout_results = {}
        for name, check in (layout_checks or {}).items():
            try:
                layout_results[name] = bool(check(layout_page))
            except Exception:
                layout_results[name] = False
        passed = failure is None and found >= SELF_TEST_MIN_WORD_SHARE * len(expected)
        return SelfTestResult(passed, len(expected), found, results, time.monotonic() - started, failure, stage=stage,
                              layout_checks=layout_results)
