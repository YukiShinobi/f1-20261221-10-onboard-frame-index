from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from onboard import locate, marker_index, Track
from render import render_pair


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path("synthetic.json").read_bytes())
        self.csv = [Path("car-a.csv"), Path("car-b.csv")]

    def lookup(self, lap=1, **options):
        return locate(self.data, lap, "T3", ["A", "B"], **options)[0]

    def test_different_frame_rates_and_clock_origins(self):
        result = self.lookup(before=500, after=200)
        self.assertTrue(result["complete"])
        self.assertEqual(result["window_ms"], [-500, 700])
        self.assertEqual(result["common"][0]["frames"], {"A": [0, 30], "B": [3, 39]})
        self.assertEqual([c["cursor_frame"] for c in result["cars"].values()], [12, 18])

    def test_rational_rate_at_long_run_boundary(self):
        track = Track.parse(dict(frames=150000, fps="30000/1001", start_ms=-30))
        self.assertEqual(track.frame(4004000 - 30), 120000)
        self.assertEqual(track.frame(4004000 - 31), 119999)

    def test_calibrate_shift_and_drift_from_nonzero_anchors(self):
        track = Track.parse(dict(frames=501, anchors=[[25, 1110], [275, 11120]]))
        self.assertEqual(track.period, Fraction(1001, 25))
        self.assertEqual(track.origin, 109)
        self.assertEqual(track.frame(11119), 274)
        self.assertEqual(track.frame(11120), 275)
        self.assertIsNone(track.frame(108))

    def test_coverage_clips_both_ends(self):
        r = self.lookup(before=800, after=4000)
        self.assertFalse(r["complete"])
        self.assertIsNone(self.lookup(before=800, at=-700)["cars"]["B"]["cursor_frame"])
        self.assertEqual(r["common"][0]["offsets_ms"][0], -500)
        self.assertEqual(r["common"][-1]["offsets_ms"][1], 3400)

    def test_gap_splits_shared_spans(self):
        r = self.lookup(lap=2, at=200)
        self.assertIsNone(r["cars"]["B"]["cursor_frame"])
        self.assertEqual([s["offsets_ms"] for s in r["common"]], [[0, 100], [300, 800]])
        self.assertEqual([s["frames"]["B"] for s in r["common"]], [[75, 78], [84, 99]])

    def test_no_video_in_common_is_explicit(self):
        self.data["cars"]["A"]["unavailable"] = [[0, 45]]
        self.assertEqual(self.lookup()["common"], [])

    def test_first_brake_and_last_observed_sample(self):
        view = self.lookup(before=500, telemetry=self.csv)["cars"]["B"]
        self.assertEqual(view["inputs"]["first_positive_brake"], {"offset_ms": -100, "frame": 15})
        self.assertEqual(view["inputs"]["at_cursor"]["age_ms"], 100)
        stale = self.lookup(before=500, telemetry=self.csv, max_age=99)
        self.assertIsNone(stale["cars"]["B"]["inputs"]["at_cursor"])

    def test_brake_in_missing_video_has_no_invented_frame(self):
        r = self.lookup(2, telemetry=self.csv)
        inputs = r["cars"]["B"]["inputs"]
        self.assertEqual(inputs["first_positive_brake"], {"offset_ms": 200, "frame": None})
        self.assertIsNone(inputs["at_cursor"])

    def test_bad_telemetry_is_rejected_even_outside_the_window(self):
        with TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.csv"
            bad.write_bytes(self.csv[0].read_bytes() + b"2,3,80,0,101,4\n")
            with self.assertRaisesRegex(ValueError, "line 6"):
                self.lookup(telemetry=[bad, self.csv[1]])

    def test_ambiguous_and_unknown_markers(self):
        with self.assertRaisesRegex(ValueError, "no marker"):
            self.lookup(3)
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.lookup(at=500)
        self.data["corners"].append(self.data["corners"][0])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            marker_index(self.data)

    def test_invalid_camera_definitions(self):
        for values in [dict(anchors=[[1, 100], [1, 200]]), dict(fps="25/0", start_ms=1),
                       dict(fps="25", start_ms=0, unavailable=[[1, 3], [2, 5]]),
                       dict(fps="25", start_ms=0, anchors=[[0, 0], [5, 200]])]:
            with self.assertRaises(ValueError):
                Track.parse(dict(frames=40, **values))

    def test_cli_blocks_incomplete_pair_before_opening_files(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "pair.mp4"
            r = subprocess.run([sys.executable, "onboard.py", "synthetic.json", "2", "T3", "A", "B",
                                "--video", "a.mp4", "b.mp4", "--output", str(out)], capture_output=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn(b"missing video", r.stderr)
            self.assertFalse(out.exists())


@unittest.skipUnless(shutil.which("ffmpeg"), "optional FFmpeg integration")
class RenderTests(unittest.TestCase):
    def test_each_output_frame_matches_both_source_clocks(self):
        data = json.loads(Path("synthetic.json").read_bytes())
        r, sources = locate(data, 1, "T3", ["A", "B"], 500, 200)
        with TemporaryDirectory() as tmp:
            files = [Path(tmp) / name for name in ("camera a.mp4", "camera b.mp4")]
            out = Path(tmp) / "pair.mp4"
            # Encode each frame number as a flat brightness value, opposite ramps.
            # A 24-level step separates adjacent frames even after lossy encoding.
            for i, (file, fps) in enumerate(zip(files, (25, 30))):
                raw = b"".join(bytes([220 - 24*(n % 9) if i else 20 + 24*(n % 9)]) * (64 * 36 * 3)
                               for n in range(45))
                subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                "-s", "64x36", "-framerate", str(fps), "-i", "pipe:0", "-c:v",
                                "libx264", "-pix_fmt", "yuv420p", str(file)], input=raw, check=True)
            self.assertEqual(render_pair(files, sources, *r["window_ms"], out), 30)
            raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(out),
                                           "-vf", "crop=2:720:318:0", "-pix_fmt", "gray",
                                           "-f", "rawvideo", "pipe:1"])
            self.assertEqual(len(raw), 30 * 1440)
            for i in range(30):
                self.assertAlmostEqual(raw[i * 1440 + 360], 20 + 24*(i % 9), delta=5)
                self.assertAlmostEqual(raw[i * 1440 + 1080], 220 - 24*((3 + 6*i//5) % 9), delta=5)
            with self.assertRaises(FileExistsError):
                render_pair(files, sources, *r["window_ms"], out)
            # A longer request than the actual input files must leave no partial output.
            missing = Path(tmp) / "short.mp4"
            with self.assertRaisesRegex(ValueError, "ended before frame"):
                render_pair(files, sources, -500, 1300, missing)
            self.assertFalse(missing.exists())
