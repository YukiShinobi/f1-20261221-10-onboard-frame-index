"""Build a corner index from an alignment sheet and local MP4 presentation times."""
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryFile

from clockmap import MAX_FRAMES, Track
from media import fingerprint, stamp
from onboard import marker_index, unique


def timeline(lines):
    pts = []
    base = duration = None
    for line in lines:
        kind, *parts = line.strip().split("|")
        fields = dict(part.split("=", 1) for part in parts if "=" in part)
        if kind == "frame":
            if len(pts) == MAX_FRAMES:
                raise ValueError("recording exceeds one million frames")
            try:
                pts.append(int(fields.get("pts", "")))
            except ValueError as exc:
                raise ValueError(f"missing presentation timestamp at frame {len(pts)}") from exc
            duration = fields.get("duration", fields.get("pkt_duration"))
        elif kind == "stream":
            if base is not None:
                raise ValueError("expected exactly one selected stream")
            base = fields.get("time_base")
    if not pts or not base:
        raise ValueError("missing video frames or stream time base")
    if not duration or not duration.isdecimal() or int(duration) <= 0:
        raise ValueError("missing positive final frame duration")
    return dict(frames=len(pts), pts=pts, time_base=base, end_pts=pts[-1] + int(duration))


def measure(path, alignment, hold):
    if not isinstance(alignment, dict) or alignment.keys() - {"start_ms", "anchors", "unavailable"}:
        raise ValueError("supply only camera alignment and optional unavailable ranges")
    before, digest = fingerprint(path)
    command = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
               "-select_streams", "v:0", "-show_entries",
               "stream=time_base:frame=pts,duration,pkt_duration", "-of", "compact=p=1:nk=0",
               str(path.resolve())]
    with TemporaryFile() as errors:
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=errors, text=True, encoding="utf-8") as process:
            try:
                result = timeline(process.stdout)
            except Exception:
                process.kill()
                raise
        if process.returncode or errors.tell():
            raise ValueError("FFprobe reported errors reading the recording")
    if stamp(path) != before:
        raise ValueError("recording changed during probe")
    result.update(alignment, source_sha256=digest, max_hold_ms=hold)
    Track.parse(result)
    return result


def build(sheet, cameras, hold):
    if not isinstance(sheet, dict) or not isinstance(sheet.get("cars"), dict):
        raise ValueError("expected a camera alignment sheet")
    paths = dict(cameras)
    if not paths or len(paths) != len(cameras) or paths.keys() != sheet["cars"].keys():
        raise ValueError("supply each camera exactly once")
    cars = {name: measure(Path(paths[name]), alignment, hold)
            for name, alignment in sheet["cars"].items()}
    index = dict(sheet, cars=cars)
    marker_index(index)
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sheet", type=Path)
    parser.add_argument("--camera", nargs=2, action="append", required=True, metavar=("CAR", "MP4"))
    parser.add_argument("--max-hold-ms", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        sheet = json.loads(args.sheet.read_bytes(), object_pairs_hook=unique)
        index = build(sheet, args.camera, args.max_hold_ms)
        with args.output.open("x", encoding="utf-8") as f:
            json.dump(index, f, separators=(",", ":"))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
