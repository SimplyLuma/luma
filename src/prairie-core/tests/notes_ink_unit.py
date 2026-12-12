# SPDX-License-Identifier: Apache-2.0
"""Notes handwriting, without a display: the page format, anchors found again after edits elsewhere, the
layer blob beside the pictures, merging two saves of one page, and what older formats and sync accept."""
import json
import tempfile
import unittest
from pathlib import Path

from luma_appkit.ink import InkLayer, Stroke

from prairie_apps import notes_crdt
from prairie_apps.notes_backend import NotesStore, _validate_runs
from prairie_apps.notes_ink import (
    PAPER_TINTS, find_offset, ink_run, make_ctx, merge_ink_runs, paper_look, read_layer, relative_luminance,
    repair_anchors, valid_ink_run, without_ink, write_run,
)


def stroke(x=0.0, y=0.0, anchor=None):
    return Stroke('pen', 'ink', 3.0, ((x, y, 0.7, 0, 0), (x + 30, y + 4, 0.8, 0, 8)), anchor=anchor)


class AnchorTest(unittest.TestCase):
    TEXT = 'Two mics across a small table. I sit facing the window.'

    def test_context_finds_the_word_after_edits_elsewhere(self):
        at = self.TEXT.index('table')
        ctx = make_ctx(self.TEXT, at)
        self.assertEqual(find_offset(self.TEXT, at, ctx), at)
        edited = 'Podcast. ' + self.TEXT.replace('small', 'tiny')
        self.assertEqual(find_offset(edited, at, make_ctx(self.TEXT, at)), edited.index('table'))

    def test_nearest_match_wins_and_lost_context_keeps_place(self):
        text = 'aaaa window bbbb ' * 3
        second = text.index('window', 10)
        ctx = make_ctx(text, second)
        self.assertEqual(find_offset('zz' + text, second, ctx), second + 2)
        self.assertEqual(find_offset('completely different', 5, ctx), 5)
        self.assertEqual(find_offset('short', 400, ctx), len('short'))
        self.assertEqual(find_offset('anything', -1, ''), -1)

    def test_repair_moves_only_what_moved(self):
        layer = InkLayer()
        at = self.TEXT.index('window')
        layer.add(stroke(anchor={'on': [at, make_ctx(self.TEXT, at)], 'd': [0, 0]}))
        layer.add(stroke(anchor={'after': [-1, ''], 'd': [4, 4]}))
        self.assertEqual(repair_anchors(layer, self.TEXT), 0)
        self.assertEqual(repair_anchors(layer, 'Note.\n' + self.TEXT), 1)
        moved = [s.anchor for s in layer.strokes() if 'on' in s.anchor][0]
        self.assertEqual(moved['on'][0], at + 6)


class FormatTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='notes-ink-'))

    def test_layer_blob_round_trip_beside_pictures(self):
        layer = InkLayer()
        layer.add(stroke(anchor={'after': [-1, ''], 'd': [0, 0]}))
        run = write_run(layer, self.dir)
        self.assertTrue(valid_ink_run(run))
        self.assertEqual(run['start'], 0)
        self.assertEqual(run['end'], 0)
        self.assertTrue((self.dir / run['src']).exists())
        again = read_layer(run, self.dir)
        self.assertEqual(again.items, layer.items)
        self.assertEqual(write_run(again, self.dir)['src'], run['src'])  # the same ink, the same blob

    def test_missing_or_damaged_blob_reads_as_none(self):
        layer = InkLayer()
        layer.add(stroke())
        run = write_run(layer, self.dir)
        (self.dir / run['src']).write_bytes(b'not ink')
        self.assertIsNone(read_layer(run, self.dir))
        self.assertIsNone(read_layer(dict(run, src='0' * 64 + '.ink'), self.dir))
        self.assertIsNone(read_layer(None, self.dir))

    def test_page_row_accepts_one_ink_run_only(self):
        layer = InkLayer()
        layer.add(stroke())
        run = write_run(layer, self.dir)
        _validate_runs('Hello', (run, {'start': 0, 'end': 5, 'style': 'bold'}))
        for bad in (dict(run, start=1, end=1), dict(run, src='x.png'), dict(run, id=''), dict(run, end=2)):
            with self.assertRaises(ValueError):
                _validate_runs('Hello', (bad,))
        with self.assertRaises(ValueError):
            _validate_runs('Hello', (run, dict(run)))

    def test_store_keeps_ink_and_backs_up_once(self):
        store = NotesStore(self.dir / 'notes.sqlite3')
        layer = InkLayer()
        layer.add(stroke())
        run = write_run(layer, self.dir)
        note = store.create_note(title='Ink', body='Typed text stays', runs=(run,))
        self.assertEqual(ink_run(store.get_note(note.id).runs), run)
        self.assertEqual(len(list(self.dir.glob('notes.sqlite3.before-ink-*'))), 1)
        store.update_note(note.id, title='Ink', body='Typed text stays', runs=(run,))
        self.assertEqual(len(list(self.dir.glob('notes.sqlite3.before-ink-*'))), 1)
        self.assertEqual(without_ink(store.get_note(note.id).runs), ())

    def test_sync_details_keep_ink_for_new_devices(self):
        from prairie_apps.notes_sync_metadata import validate
        layer = InkLayer()
        layer.add(stroke())
        run = write_run(layer, self.dir)
        meta = {'version': 1, 'runs': [run], 'mark': None, 'order': 0, 'parent': None}
        self.assertEqual(validate('Text', meta)['runs'][0]['src'], run['src'])


