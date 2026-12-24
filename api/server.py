#!/usr/bin/env python3
"""Photo Locations API, the backend of the OpenCloud "Photo Locations" web app.

Reads capture times and GPS locations of photos/videos (its own reader for common formats,
ExifTool for the rest) and writes new locations into them with ExifTool. It runs behind the
OpenCloud proxy (route /photo-locations-api/ in OpenCloud's proxy.yaml): the proxy checks the
sign-in and forwards the user's bearer token. The backend asks OpenCloud
whose token it is (Graph /me, once per token) and trusts no header for that. Every file access
goes through OpenCloud's WebDAV API with that token, so OpenCloud enforces the user's
permissions. This service has no access to the storage itself and keeps no state besides a
cache of metadata and previews per user, which only returns what that user read before, and the
hints each user chose not to see again.

Endpoints (JSON):
  GET  /photo-locations-api/v1/config
  POST /photo-locations-api/v1/metadata  {spaceId, files: [{fileId, path, etag, size}]}
  POST /photo-locations-api/v1/location  {spaceId, fileId, path, etag, latitude, longitude,
                                          overwrite} or {spaceId, fileId, path, etag, clear: true}
  POST /photo-locations-api/v1/restore   {spaceId, fileId, path, etag, previousEtag}: undo of a
                                         write, puts back the version OpenCloud kept of the file
  POST /photo-locations-api/v1/settings  {hiddenHints: [...]}, the hints the user hid for good
  GET  /photo-locations-api/v1/preview?spaceId=&path=&fileId=&etag=
                                         small JPEG of a RAW file (its embedded preview), or of a
                                         JPEG/PNG/WebP/TIFF photo OpenCloud makes no thumbnail of
  GET  /healthz                          container health check (not routed by the proxy)

Long requests answer "200, chunked" after a few seconds and send a space every few seconds
until the JSON result follows, so reverse proxies with read timeouts (often 60 s) keep the
connection. Errors in such a response are reported in the JSON body ("error", "httpStatus").
"""

import base64
import contextlib
import hashlib
import html
import http.client
import json
import math
import os
import re
import shutil
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fast_meta  # noqa: E402
import photo_meta as pm  # noqa: E402
from PIL import Image  # noqa: E402

VERSION = "1.0.0"
PREFIX = "/photo-locations-api"
OC = urllib.parse.urlsplit(os.environ.get("OC_INTERNAL_URL", "http://opencloud:9200"))
# For an https OC_INTERNAL_URL with OpenCloud's self-signed certificate (PROXY_TLS=true)
OC_TLS_VERIFY = os.environ.get("OC_INTERNAL_TLS_VERIFY", "true").strip().lower() not in ("0", "false", "no", "off")
OC_TLS_CONTEXT = ssl.create_default_context()
if not OC_TLS_VERIFY:
    OC_TLS_CONTEXT.check_hostname = False
    OC_TLS_CONTEXT.verify_mode = ssl.CERT_NONE
PORT = int(os.environ.get("PORT", "8080"))
DATA_DIR = os.environ.get("DATA_DIR", "/data")
TMP_ROOT = os.environ.get("TMP_DIR", "/tmp/photo-locations")
MAX_WRITE_BYTES = int(os.environ.get("MAX_WRITE_BYTES", str(2 * 1024**3)))
HEAD_BYTES = int(os.environ.get("HEAD_BYTES", str(128 * 1024)))
TAIL_BYTES = int(os.environ.get("TAIL_BYTES", str(128 * 1024)))
FETCH_THREADS = int(os.environ.get("FETCH_THREADS", "8"))
GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
GOOGLE_MAPS_MAP_ID = os.environ.get("GOOGLE_MAPS_MAP_ID", "").strip()
# OpenStreetMap servers of the map without a Google key. Their usage policies ask that an app can
# switch to other servers without a software update; the browser loads from them directly.
OSM_TILE_URL = os.environ.get("OSM_TILE_URL", "").strip() or "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_TILE_ATTRIBUTION = os.environ.get("OSM_TILE_ATTRIBUTION", "").strip()
NOMINATIM_URL = (os.environ.get("NOMINATIM_URL", "").strip() or "https://nominatim.openstreetmap.org").rstrip("/")
MAX_BATCH = 200
CACHE_VERSION = "1"
CACHE_KEEP_DAYS = 365
STREAM_AFTER = 5  # seconds until a slow request switches to a chunked keep-alive response
KEEPALIVE_EVERY = 10
PREVIEW_DIR = os.path.join(DATA_DIR, "previews")
PREVIEW_PX = 400
PREVIEW_HEAD = 256 * 1024
PREVIEW_CONCURRENCY = int(os.environ.get("PREVIEW_CONCURRENCY", "6"))
# OpenCloud's thumbnailer refuses some ordinary photos (for example JPEGs with a zero-length EXIF
# entry, as some Huawei phones write them). For these the web app asks the backend, which makes the
# preview from the whole file.
IMAGE_PREVIEW_EXTS = {"jpg", "jpeg", "jpe", "png", "webp", "tif", "tiff"}
IMAGE_PREVIEW_MAX_BYTES = int(os.environ.get("IMAGE_PREVIEW_MAX_BYTES", str(64 * 1024**2)))
IMAGE_PREVIEW_MAX_PIXELS = 60_000_000  # JPEGs are decoded at 1/8 size, other formats whole ...
PROGRESSIVE_MAX_PIXELS = 50_000_000  # ... and so are progressive JPEGs, inside the decoder
OWN_CHECK_MAX_BYTES = 128 * 1024**2  # larger JPEGs are checked by ExifTool, not in memory
SCAN_TIMEOUT, SCAN_FILE_TIMEOUT = 60, 15  # seconds for ExifTool: files of a scan together, one alone
GAVE_UP = "ExifTool could not read this file"
WRITE_CONCURRENCY = int(os.environ.get("WRITE_CONCURRENCY", "6"))
METADATA_CONCURRENCY = int(os.environ.get("METADATA_CONCURRENCY", "3"))
# exiftool processes that keep running (see photo_meta._Pool); each uses about 45 MB
EXIFTOOL_PROCESSES = int(os.environ.get("EXIFTOOL_PROCESSES", str(WRITE_CONCURRENCY + METADATA_CONCURRENCY + 2)))
PREVIEW_SLOTS = threading.BoundedSemaphore(PREVIEW_CONCURRENCY)
WRITE_SLOTS = threading.BoundedSemaphore(WRITE_CONCURRENCY)
META_SLOTS = threading.BoundedSemaphore(METADATA_CONCURRENCY)
FETCH_POOL = ThreadPoolExecutor(max_workers=FETCH_THREADS * 2, thread_name_prefix="fetch")
pm.set_processes(EXIFTOOL_PROCESSES)

