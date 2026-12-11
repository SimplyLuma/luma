"""Save a copy as PDF: a note with text, ink, a picture and an imported PDF page, in Pages, Canvas and Scroll.

The PDF is drawn from the note's own frame: page count and size follow the layout, every page has
content, the words stay text a PDF reader can extract, pictures stay pictures. Markdown and plain text
copies still come out of the same dialog. Poppler (already a Notes dependency) reads the result back.
"""
import io
import math
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Poppler', '0.18')
from gi.repository import Gio, GLib, Gtk, Poppler  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
DATA = tempfile.mkdtemp(prefix='notes-export-data-')
os.environ.setdefault('LUMA_NOTES_INK_DIR', tempfile.mkdtemp(prefix='notes-export-ink-'))

from prairie_apps.notes import NotesApplication  # noqa: E402
from prairie_apps.notes_lumaui import NotesLumaWindow  # noqa: E402
from prairie_apps.notes_print import capture, is_rich, plain_text, write_pdf  # noqa: E402

WORDS = 'Quarterly field notes about the harbour survey'


def pump(seconds=.1):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


def png_bytes(width, height):
    import cairo
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    cr = cairo.Context(surface)
    cr.set_source_rgb(.85, .35, .2)
    cr.paint()
    out = io.BytesIO()
    surface.write_to_png(out)
    return out.getvalue()


def pdf_bytes():
    import cairo
    out = io.BytesIO()
    surface = cairo.PDFSurface(out, 595, 842)
    cr = cairo.Context(surface)
    cr.set_source_rgb(.2, .3, .8)
    cr.rectangle(60, 60, 300, 120)
    cr.fill()
    cr.show_page()
    surface.finish()
    return out.getvalue()


def ink_pixels(document, index):
    """How many pixels of the page differ from its corner (the paper): it is not blank."""
    import cairo
    page = document.get_page(index)
    w, h = page.get_size()
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, max(1, int(w / 2)), max(1, int(h / 2)))
    cr = cairo.Context(surface)
    cr.set_source_rgb(1, 1, 1)
    cr.paint()
    cr.scale(.5, .5)
    page.render(cr)
    surface.flush()
    data, stride = surface.get_data(), surface.get_stride()
    corner = bytes(data[stride * 2 + 8: stride * 2 + 11])
    return sum(1 for y in range(0, surface.get_height(), 3) for x in range(0, surface.get_width(), 3)
               if bytes(data[y * stride + 4 * x: y * stride + 4 * x + 3]) != corner)


