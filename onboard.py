"""Locate a pair of corner clips and compare observed driver inputs at entry."""
import argparse
import csv
from dataclasses import dataclass
from fractions import Fraction
import json
import math
from pathlib import Path
import re

from render import render_pair


def integer(x, label, low=0, high=10**12):
    if type(x) is not int or not low <= x <= high:
        raise ValueError(f"invalid {label}")
    return x


def pair(value):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("expected a pair")
    return value


@dataclass(frozen=True)
class Track:
    count: int
    origin: Fraction
    period: Fraction
    holes: tuple

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict):
            raise ValueError("expected camera metadata")
        count = integer(data.get("frames"), "frame count", 1)
        keys = data.keys() - {"frames", "unavailable"}
        if keys == {"fps", "start_ms"}:
            rate = data["fps"]
            if not isinstance(rate, str) or not re.fullmatch(r"[1-9]\d{0,7}(/[1-9]\d{0,7})?", rate):
                raise ValueError("fps must be a positive rational string")
            origin = Fraction(integer(data["start_ms"], "camera start", -(10**12)))
            period = 1000 / Fraction(rate)
        elif keys == {"anchors"}:
            first, last = pair(data["anchors"])
            a, t = pair(first)
            b, u = pair(last)
            integer(a, "first frame", 0, count - 1)
            integer(b, "second frame", a + 1, count - 1)
            integer(t, "first anchor", -(10**12))
            integer(u, "second anchor", t + 1)
            period = Fraction(u - t, b - a)
            origin = t - a * period
        else:
            raise ValueError("supply fps and start_ms or two anchors")
        if not 1 <= 1000 / period <= 240:
            raise ValueError("effective rate must be between 1 and 240 fps")
        holes = []
        if not isinstance(data.get("unavailable", []), list):
            raise ValueError("expected unavailable frame ranges")
        for span in data.get("unavailable", []):
            start, end = pair(span)
            integer(start, "gap start", holes[-1][1] if holes else 0, count - 1)
            integer(end, "gap end", start + 1, count)
            holes.append((start, end))
        return cls(count, origin, period, tuple(holes))

    def frame(self, time):
        index = (time - self.origin) // self.period
        if 0 <= index < self.count and not any(a <= index < b for a, b in self.holes):
            return index
        return None

    def missing(self, entry, start, end):
        def offset(frame):
            return self.origin + frame * self.period - entry
        gaps = [(start, offset(0)), (offset(self.count), end)]
        gaps.extend((offset(a), offset(b)) for a, b in self.holes)
        return [(max(a, start), min(b, end)) for a, b in gaps if max(a, start) < min(b, end)]


def shared(start, end, gaps):
    spans = []
    cursor = start
    for a, b in sorted(gaps):
        if a > cursor:
            spans.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < end:
        spans.append((cursor, end))
    return spans


def marker_index(data):
    if (not isinstance(data, dict) or not isinstance(data.get("cars"), dict)
            or not isinstance(data.get("corners"), list)):
        raise ValueError("expected cars and corners")
    tracks = {k: Track.parse(v) for k, v in data["cars"].items()}
    markers = {}
    for m in data["corners"]:
        if not isinstance(m, dict) or set(m) != {"car", "lap", "corner", "entry_ms", "exit_ms"}:
            raise ValueError("invalid marker fields")
        lap = integer(m["lap"], "lap", 1, 1000000)
        if not all(isinstance(m[k], str) and m[k].strip() for k in ("car", "corner")):
            raise ValueError("invalid car or corner")
        key = (m["car"], lap, m["corner"])
        if key in markers or m["car"] not in tracks:
            raise ValueError("duplicate marker or unknown car")
        entry = integer(m["entry_ms"], "entry")
        markers[key] = (entry, integer(m["exit_ms"], "exit", entry + 1))
    return tracks, markers


