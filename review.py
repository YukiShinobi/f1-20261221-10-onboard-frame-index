"""Offline review at output instants, with extra stops for off-grid observations."""
from bisect import bisect_right
import json
from pathlib import Path

from clockmap import TimestampTrack, Track
from render import FPS


def uniform(track):
    if isinstance(track, TimestampTrack):
        n = len(track.pts)
        return Track(n, track.origin, (track.boundary(n) - track.origin) / n, track.holes)
    return track


def classify(actual, estimate):
    if actual is None:
        return "gap" if estimate is None else "unsupported"
    if estimate is None:
        return "omitted"
    return "match" if actual == estimate else "wrong"


def reading(rows, offset, max_age):
    i = bisect_right(rows, offset, key=lambda row: row[0]) - 1
    if i < 0 or offset - rows[i][0] > max_age:
        return None
    time, speed, pressure = rows[i]
    return dict(age=float(offset - time), speed=speed, brake=pressure)


def audit(report, sources, samples, max_age):
    start, end = report["window_ms"]
    if end - start > 60000:
        raise ValueError("review at most 60 seconds")
    grid = set(range(start, end, 1000 // FPS))
    stops = grid | {0, report["cursor_ms"]}
    brakes = {}
    for car, rows in samples.items():
        first = next((t for t, _, pressure in rows if pressure > 0), None)
        if first is not None:
            brakes[car] = first
            stops.add(first)

    offsets = sorted(stops)
    cameras = []
    summary = {}
    for car, (track, entry) in zip(report["cars"], sources):
        baseline = uniform(track)
        counts = dict(match=0, wrong=0, unsupported=0, omitted=0, gap=0)
        points = []
        for t in offsets:
            actual = track.frame(entry + t)
            estimate = baseline.frame(entry + t)
            kind = classify(actual, estimate)
            if t in grid:
                counts[kind] += 1
            points.append(dict(actual=actual, estimate=estimate, kind=kind,
                               sample=reading(samples[car], t, max_age)))
        brake = None
        if car in brakes:
            i = offsets.index(brakes[car])
            frame = points[i]["actual"]
            # An image can be present in the raw file but skipped by a 25 Hz export.
            seen = [t for t, p in zip(offsets, points) if t in grid and p["actual"] == frame]
            brake = dict(stop=i, offset_ms=float(brakes[car]), frame=frame,
                         on_grid=frame is not None and bool(seen))
        cameras.append(dict(name=car, points=points, brake=brake,
                            gaps=report["cars"][car]["missing_ms"]))
        summary[car] = dict(counts, first_brake=brake)
    return dict(corner=report["corner"], lap=report["lap"], second_lap=report.get("second_lap"),
                window=[start, end],
                cursor=offsets.index(report["cursor_ms"]), entry=offsets.index(0),
                offsets=list(map(float, offsets)), grid=[i for i, t in enumerate(offsets) if t in grid],
                cameras=cameras, max_age=max_age, complete=report["complete"],
                summary=dict(instants=len(grid), cameras=summary))


def write_review(path, report, sources, samples, max_age):
    if path.suffix.lower() != ".html":
        raise ValueError("use a new .html for the review")
    data = audit(report, sources, samples, max_age)
    template = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    with path.open("x", encoding="utf-8") as f:
        f.write(template.replace("/*AUDIT*/", payload))
    return data["summary"]
