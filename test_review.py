import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from onboard import locate
from review import audit, write_review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path("synthetic-vfr.json").read_bytes())
        self.samples = dict(A=[], B=[])
        self.csv = [Path("car-a.csv"), Path("car-b.csv")]

    def review(self, **kwargs):
        report, sources = locate(self.data, 1, "T3", ["A", "B"], telemetry=self.csv,
                                 samples=self.samples, **kwargs)
        return audit(report, sources, self.samples, kwargs.get("max_age", 250))

    def test_output_audit_matches_hand_timed_schedule(self):
        d = self.review(before=500, after=100)
        self.assertEqual(len(d["grid"]), 28)
        # Compare with a direct interval scan over the published schedule.
        for car, shift, count in [("A", 0, 30), ("B", 100, 26)]:
            wrong = unsupported = 0
            for tick in range(shift, shift+1100, 40):
                expected = max(i for i, t in enumerate(self.data["cars"][car]["pts"]) if t <= tick)
                if car == "B" and 560 <= tick < 680:
                    unsupported += 1
                elif expected != tick*count//1200:
                    wrong += 1
            c = d["summary"]["cameras"][car]
            self.assertEqual((c["wrong"], c["unsupported"]), (wrong, unsupported))
        self.assertEqual([c["points"][d["entry"]]["actual"] for c in d["cameras"]], [8, None])
        self.assertEqual(d["cameras"][1]["points"][d["entry"]]["estimate"], 13)

    def test_off_grid_brake_jump_does_not_inflate_counts(self):
        d = self.review(before=490, max_age=99)
        b = d["cameras"][1]
        j = b["brake"]["stop"]
        self.assertNotIn(j, d["grid"])
        self.assertEqual(b["points"][j]["sample"]["brake"], 55)
        self.assertIsNone(b["points"][d["entry"]]["sample"])
        self.assertEqual(d["summary"]["instants"], 25)

    def test_distinguish_skipped_image_from_no_image(self):
        self.data["cars"]["A"]["pts"][8:10] = [499, 505]
        self.data["cars"]["B"]["unavailable"] = [[12, 13]]
        a, b = self.review(before=500)["cameras"]
        self.assertEqual(a["brake"]["frame"], 8)
        self.assertFalse(a["brake"]["on_grid"])
        self.assertIsNone(b["brake"]["frame"])
        self.assertFalse(b["brake"]["on_grid"])

    def test_constant_rate_baseline_and_no_measurements(self):
        self.data = json.loads(Path("synthetic.json").read_bytes())
        self.csv = None
        d = self.review()
        for c in d["cameras"]:
            self.assertIsNone(c["brake"])
            self.assertTrue(all(r["kind"] == "match" for r in c["points"]))

    def test_same_camera_different_laps_keep_separate_clocks(self):
        data = json.loads(Path("synthetic.json").read_bytes())
        samples = {}
        report, sources = locate(data, 1, "T3", ["A", "A"], second_lap=2,
                                 telemetry=[self.csv[0]]*2, samples=samples)
        self.assertEqual(report["second_lap"], 2)
        self.assertEqual(report["common"][0]["frames"], {"A@1": [12,25], "A@2": [62,75]})
        result = audit(report, sources, samples, 250)
        self.assertEqual([c["points"][0]["sample"]["speed"] for c in result["cameras"]], [162,158])
        with self.assertRaisesRegex(ValueError, "different"):
            locate(data, 1, "T3", ["A","A"], second_lap=1)
        with self.assertRaisesRegex(ValueError, "lap 3"):
            locate(data, 1, "T3", ["A","A"], second_lap=3)

    def test_cli_embeds_data_as_text_and_refuses_replacement(self):
        with TemporaryDirectory() as tmp:
            index = Path(tmp)/"sheet.json"
            target = Path(tmp)/"view.html"
            label = "</script><script>alert(1)</script>"
            for marker in self.data["corners"]:
                marker["corner"] = label
            index.write_text(json.dumps(self.data))
            command = [sys.executable, "onboard.py", str(index), "1", label, "A", "B",
                       "--review", str(target)]
            result = json.loads(subprocess.check_output(command))
            self.assertEqual(result["output_audit"]["instants"], 13)
            raw = target.read_text(encoding="utf-8")
            self.assertNotIn(label, raw)
            self.assertIn(r"\u003c/script>", raw)
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)
            self.assertEqual(target.read_text(encoding="utf-8"), raw)

    def test_review_rejects_overlong_windows_before_building_grid(self):
        report, sources = locate(self.data, 1, "T3", ["A","B"], after=60000)
        with TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "60 seconds"):
            write_review(Path(tmp)/"large.html", report, sources, self.samples, 100)
