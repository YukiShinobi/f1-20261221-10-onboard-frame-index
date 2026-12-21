"""Local media identity checks shared by indexing and rendering."""
from hashlib import sha256


def stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def fingerprint(path):
    if path.suffix.lower() != ".mp4" or not path.is_file():
        raise ValueError("expected a local MP4")
    before = stamp(path)
    digest = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    if before != stamp(path):
        raise ValueError("recording changed while hashing")
    return before, digest.hexdigest()
