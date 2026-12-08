"""Live Tk flow, exercised under an actual or virtual X display."""

from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
import unittest
from unittest.mock import patch

from framecadence.desktop import Workbench
from framecadence.exchange import load_project, read_reference
from framecadence.session import Session

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class DesktopFlow(unittest.TestCase):
    def test_edit_roll_reopen_and_export_via_workbench(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        bench = Workbench(root, Session(load_project(EXAMPLES / "station.json")))
        root.update()

        def invoke(text):
            button = next(widget for widget in descendants(root)
                          if widget.winfo_class() == "TButton" and widget.cget("text") == text)
            button.invoke()
            root.update()

        self.assertTrue(bench.program_image.winfo_viewable())
        self.assertTrue(bench.source_image.winfo_viewable())
        self.assertEqual(bench.images["program"].width(), 192)
        notebook = next(widget for widget in descendants(root) if widget.winfo_class() == "TNotebook")
        notebook.select(1)
        root.update()
        bench.reel_form["first"].set("bottom")
        invoke("Apply reel")
        self.assertEqual(bench.session.project.reel("A").first, "bottom")

        notebook.select(0)
        root.update()
        bench.roll_delta.set("2")
        invoke("Roll")
        self.assertEqual(int(bench.cuts.item("crossing", "values")[2]), 22)
        self.assertEqual(bench.go_to.get(), "22")
        bench.shot_form["speed"].set("3/2")
        invoke("Apply shot")
        self.assertEqual(str(bench.session.project.shot("crossing").speed), "3/2")

        bench.go_to.set("2")
        invoke("Go")
        rows = [bench.fields.item(item, "values") for item in bench.fields.get_children()]
        self.assertEqual([(row[0], int(row[2])) for row in rows], [("bottom", 1), ("top", 2)])
        shown_color = tuple(bench.images["program"].get(45, 42))
        invoke("Next")
        self.assertEqual(bench.go_to.get(), "2")
        self.assertEqual(bench.session.source_frame, 2)

        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "saved.json"
            package = Path(tmp) / "frame.zip"
            with patch("framecadence.desktop.filedialog.asksaveasfilename", return_value=str(project)):
                invoke("Save project…")
            with patch("framecadence.desktop.filedialog.asksaveasfilename", return_value=str(package)):
                invoke("Export frame…")
            record, image = read_reference(package)
            self.assertEqual(record["program_frame"], 2)
            stride = int(192 * 3)
            offset = len(b"P6\n192 108\n255\n") + 42 * stride + 45 * 3
            self.assertEqual(tuple(image[offset:offset + 3]), shown_color)
            bench.go_to.set("19")
            invoke("Go")
            bench.gap_length.set("3")
            invoke("Insert")
            self.assertEqual(bench.session.project.shot("black-1").length, 3)
            self.assertEqual(bench.session.cursor, 22)
            self.assertEqual(int(bench.cuts.item("black-1", "values")[2]), 22)
            self.assertEqual(int(bench.cuts.item("crossing", "values")[2]), 25)
            bench.go_to.set("22")
            invoke("Go")
            self.assertEqual([bench.fields.item(item, "values") for item in bench.fields.get_children()],
                             [("Black", "—", "—", "All", "Gap")])
            self.assertEqual(bench.images["program"].get(0, 0), (0, 0, 0))
            self.assertEqual(bench.source_identity.get(), "Black gap  ·  no source film")
            with patch("framecadence.desktop.filedialog.asksaveasfilename", return_value=str(package)):
                invoke("Export frame…")
            black_record, black_image = read_reference(package)
            self.assertEqual(black_record["shot"], "black-1")
            self.assertIsNone(black_record["reel"])
            self.assertEqual(black_image[len(b"P6\n192 108\n255\n"):], bytes(192 * 108 * 3))
            with patch("framecadence.desktop.filedialog.askopenfilename", return_value=str(package)):
                invoke("Inspect reference…")
            self.assertEqual(bench.status.get(), "Reference digest verified.")
            self.assertTrue(any(window.winfo_viewable() for window in root.winfo_children()
                                if isinstance(window, tk.Toplevel)))
