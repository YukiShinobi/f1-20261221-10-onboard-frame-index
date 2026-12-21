"""Frame identity and coverage in exact session milliseconds."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from fractions import Fraction
import re


def integer(x, label, low=0, high=10**12):
    if type(x) is not int or not low <= x <= high:
        raise ValueError(f"invalid {label}")
    return x


def pair(value):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("expected a pair")
    return value


def holes_for(data, count):
    holes = []
    if not isinstance(data.get("unavailable", []), list):
        raise ValueError("expected unavailable frame ranges")
    for span in data.get("unavailable", []):
        start, end = pair(span)
        integer(start, "gap start", holes[-1][1] if holes else 0, count - 1)
        integer(end, "gap end", start + 1, count)
        holes.append((start, end))
    return tuple(holes)


def anchors_for(data, count):
    first, last = pair(data["anchors"])
    a, t = pair(first)
    b, u = pair(last)
    integer(a, "first frame", 0, count - 1)
    integer(b, "second frame", a + 1, count - 1)
    integer(t, "first anchor", -(10**12))
    integer(u, "second anchor", t + 1)
    return a, t, b, u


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
        if "pts" in data:
            return TimestampTrack.parse(data, count)
        keys = data.keys() - {"frames", "unavailable"}
        if keys == {"fps", "start_ms"}:
            rate = data["fps"]
            if not isinstance(rate, str) or not re.fullmatch(r"[1-9]\d{0,7}(/[1-9]\d{0,7})?", rate):
                raise ValueError("fps must be a positive rational string")
            origin = Fraction(integer(data["start_ms"], "camera start", -(10**12)))
            period = 1000 / Fraction(rate)
        elif keys == {"anchors"}:
            a, t, b, u = anchors_for(data, count)
            period = Fraction(u - t, b - a)
            origin = t - a * period
        else:
            raise ValueError("supply fps and start_ms or two anchors")
        if not 1 <= 1000 / period <= 240:
            raise ValueError("effective rate must be between 1 and 240 fps")
        return cls(count, origin, period, holes_for(data, count))

    def stop(self, time):
        return -((self.origin - time) // self.period)

    def details(self):
        return dict(effective_fps=str(1000 / self.period))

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


MAX_FRAMES = 1_000_000


@dataclass(frozen=True)
class TimestampTrack:
    """Presentation order is also the decoder's frame numbering. Never sort PTS."""
    pts: tuple
    end_pts: int
    origin: Fraction
    ms_per_tick: Fraction
    hold: int
    holes: tuple
    source_sha256: str | None

    @classmethod
    def parse(cls, data, count):
        keys = data.keys() - {"frames", "unavailable", "pts", "end_pts", "time_base",
                              "max_hold_ms", "source_sha256"}
        pts = data["pts"]
        if not isinstance(pts, list) or count > MAX_FRAMES or count != len(pts):
            raise ValueError("expected one PTS per frame, up to one million frames")
        low = -(2**63)
        for i, tick in enumerate(pts):
            low = integer(tick, f"PTS for frame {i} (must increase)", low, 2**63-1) + 1
        end = integer(data.get("end_pts"), "exclusive end PTS", low, 2**63-1)
        base = data.get("time_base")
        if not isinstance(base, str) or not re.fullmatch(r"[1-9][0-9]{0,9}/[1-9][0-9]{0,9}", base):
            raise ValueError("expected a positive rational time_base in seconds")
        scale = 1000 * Fraction(base)
        if keys == {"start_ms"}:
            origin = Fraction(integer(data["start_ms"], "camera start", -(10**12)))
        elif keys == {"anchors"}:
            a, t, b, u = anchors_for(data, count)
            fitted = Fraction(u - t, pts[b] - pts[a])
            if abs(fitted / scale - 1) > Fraction(1, 20):
                raise ValueError("anchor clock differs from time_base by over 5%")
            scale = fitted
            origin = t - (pts[a] - pts[0]) * scale
        else:
            raise ValueError("use start_ms or two anchors with PTS, without fps")
        hold = integer(data.get("max_hold_ms"), "maximum frame hold", 1, 60000)
        digest = data.get("source_sha256")
        if "source_sha256" in data:
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("invalid source_sha256")
        return cls(tuple(pts), end, origin, scale, hold, holes_for(data, count), digest)

    def details(self):
        return dict(effective_fps=None, clock="pts", max_hold_ms=self.hold,
                    ms_per_tick=str(self.ms_per_tick), source_sha256=self.source_sha256)

    def tick(self, time):
        return self.pts[0] + (time - self.origin) / self.ms_per_tick

    def boundary(self, i):
        tick = self.end_pts if i == len(self.pts) else self.pts[i]
        return self.origin + (tick - self.pts[0]) * self.ms_per_tick

    def stop(self, time):
        return bisect_left(self.pts, self.tick(time))

    def frame(self, time):
        tick = self.tick(time)
        i = bisect_right(self.pts, tick) - 1
        if i < 0 or tick >= self.end_pts or time - self.boundary(i) >= self.hold:
            return None
        gap = bisect_right(self.holes, (i, len(self.pts))) - 1
        if gap >= 0 and i < self.holes[gap][1]:
            return None
        return i

    def missing(self, entry, start, end):
        # Only scan holds that overlap the requested half-open interval.
        n = len(self.pts)
        spans = [(start, self.origin - entry), (self.boundary(n) - entry, end)]
        spans.extend((self.boundary(a) - entry, self.boundary(b) - entry) for a, b in self.holes)
        for i in range(max(0, self.stop(entry + start) - 1), self.stop(entry + end)):
            left = self.boundary(i) + self.hold - entry
            right = self.boundary(i + 1) - entry
            if left < right:
                spans.append((left, right))
        gaps = []
        for a, b in sorted(spans):
            a, b = max(a, start), min(b, end)
            if a >= b:
                continue
            if gaps and gaps[-1][1] >= a:
                gaps[-1] = gaps[-1][0], max(gaps[-1][1], b)
            else:
                gaps.append((a, b))
        return gaps
