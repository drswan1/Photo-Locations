"""Files and a small OpenCloud stand-in (real HTTP) for the backend tests."""
import io
import random
import re
import struct
import threading
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

EXIF_NS = "http://ns.adobe.com/exif/1.0/"


def noise(width, height, seed=1):
    """A picture that doesn't compress well, so its file is large."""
    return Image.frombytes("RGB", (width, height), random.Random(seed).randbytes(width * height * 3))


def jpeg(date=None, gps=None, xmp=None, image=None, **save):
    """A JPEG with an EXIF capture time and location, and an XMP packet."""
    exif = Image.Exif()
    if date:
        exif.get_ifd(0x8769)[0x9003] = date
    if gps:
        (lat, lat_ref), (lon, lon_ref) = gps
        exif.get_ifd(0x8825).update({1: lat_ref, 2: lat, 3: lon_ref, 4: lon})
    out = io.BytesIO()
    (image or noise(32, 24)).save(out, "JPEG", **({"exif": exif} if date or gps else {}), **save)
    data = out.getvalue()
    if xmp:
        seg = b"http://ns.adobe.com/xap/1.0/\0" + xmp.encode()
        data = data[:2] + b"\xff\xe1" + struct.pack(">H", len(seg) + 2) + seg + data[2:]
    return data


def box(kind, payload):
    return struct.pack(">I", len(payload) + 8) + kind + payload


def mp4(created, media=300_000):
    """An MP4 with its metadata after the media data, as phones write it. created: seconds since 1904."""
    mvhd = b"\0\0\0\0" + struct.pack(">I", created) + b"\0" * 92
    return box(b"ftyp", b"mp42\0\0\0\0mp42isom") + box(b"mdat", random.Random(2).randbytes(media)) + box(b"moov", box(b"mvhd", mvhd))


def png(xmp=None):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    text = [chunk(b"iTXt", b"XML:com.adobe.xmp\0\1\0\0\0" + zlib.compress(xmp, 9))] if xmp else []
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + b"".join(text)
            + chunk(b"IDAT", zlib.compress(b"\0\0\0\0")) + chunk(b"IEND", b""))


def many_prefixes(size):
    """XMP that names the same namespace again and again, under other prefixes."""
    out, length = [], 0
    while length < size:
        out.append('xmlns:a%d="%s" ' % (len(out), EXIF_NS))
        length += len(out[-1])
    return "".join(out).encode()


def jpeg_with_repeated_xmp_tag(times, xmp):
    """EXIF data whose first directory holds the XMP tag many times, all with the same text."""
    at = 8 + 2 + times * 12 + 4
    tiff = (b"II*\0" + struct.pack("<IH", 8, times) + struct.pack("<HHII", 0x02BC, 1, len(xmp), at) * times
            + b"\0\0\0\0" + xmp)
    seg = b"Exif\0\0" + tiff
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(seg) + 2) + seg + b"\xff\xd9"


def tiff(date):
    """The smallest TIFF with a capture time: IFD0 -> ExifIFD -> DateTimeOriginal."""
    return (b"II*\0" + struct.pack("<IH", 8, 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + b"\0\0\0\0"
            + struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, 20, 44) + b"\0\0\0\0" + date.encode() + b"\0")


def raw(preview, orientation=1, sensor=400_000):
    """A TIFF-based RAW file like Sony's: an embedded JPEG preview, then the sensor data."""
    n = 3
    at = 8 + 2 + n * 12 + 4
    ifd = struct.pack("<H", n) + struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0) \
        + struct.pack("<HHII", 0x0201, 4, 1, at) + struct.pack("<HHII", 0x0202, 4, 1, len(preview)) + b"\0\0\0\0"
    return b"II*\0" + struct.pack("<I", 8) + ifd + preview + random.Random(3).randbytes(sensor)


class FakeOpenCloud(ThreadingHTTPServer):
    """Graph /me and WebDAV GET (with Range) and PUT (with If-Match) for the files in `files`."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.files, self.edits, self.seen = {}, {}, []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.server_address[1]

    def etag(self, path):
        return "e%d" % self.edits.get(path, 0)

    def reset(self, **files):
        self.files = {"/" + name.replace("__", "."): data for name, data in files.items()}
        self.edits, self.seen = {}, []

    def gets(self, path):
        """The Range header of each download of a file."""
        return [rng for method, p, rng in self.seen if method == "GET" and p == path]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _answer(self, status, body=b"", **headers):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _path(self):
        m = re.fullmatch(r"/remote\.php/dav/spaces/[^/]+(/.*)", urllib.parse.unquote(self.path))
        return m.group(1) if m else None

    def do_GET(self):
        if self.path.startswith("/graph/v1.0/me"):
            return self._answer(200, b'{"id": "user-1"}')
        path, rng = self._path(), self.headers.get("Range")
        self.server.seen.append(("GET", path, rng))
        data = self.server.files.get(path)
        if data is None:
            return self._answer(404)
        tag = '"%s"' % self.server.etag(path)
        if rng:
            a, b = re.fullmatch(r"bytes=(\d+)-(\d+)", rng).groups()
            part = data[int(a):int(b) + 1]
            return self._answer(206, part, ETag=tag, Content_Range="bytes %s-%d/%d" % (a, int(a) + len(part) - 1, len(data)))
        self._answer(200, data, ETag=tag)

    def do_PUT(self):
        path, body = self._path(), self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append(("PUT", path, None))
        want = self.headers.get("If-Match")
        if want and want != '"%s"' % self.server.etag(path):
            return self._answer(412)
        self.server.files[path] = body
        self.server.edits[path] = self.server.edits.get(path, 0) + 1
        self._answer(204, ETag='"%s"' % self.server.etag(path))
