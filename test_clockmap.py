from fractions import Fraction
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from clockmap import Track
from onboard import locate
from probe import build, timeline
from render import render_pair


def camera(**updates):
    return dict(dict(frames=4, start_ms=0, pts=[-30, 0, 100, 110], end_pts=150,
                     time_base="1/1000", max_hold_ms=50), **updates)


class ClockTests(unittest.TestCase):
    def test_fractional_absolute_pts_and_exclusive_end(self):
        first = 2**55
        t = Track.parse(camera(pts=[first+i for i in (0, 3003, 7500, 9000)],
                               end_pts=first+12000, time_base="1/90000", start_ms=-100))
        edge = Fraction(3003, 90) - 100
        self.assertEqual(t.frame(edge - Fraction(1, 90000)), 0)
        self.assertEqual(t.frame(edge), 1)
        self.assertEqual(t.stop(edge), 1)
        self.assertIsNone(t.frame(Fraction(100, 3)))

    def test_nonzero_anchors_use_tick_distance_and_reject_clock_mixups(self):
        data = camera(anchors=[[1, 100], [2, 201]], max_hold_ms=110)
        del data["start_ms"]
        t = Track.parse(data)
        self.assertEqual(t.ms_per_tick, Fraction(101, 100))
        self.assertEqual([t.frame(x) for x in (99, 100, 200, 201)], [0, 1, 1, 2])
        data["anchors"][1][1] = 206
        with self.assertRaisesRegex(ValueError, "5%"):
            Track.parse(data)

    def test_bad_streams_are_not_sorted_or_repaired(self):
        for patch in [dict(pts=[0, 2, 2, 3]), dict(pts=[1, 3, 2, 4]), dict(pts=[0, True, 2, 3]),
                      dict(frames=5), dict(end_pts=110), dict(max_hold_ms=0), dict(time_base="0/1"),
                      dict(time_base="1/0"), dict(fps="25"), dict(source_sha256=None)]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                Track.parse(camera(**patch))

    def test_hold_and_holes_coalesce_including_last_frame(self):
        t = Track.parse(camera(unavailable=[[2, 3]], end_pts=230))
        self.assertEqual(t.missing(0, -10, 300), [(-10, 0), (80, 140), (190, 300)])
        self.assertEqual([t.frame(x) for x in (79, 80, 130, 140, 189, 190)], [1,None,None,3,3,None])

    def test_mixed_clocks_clip_spans_on_fractional_boundaries(self):
        data = json.loads(Path("alignment.json").read_bytes())
        data["cars"]["A"] = camera(start_ms=500, time_base="1/1500")
        data["cars"]["B"] = dict(frames=10, start_ms=700, fps="25")
        report, _ = locate(data, 1, "T3", ["A", "B"], at=70)
        self.assertIsNone(report["cars"]["A"]["cursor_frame"])
        self.assertEqual([c["frames"] for c in report["common"]],
                         [dict(A=[0, 2], B=[0, 2]), dict(A=[2, 4], B=[2, 3])])

    def test_even_subgrid_gaps_block_direct_render(self):
        t = Track.parse(camera(pts=[0, 35, 76, 116], max_hold_ms=40))
        self.assertTrue(all(t.frame(i) is not None for i in range(0, 120, 40)))
        with TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "missing video"):
            render_pair([], [(t, 0), (t, 0)], 0, 120, Path(tmp)/"out.mp4")

    def test_against_independent_painted_intervals(self):
        rng = random.Random(405)
        for _ in range(200):
            ticks = sorted(rng.sample(range(0, 400), 16))
            hold = rng.randint(5, 90)
            blank = rng.randrange(16)
            t = Track.parse(camera(frames=16, pts=ticks, end_pts=400, start_ms=ticks[0],
                                   max_hold_ms=hold, unavailable=[[blank, blank+1]]))
            expected = [None]*405
            for i, (lo, hi) in enumerate(zip(ticks, ticks[1:]+[400])):
                if i != blank:
                    for x in range(lo, min(hi, lo+hold)):
                        expected[x] = i
            self.assertEqual([t.frame(x) for x in range(405)], expected)
            gaps = [x for a,b in t.missing(5, -5, 400) for x in range(int(a)+5, int(b)+5)]
            self.assertEqual(gaps, [j for j,n in enumerate(expected) if n is None])

    def test_ffprobe_requires_pts_and_final_duration(self):
        for line in ["frame|pts=N/A|duration=3", "frame|pts=7", "frame|pts=7|duration=0"]:
            with self.assertRaises(ValueError):
                timeline([line, "stream|time_base=1/1000"])
        old = timeline(["frame|pts=-7|pkt_duration=20|", "stream|time_base=1/1000"])
        self.assertEqual(old["end_pts"], 13)

    def test_duplicate_camera_refused_before_probe(self):
        with self.assertRaisesRegex(ValueError, "exactly once"):
            build({"cars": {"A": {}}}, [("A", "a.mp4"), ("A", "b.mp4")], 80)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg integration")
class VideoTests(unittest.TestCase):
    def test_probe_bind_render_decode_both_panels(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b, index, out = [root/name for name in ("A clip.mp4", "B.mp4", "index.json", "pair.mp4")]
            for number, path in enumerate((a,b)):
                # A alternates 60 and 20 ms. B is uniform. Separate brightness ramps.
                ramp = bytes(20+24*(i%9) if not number else 220-24*(i%9) for i in range(40))
                pixels = b"".join(bytes([level]) * (64*36*3) for level in ramp)
                pts = "2*N+mod(N,2)" if not number else "2*N"
                subprocess.run(["ffmpeg","-v","error","-f","rawvideo","-pix_fmt","rgb24","-s","64x36",
                                "-framerate","50","-i","pipe:0","-vf",f"setpts='{pts}'",
                                "-fps_mode","passthrough","-video_track_timescale","1000","-c:v","libx264",
                                "-bf","0","-pix_fmt","yuv420p",str(path)],input=pixels,check=True)
            probe = [sys.executable, "probe.py", "alignment.json", "--camera", "B", str(b),
                     "--camera", "A", str(a), "--max-hold-ms", "80", "--output", str(index)]
            subprocess.run(probe, check=True)
            data = json.loads(index.read_bytes())
            self.assertEqual(data["cars"]["A"]["pts"][:5], [0,60,80,140,160])
            self.assertNotIn(str(root), index.read_text())
            report, sources = locate(data, 1, "T3", ["A","B"], before=500, after=100)
            with self.assertRaisesRegex(ValueError, "differs"):
                render_pair([b,a], sources, *report["window_ms"], out)
            self.assertFalse(out.exists())
            run = subprocess.check_output([sys.executable, "onboard.py", str(index), "1", "T3", "A","B",
                                           "--before","500","--after","100","--video",str(a),str(b),
                                           "--output", str(out)])
            self.assertEqual(json.loads(run)["frames_written"], 28)
            raw = subprocess.check_output(["ffmpeg","-v","error","-i",str(out),"-vf","crop=2:720:318:0",
                                           "-pix_fmt","gray","-f","rawvideo","pipe:1"])
            self.assertEqual(len(raw), 28*1440)
            for j in range(28):
                # At output instant 40*j, A still shows the even frame of its 80 ms pair.
                self.assertAlmostEqual(raw[j*1440+360], 20 + 24*((j-j%2)%9), delta=5)
                self.assertAlmostEqual(raw[j*1440+1080], 220 - 24*((j+2)%9), delta=5)