# Drive ids look like "<storage>$<space>" and, for shares, "<storage>$<space>!<share>"; file ids
# "<storage>$<space>!<node>". Both always contain "$" (so neither can be "." or "..").
ID_RE = re.compile(r"[A-Za-z0-9_@:+=-][A-Za-z0-9._@$!:+=-]{0,299}")


def valid_id(value):
    return isinstance(value, str) and "$" in value and ID_RE.fullmatch(value) is not None


_tmp_reserved = 0
_tmp_cv = threading.Condition()


@contextlib.contextmanager
def tmp_space(nbytes):
    """Reserve temporary disk space for one write. Writes that run at the same time would all see
    the same free space, so each counts what the others reserved: it waits for them to finish
    while that leaves too little, and fails only when it is alone and still doesn't fit."""
    global _tmp_reserved
    os.makedirs(TMP_ROOT, exist_ok=True)
    with _tmp_cv:
        while shutil.disk_usage(TMP_ROOT).free - _tmp_reserved < nbytes:
            if not _tmp_reserved:
                raise ApiError(507, "not enough temporary disk space on the server", code="no-space")
            _tmp_cv.wait(5)
        _tmp_reserved += nbytes
    try:
        yield
    finally:
        with _tmp_cv:
            _tmp_reserved -= nbytes
            _tmp_cv.notify_all()


def log(*parts):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *parts, flush=True)


class ApiError(Exception):
    def __init__(self, status, message, code="error", **extra):
        super().__init__(message)
        self.status, self.message, self.code, self.extra = status, message, code, extra

    def body(self):
        return {"error": self.message, "code": self.code, "httpStatus": self.status, **self.extra}


# --- metadata cache ---------------------------------------------------------------------------

_db_lock = threading.Lock()
_db = None


def cache_init():
    global _db
    os.makedirs(DATA_DIR, exist_ok=True)
    _db = sqlite3.connect(os.path.join(DATA_DIR, "metadata-cache.sqlite3"), check_same_thread=False)
    with _db_lock:
        _db.execute("PRAGMA journal_mode=WAL")
        _db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL, t INTEGER NOT NULL)")
        _db.execute("CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT NOT NULL, t INTEGER NOT NULL)")
        cur = _db.execute("DELETE FROM meta WHERE t < ?", (int(time.time()) - CACHE_KEEP_DAYS * 86400,))
        _db.commit()
        n = _db.execute("SELECT COUNT(*) FROM meta").fetchone()[0]
    log(f"cache: {n} entries ({cur.rowcount} expired entries removed)")


def _cache_key(user, file_id, etag):
    # Per user: a cached result is only returned to a user who could read the file before.
    return hashlib.sha256(f"{CACHE_VERSION}\0{user}\0{file_id}\0{etag}".encode()).hexdigest()


def cache_get(user, file_id, etag):
    if not file_id or not etag:
        return None
    k = _cache_key(user, file_id, etag)
    with _db_lock:
        row = _db.execute("SELECT v, t FROM meta WHERE k = ?", (k,)).fetchone()
        if row and row[1] < time.time() - 86400:
            _db.execute("UPDATE meta SET t = ? WHERE k = ?", (int(time.time()), k))
            _db.commit()
    return json.loads(row[0]) if row else None


def cache_put(user, file_id, etag, value):
    cache_put_many(user, [(file_id, etag, value)])


def cache_put_many(user, items):
    """Stores (file_id, etag, value) results in one transaction (one write to disk for all)."""
    now = int(time.time())
    rows = [(_cache_key(user, file_id, etag), json.dumps(value), now) for file_id, etag, value in items
            if file_id and etag]
    if rows:
        with _db_lock:
            _db.executemany("INSERT OR REPLACE INTO meta (k, v, t) VALUES (?, ?, ?)", rows)
            _db.commit()


# --- per-user settings: the hints a user hid for good ("Don't show again") -------------------

HINT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


def _settings_key(user):
    return hashlib.sha256(f"settings\0{user}".encode()).hexdigest()


def settings_get(user):
    with _db_lock:
        row = _db.execute("SELECT v FROM settings WHERE k = ?", (_settings_key(user),)).fetchone()
    try:
        hidden = json.loads(row[0]).get("hiddenHints", []) if row else []
    except (ValueError, AttributeError):
        hidden = []
    return {"hiddenHints": [h for h in hidden if isinstance(h, str) and HINT_RE.fullmatch(h)]}


# --- OpenCloud WebDAV client ------------------------------------------------------------------

_tls = threading.local()


def _connection():
    conn = getattr(_tls, "conn", None)
    if conn is None:
        # blocksize: uploads are sent in 1 MiB pieces (the default is 8 KiB)
        if OC.scheme == "https":
            conn = http.client.HTTPSConnection(OC.hostname, OC.port or 443, timeout=300, context=OC_TLS_CONTEXT,
                                               blocksize=1 << 20)
        else:
            conn = http.client.HTTPConnection(OC.hostname, OC.port or 80, timeout=300, blocksize=1 << 20)
        _tls.conn = conn
    return conn


def _drop_connection():
    conn = getattr(_tls, "conn", None)
    if conn is not None:
        conn.close()
    _tls.conn = None


