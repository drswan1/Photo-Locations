"""ExifTool wrapper of the Photo Locations API: read capture times/locations, write locations.

Everything here works on local files (temporary copies); server.py moves the bytes to and
from OpenCloud. Only file names chosen by server.py are passed to exiftool.
"""

import json
import math
import os
import re
import secrets
import selectors
import subprocess
import threading
import time

EXIFTOOL = "exiftool"

# File types we read. Everything ExifTool can parse works, this list only decides which
# files the web app sends (by extension) and how the type is named in the UI.
PHOTO_EXTS = {
    "jpg", "jpeg", "jpe", "heic", "heif", "hif", "avif", "png", "webp", "tif", "tiff", "jxl",
    "dng", "arw", "sr2", "srf", "cr2", "cr3", "crw", "nef", "nrw", "orf", "rw2", "raf", "pef",
    "srw", "x3f", "erf", "mos", "mrw", "3fr", "iiq", "gpr",
}
VIDEO_EXTS = {"mp4", "mov", "m4v", "3gp", "3g2", "qt", "insv", "lrv"}
# ExifTool can write GPS tags into these (exiftool -listwf minus formats without GPS support).
WRITABLE_EXTS = {
    "jpg", "jpeg", "jpe", "heic", "heif", "hif", "avif", "png", "webp", "tif", "tiff", "jxl",
    "dng", "arw", "sr2", "cr2", "cr3", "crw", "nef", "nrw", "orf", "rw2", "raf", "pef", "srw",
    "x3f", "erf", "mos", "mrw", "iiq", "gpr",
    "mp4", "mov", "m4v", "3gp", "3g2", "qt", "insv", "lrv",
}

READ_TAGS = [
    "-EXIF:DateTimeOriginal", "-EXIF:CreateDate", "-EXIF:OffsetTimeOriginal", "-EXIF:OffsetTime",
    "-EXIF:OffsetTimeDigitized", "-XMP:DateTimeOriginal", "-XMP:DateCreated", "-XMP:CreateDate",
    "-QuickTime:CreationDate", "-QuickTime:CreateDate", "-XML:CreationDateValue",
    "-Composite:GPSLatitude", "-Composite:GPSLongitude", "-XMP:GPSLatitude", "-XMP:GPSLongitude",
    "-QuickTime:GPSCoordinates", "-File:FileType", "-File:MIMEType", "-Error",
]

# Candidate capture times, best first. "local" values are the wall-clock time the camera
# recorded (EXIF semantics), "utc" values are UTC by specification (QuickTime CreateDate) and
# are converted to the viewer's time zone by the web app.
DATE_KEYS = [
    ("EXIF:DateTimeOriginal", "local"),
    ("XMP:DateTimeOriginal", "local"),
    ("EXIF:CreateDate", "local"),
    ("XMP:DateCreated", "local"),
    ("XMP:CreateDate", "local"),
    ("QuickTime:CreationDate", "local"),  # Apple Keys:CreationDate, local time with offset
    ("XML:CreationDateValue", "local"),  # Sony XAVC videos, local time with offset
    ("QuickTime:CreateDate", "utc"),
]

_DATE_RE = re.compile(
    r"^(\d{4})[:-](\d{2})[:-](\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?$"
)


class ExifToolError(Exception):
    pass


def ext_of(name):
    """Lower-case extension of a file name, restricted to [a-z0-9] (used in temp file names)."""
    ext = name.rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower() if "." in name.rsplit("/", 1)[-1] else ""
    return ext if re.fullmatch(r"[a-z0-9]{1,6}", ext) else "bin"


def _first(value):
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _offset(value):
    value = _first(value)
    if value is None:
        return None
    value = str(value).strip()
    if value == "Z":
        return "+00:00"
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", value)
    if not m or int(m.group(2)) > 14 or int(m.group(3)) > 59:
        return None
    return f"{m.group(1)}{m.group(2)}:{m.group(3)}"


