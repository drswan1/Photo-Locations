"""Capture times and locations read without ExifTool, for the metadata scan.

ExifTool, a Perl program, took most of a scan's time: 3-35 ms per photo (575 ms per PNG) against
0.1-0.7 ms here. This module reads the tags of photo_meta.READ_TAGS from the head and tail of a
file, as the backend fetches them, and returns a record with ExifTool's tag names, so
photo_meta.summarize() works on it unchanged.

Only the types in FAST_EXTS are read here; their answers were compared with ExifTool's on a real
photo library. server.py asks ExifTool for all other types, and for files whose metadata this module
could not follow to its end. Writing stays with ExifTool.

The files are other people's data: MAX_WORK bounds what is done for one file. A file that asks for
more raises TooMuch.
"""

import re
import struct
import zlib

FAST_EXTS = frozenset({"jpg", "jpeg", "jpe", "png", "webp", "heic", "arw", "dng", "cr2", "mp4", "mov"})

TYPE_SIZE = (0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8, 4, 8, 4)  # bytes per value, by TIFF type
TIFF_RAW = {"arw", "sr2", "srf", "cr2", "nef", "nrw", "orf", "rw2", "pef", "srw", "erf", "mos", "3fr", "iiq", "dng",
            "gpr", "dcr"}
MAX_WORK = 6 << 20  # bytes looked at for one file (normal files need far less than 1 MiB)
MAX_XMP = 1 << 20  # longest XMP text that is read
MAX_PREFIXES = 3  # prefixes tried for one XMP namespace
MAX_HITS = 50  # places looked at for one XMP property
MAX_ITEM_BYTES = 1 << 20  # largest HEIF Exif/XMP item that is read
MAX_PREVIEW = 6 << 20  # largest embedded preview of a RAW file
MAX_EXTENTS = 10000  # HEIF item locations read at most (a damaged iloc box can't keep the reader busy)


class TooMuch(Exception):
    """The file asks for more work than any normal file needs."""


class Work:
    """What reading one file took: shared by the file and the blocks inside it."""

    __slots__ = ("left", "missed", "ended")

    def __init__(self):
        self.left = MAX_WORK
        self.missed = False  # bytes were wanted that lie behind the head
        self.ended = False  # the walk came to where no metadata follows

    def use(self, n):
        self.left -= n + 16
        if self.left < 0:
            raise TooMuch


class Src:
    """Head and tail of a file of `size` bytes; get() returns None for bytes that weren't fetched
    (where ExifTool, reading the sparse copy, sees zeros)."""

    __slots__ = ("head", "tail", "size", "tail_start", "work")

    def __init__(self, head, tail, size, work=None):
        self.work = work or Work()
        if len(head) + len(tail) > size:
            tail = b""
        self.head, self.tail, self.size = head, tail, max(size, len(head))
        self.tail_start = self.size - len(tail)

    def get(self, off, n):
        end = off + n
        if off < 0 or n < 0 or end > self.size:
            return None
        if end <= len(self.head):
            self.work.use(n)
            return self.head[off:end]
        self.work.missed = True
        if off >= self.tail_start:
            self.work.use(n)
            return self.tail[off - self.tail_start:end - self.tail_start]
        return None


class Buf(Src):
    """A block of bytes in memory (an EXIF segment, a HEIF item)."""

    __slots__ = ()

    def __init__(self, data, work):
        super().__init__(data, b"", len(data), work)


# --- EXIF (TIFF structures) -----------------------------------------------------------------