class MergeTest(unittest.TestCase):
    """Two saves of one page each with new strokes: the page keeps both, never a second copy."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='notes-ink-merge-'))
        base = InkLayer(device='a')
        base.add(stroke(0, 0))
        self.base = base

    def fork(self, device, x):
        layer = InkLayer.from_json(json.loads(json.dumps(self.base.to_json())), device)
        layer.add(stroke(x, 50))
        return layer

    def test_union_of_both_devices(self):
        a, b = self.fork('a', 10), self.fork('b', 90)
        b.erase([next(iter(self.base.items))])
        mine = (write_run(a, self.dir), {'start': 0, 'end': 3, 'style': 'bold'})
        theirs = (write_run(b, self.dir),)
        merged = merge_ink_runs(mine, theirs, self.dir)
        self.assertEqual(merged[1], mine[1])
        layer = read_layer(ink_run(merged), self.dir)
        self.assertEqual(set(layer.items), set(a.items) | set(b.items))
        self.assertEqual(len(layer.strokes()), 2)  # the erased first stroke stays erased
        self.assertEqual(ink_run(merged)['id'], self.base.id)
        # Merging again changes nothing.
        self.assertEqual(merge_ink_runs(merged, theirs, self.dir), merged)

    def test_ink_arrives_on_a_page_without_any(self):
        theirs = (write_run(self.base, self.dir),)
        self.assertEqual(ink_run(merge_ink_runs(({'start': 0, 'end': 1, 'style': 'bold'},), theirs, self.dir)),
                         theirs[0])

    def test_paper_colour_syncs_and_older_builds_read_past_it(self):
        mine = self.fork('a', 10)
        mine.set_view(paper_colour='cream')
        data = mine.to_json()
        self.assertEqual(data['paper_colour'], 'cream')
        self.assertNotIn('paper_colour', self.base.to_json())        # unset: the blob is as before
        older = dict(data)
        older.pop('paper_colour')                                       # a build without colours saved it
        older_layer = InkLayer.from_json(older, 'b')
        merged = merge_ink_runs((write_run(mine, self.dir),), (write_run(older_layer, self.dir),), self.dir)
        self.assertEqual(read_layer(ink_run(merged), self.dir).paper_colour, 'cream')
        backwards = merge_ink_runs((write_run(older_layer, self.dir),), (write_run(mine, self.dir),), self.dir)
        self.assertEqual(ink_run(backwards)['src'], ink_run(merged)['src'])   # one blob either way
        later = InkLayer.from_json(json.loads(json.dumps(data)), 'b')
        later.set_view(paper_colour='')                                 # a later choice: back to automatic
        merged = merge_ink_runs((write_run(mine, self.dir),), (write_run(later, self.dir),), self.dir)
        self.assertEqual(read_layer(ink_run(merged), self.dir).paper_colour, '')
        newer = dict(data, paper_colour='sepia')                         # a newer build's colour
        self.assertEqual(InkLayer.from_json(newer).paper_colour, '')
        with self.assertRaises(ValueError):
            mine.set_view(paper_colour='sepia')

    def test_custom_paper_colour_syncs_as_hex(self):
        mine, theirs = self.fork('a', 10), self.fork('b', 90)
        theirs.set_view(paper_colour='cream', stamp='1000.b')           # the earlier choice
        mine.set_view(paper_colour='#1F3A5C', stamp='2000.a')           # stored lower case
        self.assertEqual(mine.paper_colour, '#1f3a5c')
        merged = merge_ink_runs((write_run(mine, self.dir),), (write_run(theirs, self.dir),), self.dir)
        self.assertEqual(read_layer(ink_run(merged), self.dir).paper_colour, '#1f3a5c')
        backwards = merge_ink_runs((write_run(theirs, self.dir),), (write_run(mine, self.dir),), self.dir)
        self.assertEqual(ink_run(backwards)['src'], ink_run(merged)['src'])
        for bad in ('#12345', '#12345g', '1f3a5c', '#1f3a5c00'):
            with self.assertRaises(ValueError):
                mine.set_view(paper_colour=bad)
            self.assertEqual(InkLayer.from_json(dict(mine.to_json(), paper_colour=bad)).paper_colour, '')

    def test_a_layer_not_here_never_replaces_one_that_is(self):
        mine = (write_run(self.fork('a', 10), self.dir),)
        absent = ({'start': 0, 'end': 0, 'style': 'ink', 'src': 'f' * 64 + '.ink', 'id': self.base.id},)
        self.assertEqual(merge_ink_runs(mine, absent, self.dir), mine)
        self.assertEqual(merge_ink_runs(absent, mine, self.dir), mine)


@unittest.skipUnless(notes_crdt.available(), 'pycrdt is not installed')
class LiveDocumentTest(unittest.TestCase):
    def test_ink_run_survives_the_live_document(self):
        run = {'start': 0, 'end': 0, 'style': 'ink', 'src': 'a' * 64 + '.ink', 'id': 'layer'}
        doc = notes_crdt.PageDoc.genesis('n1', 'T', 'Hello', (run,))
        self.assertIn(run, doc.materialize()[2])
        newer = dict(run, src='b' * 64 + '.ink')
        self.assertTrue(doc.set_content('T', 'Hello there', (newer,)))
        self.assertIn(newer, doc.materialize()[2])
        self.assertNotIn(run, doc.materialize()[2])
        self.assertTrue(doc.set_content('T', 'Hello there', ()))
        self.assertIsNone(notes_backend_ink(doc.materialize()[2]))


class RecordingFormatTest(unittest.TestCase):
    """A recording is a file run older apps show as a file card, with its length and shape."""

    def test_peaks_pack_small_and_come_back(self):
        from prairie_apps.notes_recording import PEAK_BINS, pack_peaks, unpack_peaks
        peaks = [k / 179 for k in range(180)]
        packed = pack_peaks(peaks)
        self.assertLessEqual(len(packed), 4 * PEAK_BINS)
        back = unpack_peaks(packed)
        self.assertEqual(len(back), PEAK_BINS)
        self.assertAlmostEqual(back[-1], 1.0, places=2)
        self.assertIsNone(unpack_peaks('not base64!'))
        self.assertIsNone(unpack_peaks(7))

    def test_kept_recording_is_a_valid_file_run_everywhere(self):
        from prairie_apps import notes_sync_metadata
        from prairie_apps.notes_recording import keep_recording, recording_fields
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            made = folder / 'New recording.ogg'
            made.write_bytes(b'OggS' + bytes(200))
            (folder / 'New recording.ogg.memo.json').write_text('{}')
            metadata = keep_recording(made, [0.1, 0.9, 0.4], 3.456, directory=folder / 'files')
            self.assertFalse(made.exists())
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ['files'])
            self.assertTrue((folder / 'files' / metadata['src']).is_file())
        self.assertTrue(metadata['src'].endswith('.ogg'))
        self.assertEqual(metadata['seconds'], 3.46)
        seconds, peaks = recording_fields(metadata)
        self.assertEqual((seconds, len(peaks)), (3.46, 3))
        self.assertIsNone(recording_fields({'src': metadata['src'], 'name': 'x.ogg', 'size': 1}))
        body = 'Interview\n\ufffc\n'
        run = dict(metadata, start=10, end=11, style='file')
        _validate_runs(body, (run,))
        value = {'version': 1, 'runs': [run], 'mark': None, 'order': 0, 'parent': None}
        self.assertEqual(notes_sync_metadata.validate(body, value)['runs'][0]['kind'], 'recording')
        try:
            doc = notes_crdt.PageDoc.genesis('n1', 'T', body, (run,))
        except (ImportError, RuntimeError):
            self.skipTest('no pycrdt')
        self.assertIn(run, doc.materialize()[2])


def notes_backend_ink(runs):
    return ink_run(runs)



class NegativeCanvasTest(unittest.TestCase):
    """The Canvas has room past the text's left and top: free ink and blocks there keep negative places
    through save, load and merge (zigzag varints and plain JSON numbers; old builds read them as is)."""

    def test_negative_free_ink_round_trips_and_merges(self):
        stroke = Stroke(tool='pen', ink='ink', width=2.0, points=((-5.5, -3.25, 0.5, 0, 0), (-90000.0, 40.0, 0.7, 0, 8)),
                        anchor={'at': [-48211.5, -730.25]})
        layer = InkLayer(device='a')
        layer.add(stroke)
        back = InkLayer.from_json(json.loads(json.dumps(layer.to_json())))
        item = back.stroke(stroke.id)
        self.assertEqual(item.anchor, {'at': [-48211.5, -730.25]})
        self.assertAlmostEqual(item.points[1][0], -90000.0, delta=1 / 16)
        self.assertAlmostEqual(item.points[0][1], -3.25, delta=1 / 16)
        other = InkLayer(device='b')
        merged = other.merge(back)
        self.assertEqual(merged.stroke(stroke.id).anchor, {'at': [-48211.5, -730.25]})

    def test_a_block_above_and_left_of_the_text_is_a_valid_place(self):
        _validate_runs('Hello', ({'start': 0, 'end': 5, 'style': 'place', 'x': -1200.0, 'y': -640.0, 'w': 300.0},))

class PaperLookTest(unittest.TestCase):
    def test_presets_keep_their_look(self):
        for key, (fill, dark, rule) in PAPER_TINTS.items():
            self.assertEqual(paper_look(key)[:3], (fill, dark, rule))
        self.assertEqual(paper_look('cream')[3], 'rgba(90,62,20,0.20)')
        self.assertIsNone(paper_look(''))
        self.assertIsNone(paper_look('sepia'))
        self.assertIsNone(paper_look('#12345'))

    def test_custom_paper_is_dark_by_luminance(self):
        self.assertAlmostEqual(relative_luminance('#ffffff'), 1.0)
        self.assertAlmostEqual(relative_luminance('#000000'), 0.0)
        for colour in ('#1f2a38', '#000000', '#8b0000', '#3a3a3a', '#0000ff'):
            fill, dark, rule, dot = paper_look(colour)
            self.assertTrue(dark, colour)                                 # light ink and text, as on Dark
            self.assertTrue(rule.startswith('rgba(255,255,255') and dot.startswith('rgba(255,255,255'))
        for colour in ('#fff4c2', '#e5effa', '#cccccc', '#ffff00', '#00ff00'):
            fill, dark, rule, dot = paper_look(colour)
            self.assertFalse(dark, colour)
            self.assertTrue(rule.startswith('rgba(0,0,0') and dot.startswith('rgba(0,0,0'))
        self.assertEqual(paper_look('#1F2A38')[0], '#1f2a38')
        # The presets fall on the same side of the rule as their names say.
        for key, (fill, dark, _rule) in PAPER_TINTS.items():
            self.assertEqual(paper_look(fill)[1], dark, key)


if __name__ == '__main__':
    unittest.main()


class PlaceRunTest(unittest.TestCase):
    def test_older_apps_keep_text_and_never_send_placements_back(self):
        """Placed blocks reach an older app as lossy: it shows the body and does not replace the details."""
        from unittest import mock
        from prairie_apps import notes_backend
        from prairie_apps.connect_notes import NotesDeltaSync
        body = "first\nbeside"
        place = {"start": 6, "end": 12, "style": "place", "x": 320, "y": 48, "w": 240}
        item = {"meta": {"version": 1, "runs": [place], "mark": None, "order": 0, "parent": None}}
        sync = object.__new__(NotesDeltaSync)
        self.assertEqual(NotesDeltaSync._usable_details(sync, item, body, [])["runs"], [place])
        older = notes_backend.RUN_STYLES - {"ink", "place"}
        with mock.patch.object(notes_backend, "RUN_STYLES", older):
            self.assertIsNone(NotesDeltaSync._usable_details(sync, item, body, []))

    def test_store_backs_up_once_before_the_first_placed_block(self):
        folder = Path(tempfile.mkdtemp(prefix='notes-place-'))
        store = NotesStore(folder / 'notes.sqlite3')
        run = {"start": 6, "end": 12, "style": "place", "x": 40, "y": 24, "w": 240}
        note = store.create_note(title='Blocks', body='first\nsecond', runs=(run,))
        store.update_note(note.id, title='Blocks', body='first\nsecond', runs=(run,))
        self.assertEqual(len(list(folder.glob('notes.sqlite3.before-ink-*'))), 1)

    def test_backend_takes_placed_blocks_and_refuses_bad_ones(self):
        from prairie_apps.notes_backend import _validate_runs
        body = "first\nsecond"
        _validate_runs(body, ({"start": 6, "end": 12, "style": "place", "x": 40, "y": 320.5, "w": 300},))
        _validate_runs(body, ({"start": 12, "end": 12, "style": "place", "x": 0, "y": 0, "w": 240},))
        for bad in ({"x": 40, "y": 3}, {"x": "40", "y": 3, "w": 9}, {"x": 1, "y": 2, "w": 0}, {"x": True, "y": 1, "w": 2}):
            with self.assertRaises(ValueError):
                _validate_runs(body, ({"start": 6, "end": 12, "style": "place", **bad},))


class PictureFormatTest(unittest.TestCase):
    """A picture's look (turn, mirror, border, shadow, corners, crop) rides on its image run; anything an
    older or newer build does not know is left out, never an error."""

    RUN = {"start": 4, "end": 5, "style": "image", "src": "a" * 64 + ".png", "width": 320, "rot": 30, "z": 1,
           "flip": 1, "border": [5, "#ff5a4f"], "shadow": 2, "round": 0, "crop": [0.1, 0.2, 0.9, 0.75]}
    BODY = "One\n￼\nTwo"

    def test_look_reads_back(self):
        from prairie_apps.notes_richtext import _picture_look, picture_fields
        look = _picture_look(self.RUN)
        self.assertEqual(look, {"rotation": 30, "z": 1, "flip": True, "border": (5, "#ff5a4f"), "shadow": 2,
                                "rounding": 0, "crop": (0.1, 0.2, 0.9, 0.75)})

        class Picture:
            rotation, z, flip, border, shadow, rounding, crop = 30, 1, True, (5, "#ff5a4f"), 2, 0, (0.1, 0.2, 0.9, 0.75)
        self.assertEqual(picture_fields(Picture), {k: v for k, v in self.RUN.items()
                                                   if k in ("rot", "z", "flip", "border", "shadow", "round", "crop")})

        class Plain:
            rotation, z, flip, border, shadow, rounding, crop = 0, 0, False, (0, "ink"), 1, 1, None
        self.assertEqual(picture_fields(Plain), {})                     # the default look adds nothing
        self.assertEqual(_picture_look({"src": "x"}), {})

    def test_bad_or_newer_values_are_left_out(self):
        from prairie_apps.notes_richtext import _picture_look
        for bad in ({"flip": "yes"}, {"flip": 2}, {"border": [5]}, {"border": [0, "#ffffff"]},
                    {"border": [5, "red"]}, {"border": [True, "#ffffff"]}, {"border": [99, "#ffffff"]},
                    {"shadow": 3}, {"shadow": True}, {"round": -1}, {"round": "2"},
                    {"crop": [0.5, 0, 0.4, 1]}, {"crop": [0, 0, 1]}, {"crop": [0, 0, 1.2, 1]},
                    {"crop": [0, 0, 0.001, 1]}, {"crop": "0,0,1,1"}, {"rot": 400}):
            self.assertEqual(_picture_look(bad), {}, bad)
        self.assertEqual(_picture_look({"border": [3, "ink"]}), {"border": (3, "ink")})

    def test_older_builds_and_merges_keep_the_look(self):
        _validate_runs(self.BODY, (self.RUN,))          # the store takes it
        older = {k: v for k, v in self.RUN.items() if k not in ("flip", "border", "shadow", "round", "crop")}
        _validate_runs(self.BODY, (older,))
        if not notes_crdt.available():
            self.skipTest('pycrdt is not installed')
        doc = notes_crdt.PageDoc.genesis('n1', 'T', self.BODY, (self.RUN,))
        self.assertIn(self.RUN, doc.materialize()[2])               # the live document carries every field
        other = notes_crdt.PageDoc(doc.state())
        styled = dict(self.RUN, shadow=0, border=[10, "ink"])
        self.assertTrue(other.set_content('T', self.BODY, (styled,)))
        doc.apply_update(other.update_since(doc.state_vector()))
        self.assertIn(styled, doc.materialize()[2])                 # another device's change arrives whole
        self.assertTrue(doc.set_content('T', self.BODY, (older,)))   # an older build rewrote the page
        runs = doc.materialize()[2]
        self.assertIn(older, runs)