def oc_request(method, path, token, headers=None, body=None, body_len=None, sink=None, limit=None):
    """One request to OpenCloud. Returns (status, lower-case headers, body bytes).

    sink: file object that receives a 2xx response body (streamed, at most `limit` bytes).
    limit: without sink, read at most this many bytes of the body (rest is discarded).
    """
    hdrs = {"Authorization": token, "User-Agent": f"photo-locations/{VERSION}"}
    hdrs.update(headers or {})
    if body is not None:
        hdrs["Content-Length"] = str(body_len)
    for attempt in (1, 2):
        conn = _connection()
        try:
            if body is not None:
                body.seek(0)
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            rh = {k.lower(): v for k, v in resp.getheaders()}
            if sink is not None and 200 <= resp.status < 300:
                size = int(rh.get("content-length") or -1)
                if limit is not None and size > limit:
                    _drop_connection()
                    raise ApiError(413, f"the file is larger than {limit // 1024**2} MiB", code="too-large")
                n = 0
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    n += len(chunk)
                    if limit is not None and n > limit:
                        _drop_connection()
                        raise ApiError(413, f"the file is larger than {limit // 1024**2} MiB", code="too-large")
                    sink.write(chunk)
                if size >= 0 and n != size:
                    _drop_connection()
                    raise ApiError(502, "download from OpenCloud was incomplete", code="upstream")
                data = b""
            elif limit is not None:
                data = resp.read(limit)
                if not resp.isclosed():  # longer than we wanted, e.g. a Range header was ignored
                    _drop_connection()
            else:
                data = resp.read()
            if rh.get("connection", "").lower() == "close":
                _drop_connection()
            return resp.status, rh, data
        except (http.client.HTTPException, OSError) as e:
            _drop_connection()
            if attempt == 2:
                raise ApiError(502, f"OpenCloud request failed: {e}", code="upstream") from e
    raise AssertionError("unreachable")


def dav_path(space_id, path):
    if not valid_id(space_id):
        raise ApiError(400, "invalid spaceId", code="bad-request")
    if (not isinstance(path, str) or not path.startswith("/") or len(path) > 4096 or "\x00" in path
            or any(seg in (".", "..") for seg in path.split("/"))):
        raise ApiError(400, "invalid path", code="bad-request")
    return ("/remote.php/dav/spaces/" + urllib.parse.quote(space_id, safe="$!:@=+")
            + urllib.parse.quote(path, safe="/"))


def norm_etag(value):
    if not value:
        return ""
    value = str(value).strip()
    if value.startswith("W/"):
        value = value[2:]
    return value.strip('"')


def upstream_error(status, what):
    errors = {
        401: (401, "OpenCloud rejected the session token", "unauthorized"),
        403: (403, f"no permission to {what}", "forbidden"),
        404: (404, "file not found (moved or deleted?)", "not-found"),
        409: (409, "the file changed since it was scanned", "changed"),
        412: (409, "the file changed since it was scanned", "changed"),
        423: (423, "the file is locked", "locked"),
        425: (425, "OpenCloud is still processing this file, try again in a moment", "processing"),
        507: (507, "not enough storage space (quota)", "quota"),
    }
    st, msg, code = errors.get(status, (502, f"OpenCloud answered HTTP {status} when trying to {what}", "upstream"))
    return ApiError(st, msg, code=code)