def parse_date(value):
    """'2024:07:20 11:09:31+01:00' -> ('2024-07-20T11:09:31', '+01:00'); None if unusable."""
    value = _first(value)
    if value is None:
        return None
    m = _DATE_RE.match(str(value).strip())
    if not m:
        return None
    y, mo, d, h, mi, s, tz = m.groups()
    s = s or "00"
    try:
        year, month, day = int(y), int(mo), int(d)
        hour, minute, second = int(h), int(mi), int(s)
    except ValueError:
        return None
    if not (1800 <= year <= 2200 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    if hour > 23 or minute > 59 or second > 60:
        return None
    return f"{y}-{mo}-{d}T{h}:{mi}:{s}", _offset(tz)


def pick_taken(rec):
    for key, kind in DATE_KEYS:
        parsed = parse_date(rec.get(key))
        if not parsed:
            continue
        local, offset = parsed
        if kind == "local" and offset is None and key.startswith("EXIF:"):
            other = "EXIF:OffsetTimeOriginal" if key == "EXIF:DateTimeOriginal" else "EXIF:OffsetTimeDigitized"
            offset = _offset(rec.get(other)) or _offset(rec.get("EXIF:OffsetTime"))
        return {"taken": local, "offset": offset, "utc": kind == "utc", "source": key}
    return None


def _coord(value, limit):
    value = _first(value)
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or abs(f) > limit:
        return None
    return f


def pick_gps(rec):
    """Signed decimal degrees of the file's location, or None. (0, 0) counts as no location."""
    candidates = [(rec.get("Composite:GPSLatitude"), rec.get("Composite:GPSLongitude"))]
    coords = _first(rec.get("QuickTime:GPSCoordinates"))
    if coords is not None:
        parts = str(coords).replace(",", " ").split()
        if len(parts) >= 2:
            candidates.append((parts[0], parts[1]))
    candidates.append((rec.get("XMP:GPSLatitude"), rec.get("XMP:GPSLongitude")))
    for lat, lon in candidates:
        lat, lon = _coord(lat, 90), _coord(lon, 180)
        if lat is None or lon is None or (lat == 0 and lon == 0):
            continue
        return {"lat": round(lat, 7), "lon": round(lon, 7)}
    return None


def summarize(rec):
    """The part of an exiftool record the web app needs."""
    out = {"taken": None, "offset": None, "utc": False, "takenSource": None, "location": None}
    taken = pick_taken(rec)
    if taken:
        out.update(taken=taken["taken"], offset=taken["offset"], utc=taken["utc"], takenSource=taken["source"])
    out["location"] = pick_gps(rec)
    file_type = _first(rec.get("File:FileType"))
    if file_type:
        out["fileType"] = str(file_type)
    error = _first(rec.get("ExifTool:Error"))
    if error and not taken and not out["location"]:
        out["error"] = str(error)
    return out


class _Result:
    """What one exiftool command printed (like subprocess.CompletedProcess)."""

    def __init__(self, stdout, stderr):
        self.stdout, self.stderr = stdout, stderr
        # exiftool exits with 1 when it printed an error; -stay_open has no exit codes
        self.returncode = 1 if re.search(rb"(?m)^Error", stderr) else 0


class _ExifTool:
    """One `exiftool -stay_open True -@ -` process. Starting exiftool (Perl) takes 0.1-0.2 s, more
    than processing a photo, so commands go to processes that keep running. One thread at a time."""

    def __init__(self):
        self.proc = subprocess.Popen([EXIFTOOL, "-stay_open", "True", "-@", "-"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for pipe in (self.proc.stdout, self.proc.stderr):
            os.set_blocking(pipe.fileno(), False)
        self.seq = 0
        self.broken = False
        self.used = time.monotonic()

    def execute(self, args, timeout):
        if any("\n" in a for a in args):
            raise ExifToolError("exiftool arguments must not contain line breaks")
        # a random number per command: file contents can't fake the end of a command's output
        self.seq = 100_000_000 + secrets.randbelow(900_000_000)
        marker = f"{{ready{self.seq}}}\n".encode()
        # -echo4 writes the marker to stderr when the command is done; stdout gets it from -executeN
        cmd = "\n".join([*args, "-echo4", marker.decode().strip(), f"-execute{self.seq}"]) + "\n"
        bufs = {self.proc.stdout: bytearray(), self.proc.stderr: bytearray()}
        done = set()
        deadline = time.monotonic() + timeout
        try:
            self.proc.stdin.write(cmd.encode("utf-8"))
            self.proc.stdin.flush()
            with selectors.DefaultSelector() as sel:
                for pipe in bufs:
                    sel.register(pipe, selectors.EVENT_READ)
                while len(done) < 2:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise ExifToolError(f"exiftool timed out after {timeout}s")
                    for key, _ in sel.select(left):
                        chunk = os.read(key.fileobj.fileno(), 1 << 16)
                        if not chunk:
                            raise ExifToolError("exiftool stopped unexpectedly")
                        buf = bufs[key.fileobj]
                        buf += chunk
                        if buf.endswith(marker):
                            done.add(key.fileobj)
                            sel.unregister(key.fileobj)
        except BaseException:
            self.close()
            raise
        self.used = time.monotonic()
        return _Result(bytes(bufs[self.proc.stdout][: -len(marker)]), bytes(bufs[self.proc.stderr][: -len(marker)]))

    def close(self):
        self.broken = True
        try:
            self.proc.kill()
            self.proc.wait(5)
        except Exception:  # noqa: BLE001
            pass


class _Pool:
    """Up to `size` exiftool processes, started when needed; idle ones end after IDLE_SECONDS."""

    IDLE_SECONDS = 600

    def __init__(self, size):
        self.size = max(1, size)
        self.idle = []  # most recently used last
        self.count = 0
        self.cv = threading.Condition()
        threading.Thread(target=self._reap, name="exiftool-reaper", daemon=True).start()

    def _reap(self):
        while True:
            time.sleep(60)
            with self.cv:
                stale = [e for e in self.idle if time.monotonic() - e.used > self.IDLE_SECONDS]
                self.idle = [e for e in self.idle if e not in stale]
                self.count -= len(stale)
            for e in stale:
                e.close()

    def run(self, args, timeout):
        with self.cv:
            while not self.idle and self.count >= self.size:
                self.cv.wait()
            et = self.idle.pop() if self.idle else None
            if et is None:
                self.count += 1
        try:
            if et is None:
                et = _ExifTool()
            return et.execute(args, timeout)
        finally:
            with self.cv:
                if et is not None and not et.broken:
                    self.idle.append(et)
                else:
                    self.count -= 1
                self.cv.notify()


_pool = None
_pool_lock = threading.Lock()


def set_processes(n):
    """How many exiftool processes may run at once (call before the first command)."""
    global _pool
    with _pool_lock:
        _pool = _Pool(n)


def _files(paths):
    """File arguments. exiftool reads its commands as lines from stdin (-stay_open), where "--"
    would turn the -execute that ends a command into a file name. Absolute paths can't be
    mistaken for options or comments, so they need no "--"."""
    paths = list(paths)
    for p in paths:
        if not p.startswith("/") or "\n" in p:
            raise ExifToolError(f"not an absolute path: {p!r}")
    return paths


def _run(args, timeout):
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = _Pool(4)
    return _pool.run(args, timeout)


def read(paths, timeout=300, with_hash=False):
    """exiftool records for paths, keyed by path. Files exiftool cannot read get {}.
    with_hash: also compute ImageDataHash (see image_hash), returned as rec["ImageDataHash"]."""
    if not paths:
        return {}
    args = ["-j", "-n", "-G0", "-m", "-q", "-q", "-api", "LargeFileSupport=1"]
    if with_hash:
        args += ["-api", "ImageHashType=MD5", "-ImageDataHash"]
    args += READ_TAGS + _files(paths)
    proc = _run(args, timeout)
    try:
        records = json.loads(proc.stdout.decode("utf-8", "replace") or "[]")
    except json.JSONDecodeError as e:
        err = proc.stderr.decode("utf-8", "replace")
        for p in paths:
            err = err.replace(p, os.path.basename(p))
        raise ExifToolError("exiftool returned invalid JSON: " + err[:300]) from e
    out = {p: {} for p in paths}
    for rec in records:
        src = rec.pop("SourceFile", None)
        if src in out:
            for key in [k for k in rec if k.endswith(":ImageDataHash")]:
                rec["ImageDataHash"] = str(rec.pop(key))
            out[src] = rec
    return out


def image_hash(path, timeout=600):
    """MD5 of the image/video data without metadata (ExifTool ImageDataHash), or None if the
    format isn't supported. Used to prove that writing a location changed metadata only; MD5 is
    enough to catch accidental changes and hashes ~1.5x faster than SHA-256."""
    proc = _run(["-j", "-m", "-q", "-q", "-api", "ImageHashType=MD5", "-api", "LargeFileSupport=1",
                 "-ImageDataHash", *_files([path])], timeout)
    try:
        records = json.loads(proc.stdout.decode("utf-8", "replace") or "[]")
    except json.JSONDecodeError:
        return None
    value = records[0].get("ImageDataHash") if records else None
    return str(value) if value else None


# RAW formats: OpenCloud makes no thumbnails of them, the app shows their embedded JPEG preview.
RAW_PREVIEW_EXTS = {
    "arw", "sr2", "srf", "cr2", "crw", "cr3", "nef", "nrw", "orf", "rw2", "raf", "pef", "srw", "x3f",
    "erf", "mos", "mrw", "3fr", "iiq", "gpr", "dng",
}
_PREVIEW_TAGS = [("PreviewImageStart", "PreviewImageLength", 6 << 20), ("JpgFromRawStart", "JpgFromRawLength", 6 << 20),
                 ("OtherImageStart", "OtherImageLength", 6 << 20), ("ThumbnailOffset", "ThumbnailLength", 1 << 20)]


def preview_regions(path, timeout=60):
    """Byte ranges (start, length) of the JPEG previews embedded in a RAW file, preferred first,
    and the orientation of the photo. Works on a sparse copy holding only the file's head."""
    args = ["-j", "-n", "-m", "-q", "-q", "-Orientation"]
    for start, length, _ in _PREVIEW_TAGS:
        args += ["-" + start, "-" + length]
    proc = _run(args + _files([path]), timeout)
    try:
        rec = (json.loads(proc.stdout.decode("utf-8", "replace") or "[]") or [{}])[0]
    except json.JSONDecodeError:
        return [], 1
    regions = []
    for start, length, limit in _PREVIEW_TAGS:
        a, n = rec.get(start), rec.get(length)
        if isinstance(a, int) and isinstance(n, int) and a > 0 and 2048 <= n <= limit:
            regions.append((a, n))
    orientation = rec.get("Orientation")
    return regions, orientation if isinstance(orientation, int) and 1 <= orientation <= 8 else 1


def _is_video(ext):
    return ext in VIDEO_EXTS


def _fmt(value):
    return f"{value:.8f}".rstrip("0").rstrip(".")


def write_args(ext, rec, lat, lon, clear=False):
    """exiftool arguments that set (or with clear=True remove) the location of a file."""
    args = []
    has_xmp_gps = rec.get("XMP:GPSLatitude") is not None or rec.get("XMP:GPSLongitude") is not None
    if _is_video(ext):
        # QuickTime keeps GPS in up to three places (Apple Keys, UserData ©xyz, ItemList used by
        # some Android phones). Remove them all, then write Keys and UserData.
        args += ["-QuickTime:GPSCoordinates="]
        if has_xmp_gps:
            args += ["-XMP:GPSLatitude=", "-XMP:GPSLongitude=", "-XMP:GPSAltitude=", "-XMP:GPSAltitudeRef="]
        if not clear:
            coords = f"{_fmt(lat)}, {_fmt(lon)}"
            args += [f"-Keys:GPSCoordinates={coords}", f"-UserData:GPSCoordinates={coords}"]
        return args
    # Photos: replace the whole EXIF GPS block so no altitude/time/direction of an old location
    # survives, then write latitude/longitude (ExifTool adds GPSVersionID itself).
    args += ["-GPS:all="]
    if has_xmp_gps:
        args += ["-XMP-exif:GPS*="]
    if not clear:
        args += [
            f"-GPS:GPSLatitude={_fmt(abs(lat))}", f"-GPS:GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
            f"-GPS:GPSLongitude={_fmt(abs(lon))}", f"-GPS:GPSLongitudeRef={'E' if lon >= 0 else 'W'}",
        ]
        if has_xmp_gps:
            args += [f"-XMP-exif:GPSLatitude={_fmt(lat)}", f"-XMP-exif:GPSLongitude={_fmt(lon)}"]
    return args


def write(path, ext, rec, lat, lon, clear=False, timeout=900):
    """Set the location in place (path is a private temporary copy)."""
    args = ["-m", "-q", "-q", "-overwrite_original", "-api", "LargeFileSupport=1"]
    args += write_args(ext, rec, lat, lon, clear) + _files([path])
    proc = _run(args, timeout)
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).decode("utf-8", "replace").replace(path, os.path.basename(path))
        lines = msg.strip().splitlines()
        raise ExifToolError(lines[-1] if lines else f"exiftool exited with {proc.returncode}")


def matches(location, lat, lon, ext):
    """Did the write land? Videos store 4-5 decimals (ISO 6709), photos ~1e-8."""
    if location is None:
        return False
    tol = 2e-4 if _is_video(ext) else 1e-6
    return abs(location["lat"] - lat) <= tol and abs(location["lon"] - lon) <= tol