class ExportPdf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {
            'LUMA_NOTES_FIXTURE': str(ROOT / 'tests/fixtures/notes-v70.json'),
            'LUMA_NOTES_STYLE_PATH': str(ROOT / 'src/prairie-core/style/notes.css'),
            'LUMA_NOTES_PEN_TOOLS': os.path.join(DATA, 'pen-tools.json'),
            'LUMA_NOTES_DATA_DIR': DATA, 'XDG_DATA_HOME': DATA,
        })
        cls.env.start()
        cls.app = NotesApplication()
        cls.app.set_application_id('org.projectluma.Notes.Export')
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        cls.out = Path(tempfile.mkdtemp(prefix='notes-export-out-'))

    @classmethod
    def tearDownClass(cls):
        cls.app.run_dispose()
        cls.env.stop()

    def setUp(self):
        with mock.patch.object(NotesLumaWindow, '_watch_store', side_effect=AssertionError('real store watcher')):
            self.w = NotesLumaWindow(self.app)
        self.w.set_default_size(1180, 740)
        self.w.present()
        pump(.3)
        self.w._open_note(self.w.store.get_note('3'))
        pump(.2)

    def tearDown(self):
        self.w.destroy()
        pump()

    def build(self, layout):
        """The fixture note in `layout`, with words, a picture, an imported PDF page and a stroke."""
        from prairie_apps.notes_attachments import store_picture
        w, page = self.w, self.w.page
        w._set_ink_layout(layout)
        pump(.4)
        buffer = page.buffer
        buffer.insert(buffer.get_start_iter(), WORDS + '\n')
        for n in range(60 if layout == 'scroll' else 6):
            buffer.insert(buffer.get_end_iter(), f'\nLine {n} of the survey log, with enough words to fill a row.')
        folder = Path(DATA) / 'pictures'
        folder.mkdir(exist_ok=True)
        name = store_picture(png_bytes(320, 200), folder)
        page.picture_paths[name] = folder / name    # the fixture library reads pictures from its own map
        page.insert_picture(name, buffer.get_end_iter())
        finished = []
        self.assertTrue(page.import_pdf(pdf_bytes(), finished.append))
        for _ in range(60):
            pump(.1)
            if finished:
                break
        self.assertEqual(finished, [1])
        pump(.4)
        canvas = page.ink.over
        canvas.begin(40, 40, .8, t_ms=0)
        for i in range(1, 30):
            canvas.extend(40 + i * 6, 40 + 20 * math.sin(i / 4), .7, t_ms=i * 4)
        canvas.end()
        pump(.3)
        self.assertEqual(page.ink.layout, layout)
        return page

    def export(self, layout):
        self.build(layout)
        self.w._flush_save()
        self.assertTrue(is_rich(self.w.store.get_note(self.w.current.id), layout))
        plan = capture(self.w)
        target = self.out / f'{layout}.pdf'
        write_pdf(plan, target, 'Field notes')
        document = Poppler.Document.new_from_file(target.as_uri(), None)
        if os.environ.get('NOTES_INK_SHOTS'):
            import cairo
            for k in range(document.get_n_pages()):
                pdf_page = document.get_page(k)
                w, h = pdf_page.get_size()
                surface = cairo.ImageSurface(cairo.FORMAT_RGB24, int(w), int(h))
                cr = cairo.Context(surface)
                cr.set_source_rgb(1, 1, 1)
                cr.paint()
                pdf_page.render(cr)
                surface.write_to_png(str(Path(os.environ['NOTES_INK_SHOTS']) / f'export-{layout}-{k + 1}.png'))
        return plan, document

    def assert_content(self, document):
        text = ''.join(document.get_page(k).get_text() for k in range(document.get_n_pages()))
        self.assertIn('Quarterly field notes', ' '.join(text.split()))   # vector, selectable text
        images = sum(len(document.get_page(k).get_image_mapping()) for k in range(document.get_n_pages()))
        self.assertGreaterEqual(images, 2)                                 # the picture and the PDF page
        for k in range(document.get_n_pages()):
            self.assertGreater(ink_pixels(document, k), 50, f'page {k + 1} is blank')

    def test_pages_layout_is_one_pdf_page_per_note_page(self):
        plan, document = self.export('pages')
        frame = self.w.page.ink.frame
        self.assertGreaterEqual(document.get_n_pages(), 2)   # the imported A4 page alone is taller than a page's text
        self.assertEqual(document.get_n_pages(), len(plan.pages))
        self.assertLessEqual(document.get_n_pages(), frame.pages)
        for k in range(document.get_n_pages()):
            w, h = document.get_page(k).get_size()
            self.assertAlmostEqual(w, 595, delta=.5)
            self.assertAlmostEqual(h, 842, delta=.5)
        self.assert_content(document)

    def test_canvas_layout_is_one_page_around_everything(self):
        _plan, document = self.export('canvas')
        self.assertEqual(document.get_n_pages(), 1)
        w, h = document.get_page(0).get_size()
        self.assertGreater(w, 595)         # the imported page and a margin on each side
        self.assertGreater(h, 842)
        self.assert_content(document)

    def test_scroll_layout_is_a4_pages_cut_between_lines(self):
        plan, document = self.export('scroll')
        self.assertGreaterEqual(document.get_n_pages(), 2)
        for k in range(document.get_n_pages()):
            w, h = document.get_page(k).get_size()
            self.assertAlmostEqual(w, 595, delta=.5)
            self.assertAlmostEqual(h, 842, delta=.5)
        self.assert_content(document)
        # No line of the log is cut in two: each comes out whole on one page.
        for n in range(60):
            line = f'Line {n} of the survey log'
            pages = [k for k in range(document.get_n_pages())
                     if line + ',' in ' '.join(document.get_page(k).get_text().split())]
            self.assertEqual(len(pages), 1, (line, [' '.join(document.get_page(k).get_text().split())[-90:]
                                                    for k in range(document.get_n_pages())]))

    def test_text_only_scroll_note_defaults_to_markdown_and_saves_plain_text(self):
        note = self.w.current
        self.assertFalse(is_rich(type('N', (), {'runs': ()})(), 'scroll'))
        self.assertTrue(is_rich(type('N', (), {'runs': ({'style': 'ink'},)})(), 'scroll'))
        self.assertTrue(plain_text(note).startswith(note.title.strip()))
        destination = self.out / 'copy.txt'

        class Chosen:
            def __init__(self, **kwargs):
                Chosen.kwargs = kwargs
            def save(self, parent, cancellable, callback): callback(self, None)
            def save_finish(self, result): return Gio.File.new_for_path(str(destination))
        self.w.create_note()
        pump(.3)
        self.w.fixture = False
        self.w.page.buffer.set_text('Just words')
        self.w._flush_save()
        with mock.patch('prairie_apps.notes_lumaui.Gtk.FileDialog', Chosen):
            self.w._export_note(self.w.current)
        for _ in range(100):
            pump(.02)
            if destination.exists():
                break
        self.assertEqual([f.get_name() for f in Chosen.kwargs['filters']], ['PDF', 'Markdown', 'Plain text'])
        self.assertEqual(Chosen.kwargs['default_filter'].get_name(), 'Markdown')
        self.assertTrue(Chosen.kwargs['initial_name'].endswith('.md'))
        self.assertIn('Just words', destination.read_text())


if __name__ == '__main__':
    unittest.main()
