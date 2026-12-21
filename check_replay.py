"""End-to-end rehearsal using the Live telemetry system's synthetic session."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def check(replay):
    sys.path.insert(0, str(replay.resolve()))
    from recording import Recording

    rows = Recording.load()
    with TemporaryDirectory() as tmp:
        csv = Path(tmp) / "session.csv"
        index = Path(tmp) / "index.json"
        html = Path(tmp) / "pair.html"
        csv.write_bytes(rows.data)
        assert Recording.load(csv).rows == rows.rows
        # An imaginary camera alternating 60/20 ms. Both laps use this same file.
        pts = [40*i+20*(i%2) for i in range(3100)]
        camera = dict(frames=len(pts), pts=pts, start_ms=0, time_base="1/1000",
                      end_pts=124000, max_hold_ms=80)
        corners = [dict(car="demo", lap=i, corner="T2", entry_ms=t, exit_ms=t+3000)
                   for i, t in [(1, 17000), (2, 78000)]]
        index.write_text(json.dumps(dict(cars=dict(demo=camera), corners=corners)))
        args = [sys.executable, "onboard.py", str(index), "1", "T2", "demo", "demo",
                "--second-lap", "2", "--before", "6000", "--telemetry", str(csv), str(csv),
                "--review", str(html)]
        result = json.loads(subprocess.check_output(args))
        assert result["complete"] and result["output_audit"]["instants"] == 225
        for i, (time, speed, expected) in enumerate([(17, 91, 424), (78, 98.9, 1950)], 1):
            data = result["cars"][f"demo@{i}"]
            actual = data["inputs"]["at_cursor"]
            original = next(r for r in rows.rows if r["elapsed_s"] == time)
            assert original["lap"] == i and original["speed_kph"] == actual["speed_kph"] == speed
            assert data["cursor_frame"] == expected
            assert f"demo@{i}" in html.read_text(encoding="utf-8")
            print(f"Lap {i} at {time}s, {speed} km/h, frame {expected}")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
