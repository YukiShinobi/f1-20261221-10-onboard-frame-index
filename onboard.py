"""Locate a pair of corner clips and compare observed driver inputs at entry."""
import argparse
import csv
from fractions import Fraction
import json
import math
from pathlib import Path

from clockmap import Track, integer
from render import render_pair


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


def observations(path, lap, track, entry, start, end, at, max_age, *, readings=None):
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
            if readings is not None:
                readings.append((offset, speed, pressure))
            if brake is None and pressure > 0:
                brake = dict(offset_ms=float(offset), frame=track.frame(entry + offset))
            if 0 <= at - offset <= max_age:
                sample = dict(age_ms=float(at - offset), speed_kph=speed, throttle_pct=gas,
                              brake_pct=pressure, gear=int(gear))
    return dict(at_cursor=sample, first_positive_brake=brake)


def locate(data, lap, corner, cars, before=0, after=0, at=0, telemetry=None, max_age=250, *,
           second_lap=None, samples=None):
    cameras, markers = marker_index(data)
    integer(before, "pre-roll")
    integer(after, "post-roll")
    integer(max_age, "maximum sample age")
    laps = [integer(lap, "lap", 1, 1000000),
            lap if second_lap is None else integer(second_lap, "second lap", 1, 1000000)]
    if len(cars) != 2 or (cars[0] == cars[1] and laps[0] == laps[1]):
        raise ValueError("select two different cars or laps")
    labels = cars if laps[0] == laps[1] else [f"{car}@{n}" for car, n in zip(cars, laps)]
    tracks = {}
    entries = {}
    durations = {}
    for label, car, n in zip(labels, cars, laps):
        key = (car, n, corner)
        if key not in markers:
            raise ValueError(f"no marker for {car}, lap {n}, {corner}")
        entry, exit_time = markers[key]
        tracks[label] = cameras[car]
        entries[label] = entry
        durations[label] = exit_time - entry
        if samples is not None:
            samples[label] = []

    start, end = -before, min(durations.values()) + after
    integer(at, "cursor offset", start, end - 1)
    gaps = []
    views = {}
    for i, car in enumerate(labels):
        track, entry = tracks[car], entries[car]
        missing = track.missing(entry, start, end)
        gaps.extend(missing)
        view = dict(entry_ms=entry, corner_ms=durations[car], **track.details(),
                    cursor_frame=track.frame(entry + at),
                    missing_ms=[[float(a), float(b)] for a, b in sorted(missing)])
        if telemetry:
            view["inputs"] = observations(telemetry[i], laps[i], track, entry, start, end, at, max_age,
                                          readings=samples[car] if samples is not None else None)
        views[car] = view

    spans = shared(start, end, gaps)
    edits = []
    for a, b in spans:
        ranges = {}
        for car in labels:
            track = tracks[car]
            first = track.frame(entries[car] + a)
            stop = track.stop(entries[car] + b)
            ranges[car] = [first, stop]
        edits.append(dict(offsets_ms=[float(a), float(b)], frames=ranges))
    report = dict(lap=lap, corner=corner, window_ms=[start, end], cursor_ms=at,
                  cars=views, complete=not gaps, common=edits)
    if laps[0] != laps[1]:
        report["second_lap"] = laps[1]
    return report, [(tracks[c], entries[c]) for c in labels]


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
    parser.add_argument("--second-lap", type=int, help="compare against another lap, even on the same camera")
    parser.add_argument("--before", type=int, default=0)
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--at", type=int, default=0, help="cursor relative to entry in ms")
    parser.add_argument("--telemetry", nargs=2, type=Path, help="replay CSVs in car order")
    parser.add_argument("--max-age", type=int, default=250)
    parser.add_argument("--video", nargs=2, type=Path, help="local MP4s in car order")
    parser.add_argument("--output", type=Path, help="new paired MP4")
    parser.add_argument("--review", type=Path, help="write an offline frame audit to a new HTML file")
    args = vars(parser.parse_args())
    review = args.pop("review")
    videos, target = args.pop("video"), args.pop("output")
    if bool(videos) != bool(target):
        parser.error("--video and --output are used together")
    if review and videos:
        parser.error("run the review separately from MP4 rendering")
    try:
        data = json.loads(args.pop("index").read_bytes(), object_pairs_hook=unique)
        samples = {} if review else None
        report, sources = locate(data, samples=samples, **args)
        if review:
            from review import write_review
            report["output_audit"] = write_review(review, report, sources, samples, args["max_age"])
        if videos:
            if not report["complete"]:
                raise ValueError("cannot render across missing video")
            report["frames_written"] = render_pair(videos, sources, *report["window_ms"], target)
        print(json.dumps(report, indent=2))
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