def propfind_etag(path, token):
    body = (b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>')
    st, _, data = oc_request("PROPFIND", path, token, headers={"Depth": "0", "Content-Type": "application/xml"},
                             body=_Bytes(body), body_len=len(body))
    m = re.search(rb"<d:getetag>([^<]*)</d:getetag>", data or b"")
    return norm_etag(m.group(1).decode()) if st == 207 and m else ""


def propfind_stat(path, token):
    """(etag, size) of a file; raises ApiError when OpenCloud can't tell."""
    body = (b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/><d:getcontentlength/>'
            b'</d:prop></d:propfind>')
    st, _, data = oc_request("PROPFIND", path, token, headers={"Depth": "0", "Content-Type": "application/xml"},
                             body=_Bytes(body), body_len=len(body))
    if st != 207:
        raise upstream_error(st, "read the file")
    etag = re.search(rb"<d:getetag>([^<]*)</d:getetag>", data or b"")
    size = re.search(rb"<d:getcontentlength>(\d+)</d:getcontentlength>", data or b"")
    return (norm_etag(html.unescape(etag.group(1).decode())) if etag else "", int(size.group(1)) if size else 0)


def list_versions(file_id, token):
    """[(href, etag)] of the versions OpenCloud keeps of a file: the content each write replaced,
    with the etag the file had then."""
    body = b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
    st, _, data = oc_request("PROPFIND", "/remote.php/dav/meta/" + urllib.parse.quote(file_id, safe="$!:@=+") + "/v",
                             token, headers={"Depth": "1", "Content-Type": "application/xml"}, body=_Bytes(body),
                             body_len=len(body))
    if st != 207:
        raise upstream_error(st, "list the versions of the file")
    found = []
    for block in re.findall(rb"<d:response>(.*?)</d:response>", data or b"", re.S):
        href = re.search(rb"<d:href>([^<]+)</d:href>", block)
        etag = re.search(rb"<d:getetag>([^<]*)</d:getetag>", block)
        if href and etag:
            found.append((html.unescape(href.group(1).decode()), norm_etag(html.unescape(etag.group(1).decode()))))
    return found


class _Bytes:
    """Seekable request body from bytes (oc_request rewinds bodies before a retry)."""

    def __init__(self, data):
        self.data, self.pos = data, 0

    def seek(self, pos):
        self.pos = pos

    def read(self, n=-1):
        end = len(self.data) if n is None or n < 0 else self.pos + n
        chunk = self.data[self.pos:end]
        self.pos += len(chunk)
        return chunk


def token_seconds_left(token):
    try:
        payload = token.split(None, 1)[1].split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return float(json.loads(base64.urlsafe_b64decode(payload))["exp"]) - time.time()
    except (IndexError, KeyError, ValueError, TypeError):
        return None


# --- who is asking -----------------------------------------------------------------------------

_users = {}  # sha256(token) -> (user id, valid until)
_users_lock = threading.Lock()
USER_CACHE_SECONDS = 300


def user_of(token):
    """The id of the user a bearer token belongs to, as OpenCloud says (Graph /me). Request headers
    like X-Remote-User are not trusted, so the backend stays safe even when other clients than
    OpenCloud's proxy can reach it. Remembered for 5 minutes at most, never past the token's expiry."""
    key = hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
    now = time.time()
    with _users_lock:
        hit = _users.get(key)
        if hit and hit[1] > now:
            return hit[0]
    try:
        st, _, data = oc_request("GET", "/graph/v1.0/me?%24select=id", token, limit=1 << 16)
    except ValueError as e:  # a token http.client refuses to send
        raise ApiError(401, "invalid session token", code="unauthorized") from e
    finally:
        _drop_connection()
    if st == 401:
        raise ApiError(401, "OpenCloud rejected the session token", code="unauthorized")
    if st != 200:
        raise upstream_error(st, "check the sign-in")
    try:
        user = json.loads(data)["id"]
    except (ValueError, KeyError, TypeError):
        user = None
    if not isinstance(user, str) or not user:
        raise ApiError(502, "OpenCloud returned no user id", code="upstream")
    left = token_seconds_left(token)
    until = now + max(0.0, min(USER_CACHE_SECONDS, left if left is not None else 60))
    with _users_lock:
        if len(_users) > 10000:
            for k in [k for k, v in _users.items() if v[1] <= now]:
                del _users[k]
        _users[key] = (user, until)
    return user


# --- endpoints --------------------------------------------------------------------------------

def ep_config(user, token, body):
    return {
        "version": VERSION,
        "googleMapsApiKey": GOOGLE_MAPS_API_KEY,
        "googleMapsMapId": GOOGLE_MAPS_MAP_ID,
        "osmTileUrl": OSM_TILE_URL,
        "osmTileAttribution": OSM_TILE_ATTRIBUTION,
        "nominatimUrl": NOMINATIM_URL,
        "maxWriteBytes": MAX_WRITE_BYTES,
        "writeConcurrency": WRITE_CONCURRENCY,
        "photoExtensions": sorted(pm.PHOTO_EXTS),
        "videoExtensions": sorted(pm.VIDEO_EXTS),
        "writableExtensions": sorted(pm.WRITABLE_EXTS),
        "previewExtensions": sorted(pm.RAW_PREVIEW_EXTS),
        "imagePreviewExtensions": sorted(IMAGE_PREVIEW_EXTS),
        "settings": settings_get(user),
    }


def _fetch_head(token, space_id, f):
    """The first HEAD_BYTES of a file: (head, size of the file, etag)."""
    wanted = {"Range": f"bytes=0-{HEAD_BYTES - 1}"} if f["size"] > HEAD_BYTES else {}
    st, h, head = oc_request("GET", dav_path(space_id, f["path"]), token, headers=wanted, limit=HEAD_BYTES)
    if st not in (200, 206):
        raise upstream_error(st, "read the file")
    m = re.search(r"/(\d+)\s*$", h.get("content-range", "")) if st == 206 else None
    size = int(m.group(1) if m else h.get("content-length") or 0)
    return head, max(size, len(head)), norm_etag(h.get("etag"))


def _fetch_tail(token, space_id, f, size):
    """The last TAIL_BYTES of a file, without what the head has already."""
    start = max(HEAD_BYTES, size - TAIL_BYTES)
    if start >= size:
        return b""
    st, _, tail = oc_request("GET", dav_path(space_id, f["path"]), token,
                             headers={"Range": f"bytes={start}-{size - 1}"}, limit=TAIL_BYTES)
    return tail if st == 206 else b""


def _read_file(token, space_id, f):
    """Capture time and location of a file: (summary, etag, None), or (None, etag, item) when
    ExifTool has to read it (_read_with_exiftool). Most photos need one request: their metadata is
    in the head, and the own reader (fast_meta) tells when the end of the file could add something."""
    ext = pm.ext_of(f["path"])
    head, size, etag = _fetch_head(token, space_id, f)
    tail = None
    if ext in fast_meta.FAST_EXTS:
        try:
            rec, more, ended = fast_meta.read_more(head, b"", size, ext)
            if more:
                tail = _fetch_tail(token, space_id, f, size)
                rec, _, ended = fast_meta.read_more(head, tail, size, ext)
            summary = pm.summarize(rec)
            if ended or summary["taken"] or summary["location"]:
                return summary, etag, None
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001 - ExifTool reads what the own reader trips over
            log(f"own metadata reader failed on a .{ext} file ({type(e).__name__}), ExifTool reads it")
    if tail is None:
        tail = _fetch_tail(token, space_id, f, size)
    return None, etag, (ext, head, tail, size)


def _sparse_copy(local, head, tail, total):
    """A local file of the original size with the head and tail in place (the rest is a hole),
    for ExifTool."""
    with open(local, "wb") as out:
        out.truncate(total)
        out.write(head)
        if tail:
            out.seek(total - len(tail))
            out.write(tail)
    return local


def _read_with_exiftool(items):
    """Summaries of files from their head and tail; items are (ext, head, tail, size). If ExifTool
    gives up on them together, it gets each one alone: one file must not cost the others."""
    if not items:
        return []
    tmpdir = tempfile.mkdtemp(dir=TMP_ROOT)
    try:
        paths = [_sparse_copy(os.path.join(tmpdir, f"{i}.{ext}"), *rest) for i, (ext, *rest) in enumerate(items)]
        try:
            records = pm.read(paths, timeout=SCAN_TIMEOUT)
        except pm.ExifToolError:
            records, end = {}, time.monotonic() + 2 * SCAN_TIMEOUT
            for path in paths:
                try:
                    records.update(pm.read([path], timeout=SCAN_FILE_TIMEOUT) if time.monotonic() < end else {})
                except pm.ExifToolError:
                    pass
                records.setdefault(path, {"ExifTool:Error": GAVE_UP})
        return [pm.summarize(records.get(path, {})) for path in paths]
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _file_args(f):
    if not isinstance(f, dict):
        raise ApiError(400, "files[] entries must be objects", code="bad-request")
    file_id, path = str(f.get("fileId") or ""), f.get("path")
    try:
        size = int(f.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if not isinstance(path, str):
        raise ApiError(400, "files[] entries need fileId and path", code="bad-request")
    if not valid_id(file_id):
        raise ApiError(400, "invalid fileId", code="bad-request")
    return {"fileId": file_id, "path": path, "etag": norm_etag(f.get("etag")), "size": max(size, 0)}


def ep_metadata(user, token, body):
    space_id = body.get("spaceId")
    files = body.get("files")
    if not isinstance(files, list) or len(files) > MAX_BATCH:
        raise ApiError(400, f"files must be a list of at most {MAX_BATCH} entries", code="bad-request")
    files = [_file_args(f) for f in files]
    results, todo = {}, []
    for f in files:
        dav_path(space_id, f["path"])  # validates the input
        if pm.ext_of(f["path"]) not in pm.PHOTO_EXTS | pm.VIDEO_EXTS:
            results[f["fileId"]] = {"error": "not a photo or video type", "code": "unsupported"}
            continue
        hit = cache_get(user, f["fileId"], f["etag"])
        if hit is not None:
            results[f["fileId"]] = dict(hit, etag=f["etag"], cached=True)
        else:
            todo.append(f)
    if not todo:
        return {"results": results}
    with META_SLOTS:
        def read(f):
            try:
                return _read_file(token, space_id, f), None
            except ApiError as e:
                return None, e

        answers = list(FETCH_POOL.map(read, todo))
        for _, err in answers:
            if err is not None and err.status == 401:
                raise err
        for_exiftool = [res[2] for res, _ in answers if res and res[2]]
        from_exiftool = iter(_read_with_exiftool(for_exiftool))
        rows = []
        for f, (res, err) in zip(todo, answers):
            if err is not None:
                results[f["fileId"]] = {"error": err.message, "code": err.code}
                continue
            summary, etag, item = res
            summary, etag = next(from_exiftool) if item else summary, etag or f["etag"]
            results[f["fileId"]] = dict(summary, etag=etag)
            if summary.get("error") != GAVE_UP:
                rows.append((f["fileId"], etag, summary))
        cache_put_many(user, rows)
    log(f"user={user[:8]} metadata space={space_id[-12:]} files={len(files)} read={len(todo)} "
        f"exiftool={len(for_exiftool)}")
    return {"results": results}


def _number(body, key, limit):
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > limit:
        raise ApiError(400, f"{key} must be a number between -{limit} and {limit}", code="bad-request")
    return float(value)


def _picture_digest(data):
    """Digest of everything in a JPEG that a viewer decodes: all segments but the APPn and comment
    ones, and every byte from the image data on."""
    h, pos = hashlib.sha256(), 2
    while data[pos] == 0xFF:
        m = data[pos + 1]
        if m == 0xDA:
            h.update(memoryview(data)[pos:])
            return h.hexdigest(), pos
        if m == 0xFF:
            pos += 1
        elif m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
            pos += 2
        else:
            end = pos + 2 + (data[pos + 2] << 8 | data[pos + 3])
            if not (0xE0 <= m <= 0xEF or m == 0xFE):
                h.update(data[pos:end])
            pos = end
    raise ValueError("no image data")


def _own_look(local, ext):
    """(metadata record, digest of the picture) of a JPEG, read here in a few ms; None if that
    isn't enough to write into it safely."""
    if ext not in ("jpg", "jpeg", "jpe") or os.path.getsize(local) > OWN_CHECK_MAX_BYTES:
        return None
    with open(local, "rb") as fh:
        data = fh.read()
    try:
        rec, _, ended = fast_meta.read_more(data, b"", len(data), ext)
        digest, picture = _picture_digest(data)
    except Exception as e:  # noqa: BLE001 - ExifTool looks at what is odd
        log(f"own check failed on a .{ext} file ({type(e).__name__}), ExifTool does it")
        return None
    # an XMP location has to be replaced as well, also one that is no valid coordinate
    if data.find(b":GPSL", 0, picture) >= 0 and not {"XMP:GPSLatitude", "XMP:GPSLongitude"} <= set(rec):
        return None
    return (rec, digest) if ended else None


def _exiftool_look(local):
    rec = pm.read([local], with_hash=True)[local]  # metadata and image hash in one command
    return rec, rec.get("ImageDataHash")


def ep_location(user, token, body):
    f = _file_args(body)
    space_id = body.get("spaceId")
    clear = body.get("clear") is True
    overwrite = body.get("overwrite") is True
    lat = lon = 0.0
    if not clear:
        lat, lon = _number(body, "latitude", 90), _number(body, "longitude", 180)
    ext = pm.ext_of(f["path"])
    if ext not in pm.WRITABLE_EXTS:
        raise ApiError(415, f"locations can't be written into .{ext} files", code="unsupported")
    if f["size"] <= 0:
        raise ApiError(400, "size is required", code="bad-request")
    if f["size"] > MAX_WRITE_BYTES:
        raise ApiError(413, f"the file is larger than {MAX_WRITE_BYTES // 1024**2} MiB", code="too-large")
    path = dav_path(space_id, f["path"])

    # OpenCloud checks the token when a request starts: it must stay valid until the upload
    # begins. The web app renews tokens about a minute before they expire, so ask it to retry.
    left = token_seconds_left(token)
    needed = 15 + f["size"] / 40e6
    if left is not None and left < needed:
        raise ApiError(503, "session token is about to be renewed, retrying shortly", code="token-expiring",
                       retryAfter=5)

    with WRITE_SLOTS, tmp_space(2.2 * f["size"] + 200 * 1024**2):
        # The own check also covers what follows the picture in the file, where ExifTool may have
        # to change something. If it objects, the write starts over with ExifTool's check.
        return (_write_location(user, token, f, path, ext, lat, lon, clear, overwrite, own_check=True)
                or _write_location(user, token, f, path, ext, lat, lon, clear, overwrite, own_check=False))


def _write_location(user, token, f, path, ext, lat, lon, clear, overwrite, own_check):
    """Downloads the file, changes its location, checks the result and uploads it. Returns the answer
    of ep_location, or None if the own check found the picture changed."""
    tmpdir = tempfile.mkdtemp(dir=TMP_ROOT)
    try:
        t0 = time.perf_counter()
        local = os.path.join(tmpdir, f"file.{ext}")
        try:
            # at most the size the scan saw: temporary space was reserved for that
            with open(local, "wb") as out:
                st, h, _ = oc_request("GET", path, token, sink=out, limit=f["size"])
        except ApiError as e:
            if e.code == "too-large":
                raise ApiError(409, "the file changed since it was scanned, scan again", code="changed") from e
            raise
        if st != 200:
            raise upstream_error(st, "download the file")
        etag = norm_etag(h.get("etag"))
        if f["etag"] and etag and etag != f["etag"]:
            raise ApiError(409, "the file changed since it was scanned, scan again", code="changed")

        t1 = time.perf_counter()
        look = _own_look(local, ext) if own_check else None
        own_check = look is not None
        rec, picture = look or _exiftool_look(local)
        before = pm.summarize(rec)
        size = os.path.getsize(local)
        if clear and not before["location"]:
            return {"status": "unchanged", "etag": etag, "size": size, "metadata": before}
        if not clear and before["location"]:
            if pm.matches(before["location"], lat, lon, ext):
                return {"status": "unchanged", "etag": etag, "size": size, "metadata": before}
            if not overwrite:
                return {"status": "skipped", "reason": "has-location", "etag": etag, "size": size,
                        "metadata": before}

        pm.write(local, ext, rec, lat, lon, clear)
        rec_after, picture_after = (own_check and _own_look(local, ext)) or _exiftool_look(local)
        if own_check and picture_after != picture:
            return None
        after = pm.summarize(rec_after)
        landed = after["location"] is None if clear else pm.matches(after["location"], lat, lon, ext)
        if not landed:
            raise ApiError(500, "the new location could not be verified, nothing was uploaded", code="verify")
        if after["taken"] != before["taken"]:
            raise ApiError(500, "the capture time changed unexpectedly, nothing was uploaded", code="verify")
        if picture_after != picture:
            raise ApiError(500, "the image data changed unexpectedly, nothing was uploaded", code="verify")

        t2 = time.perf_counter()
        size = os.path.getsize(local)
        with open(local, "rb") as fh:
            headers = {"Content-Type": "application/octet-stream"}
            if etag:
                headers["If-Match"] = f'"{etag}"'
            st, h, _ = oc_request("PUT", path, token, headers=headers, body=fh, body_len=size)
        if st not in (200, 201, 204):
            raise upstream_error(st, "save the file")
        new_etag = norm_etag(h.get("etag") or h.get("oc-etag")) or propfind_etag(path, token)
        cache_put(user, f["fileId"], new_etag, after)
        t3 = time.perf_counter()
        status = "cleared" if clear else "written"
        where = "" if clear else f" to {lat:.5f},{lon:.5f}"
        log(f"user={user[:8]} {status} file={f['fileId'][-12:]} ext={ext} size={size}{where} "
            f"in {t3 - t0:.2f}s (get {t1 - t0:.2f}, exiftool {t2 - t1:.2f}, put {t3 - t2:.2f})")
        return {"status": status, "etag": new_etag, "size": size, "metadata": after}
    except pm.ExifToolError as e:
        msg = str(e).replace(tmpdir + "/", "")  # no server paths in messages
        raise ApiError(422, f"ExifTool could not write this file: {msg}", code="exiftool") from e
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


VERSION_HREF_RE = re.compile(r"/remote\.php/dav/meta/[^/\s?#]+/v/[^/\s?#]+")
RESTORE_TRIES = 6  # OpenCloud answers 425 while it still processes the upload of the write


def ep_restore(user, token, body):
    """Undo of a write: puts back the version of the file that has the etag `previousEtag`, the
    content the write replaced (OpenCloud keeps it as a version). Only while the file still has the
    etag the write gave it (`etag`), so a change made since is not undone."""
    f = _file_args(body)
    space_id = body.get("spaceId")
    previous = norm_etag(body.get("previousEtag"))
    if not f["etag"] or not previous:
        raise ApiError(400, "etag and previousEtag are required", code="bad-request")
    path = dav_path(space_id, f["path"])
    ext = pm.ext_of(f["path"])
    with WRITE_SLOTS:
        t0 = time.perf_counter()
        if propfind_stat(path, token)[0] != f["etag"]:
            raise ApiError(409, "the file changed after the location was written", code="changed")
        hrefs = [urllib.parse.urlsplit(h).path.rstrip("/") for h, e in list_versions(f["fileId"], token) if e == previous]
        if not hrefs:
            raise ApiError(404, "OpenCloud no longer has the previous version of this file", code="no-version")
        if not VERSION_HREF_RE.fullmatch(hrefs[-1]):
            raise ApiError(502, "OpenCloud listed the version at an unexpected address", code="upstream")
        # A COPY of a version restores it, as in the Versions panel of Files. The content the file
        # has then becomes a version in turn: even a change made right after the check above stays.
        for attempt in range(RESTORE_TRIES):
            st, _, _ = oc_request("COPY", hrefs[-1], token)
            if st != 425 or attempt == RESTORE_TRIES - 1:
                break
            time.sleep(min(0.5 * 2 ** attempt, 4))
        if st not in (200, 201, 204):
            raise upstream_error(st, "restore the previous version")
        # The file is restored: what follows only informs the app and must not report a failure.
        new_etag, size, meta = "", 0, None
        try:
            new_etag, size = propfind_stat(path, token)
            meta, _, item = _read_file(token, space_id, dict(f, size=size))
            if item:
                meta = _read_with_exiftool([item])[0]
            cache_put(user, f["fileId"], new_etag, meta)
        except Exception as e:  # noqa: BLE001
            log(f"user={user[:8]} restored file={f['fileId'][-12:]}, reading it again failed: {e!r}")
        log(f"user={user[:8]} restored file={f['fileId'][-12:]} ext={ext} size={size} "
            f"in {time.perf_counter() - t0:.2f}s")
        return {"status": "restored", "etag": new_etag, "size": size, "metadata": meta}


def ep_settings(user, token, body):
    """Saves the hints the user hid for good; the config endpoint returns them."""
    hidden = body.get("hiddenHints")
    if (not isinstance(hidden, list) or len(hidden) > 50
            or not all(isinstance(h, str) and HINT_RE.fullmatch(h) for h in hidden)):
        raise ApiError(400, "hiddenHints must be a list of at most 50 hint names", code="bad-request")
    value = {"hiddenHints": sorted(set(hidden))}
    with _db_lock:
        _db.execute("INSERT OR REPLACE INTO settings (k, v, t) VALUES (?, ?, ?)",
                    (_settings_key(user), json.dumps(value), int(time.time())))
        _db.commit()
    return value


class Binary:
    """A non-JSON answer of an endpoint."""

    def __init__(self, data, content_type, cache_control):
        self.data, self.content_type, self.cache_control = data, content_type, cache_control


_TRANSPOSE = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
              5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
              8: Image.Transpose.ROTATE_90}


def _preview_file(user, file_id, etag):
    k = hashlib.sha256(f"p1\0{user}\0{file_id}\0{etag}".encode()).hexdigest()
    return os.path.join(PREVIEW_DIR, k[:2], k + ".jpg")


def _raw_previews(head, size, ext):
    """Where the previews in a RAW file are, and its orientation."""
    if ext in fast_meta.FAST_EXTS:
        try:
            regions, orientation = fast_meta.raw_previews(head, size)
            if regions:
                return regions, orientation
        except Exception as e:  # noqa: BLE001 - ExifTool looks at what is odd
            log(f"own preview search failed on a .{ext} file ({type(e).__name__}), ExifTool does it")
    tmpdir = tempfile.mkdtemp(dir=TMP_ROOT)
    try:
        return pm.preview_regions(_sparse_copy(os.path.join(tmpdir, "head." + ext), head, b"", size))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _make_preview(token, path, ext):
    """The embedded JPEG preview of a RAW file, scaled to PREVIEW_PX and turned upright.
    Reads only the file's head (where the preview's position is stored) and the preview itself."""
    st, h, head = oc_request("GET", path, token, headers={"Range": f"bytes=0-{PREVIEW_HEAD - 1}"}, limit=PREVIEW_HEAD)
    if st not in (200, 206):
        raise upstream_error(st, "read the file")
    m = re.search(r"/(\d+)\s*$", h.get("content-range", ""))
    total = int(m.group(1)) if m else len(head)
    regions, orientation = _raw_previews(head, total, ext)
    for start, length in regions:
        if start + length > total:
            continue
        if start + length <= len(head):
            data = head[start:start + length]
        else:
            st, _, data = oc_request("GET", path, token, headers={"Range": f"bytes={start}-{start + length - 1}"},
                                     limit=length)
            if st != 206 or len(data) != length:
                continue
        if data[:2] != b"\xff\xd8":
            continue
        try:
            img = Image.open(BytesIO(data), formats=("JPEG",))
            img.draft("RGB", (PREVIEW_PX, PREVIEW_PX))
            img = img.convert("RGB")
            img.thumbnail((PREVIEW_PX, PREVIEW_PX))
            if orientation in _TRANSPOSE:
                img = img.transpose(_TRANSPOSE[orientation])
            out = BytesIO()
            img.save(out, "JPEG", quality=80, optimize=True)
            return out.getvalue(), norm_etag(h.get("etag"))
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    raise ApiError(404, "this file has no preview", code="no-preview")


def _make_image_preview(token, path, ext):
    """A preview of an ordinary photo (IMAGE_PREVIEW_EXTS) whose thumbnail OpenCloud refused to make,
    scaled to PREVIEW_PX and turned upright. Downloads the whole file (at most IMAGE_PREVIEW_MAX_BYTES)."""
    tmpdir = tempfile.mkdtemp(dir=TMP_ROOT)
    try:
        local = os.path.join(tmpdir, "image." + ext)
        with open(local, "wb") as sink:
            st, h, _ = oc_request("GET", path, token, sink=sink, limit=IMAGE_PREVIEW_MAX_BYTES)
        if st != 200:
            raise upstream_error(st, "read the file")
        try:
            # only what IMAGE_PREVIEW_EXTS promises: Pillow would open some 40 other formats
            with Image.open(local, formats=("JPEG", "PNG", "WEBP", "TIFF")) as img:
                pixels = img.width * img.height
                if (img.info.get("progressive") and pixels > PROGRESSIVE_MAX_PIXELS
                        or img.format not in ("JPEG", "MPO") and pixels > IMAGE_PREVIEW_MAX_PIXELS):
                    raise ApiError(404, "this file has no preview", code="no-preview")
                try:
                    orientation = img.getexif().get(0x0112)
                except Exception:  # an unreadable EXIF block must not cost the preview
                    orientation = None
                img.draft("RGB", (PREVIEW_PX, PREVIEW_PX))
                small = img.convert("RGB")
            small.thumbnail((PREVIEW_PX, PREVIEW_PX))
            if orientation in _TRANSPOSE:
                small = small.transpose(_TRANSPOSE[orientation])
            out = BytesIO()
            small.save(out, "JPEG", quality=80, optimize=True)
            return out.getvalue(), norm_etag(h.get("etag"))
        except ApiError:
            raise
        except Exception:  # Pillow raises many kinds of errors for files it can't decode
            raise ApiError(404, "this file has no preview", code="no-preview")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def ep_preview(user, token, query):
    space_id, path = query.get("spaceId"), query.get("path")
    file_id, etag = str(query.get("fileId") or ""), norm_etag(query.get("etag"))
    dav = dav_path(space_id, path)
    ext = pm.ext_of(path)
    if ext in pm.RAW_PREVIEW_EXTS:
        make = _make_preview
    elif ext in IMAGE_PREVIEW_EXTS:
        make = _make_image_preview
    else:
        raise ApiError(415, "previews are made for RAW files and common photo formats only", code="unsupported")
    cache_control = "private, max-age=31536000, immutable"
    cached = _preview_file(user, file_id, etag) if file_id and etag else None
    if cached and os.path.exists(cached):
        with open(cached, "rb") as fh:
            return Binary(fh.read(), "image/jpeg", cache_control)
    with PREVIEW_SLOTS:
        data, real_etag = make(token, dav, ext)
    if file_id and real_etag:
        target = _preview_file(user, file_id, real_etag)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = f"{target}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, target)
    return Binary(data, "image/jpeg", cache_control if real_etag == etag else "no-store")


def previews_expire():
    """Remove previews nobody asked for in CACHE_KEEP_DAYS (their files changed or are gone)."""
    cutoff, removed = time.time() - CACHE_KEEP_DAYS * 86400, 0
    for root, _, files in os.walk(PREVIEW_DIR):
        for name in files:
            p = os.path.join(root, name)
            try:
                if os.stat(p).st_atime < cutoff and os.stat(p).st_mtime < cutoff:
                    os.remove(p)
                    removed += 1
            except OSError:
                pass
    return removed


ROUTES = {
    ("GET", PREFIX + "/v1/config"): ep_config,
    ("POST", PREFIX + "/v1/metadata"): ep_metadata,
    ("POST", PREFIX + "/v1/location"): ep_location,
    ("POST", PREFIX + "/v1/restore"): ep_restore,
    ("POST", PREFIX + "/v1/settings"): ep_settings,
    ("GET", PREFIX + "/v1/preview"): ep_preview,
}


# --- HTTP server ------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "photo-locations"
    sys_version = ""
    timeout = 120  # idle or slow clients (reading the request, writing the answer)

    def log_message(self, fmt, *args):  # requests are logged by the endpoints
        pass

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _send(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _dispatch(self, method):
        path = urllib.parse.urlsplit(self.path).path
        if method == "GET" and path == "/healthz":
            return self._send(200, {"ok": True, "version": VERSION})
        fn = ROUTES.get((method, path))
        if fn is None:
            return self._send(404, {"error": "not found", "code": "not-found", "httpStatus": 404})
        token = (self.headers.get("Authorization") or "").strip()
        if not token.lower().startswith("bearer ") or len(token) > 16384:
            return self._send(401, {"error": "not authenticated", "code": "unauthorized", "httpStatus": 401})
        try:
            user = user_of(token)
        except ApiError as e:
            return self._send(e.status, e.body())
        body = {}
        if fn is ep_preview:
            query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}
            try:
                res = fn(user, token, query)
            except ApiError as e:
                return self._send(e.status, e.body())
            except Exception as e:  # noqa: BLE001
                log(f"user={user[:8]} preview error: {e!r}")
                return self._send(500, {"error": "internal error", "code": "internal", "httpStatus": 500})
            finally:
                _drop_connection()
            self.send_response(200)
            self.send_header("Content-Type", res.content_type)
            self.send_header("Cache-Control", res.cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(res.data)))
            self.end_headers()
            self.wfile.write(res.data)
            return
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > 2_000_000:
                return self._send(413, {"error": "request too large", "code": "bad-request", "httpStatus": 413})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, RecursionError):  # RecursionError: absurdly deep nesting
                body = None
            if not isinstance(body, dict):
                return self._send(400, {"error": "body must be a JSON object", "code": "bad-request", "httpStatus": 400})
        self._run(fn, user, token, body)

    def _run(self, fn, user, token, body):
        result = {}

        def work():
            try:
                result["status"], result["body"] = 200, fn(user, token, body)
            except ApiError as e:
                result["status"], result["body"] = e.status, e.body()
            except Exception as e:  # noqa: BLE001 - report, don't kill the connection
                log(f"user={user[:8]} internal error: {e!r}")
                result["status"], result["body"] = 500, {"error": "internal error", "code": "internal", "httpStatus": 500}
            finally:
                _drop_connection()  # this thread ends now, close its connection to OpenCloud

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        worker.join(STREAM_AFTER)
        if not worker.is_alive():
            return self._send(result["status"], result["body"])
        # Slow request: answer now and keep the connection busy until the result is ready.
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            while True:
                worker.join(KEEPALIVE_EVERY)
                if not worker.is_alive():
                    break
                self.wfile.write(b"1\r\n \r\n")
                self.wfile.flush()
            data = json.dumps(result["body"]).encode()
            self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(data), data))
            self.wfile.flush()
        except OSError:  # client went away; a running write still completes
            worker.join()
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


