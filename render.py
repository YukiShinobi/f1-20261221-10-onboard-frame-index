"""Optional offline FFmpeg adapter. Read only local MP4 files and emit silent pairs."""
from contextlib import ExitStack
from os import link
from pathlib import Path
from subprocess import PIPE, Popen
from tempfile import TemporaryDirectory

from media import fingerprint, stamp

WIDTH, HEIGHT, FPS = 640, 360, 25
FRAME_BYTES = WIDTH * HEIGHT * 3


def decoder(path, first, last):
    if not path.is_file() or path.suffix.lower() != ".mp4":
        raise ValueError("expected a local MP4")
    filters = (f"trim=start_frame={first}:end_frame={last+1},"
               f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
               f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1")
    return Popen(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
                  "-f", "mov", "-i", str(path.resolve()), "-map", "0:v:0", "-vf", filters,
                  "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
                 stdout=PIPE)


def encoder(path):
    return Popen(["ffmpeg", "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                  "-s", f"{WIDTH}x{2*HEIGHT}", "-framerate", str(FPS), "-i", "pipe:0",
                  "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                  "-map_metadata", "-1", "-n", str(path)], stdin=PIPE)


def render_pair(videos, sources, start, end, target):
    if end - start > 60000 or target.suffix.lower() != ".mp4":
        raise ValueError("use a new .mp4 and a window of at most 60 seconds")
    if target.exists():
        raise FileExistsError(f"refusing to replace {target}")
    if any(track.missing(entry, start, end) for track, entry in sources):
        raise ValueError("cannot render across missing video")
    checked = {}
    for path, (track, _) in zip(videos, sources):
        expected = getattr(track, "source_sha256", None)
        if expected is not None:
            checked[path], actual = fingerprint(path)
            if actual != expected:
                raise ValueError("recording differs from the indexed MP4")
    offsets = range(start, end, 1000 // FPS)
    indices = [[track.frame(entry + t) for t in offsets] for track, entry in sources]
    if any(None in seq for seq in indices):
        raise ValueError("missing source frames")
    with TemporaryDirectory(dir=target.parent) as tmp:
        result = Path(tmp) / "pair.mp4"
        with ExitStack() as stack:
            readers = [stack.enter_context(decoder(path, seq[0], seq[-1]))
                       for path, seq in zip(videos, indices)]
            writer = stack.enter_context(encoder(result))

            def stop_on_error(exc_type, exc_value, traceback):
                if exc_type:
                    for process in [*readers, writer]:
                        if process.poll() is None:
                            process.kill()

            stack.push(stop_on_error)
            previous = [seq[0] - 1 for seq in indices]
            buffers = [None, None]
            for pair in zip(*indices):
                for i, frame in enumerate(pair):
                    while previous[i] < frame:
                        buffers[i] = readers[i].stdout.read(FRAME_BYTES)
                        if len(buffers[i]) != FRAME_BYTES:
                            raise ValueError(f"camera {i+1} ended before frame {frame}")
                        previous[i] += 1
                writer.stdin.write(b"".join(buffers))
            writer.stdin.close()
        if any(p.returncode for p in [*readers, writer]):
            raise ValueError("FFmpeg failed to process the selected sources")
        if any(stamp(path) != before for path, before in checked.items()):
            raise ValueError("recording changed during render")
        # Publish the complete file atomically without replacing a concurrent output.
        link(result, target)
    return len(offsets)