class Tiff:
    def __init__(self, src):
        self.src, self.ok = src, False
        h = src.get(0, 8)
        if h is None or h[:2] not in (b"II", b"MM"):
            return
        self.e = "<" if h[:2] == b"II" else ">"
        magic, self.ifd0 = struct.unpack(self.e + "HI", h[2:8])
        self.ok = magic in (42, 0x4F52, 0x5352, 0x55)  # TIFF, ORF, RW2

    def ifd(self, off):
        """Entries (tag, type, count, 4 value bytes) of the IFD at `off`."""
        h = self.src.get(off, 2) if off >= 8 else None
        if h is None:
            return []
        n = struct.unpack(self.e + "H", h)[0]
        table = self.src.get(off + 2, n * 12) if 0 < n <= 1000 else None
        if table is None:
            return []
        return [struct.unpack_from(self.e + "HHI4s", table, i * 12) for i in range(n)]

    def value(self, entry):
        _, typ, count, raw = entry
        size = (TYPE_SIZE[typ] if typ < len(TYPE_SIZE) else 0) * count
        if not 0 < size <= 1 << 24:
            return None
        if size <= 4:
            return raw[:size]
        return self.src.get(struct.unpack(self.e + "I", raw)[0], size)

    def string(self, entry):
        """A text value up to its first NUL, as ExifTool reads them."""
        if entry[1] not in (1, 2, 7):
            return None
        v = self.value(entry)
        return None if v is None else v.split(b"\0", 1)[0].decode("utf-8", "replace")

    def uint(self, entry):
        v, typ = self.value(entry), entry[1]
        if v is None or typ not in (1, 3, 4, 13):
            return None
        return v[0] if typ == 1 else struct.unpack_from(self.e + ("H" if typ == 3 else "I"), v)[0]

    def numbers(self, entry):
        """Numeric values; x/0 gives inf or nan (ExifTool's "inf"/"undef")."""
        v, typ = self.value(entry), entry[1]
        if v is None:
            return None
        if typ in (5, 10):
            f = "II" if typ == 5 else "ii"
            out = []
            for i in range(len(v) // 8):
                a, b = struct.unpack_from(self.e + f, v, i * 8)
                out.append(a / b if b else (float("inf") if a else float("nan")))
            return out
        fmt = {1: "B", 3: "H", 4: "I", 8: "h", 9: "i", 11: "f", 12: "d", 13: "I"}.get(typ)
        if fmt is None:
            return None
        n = len(v) // struct.calcsize(fmt)
        return [float(x) for x in struct.unpack_from(f"{self.e}{n}{fmt}", v)]


DATE_TAGS = {0x9003: "EXIF:DateTimeOriginal", 0x9004: "EXIF:CreateDate", 0x9010: "EXIF:OffsetTime",
             0x9011: "EXIF:OffsetTimeOriginal", 0x9012: "EXIF:OffsetTimeDigitized"}


def to_degrees(v):
    """ExifTool's ToDegrees: d + m/60 + s/3600; None if a value is inf or undefined."""
    if not v or any(x != x or x in (float("inf"), float("-inf")) for x in v[:3]):
        return None
    d, m, s = (list(v) + [0.0, 0.0])[:3]
    return d + (m + s / 60) / 60


def exif(src, rec):
    """Dates (IFD0 and ExifIFD), GPS and the XMP packet of IFD0 of a TIFF block."""
    t = Tiff(src)
    if not t.ok:
        return t
    exif_ifd = gps_ifd = None
    for entry in t.ifd(t.ifd0):
        tag = entry[0]
        if tag == 0x8769:
            exif_ifd = t.uint(entry)
        elif tag == 0x8825:
            gps_ifd = t.uint(entry)
        elif tag == 0x02BC:
            xmp(t.value(entry), rec, src.work)
        elif tag in DATE_TAGS:
            s = t.string(entry)
            if s is not None:
                rec[DATE_TAGS[tag]] = s
    if exif_ifd is not None and exif_ifd != t.ifd0:
        for entry in t.ifd(exif_ifd):
            if entry[0] in DATE_TAGS:
                s = t.string(entry)
                if s is not None:
                    rec[DATE_TAGS[entry[0]]] = s
    if gps_ifd is not None:
        gps(t, gps_ifd, rec)
    return t


def gps(t, off, rec):
    refs, coords = {}, {}
    for entry in t.ifd(off):
        if entry[0] in (1, 3):
            refs[entry[0]] = t.string(entry)
        elif entry[0] in (2, 4):
            coords[entry[0]] = to_degrees(t.numbers(entry))
    lat, lat_ref, lon, lon_ref = coords.get(2), refs.get(1), coords.get(4), refs.get(3)
    # ExifTool's Composite:GPSLatitude/Longitude need the value and its reference
    if None not in (lat, lat_ref, lon, lon_ref):
        rec["Composite:GPSLatitude"] = -lat if lat_ref.startswith(("S", "s")) else lat
        rec["Composite:GPSLongitude"] = -lon if lon_ref.startswith(("W", "w")) else lon


# --- XMP ------------------------------------------------------------------------------------

XMP_SIG = b"http://ns.adobe.com/xap/1.0/\0"
NS = {"http://ns.adobe.com/exif/1.0/": "exif", "http://ns.adobe.com/photoshop/1.0/": "ps",
      "http://ns.adobe.com/xap/1.0/": "xmp"}
_XMLNS = re.compile(r"""xmlns:([A-Za-z_][\w.-]*)\s*=\s*["']([^"']*)["']""")


def _unescape(s):
    if "&" not in s:
        return s
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&")


def _skip_space(text, i):
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _xmp_value(text, prefix, name):
    """The value of property prefix:name, written as an attribute or as a simple element."""
    qname = f"{prefix}:{name}"
    start = 0
    for _ in range(MAX_HITS):
        at = text.find(qname, start)
        if at < 0:
            return None
        start = at + len(qname)
        after = text[start:start + 1]
        if not after or not (after in "=>/" or after.isspace()):
            continue  # a longer name that begins the same
        before = text[at - 1:at]
        if before == "<":
            gt = text.find(">", start)
            if gt < 0:
                return None
            if text[gt - 1] == "/":
                continue  # empty element
            end = text.find("<", gt + 1)
            if end < 0:
                return None
            v = text[gt + 1:end].strip()
            if v:
                return _unescape(v)
        elif before.isspace():
            i = _skip_space(text, start)
            if text[i:i + 1] != "=":
                continue
            i = _skip_space(text, i + 1)
            q = text[i:i + 1]
            if q not in ('"', "'"):
                continue
            end = text.find(q, i + 1)
            if end < 0:
                return None
            return _unescape(text[i + 1:end])


def _xmp_coord(v):
    """An XMP GPS coordinate ("48,51.5034N", "48,51,30N" or decimal) in signed degrees."""
    v = v.strip()
    last = v[-1:]
    body = v[:-1] if last and last in "NnSsEeWw" else v
    try:
        nums = [float(x) for x in re.split(r"[ ,]+", body) if x]
    except ValueError:
        return None
    d = to_degrees(nums)
    return None if d is None else (-d if last and last in "SsWw" else d)


def xmp(data, rec, work):
    if not data:
        return
    data = data[:MAX_XMP]
    work.use(len(data))
    text = data.decode("utf-8", "replace")
    prefixes = {}
    for p, uri in _XMLNS.findall(text):
        if uri in NS:
            known = prefixes.setdefault(NS[uri], [])
            if p not in known and len(known) < MAX_PREFIXES:
                known.append(p)
    if not prefixes:
        return
    for ns, name, key in (("exif", "DateTimeOriginal", "XMP:DateTimeOriginal"), ("ps", "DateCreated", "XMP:DateCreated"),
                          ("xmp", "CreateDate", "XMP:CreateDate"), ("exif", "GPSLatitude", "XMP:GPSLatitude"),
                          ("exif", "GPSLongitude", "XMP:GPSLongitude")):
        for p in prefixes.get(ns, ()):
            v = _xmp_value(text, p, name)
            if v is not None:
                if name.startswith("GPS"):
                    v = _xmp_coord(v)
                if v is not None:
                    rec[key] = v
                break


# --- JPEG, PNG, WebP, TIFF-based RAW --------------------------------------------------------


def jpeg(src, rec):
    rec["File:FileType"] = "JPEG"
    pos = 2
    while True:
        h = src.get(pos, 4)
        if h is None or h[0] != 0xFF:
            break
        m = h[1]
        if m == 0xFF:  # fill byte
            pos += 1
            continue
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:  # markers without a length
            pos += 2
            continue
        if m in (0xDA, 0xD9):  # image data: the metadata segments come before it
            src.work.ended = True
            break
        n = h[2] << 8 | h[3]
        if n < 2:
            break
        if m == 0xE1:
            seg = src.get(pos + 4, n - 2)
            if seg is not None:
                if seg[:5] == b"Exif\0" and len(seg) > 6:
                    exif(Buf(seg[6:], src.work), rec)
                elif seg.startswith(XMP_SIG):
                    xmp(seg[len(XMP_SIG):], rec, src.work)
        pos += 2 + n


def _inflate(data):
    try:
        return zlib.decompressobj().decompress(data, 2 * MAX_XMP)
    except zlib.error:
        return None


def _raw_profile(text):
    """ImageMagick's "Raw profile" text: "\\nexif\\n    1234\\n4578696600..." (name, length, hex)."""
    lines = text.decode("latin-1").lstrip("\n").split("\n", 2)
    if len(lines) < 3:
        return None
    try:
        return bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", lines[2]))[:int(lines[1].strip())]
    except ValueError:
        return None


def png(src, rec):
    src.work.ended = True  # chunks this walk can't reach lie in a hole, ExifTool can't reach them either
    rec["File:FileType"] = "PNG"
    pos = 8
    while True:
        h = src.get(pos, 8)
        if h is None:
            break
        n, typ = struct.unpack(">I4s", h)
        if typ == b"IEND" or n > 0x7FFFFFFF or not typ.isalpha():
            break
        if typ in (b"eXIf", b"iTXt", b"tEXt", b"zTXt"):
            d = src.get(pos + 8, n)
            if d is not None:
                if typ == b"eXIf":
                    exif(Buf(d[6:] if d.startswith(b"Exif\0\0") else d, src.work), rec)
                else:
                    _png_text(src, typ, d, rec)
        pos += 12 + n


def _png_text(src, typ, d, rec):
    key, sep, rest = d.partition(b"\0")
    if not sep or key not in (b"XML:com.adobe.xmp", b"Raw profile type exif", b"Raw profile type APP1"):
        return
    if typ == b"zTXt":
        text = _inflate(rest[1:])
    elif typ == b"iTXt":  # compression flag, method, language\0, translated keyword\0, text
        parts = rest[2:].split(b"\0", 2)[2:]
        text = (_inflate(parts[0]) if rest[:1] == b"\1" else parts[0]) if parts else None
    else:
        text = rest
    if text is None:
        return
    if key == b"XML:com.adobe.xmp":
        xmp(text, rec, src.work)
        return
    b = _raw_profile(text)
    if b:
        if b.startswith(XMP_SIG):
            xmp(b[len(XMP_SIG):], rec, src.work)
        else:
            exif(Buf(b[6:] if b.startswith(b"Exif\0\0") else b, src.work), rec)


def webp(src, rec):
    src.work.ended = True  # as in png()
    rec["File:FileType"] = "WEBP"
    pos, first = 12, True
    while True:
        h = src.get(pos, 8)
        if h is None:
            break
        typ, n = struct.unpack("<4sI", h)
        if first and typ == b"VP8X":
            rec["File:FileType"] = "Extended WEBP"
        first = False
        if typ in (b"EXIF", b"XMP "):
            d = src.get(pos + 8, n)
            if d is not None:
                if typ == b"EXIF":
                    exif(Buf(d[6:] if d.startswith(b"Exif\0\0") else d, src.work), rec)
                else:
                    xmp(d, rec, src.work)
        pos += 8 + n + (n & 1)


def tiff_file(src, ext, rec):
    t = exif(src, rec)
    if any(e[0] == 0xC612 for e in t.ifd(t.ifd0)):  # DNGVersion
        rec["File:FileType"] = "DNG"
    elif src.get(8, 2) == b"CR":
        rec["File:FileType"] = "CR2"
    else:
        rec["File:FileType"] = ext.upper() if ext in TIFF_RAW else "TIFF"


# --- ISO media files: MP4, MOV, HEIC, CR3 ---------------------------------------------------

CR3_UUID = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")
XMP_UUID = bytes.fromhex("be7acfcb97a942e89c71999491e3afac")
FTYP = {b"qt  ": "MOV", b"mif1": "HEIF", b"msf1": "HEIF", b"avif": "AVIF", b"avis": "AVIF", b"crx ": "CR3",
        b"M4A ": "M4A", **{b: "HEIC" for b in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx")},
        **{b: "3GP" for b in (b"3gp4", b"3gp5", b"3gp6", b"3gp7", b"3ge6", b"3ge7", b"3gg6")},
        **{b: "3G2" for b in (b"3g2a", b"3g2b", b"3g2c")}, **{b: "M4V" for b in (b"M4V ", b"M4VH", b"M4VP")}}


def children(src, start, end):
    """The boxes in [start, end): (type, payload start, payload end)."""
    out, pos = [], start
    while pos + 8 <= end and len(out) < 4096:
        h = src.get(pos, 8)
        if h is None:
            break
        size, typ = struct.unpack(">I4s", h)
        hdr = 8
        if size == 1:
            big = src.get(pos + 8, 8)
            if big is None:
                break
            size, hdr = struct.unpack(">Q", big)[0], 16
        elif size == 0:
            size = end - pos
        if size < hdr or typ == b"\0\0\0\0":
            break
        size = min(size, end - pos)
        out.append((typ, pos + hdr, pos + size))
        pos += size
    return out


def qt_date(secs):
    """ExifTool's QuickTime:CreateDate: UTC "YYYY:MM:DD HH:MM:SS" of seconds since 1904."""
    offset = (66 * 365 + 17) * 86400
    unix = secs - offset if secs >= offset else secs  # ExifTool: earlier values are Unix times
    if unix == 0:
        return "0000:00:00 00:00:00"
    days, rem = divmod(unix, 86400)
    z = days + 719468  # civil date from days (Howard Hinnant)
    era, doe = divmod(z, 146097)
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d, m = doy - (153 * mp + 2) // 5 + 1, mp + 3 if mp < 10 else mp - 9
    y = yoe + era * 400 + (m <= 2)
    return f"{y:04}:{m:02}:{d:02} {rem // 3600:02}:{rem % 3600 // 60:02}:{rem % 60:02}"


_ISO = (re.compile(r"([-+]\d{1,2}(?:\.\d*)?)([-+]\d{1,3}(?:\.\d*)?)([-+]\d+(?:\.\d*)?)?"),
        re.compile(r"([-+])(\d{2})(\d{2}(?:\.\d*)?)([-+])(\d{3})(\d{2}(?:\.\d*)?)"),
        re.compile(r"([-+])(\d{2})(\d{2})(\d{2}(?:\.\d*)?)([-+])(\d{3})(\d{2})(\d{2}(?:\.\d*)?)"))


def iso6709(v):
    """ExifTool's ConvertISO6709: "+48.8584+002.2945+035.0/" as "48.8584 2.2945 35"."""
    m = _ISO[0].match(v)
    if m:
        return " ".join(f"{float(g):.15g}" for g in m.groups() if g)
    m = _ISO[1].match(v)
    if m:
        s1, d1, m1, s2, d2, m2 = m.groups()
        lat, lon = float(d1) + float(m1) / 60, float(d2) + float(m2) / 60
    else:
        m = _ISO[2].match(v)
        if not m:
            return v
        s1, d1, m1, x1, s2, d2, m2, x2 = m.groups()
        lat = float(d1) + float(m1) / 60 + float(x1) / 3600
        lon = float(d2) + float(m2) / 60 + float(x2) / 3600
    return f"{-lat if s1 == '-' else lat} {-lon if s2 == '-' else lon}"


# ExifTool reports these extensions instead of "MOV" when the content says QuickTime/MP4 family
QT_SUBTYPES = {"mp4", "m4v", "m4a", "3gp", "3g2"}


def bmff(src, rec, ext):
    _bmff(src, rec)
    if rec.get("File:FileType") == "MOV" and ext in QT_SUBTYPES:
        rec["File:FileType"] = ext.upper()


def _bmff(src, rec):
    for typ, s, e in children(src, 0, src.size):
        if typ == b"ftyp":
            major = src.get(s, 4)
            if major is not None:
                rec["File:FileType"] = FTYP.get(major, "MP4")
        elif typ == b"moov":
            moov(src, s, e, rec)
        elif typ == b"meta":
            meta(src, s, e, rec)
        elif typ == b"uuid" and src.get(s, 16) == XMP_UUID:
            xmp(src.get(s + 16, e - s - 16), rec, src.work)


def moov(src, start, end, rec):
    for typ, s, e in children(src, start, end):
        if typ == b"mvhd":
            v = src.get(s, 1)
            t = src.get(s + 4, 8 if v[0] == 1 else 4) if v is not None else None
            if t is not None:
                rec["QuickTime:CreateDate"] = qt_date(int.from_bytes(t, "big"))
        elif typ == b"udta":
            udta(src, s, e, rec)
        elif typ == b"meta":
            meta(src, s, e, rec)
        elif typ == b"uuid":
            u = src.get(s, 16)
            if u == CR3_UUID:
                cr3(src, s + 16, e, rec)
            elif u == XMP_UUID:
                xmp(src.get(s + 16, e - s - 16), rec, src.work)


def udta(src, start, end, rec):
    for typ, s, e in children(src, start, end):
        if typ == b"\xa9xyz":  # UserData GPSCoordinates
            h = src.get(s, 2)
            text = src.get(s + 4, min(int.from_bytes(h, "big"), e - s - 4)) if h else None
            if text is not None and "QuickTime:GPSCoordinates" not in rec:
                rec["QuickTime:GPSCoordinates"] = iso6709(text.decode("utf-8", "replace"))
        elif typ == b"meta":
            meta(src, s, e, rec)
        elif typ == b"XMP_":
            xmp(src.get(s, e - s), rec, src.work)


def meta(src, start, end, rec):
    """Apple Keys (moov), iTunes item list (udta), HEIF items, Sony's XML."""
    if src.get(start + 4, 4) != b"hdlr":  # an ISO 'meta' box has version and flags first
        start += 4
    kids = children(src, start, end)
    keys = []
    for typ, s, e in kids:
        if typ == b"keys":
            h = src.get(s + 4, 4)
            pos = s + 8
            for _ in range(min(int.from_bytes(h, "big"), 4096) if h else 0):
                kh = src.get(pos, 8)
                n = int.from_bytes(kh[:4], "big") if kh else 0
                if n < 8 or pos + n > e:
                    break
                keys.append((src.get(pos + 8, n - 8) or b"").decode("utf-8", "replace"))
                pos += n
    iinf = iloc = idat = None
    for typ, s, e in kids:
        if typ == b"ilst":
            for item, a, b in children(src, s, e):
                data = next(((x, y) for t, x, y in children(src, a, b) if t == b"data"), None)
                v = src.get(data[0] + 8, data[1] - data[0] - 8) if data and data[1] - data[0] >= 8 else None
                if v is None:
                    continue
                text = v.decode("utf-8", "replace")
                i = int.from_bytes(item, "big")
                key = keys[i - 1] if keys and 1 <= i <= len(keys) else ""
                if key == "com.apple.quicktime.creationdate":
                    rec["QuickTime:CreationDate"] = text
                elif key == "com.apple.quicktime.location.ISO6709":
                    rec["QuickTime:GPSCoordinates"] = iso6709(text)
                elif not key and item == b"\xa9xyz" and "QuickTime:GPSCoordinates" not in rec:
                    rec["QuickTime:GPSCoordinates"] = iso6709(text)
        elif typ == b"xml ":  # Sony XAVC: <CreationDate value="..."/>
            d = src.get(s + 4, e - s - 4)
            m = re.search(rb"""<CreationDate[^>]*?\bvalue=["']([^"']*)["']""", d) if d else None
            if m:
                rec["XML:CreationDateValue"] = m.group(1).decode("utf-8", "replace")
        elif typ == b"iinf":
            iinf = (s, e)
        elif typ == b"iloc":
            iloc = (s, e)
        elif typ == b"idat":
            idat = (s, e)
    if iinf and iloc:
        heif(src, iinf, iloc, idat, rec)


class _Missing(Exception):
    pass


def heif(src, iinf, iloc, idat, rec):
    """The Exif and XMP items of a HEIF file: listed in iinf, located by iloc."""
    v = src.get(iinf[0], 1)
    if v is None:
        return
    wanted = {}  # item id -> True for Exif, False for XMP
    for typ, s, e in children(src, iinf[0] + (6 if v[0] == 0 else 8), iinf[1]):
        h = src.get(s, 4)
        if typ != b"infe" or h is None or h[0] < 2:
            continue
        n = 2 if h[0] == 2 else 4
        item, p = src.get(s + 4, n), s + 6 + n
        t = src.get(p, 4)
        if item is None or t is None:
            continue
        if t == b"Exif":
            wanted[int.from_bytes(item, "big")] = True
        elif t == b"mime":
            parts = (src.get(p + 4, min(e - p - 4, 512)) or b"").split(b"\0")
            if len(parts) > 1 and parts[1] == b"application/rdf+xml":
                wanted[int.from_bytes(item, "big")] = False
    h = src.get(iloc[0], 8)
    if not wanted or h is None:
        return
    ver, a, b = h[0], h[4], h[5]
    off_size, len_size, base_size = a >> 4, a & 15, b >> 4
    index_size = b & 15 if ver in (1, 2) else 0
    id_size = 2 if ver < 2 else 4
    pos = iloc[0] + 6

    def take(size):
        nonlocal pos
        if not size:
            return 0
        d = src.get(pos, size)
        if d is None or pos + size > iloc[1]:
            raise _Missing
        pos += size
        return int.from_bytes(d, "big")

    budget = MAX_EXTENTS
    try:
        for _ in range(take(id_size)):
            item = take(id_size)
            method = take(2) & 15 if ver in (1, 2) else 0
            take(2)  # data_reference_index
            base = take(base_size)
            data, ok = b"", True
            for _ in range(take(2)):
                budget -= 1
                if budget < 0:
                    return
                take(index_size)
                off, length = take(off_size), take(len_size)
                at = base + off if method == 0 else (idat[0] + base + off if method == 1 and idat else None)
                d = src.get(at, length) if at is not None and len(data) + length <= MAX_ITEM_BYTES else None
                if d is None:
                    ok = False
                elif ok:
                    data += d
            is_exif = wanted.get(item)
            if is_exif is None or not ok or len(data) < 4:
                continue
            if is_exif:
                exif(Buf(data[4 + int.from_bytes(data[:4], "big"):], src.work), rec)
            else:
                xmp(data, rec, src.work)
    except _Missing:
        return


def cr3(src, start, end, rec):
    """Canon CR3: TIFF blocks CMT1 (IFD0), CMT2 (ExifIFD) and CMT4 (GPS) in a uuid box."""
    rec["File:FileType"] = "CR3"
    for typ, s, e in children(src, start, end):
        if typ not in (b"CMT1", b"CMT2", b"CMT4"):
            continue
        block = src.get(s, e - s)
        t = Tiff(Buf(block, src.work)) if block else None
        if t is None or not t.ok:
            continue
        if typ == b"CMT4":
            gps(t, t.ifd0, rec)
        else:
            for entry in t.ifd(t.ifd0):
                if entry[0] in DATE_TAGS and t.string(entry) is not None:
                    rec[DATE_TAGS[entry[0]]] = t.string(entry)


def raw_previews(head, size):
    """The JPEG previews in a TIFF-based RAW file as [(start, length)], largest first, and the
    orientation of the photo. Needs the head of the file, where the directories are."""
    src = Src(head, b"", size)
    t = Tiff(src)
    found, orientation, todo, seen = set(), 1, [t.ifd0] if t.ok else [], set()
    while todo and len(seen) < 16:
        off = todo.pop()
        if off in seen:
            continue
        seen.add(off)
        entries = {e[0]: e for e in t.ifd(off)}

        def number(tag):
            return t.uint(entries[tag]) if tag in entries else None

        if off == t.ifd0:
            orientation = number(0x0112) or 1
        found.add((number(0x0201), number(0x0202)))  # JPEGInterchangeFormat and its length
        if number(0x0103) in (6, 7) and 0x0111 in entries and entries[0x0111][2] == 1:
            found.add((number(0x0111), number(0x0117)))  # a JPEG in a single strip
        if 0x014A in entries:  # SubIFDs
            v = t.value(entries[0x014A]) or b""
            todo += struct.unpack(f"{t.e}{len(v) // 4}I", v[:len(v) // 4 * 4])
        n = src.get(off, 2)
        following = src.get(off + 2 + struct.unpack(t.e + "H", n)[0] * 12, 4) if n else None
        if following:
            todo.append(struct.unpack(t.e + "I", following)[0])
    found = [(a, n) for a, n in found if a and n and 2048 <= n <= MAX_PREVIEW and a + n <= size]
    return sorted(found, key=lambda r: -r[1]), orientation if 1 <= orientation <= 8 else 1


def read(head, tail, size, ext):
    """A photo_meta-style record of a file from its head and tail (all of it if it's small)."""
    return read_more(head, tail, size, ext)[0]


def read_more(head, tail, size, ext):
    """read(), and how far it got: (record, whether the tail could add something, whether there is
    nothing more to find in this file)."""
    src = Src(head, tail, size)
    rec = _read(src, head, tail, size, ext)
    return rec, src.work.missed and not tail, src.work.ended


def _read(src, head, tail, size, ext):
    rec = {}
    m = head[:16]
    if len(m) < 4:
        rec["ExifTool:Error"] = "File is empty"
    elif m[:2] == b"\xff\xd8":
        jpeg(src, rec)
    elif m[:8] == b"\x89PNG\r\n\x1a\n":
        png(src, rec)
    elif m[:4] == b"RIFF" and m[8:12] == b"WEBP":
        webp(src, rec)
    elif m.startswith(b"FUJIFILMCCD-RAW"):
        rec["File:FileType"] = "RAF"
        off = int.from_bytes(src.get(84, 4) or b"", "big")
        if off:
            jpeg(Src(head[off:], tail, size - off, src.work), rec)
            rec["File:FileType"] = "RAF"
    elif m[4:8] == b"ftyp" or m[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        if m[4:8] != b"ftyp":
            rec["File:FileType"] = "MOV"
        bmff(src, rec, ext)
    elif Tiff(src).ok:
        tiff_file(src, ext, rec)
    else:
        rec["ExifTool:Error"] = "Unknown file type"
    return rec
