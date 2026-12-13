"""Windows-OCR adapter: clean "not available" elsewhere, control flow against stand-ins.

The stand-ins follow the PyWinRT 4.x type hints of the projection packages
(winrt-Windows.Media.Ocr, -Data.Pdf, -Graphics.Imaging, -Storage.Streams);
the real Windows calls can only be tested on Windows.
"""
import io
from types import SimpleNamespace
import unittest
from unittest import mock

from pypdf import PdfReader

from scripts import dry_run_returns as dry_run
from webapp.adapters import windows_ocr


class FakeOperation:
    def __init__(self, result=None, *, error=None, status=1):
        self.result = result
        self.error = error
        self.status = status
        self.cancelled = False

    def wait(self, timeout):
        return self.status

    def get_results(self):
        if self.error is not None:
            raise self.error
        return self.result

    def cancel(self):
        self.cancelled = True


class Closable:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeStream(Closable):
    def __init__(self):
        self.content = b''

    def write_async(self, content):
        self.content = bytes(content)
        return FakeOperation(len(content))

    def seek(self, position):
        pass


class FakePage(Closable):
    def __init__(self, world, index):
        self.world = world
        self.index = index
        self.size = SimpleNamespace(width=595.0, height=842.0)

    def render_to_stream_async(self, stream, options):
        self.world.rendered.append((options.destination_width, options.destination_height))
        if self.index in self.world.failing_pages:
            return FakeOperation(error=OSError('Seite defekt'))
        stream.page = self.index
        return FakeOperation()


class FakeWorld:
    """The WinRT types the adapter uses, as plain Python objects."""

    def __init__(self, *, page_count=2, tags=('en-US', 'de-DE', 'de-CH'), max_dimension=10000, failing_pages=()):
        self.page_count = page_count
        self.failing_pages = set(failing_pages)
        self.rendered = []
        self.chosen = None
        world = self
        languages = [SimpleNamespace(language_tag=tag) for tag in tags]

        class Engine:
            def __init__(self, language):
                self.recognizer_language = language

            def recognize_async(self, bitmap):
                lines = [SimpleNamespace(text=f'Seite {bitmap.page + 1}'), SimpleNamespace(text='Zeile zwei')]
                return FakeOperation(SimpleNamespace(lines=lines, text_angle=2.5 if bitmap.page else None))

        def create_engine(language):
            world.chosen = language.language_tag
            return Engine(language)

        def load(stream):
            document = SimpleNamespace(page_count=world.page_count,
                                       get_page=lambda index: FakePage(world, index))
            return FakeOperation(document)

        def decoder(stream):
            bitmap = Closable()
            bitmap.page = stream.page
            return FakeOperation(SimpleNamespace(get_software_bitmap_async=lambda *args: FakeOperation(bitmap)))

        self.namespace = SimpleNamespace(
            PdfDocument=SimpleNamespace(load_from_stream_async=load),
            PdfPageRenderOptions=SimpleNamespace,
            BitmapAlphaMode=SimpleNamespace(PREMULTIPLIED=0),
            BitmapDecoder=SimpleNamespace(create_async=decoder),
            BitmapPixelFormat=SimpleNamespace(BGRA8=87),
            OcrEngine=SimpleNamespace(
                available_recognizer_languages=languages, max_image_dimension=max_dimension,
                try_create_from_language=create_engine,
                try_create_from_user_profile_languages=lambda: None),
            InMemoryRandomAccessStream=FakeStream,
        )


def on_windows(world):
    return mock.patch.multiple(windows_ocr, _load_winrt=lambda: world.namespace,
                               sys=SimpleNamespace(platform='win32'))


class UnavailableTest(unittest.TestCase):
    def test_other_systems_report_a_fixed_code_and_read_nothing(self):
        reader = windows_ocr.WindowsOcr()
        with mock.patch.object(windows_ocr, 'sys', SimpleNamespace(platform='linux')):
            state = reader.availability()
            self.assertEqual((state.available, state.code), (False, windows_ocr.NOT_WINDOWS))
            with self.assertRaises(windows_ocr.OcrUnavailableError) as raised:
                reader.read_pdf_bytes(b'%PDF-1.4')
            self.assertEqual(raised.exception.code, windows_ocr.NOT_WINDOWS)
            result = reader.self_test()
        self.assertFalse(result.passed)
        self.assertEqual(result.unavailable_code, windows_ocr.NOT_WINDOWS)

    def test_missing_packages_on_windows_are_reported(self):
        def missing():
            raise ModuleNotFoundError("No module named 'winrt'", name='winrt')

        with mock.patch.multiple(windows_ocr, _load_winrt=missing, sys=SimpleNamespace(platform='win32')):
            state = windows_ocr.WindowsOcr().availability()
        self.assertEqual(state.code, windows_ocr.PACKAGES_MISSING)
        self.assertIsInstance(state.error, ImportError)

    def test_diagnosis_adds_fixed_codes_but_never_the_message(self):
        def fail(error):
            raise error

        for error, ending in ((ModuleNotFoundError('Pfad C:/Users/Rufname1', name='winrt.windows.media.ocr'),
                               ' Modul winrt.windows.media.ocr'),
                              (type('WinError', (OSError,), {'winerror': -2147024891})('Rufname1'),
                               ' HRESULT 0x80070005')):
            try:
                fail(error)
            except Exception as raised:
                diagnosis = dry_run.ocr_diagnosis(raised)
            self.assertTrue(diagnosis.endswith(ending), diagnosis)
            self.assertNotIn('Rufname1', diagnosis)

    def test_without_any_ocr_language_the_code_says_so(self):
        world = FakeWorld(tags=())
        with on_windows(world):
            state = windows_ocr.WindowsOcr().availability()
        self.assertEqual(state.code, windows_ocr.NO_LANGUAGE)

    def test_a_failing_engine_start_is_reported(self):
        world = FakeWorld()
        world.namespace.OcrEngine.try_create_from_language = mock.Mock(side_effect=OSError('kaputt'))
        with on_windows(world):
            state = windows_ocr.WindowsOcr().availability()
        self.assertEqual(state.code, windows_ocr.ENGINE_FAILED)


