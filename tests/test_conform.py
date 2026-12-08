import json
from dataclasses import replace
from fractions import Fraction as F
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from framecadence.exchange import (decode_project, encode_project, export_reference, load_project,
                                   read_reference)
from framecadence.mapping import Timeline, field_at
from framecadence.pixels import HEADER, HEIGHT, WIDTH, raster, render
from framecadence.project import Shot, fill_gap, insert_black_gap, put_shot
from framecadence.session import Session

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class ConformTests(unittest.TestCase):
    def setUp(self):
        self.project = load_project(EXAMPLES / "station.json")
        self.session = Session(self.project)

    def test_fractional_ticks_and_half_open_cuts(self):
        timeline = self.session.timeline
        self.assertEqual(timeline.cuts, (20, 38, 54))
        self.assertEqual((timeline.sample(19).shot_id, timeline.sample(20).shot_id),
                         ("canopy", "crossing"))
        self.assertEqual(timeline.sample(23).cursor, F(57025, 8000))
        self.assertEqual(timeline.sample(23).seconds, F(23023, 30000))
        self.assertEqual(timeline.sample(37).frame, 21)
        with self.assertRaises(ValueError):
            timeline.sample(68)

    def test_repeated_fields_match_expanded_oracle(self):
        for reel in (self.project.reel("A"), self.project.reel("C")):
            fields = []
            for frame in range(reel.frames):
                for occurrence in range(1, reel.cadence[frame % len(reel.cadence)] + 1):
                    top = (len(fields) % 2 == 0) == (reel.first == "top")
                    fields.append((frame, occurrence, "top" if top else "bottom"))
            self.assertEqual(reel.units, len(fields))
            for unit, expected in enumerate(fields):
                actual = field_at(reel, unit)
                self.assertEqual((actual.frame, actual.occurrence, actual.parity), expected)

    def test_actual_mixed_rows_from_two_film_frames(self):
        sample = self.session.timeline.sample(2)
        self.assertEqual([(field.frame, field.parity) for field in sample.fields],
                         [(1, "top"), (2, "bottom")])
        reel = self.project.reel("A")
        sources = [raster(reel, frame) for frame in (1, 2)]
        rgb = render(self.project, sample)
        stride = 3 * WIDTH
        for row in range(HEIGHT):
            self.assertEqual(rgb[row*stride:(row+1)*stride],
                             sources[row % 2][row*stride:(row+1)*stride])
        self.assertNotEqual(rgb, sources[0])
        self.assertNotEqual(rgb, sources[1])

    def test_isolated_last_field_has_marked_tail_fill(self):
        project = load_project(EXAMPLES / "gate-check.json")
        sample = Timeline(project).sample(0)
        self.assertEqual([(f.frame, f.unit, f.parity, f.synthetic) for f in sample.fields],
                         [(2, 8, "bottom", False), (2, 8, "top", True)])
        self.assertEqual(render(project, sample), raster(project.reel("X"), 2))

    def test_roll_preserves_later_addresses_and_rejects_invalid_cut(self):
        before = self.session.timeline
        self.session.roll("canopy", 2)
        after = self.session.timeline
        self.assertEqual(after.cuts, (22, 38, 54))
        self.assertEqual(self.session.cursor, 22)
        for frame in range(22, self.project.length):
            old, new = before.sample(frame), after.sample(frame)
            self.assertEqual((new.reel_id, new.cursor, new.frame, new.fields),
                             (old.reel_id, old.cursor, old.frame, old.fields))
        with self.assertRaises(ValueError):
            self.session.roll("canopy", 16)
        self.assertIs(self.session.timeline, after)
        self.assertEqual(self.session.cursor, 22)
        self.session.roll("canopy", -2)
        self.assertEqual(self.session.project, self.project)

    def test_reel_edit_reinterprets_each_occurrence(self):
        reel = self.project.reel("A")
        old = [self.session.timeline.sample(index) for index in (2, 60)]
        self.session.write_reel(replace(reel, first="bottom"))
        new = [self.session.timeline.sample(index) for index in (2, 60)]
        self.assertEqual([sample.cursor for sample in old], [sample.cursor for sample in new])
        self.assertNotEqual([sample.fields[0].parity for sample in old],
                            [sample.fields[0].parity for sample in new])

    def test_project_and_reference_roundtrip(self):
        self.session.roll("canopy", 2)
        self.session.seek(2)
        with TemporaryDirectory() as tmp:
            saved = Path(tmp) / "project.json"
            package = Path(tmp) / "frame.zip"
            self.session.save(saved)
            self.session.export(package)
            clone = Session(load_project(saved))
            clone.seek(2)
            self.assertEqual(clone.project, self.session.project)
            self.assertEqual(clone.sample, self.session.sample)
            record, image = read_reference(package)
            self.assertEqual(image, HEADER + render(clone.project, clone.sample))
            self.assertEqual(record["source_cursor"], "9/2")
            self.assertEqual([field["frame"] for field in record["fields"]], [1, 2])
            self.assertEqual(record["program_frame"], 2)
            with ZipFile(package, "w") as archive:
                archive.writestr("reference.json", json.dumps(record))
                archive.writestr("reference.ppm", image[:-1] + bytes([image[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "digest"):
                read_reference(package)

    def test_black_gap_leaves_later_samples_untouched_and_fills_in_place(self):
        before = self.session.timeline
        self.session.insert_gap("canopy", 6)
        after = self.session.timeline
        gap = self.session.project.shot("black-1")
        self.assertEqual(after.cuts, (20, 26, 44, 60))
        self.assertTrue(gap.black)
        self.assertEqual((gap.length, gap.start, gap.speed), (6, 0, 1))
        self.assertEqual(self.session.cursor, 20)
        for frame in range(6):
            sample = after.sample(20 + frame)
            self.assertEqual((sample.reel_id, sample.cursor, sample.frame, sample.fields),
                             (None, None, None, ()))
        for frame in range(20, self.project.length):
            old, new = before.sample(frame), after.sample(frame + 6)
            self.assertEqual((new.reel_id, new.cursor, new.frame, new.fields),
                             (old.reel_id, old.cursor, old.frame, old.fields))
        black = after.sample(20)
        self.assertEqual(render(self.project, black), bytes(WIDTH * HEIGHT * 3))
        with TemporaryDirectory() as tmp:
            package = Path(tmp) / "black.zip"
            export_reference(package, self.project, black)
            record, image = read_reference(package)
        self.assertEqual((record["reel"], record["source_frame"], record["source_cursor"]),
                         (None, None, None))
        self.assertEqual(record["fields"], [])
        self.assertEqual(image, HEADER + bytes(WIDTH * HEIGHT * 3))
        right = self.project.shot("crossing")
        filled = fill_gap(self.session.project, "black-1", "B", right.start, right.speed)
        measure = Timeline(filled)
        self.assertEqual(filled.length, self.session.project.length)
        for frame in range(6):
            old, new = before.sample(20 + frame), measure.sample(20 + frame)
            self.assertEqual((new.reel_id, new.cursor, new.frame, new.fields),
                             (old.reel_id, old.cursor, old.frame, old.fields))
        for frame in range(26, filled.length):
            self.assertEqual(measure.sample(frame), after.sample(frame))

    def test_black_gap_accepts_negative_roll_into_the_gap(self):
        self.session.insert_gap("canopy", 6)
        self.session.roll("canopy", -2)
        self.assertEqual(self.session.timeline.cuts, (18, 26, 44, 60))
        self.assertEqual(self.session.project.shot("black-1").length, 8)

    def test_black_shots_reject_source_fields(self):
        with self.assertRaises(ValueError):
            put_shot(self.project, Shot("spliced", None, F(0), 1, F(1)))
        with self.assertRaises(ValueError):
            insert_black_gap(self.project, "signal", 0)
        with self.assertRaises(ValueError):
            insert_black_gap(self.project, "canopy-tail", 3)

    def _exported(self, sample):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "black.zip"
            export_reference(path, self.session.project, sample)
            return path

        self.session.seek(38)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            data = json.loads(encode_project(self.project))
            data["shots"][0]["start"] = "0/0"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.session.open(path)
        self.assertEqual(self.session.cursor, 38)
        self.assertIs(self.session.project, self.project)
        self.assertEqual(decode_project(encode_project(self.project)), self.project)