def observations(path, lap, track, entry, start, end, at, max_age):
    """Read a replay CSV on this car's session clock, with no interpolation."""
    last_time, last_lap = -1, 0
    sample = brake = None
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, strict=True)
        if next(reader, []) != ["lap", "elapsed_s", "speed_kph", "throttle_pct", "brake_pct", "gear"]:
            raise ValueError("expected the six replay CSV columns")
        for row in reader:
            try:
                if len(row) != 6 or any(not v.isascii() or "_" in v for v in row):
                    raise ValueError
                n, t, speed, gas, pressure, gear = map(float, row)
                if not (all(map(math.isfinite, (n, t, speed, gas, pressure, gear)))
                        and n.is_integer() and max(last_lap, 1) <= n <= 1000000
                        and 0 <= t <= 1e9 and t > last_time and 0 <= speed <= 2000
                        and 0 <= gas <= 100 and 0 <= pressure <= 100
                        and gear.is_integer() and 0 <= gear <= 8):
                    raise ValueError
            except ValueError as exc:
                raise ValueError(f"invalid reading on line {reader.line_num}") from exc
            last_time, last_lap = t, n
            offset = Fraction(str(t)) * 1000 - entry
            if n != lap or not start <= offset < end:
                continue
            if brake is None and pressure > 0:
                brake = dict(offset_ms=float(offset), frame=track.frame(entry + offset))
            if 0 <= at - offset <= max_age:
                sample = dict(age_ms=float(at - offset), speed_kph=speed, throttle_pct=gas,
                              brake_pct=pressure, gear=int(gear))
    return dict(at_cursor=sample, first_positive_brake=brake)


def locate(data, lap, corner, cars, before=0, after=0, at=0, telemetry=None, max_age=250):
    tracks, markers = marker_index(data)
    integer(before, "pre-roll")
    integer(after, "post-roll")
    integer(max_age, "maximum sample age")
    if len(cars) != 2 or cars[0] == cars[1]:
        raise ValueError("select two different cars")
    entries = {}
    durations = {}
    for car in cars:
        key = (car, lap, corner)
        if key not in markers:
            raise ValueError(f"no marker for {car}, lap {lap}, {corner}")
        entry, exit_time = markers[key]
        entries[car] = entry
        durations[car] = exit_time - entry

    start, end = -before, min(durations.values()) + after
    integer(at, "cursor offset", start, end - 1)
    gaps = []
    views = {}
    for i, car in enumerate(cars):
        track, entry = tracks[car], entries[car]
        missing = track.missing(entry, start, end)
        gaps.extend(missing)
        view = dict(entry_ms=entry, corner_ms=durations[car], effective_fps=str(1000 / track.period),
                    cursor_frame=track.frame(entry + at),
                    missing_ms=[[float(a), float(b)] for a, b in sorted(missing)])
        if telemetry:
            view["inputs"] = observations(telemetry[i], lap, track, entry, start, end, at, max_age)
        views[car] = view

    spans = shared(start, end, gaps)
    edits = []
    for a, b in spans:
        ranges = {}
        for car in cars:
            track = tracks[car]
            first = track.frame(entries[car] + a)
            stop = math.ceil((entries[car] + b - track.origin) / track.period)
            ranges[car] = [first, stop]
        edits.append(dict(offsets_ms=[float(a), float(b)], frames=ranges))
    report = dict(lap=lap, corner=corner, window_ms=[start, end], cursor_ms=at,
                  cars=views, complete=not gaps, common=edits)
    return report, [(tracks[c], entries[c]) for c in cars]


def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate JSON key")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("lap", type=int)
    parser.add_argument("corner")
    parser.add_argument("cars", nargs=2)
    parser.add_argument("--before", type=int, default=0)
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--at", type=int, default=0, help="cursor relative to entry in ms")
    parser.add_argument("--telemetry", nargs=2, type=Path, help="replay CSVs in car order")
    parser.add_argument("--max-age", type=int, default=250)
    parser.add_argument("--video", nargs=2, type=Path, help="local MP4s in car order")
    parser.add_argument("--output", type=Path, help="new paired MP4")
    args = vars(parser.parse_args())
    videos, target = args.pop("video"), args.pop("output")
    if bool(videos) != bool(target):
        parser.error("--video and --output are used together")
    try:
        data = json.loads(args.pop("index").read_bytes(), object_pairs_hook=unique)
        report, sources = locate(data, **args)
        if videos:
            if not report["complete"]:
                raise ValueError("cannot render across missing video")
            report["frames_written"] = render_pair(videos, sources, *report["window_ms"], target)
        print(json.dumps(report, indent=2))
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