def check_settings():
    for name, url in (("OSM_TILE_URL", OSM_TILE_URL), ("NOMINATIM_URL", NOMINATIM_URL)):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.netloc or re.search(r"[\s\"'<>\\]", url):
            raise SystemExit(f"{name} must be an http(s) URL, got {url!r}")
    if not all(p in OSM_TILE_URL for p in ("{z}", "{x}", "{y}")):
        raise SystemExit(f"OSM_TILE_URL must contain {{z}}, {{x}} and {{y}}, got {OSM_TILE_URL!r}")


def main():
    check_settings()
    shutil.rmtree(TMP_ROOT, ignore_errors=True)
    os.makedirs(TMP_ROOT, exist_ok=True)
    cache_init()
    os.makedirs(PREVIEW_DIR, exist_ok=True)
    log(f"previews: {previews_expire()} expired previews removed")
    log(f"photo-locations api {VERSION} on :{PORT}, OpenCloud at {OC.geturl()}, "
        f"Google Maps key {'set' if GOOGLE_MAPS_API_KEY else 'not set'}")
    log(f"OpenStreetMap servers: tiles {urllib.parse.urlsplit(OSM_TILE_URL).netloc}, "
        f"search {urllib.parse.urlsplit(NOMINATIM_URL).netloc}")
    Server(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