class ReadingTest(unittest.TestCase):
    def test_german_is_preferred_and_reported(self):
        world = FakeWorld()
        with on_windows(world):
            state = windows_ocr.WindowsOcr().availability()
        self.assertEqual((state.code, state.language_tag), (windows_ocr.AVAILABLE, 'de-CH'))
        self.assertEqual(state.installed_languages, ('en-US', 'de-DE', 'de-CH'))
        world = FakeWorld(tags=('en-US', 'de-AT'))
        with on_windows(world):
            self.assertEqual(windows_ocr.WindowsOcr().availability().language_tag, 'de-AT')

    def test_pages_are_read_up_to_the_limit_and_a_failing_page_is_kept_apart(self):
        world = FakeWorld(page_count=12, failing_pages={1})
        with on_windows(world):
            reading = windows_ocr.WindowsOcr(max_pages=3).read_pdf_bytes(b'%PDF-1.4')
        self.assertIsNone(reading.error)
        self.assertEqual((reading.page_count, reading.pages_read, reading.pages_failed, reading.pages_skipped),
                         (12, 2, 1, 9))
        self.assertIsInstance(reading.pages[1].error, OSError)
        self.assertEqual(reading.text, 'Seite 1\nZeile zwei\nSeite 3\nZeile zwei')
        self.assertEqual((reading.pages[0].text_angle, reading.pages[2].text_angle), (None, 2.5))
        # A4 rendered with about 300 dpi on the long side.
        self.assertEqual(world.rendered[0], (2479, 3508))

    def test_the_render_size_stays_within_the_ocr_limit(self):
        world = FakeWorld(page_count=1, max_dimension=2000)
        with on_windows(world):
            reader = windows_ocr.WindowsOcr()
            reader.read_pdf_bytes(b'%PDF-1.4')
        self.assertEqual(reader.long_side(), 2000)
        self.assertEqual(world.rendered[0][1], 2000)

    def test_a_document_that_does_not_open_is_reported_without_pages(self):
        world = FakeWorld()
        world.namespace.PdfDocument.load_from_stream_async = lambda stream: FakeOperation(error=OSError('defekt'))
        with on_windows(world):
            reading = windows_ocr.WindowsOcr().read_pdf_bytes(b'kein pdf')
        self.assertIsInstance(reading.error, OSError)
        self.assertEqual((reading.pages, reading.text), ((), ''))

    def test_an_operation_that_does_not_finish_is_cancelled(self):
        operation = FakeOperation(status=0)
        with self.assertRaises(windows_ocr.OcrTimeoutError):
            windows_ocr._wait(operation, 0.1)
        self.assertTrue(operation.cancelled)
        failed = FakeOperation(error=OSError('fehlgeschlagen'), status=3)
        with self.assertRaises(OSError):
            windows_ocr._wait(failed, 0.1)


class SelfTestTest(unittest.TestCase):
    def test_probe_pdf_carries_the_probe_text(self):
        content = windows_ocr.self_test_pdf()
        self.assertTrue(content.startswith(b'%PDF'))
        text = PdfReader(io.BytesIO(content)).pages[0].extract_text()
        for _size, line in windows_ocr.SELF_TEST_LINES:
            self.assertIn(line, text)

    def test_form_checks_of_the_dry_run_pass_on_a_perfect_reading(self):
        text = windows_ocr.self_test_text()
        self.assertEqual({name: check(text) for name, check in dry_run.SELF_TEST_CHECKS.items()},
                         dict.fromkeys(dry_run.SELF_TEST_CHECKS, True))
        self.assertFalse(any(check('') for check in dry_run.SELF_TEST_CHECKS.values()))

    def test_self_test_counts_words_but_returns_no_text(self):
        world = FakeWorld(page_count=1)
        with on_windows(world):
            result = windows_ocr.WindowsOcr().self_test({'Seite': lambda text: 'Seite 1' in text})
        # The stand-in recognises "Seite 1 / Zeile zwei", not the probe text.
        self.assertFalse(result.passed)
        self.assertEqual(result.found_words, 0)
        self.assertGreater(result.expected_words, 10)
        self.assertEqual(result.checks, {'Seite': True})
        self.assertNotIn('text', vars(result))


if __name__ == '__main__':
    unittest.main()
