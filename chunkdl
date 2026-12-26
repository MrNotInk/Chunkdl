#!/usr/bin/env python3
"""chunkdl - download a file in parallel chunks, one connection per thread.

The file is cut into chunks. Each thread takes a chunk from a shared queue and
fetches it with HTTP Range requests, writing it at the right offset of a
full-size .part file kept in ~/.chunkdl. Received data is collected in memory,
5 MiB for all threads together, and written in large pieces. Progress is drawn
as pacman-style bars: one per thread plus a total. An interrupted download is
resumed by the next run.

With --gui the window of chunkdl_gui.py is opened instead, which has to be in
the same folder.

Needs Python 3.10 or newer and nothing else.
"""

import argparse
import base64
import email.utils
import errno
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from http.client import HTTPException
from itertools import pairwise
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

VERSION = "0.8.0"
STATE_DIR = ".chunkdl"
USER_AGENT = f"chunkdl/{VERSION}"
READ_SIZE = 1 << 16
BUFFER_SIZE = 5 << 20       # memory for received data, shared by all threads
MAX_DEFAULT_THREADS = 16
MIN_CHUNK = 1 << 20         # do not cut a file into smaller chunks than this
MIN_BAR = 10
SYNC_EVERY = 5.0            # seconds between saves of the progress to the disk
STALL_SPEED = 1024          # bytes/s; a connection slower than this ...
STALL_SECONDS = 15.0        # ... for this long is replaced by a new one
MAX_BACKOFF = 15.0
MAX_RETRY_AFTER = 60.0
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 5
BOLD, DIM, RED, GREEN, CYAN = "1", "2", "31", "32", "36"


class Retryable(Exception):
    """A failure that another attempt may fix, after `wait` seconds if that is given."""

    def __init__(self, message, wait=None):
        super().__init__(message)
        self.wait = wait


class Fatal(Exception):
    """A failure that another attempt cannot fix.

    `hint` is what the command line adds about how to go on from here.
    """

    def __init__(self, message, hint=None):
        super().__init__(message)
        self.hint = hint


def human(size):
    """Format a byte count the way pacman does: 1.4 MiB."""
    if size is None:
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def clock(seconds):
    """Format a duration as mm:ss, or --:-- when it is not known."""
    if seconds is None:
        return "--:--"
    seconds = int(seconds)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def cpu_threads():
    """Number of logical CPUs this process may run on."""
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


def die(message):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def state_dir():
    """The directory that holds partial downloads: ~/.chunkdl."""
    home = os.path.expanduser("~")
    if home == "~":
        raise Fatal("cannot find the home directory; set HOME")
    return os.path.join(home, STATE_DIR)


def part_paths(output):
    """Where the partial file and its journal for an output file are kept.

    The name is derived from the absolute path of the output, so two downloads
    of files with the same name never share a partial file.
    """
    target = os.path.abspath(output)
    digest = hashlib.sha256(os.fsencode(target)).hexdigest()[:12]
    name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(target))[:80] or "download"
    base = os.path.join(state_dir(), f"{name}.{digest}")
    return base + ".part", base + ".part.journal"


def filename_from_url(url):
    """The last part of the URL path, which can never point outside the current folder."""
    name = os.path.basename(unquote(urlsplit(url).path))
    name = re.sub(r"[\x00-\x1f\x7f-\x9f]", "_", name)
    return name if name and name not in (".", "..") else "download"


def require_space(folder, size):
    """Raise Fatal when a folder does not have room for `size` more bytes."""
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return
    if free < size:
        raise Fatal(f"not enough disk space in {folder}: {human(size)} needed, {human(free)} free")


def parse_size(text):
    """Parse 250M, 16MiB or 65536 into a number of bytes."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmgt]?)(?:i?b)?", text.strip(), re.IGNORECASE)
    if not match:
        raise argparse.ArgumentTypeError(f"invalid size {text!r} (try 250M or 16MiB)")
    number, unit = match.groups()
    power = "kmgt".find(unit.lower()) + 1 if unit else 0
    return max(1, int(float(number) * 1024 ** power))


def sha256_arg(text):
    value = text.strip().lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("expected 64 hex digits")
    return value


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def endpoint(url):
    """Return (scheme, host, port) for an http(s) URL, or raise Fatal."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(url)
        return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise Fatal(f"unsupported URL: {url}") from None


def public_url(url):
    """The URL without the user name, password and fragment."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, parts.query, ""))


def idna(host):
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


def host_header(parts):
    host = idna(parts.hostname or "")
    if ":" in host:
        host = f"[{host}]"
    if parts.port and parts.port != (443 if parts.scheme == "https" else 80):
        return f"{host}:{parts.port}"
    return host


def basic_auth(parts):
    if not parts.username:
        return None
    token = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
    return "Basic " + base64.b64encode(token.encode()).decode()


def may_send_auth(origin, target):
    """True when credentials given for one (scheme, host, port) may go to another.

    Only the same endpoint qualifies, or the same host moving from plain HTTP to
    HTTPS on the standard ports.
    """
    return origin == target or (origin[1] == target[1] and origin[0::2] == ("http", 80)
                                and target[0::2] == ("https", 443))


class Visit:
    """How a web browser asked for a file, so that chunkdl can ask in the same way.

    Sites that need a login recognise the browser by its cookies. Each cookie is
    a dict with name, value, domain, path, secure and hostOnly, and is only sent
    to the hosts that it was made for, also after a redirect. `mime` is the type
    of the file that the browser got.
    """

    def __init__(self, agent="", referrer="", cookies=(), mime=""):
        self.agent, self.referrer, self.cookies, self.mime = agent, referrer, cookies, mime

    def headers(self, url):
        headers = []
        if self.agent:
            headers.append(("User-Agent", self.agent))
        if self.referrer:
            headers.append(("Referer", self.referrer_for(url)))
        cookies = "; ".join(f"{cookie['name']}={cookie['value']}" if cookie["name"] else cookie["value"]
                            for cookie in self.cookies if self.belongs(cookie, url))
        if cookies:
            headers.append(("Cookie", cookies))
        # As bytes, because a cookie can have characters that are not Latin-1.
        return [(name, value.encode()) for name, value in headers if value]

    def referrer_for(self, url):
        """The whole address for the same site, only the name of the site for others."""
        try:
            parts = urlsplit(self.referrer)
            here, there = endpoint(self.referrer), endpoint(url)
        except Fatal:
            return ""
        if here == there:
            return public_url(self.referrer)
        if here[0] == "https" and there[0] != "https":
            return ""
        return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}/"

    @staticmethod
    def belongs(cookie, url):
        scheme, host, _ = endpoint(url)
        domain, path = cookie["domain"].lstrip(".").lower(), cookie["path"]
        asked = urlsplit(url).path or "/"
        return ((host == domain or (not cookie["hostOnly"] and host.endswith("." + domain)))
                and (asked == path or asked.startswith(path if path.endswith("/") else path + "/"))
                and (scheme == "https" or not cookie["secure"]))


class Proxy:
    """An HTTP proxy taken from the environment, the way urllib finds it."""

    def __init__(self, url):
        parts = urlsplit(url)
        self.secure = parts.scheme == "https"
        self.host = parts.hostname
        self.port = parts.port or (443 if self.secure else 80)
        self.headers = {}
        auth = basic_auth(parts)
        if auth:
            self.headers["Proxy-Authorization"] = auth


def proxy_for(scheme, host):
    proxy = urllib.request.getproxies().get(scheme)
    if not proxy or urllib.request.proxy_bypass(host):
        return None
    return Proxy(proxy)


_tls = None
_tls_lock = threading.Lock()


def tls_context():
    global _tls
    with _tls_lock:
        if _tls is None:
            _tls = ssl.create_default_context()
        return _tls


def drained(response):
    """True when the body of a response has been read to its end."""
    return response.length == 0 or response.isclosed()


def content_range(response):
    """(first byte, total size) from a Content-Range header; None for what is not given."""
    value = response.getheader("Content-Range", "")
    first = re.search(r"(\d+)\s*-\s*\d+\s*/", value)
    total = re.search(r"/\s*(\d+)\s*$", value)
    return int(first[1]) if first else None, int(total[1]) if total else None


def content_length(response):
    length = response.getheader("Content-Length")
    return int(length) if length and length.isdecimal() else None


def retry_after(response):
    """Seconds the server asks us to wait, or None."""
    value = (response.getheader("Retry-After") or "").strip()
    if value.isdecimal():
        seconds = int(value)
    else:
        try:
            seconds = email.utils.parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    return min(max(seconds, 0), MAX_RETRY_AFTER)


def reason(response):
    return f"HTTP {response.status} {response.reason}".strip()


def denied(response):
    """True for a status that says no, as opposed to one that says not now."""
    return 400 <= response.status < 500 and response.status not in (408, 416, 429)


def backoff(failures):
    """Seconds to wait after a number of failures in a row."""
    return min(2 ** (failures - 1), MAX_BACKOFF) * random.uniform(0.8, 1.2)


class TLSConnection(http.client.HTTPSConnection):
    """An HTTPS connection whose handshake can be interrupted.

    http.client only stores the TLS socket once the handshake is over; until
    then a stalled handshake could not be woken up by shutting the socket down.
    """

    def connect(self):
        http.client.HTTPConnection.connect(self)
        self.sock = self._context.wrap_socket(self.sock, do_handshake_on_connect=False,
                                              server_hostname=self._tunnel_host or self.host)
        self.sock.do_handshake()


class Connection:
    """One keep-alive HTTP connection, opened ahead of the request it carries.

    Requests follow redirects, reuse the connection whenever the server keeps
    it open, and reconnect once when the server has dropped an idle connection.
    """

    def __init__(self, url, timeout, visit=None):
        self.url = url
        self.timeout = timeout
        self._visit = visit
        self._conn = None
        self._proxy = None
        self._aborted = False
        self._auth = basic_auth(urlsplit(url))
        self._auth_origin = endpoint(url)

    def _dial(self, scheme, host, port):
        if scheme == "https":
            return TLSConnection(host, port, timeout=self.timeout, context=tls_context())
        return http.client.HTTPConnection(host, port, timeout=self.timeout)

    def connect(self):
        """Open the connection and finish the handshake, without sending a request."""
        if self._aborted:
            raise ConnectionResetError("download stopped")
        scheme, host, port = endpoint(self.url)
        host = idna(host)
        self._proxy = proxy_for(scheme, host)
        if self._proxy is None:
            self._conn = self._dial(scheme, host, port)
        elif scheme == "https":
            self._conn = self._dial("https", self._proxy.host, self._proxy.port)
            self._conn.set_tunnel(host, port, headers=self._proxy.headers)
        else:
            via = "https" if self._proxy.secure else "http"
            self._conn = self._dial(via, self._proxy.host, self._proxy.port)
        try:
            self._conn.connect()
        except ssl.SSLCertVerificationError as exc:
            self.close()
            raise Fatal(f"cannot trust {host}: {exc.verify_message or exc}") from None
        except OSError as exc:
            self.close()
            raise ConnectionError(f"cannot connect to {host}: {exc}") from None
        if self._aborted:
            self.close()
            raise ConnectionResetError("download stopped")

    def _send(self, byte_range):
        parts = urlsplit(self.url)
        headers = [("Host", host_header(parts)), ("Accept-Encoding", "identity")]
        headers += self._visit.headers(self.url) if self._visit else [("User-Agent", USER_AGENT)]
        if byte_range:
            headers.append(("Range", byte_range))
        if self._auth and may_send_auth(self._auth_origin, endpoint(self.url)):
            headers.append(("Authorization", self._auth))
        for attempt in (0, 1):
            if self._conn is None:
                self.connect()
            if self._proxy is not None and parts.scheme == "http":
                target, extra = public_url(self.url), list(self._proxy.headers.items())
            else:
                target, extra = parts.path or "/", []
                if parts.query:
                    target += "?" + parts.query
            try:
                self._conn.putrequest("GET", target, skip_host=True, skip_accept_encoding=True)
                for name, value in headers + extra:
                    self._conn.putheader(name, value)
                self._conn.endheaders()
                return self._conn.getresponse()
            except http.client.InvalidURL as exc:
                raise Fatal(f"invalid URL: {exc}") from None
            except TimeoutError:
                self.close()
                raise
            except (HTTPException, OSError):
                self.close()
                if attempt:
                    raise

    def get(self, byte_range=None):
        """GET the URL and return the response, following redirects."""
        for _ in range(MAX_REDIRECTS + 1):
            response = self._send(byte_range)
            location = response.getheader("Location") if response.status in REDIRECT_STATUSES else None
            if not location:
                return response
            try:
                response.read(65536)
                self.release(response)
            except (HTTPException, OSError):
                self.close()
            self.retarget(urljoin(self.url, location))
        self.close()
        raise Fatal("too many redirects")

    def release(self, response):
        """Give the connection back for reuse, or close it if the body is unread."""
        if response.length == 0:
            response.close()
        if not drained(response) or response.will_close:
            self.close()

    def retarget(self, url):
        """Point at another URL, keeping the connection if it leads to the same server."""
        if endpoint(url) != endpoint(self.url):
            self.close()
        self.url = url

    def abort(self):
        """Wake up a thread that is blocked on this connection; it must not reconnect."""
        self._aborted = True
        conn = self._conn
        sock = conn.sock if conn is not None else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None


class PartLock:
    """Keeps two runs from working on the same partial file at the same time."""

    def __init__(self, path):
        self.path = path
        while True:
            try:
                self._file = open(path, "a+b")  # noqa: SIM115 (open as long as the lock is held)
            except OSError as exc:
                raise Fatal(f"cannot write {path}: {exc.strerror or exc}") from exc
            try:
                if fcntl is not None:
                    fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            except (BlockingIOError, PermissionError):
                self._file.close()
                raise Fatal("another chunkdl is already downloading to this file") from None
            except OSError:
                return  # this filesystem has no locks
            try:
                if os.path.samestat(os.fstat(self._file.fileno()), os.stat(path)):
                    return
            except OSError:
                pass
            self._file.close()  # the previous owner removed the file just now; try again

    def release(self):
        if not self._file.closed:
            remove(self.path)
            self._file.close()
            if fcntl is None:
                remove(self.path)


def merge(spans):
    """Sort [start, end) ranges and join the ones that touch or overlap."""
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [tuple(span) for span in merged]


def missing(spans, size):
    """The [start, end) ranges of a file that merged spans do not cover."""
    gaps, position = [], 0
    for start, end in spans:
        if start > position:
            gaps.append((position, start))
        position = end
    if position < size:
        gaps.append((position, size))
    return gaps


class Buffer:
    """Collects what one connection receives and writes it to the file in large pieces.

    It is written when `limit` bytes have come together, and by any thread that
    calls flush(). `written(start, end)` hears about bytes once they are in the
    file, so data that is still in memory is never taken for saved.
    """

    def __init__(self, path, limit, written):
        self._path, self._limit, self._written = path, limit, written
        self._lock = threading.Lock()
        self._start, self._data = 0, bytearray()
        self._file = open(path, "r+b", buffering=0)  # noqa: SIM115 (open until close())

    def add(self, position, data):
        with self._lock:
            if (position != self._start + len(self._data)
                    or len(self._data) + len(data) > self._limit):
                self._write()
                self._start = position
            self._data += data

    def flush(self):
        with self._lock:
            self._write()

    def _write(self):
        begin, count = self._start, 0
        if not self._data:
            return
        try:
            self._file.seek(begin)
            while count < len(self._data):
                count += self._file.write(memoryview(self._data)[count:])
        except OSError as exc:
            raise Fatal(f"cannot write {self._path}: {exc.strerror or exc}") from exc
        finally:
            self._start, self._data = begin + count, self._data[count:]
            self._written(begin, begin + count)

    def rewind(self, size):
        """Forget everything and make the file empty again."""
        with self._lock:
            self._data = bytearray()
            try:
                self._file.truncate(0)
                self._file.truncate(size)
            except OSError as exc:
                raise Fatal(f"cannot write {self._path}: {exc.strerror or exc}") from exc

    def close(self):
        """Close the file. Whatever could not be written by flush() is given up."""
        with self._lock:
            self._data = bytearray()
            try:
                self._file.close()
            except OSError:
                pass


class Journal:
    """Append-only record of the byte ranges of the .part file that are downloaded.

    The first line is JSON metadata about the file; every later line is a
    [start, end] pair. A crashed run can leave a torn last line, which is
    ignored when the journal is read back.

    A range is only written down after the .part file has been synced to disk,
    so the journal never claims bytes that a power cut could still take away.
    `flush` is called before that, to write what is still in memory.
    """

    def __init__(self, path, part, meta, append=False, flush=None):
        self._flush = flush
        self._lock = threading.Lock()
        self._spans = []
        self._closed = threading.Event()
        # Both files stay open until close().
        self._part = open(part, "r+b", buffering=0)  # noqa: SIM115
        try:
            self._file = open(path, "a" if append else "w")  # noqa: SIM115
            # The empty line ends a line that a crashed run may have left torn.
            self._file.write("\n" if append else json.dumps(meta) + "\n")
            self._file.flush()
        except OSError:
            self._part.close()
            raise
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def add(self, start, end):
        if end > start:
            with self._lock:
                self._spans.append((start, end))

    def _run(self):
        while not self._closed.wait(SYNC_EVERY):
            self._sync()

    def _sync(self):
        if self._flush is not None:
            self._flush()
        with self._lock:
            spans, self._spans = merge(self._spans), []
        if not spans:
            return
        try:
            os.fsync(self._part.fileno())
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
                return
        try:
            self._file.write("".join(f"[{start}, {end}]\n" for start, end in spans))
            self._file.flush()
        except OSError:
            pass  # these ranges will be downloaded again

    def close(self):
        self._closed.set()
        self._thread.join()
        self._sync()
        self._part.close()
        try:
            self._file.close()
        except OSError:
            pass

    @staticmethod
    def load(path):
        """Return (meta, spans) from a journal, or None when it is unusable.

        Spans are sorted, merged [start, end) byte ranges.
        """
        try:
            with open(path) as handle:
                lines = handle.readlines()
            meta = json.loads(lines[0])
        except (OSError, ValueError, IndexError):
            return None
        if not isinstance(meta, dict) or not isinstance(meta.get("size"), int):
            return None
        size = meta["size"]
        spans = []
        for line in lines[1:]:
            try:
                start, end = json.loads(line)
            except (ValueError, TypeError):
                continue
            if all(isinstance(value, int) for value in (start, end)) and 0 <= start < end <= size:
                spans.append((start, end))
        return meta, merge(spans)


def same_remote(saved, current):
    """True when a saved partial download still matches the file on the server."""
    if saved.get("size") != current["size"]:
        return False
    checked = False
    for key in ("etag", "modified"):
        if saved.get(key) and current.get(key):
            if saved[key] != current[key]:
                return False
            checked = True
    return checked or public_url(saved.get("url") or "") == current["url"]


class Rate:
    """Bytes per second, averaged over the last few seconds."""

    WINDOW = 3.0

    def __init__(self):
        self.samples = deque()

    def update(self, now, done):
        if self.samples and done < self.samples[-1][1]:
            self.samples.clear()  # the download started over
        self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.WINDOW:
            self.samples.popleft()
        (t0, d0), (t1, d1) = self.samples[0], self.samples[-1]
        return (d1 - d0) / (t1 - t0) if t1 > t0 else 0.0


class Chunk:
    """The bytes [start, end) of the file, of which the first `done` have arrived.

    The last of those may still be in the Buffer of the thread, not in the file.
    `end` is None when the size of the file is not known. `end` and `done` are
    only changed while the lock of the download is held.
    """

    def __init__(self, start, end, number=None):
        self.number = number
        self.start, self.end, self.done = start, end, 0

    @property
    def size(self):
        return None if self.end is None else self.end - self.start

    @property
    def position(self):
        return self.start + self.done

    @property
    def left(self):
        return self.end - self.position


class Worker:
    """One download thread and what it is doing."""

    def __init__(self, number):
        self.number = number
        self.thread = None
        self.chunk = None
        self.state = "wait"         # wait, active, done, failed or off
        self.used = False
        self.bytes = 0
        self.speed = 0.0
        self.rate = Rate()
        self.out = None
        self.conn = None
        self.failures = 0           # requests in a row that brought no data
        self.mark = 0               # what the download had received before the first of them
        self.resume = 0.0           # do not take work before this time


class Download:
    """Cuts a file into chunks and downloads them over parallel connections."""

    def __init__(self, url, output, threads, chunk_size=None, retries=3, timeout=30.0,
                 restart=False, sha256=None, visit=None):
        self.url, self.output, self.visit = url, output, visit
        self.part, self.journal_path = part_paths(output)
        self.threads, self.chunk_size = threads, chunk_size
        self.retries, self.timeout = retries, timeout
        self.restart, self.sha256 = restart, sha256
        self.stop, self.ready = threading.Event(), threading.Event()
        self.done = threading.Event()
        self.changed = threading.Condition()
        self.error = None
        self.final_url = url
        self.origin = None
        self.size = self.etag = self.modified = None
        self.ranged = False
        self.why = ""
        self.notice = ""
        self.count = self.taken = 0
        self.pending = deque()
        self.base_done = self.downloaded = 0
        self.speed, self.rate = 0.0, Rate()
        self.journal = None
        self.workers = []
        self.started = time.monotonic()
        try:
            os.makedirs(os.path.dirname(self.part), mode=0o700, exist_ok=True)
        except OSError as exc:
            raise Fatal(f"cannot create {os.path.dirname(self.part)}: {exc.strerror or exc}") from exc
        self.part_lock = PartLock(self.part + ".lock")
        self.saved = self.load_state()
        self.finished = self.saved is not None and self._saved_everything()

    def load_state(self):
        """Read the journal left by an earlier run, if it still fits the .part file."""
        if self.restart:
            return None
        try:
            state = Journal.load(self.journal_path)
            if state is None or os.path.getsize(self.part) != state[0]["size"]:
                return None
        except OSError:
            return None
        return state

    def _saved_everything(self):
        meta, spans = self.saved
        return (public_url(meta.get("url") or "") == public_url(self.url)
                and not missing(spans, meta["size"]))

    def start(self):
        """Open every connection at once; thread 0 also discovers the file."""
        self.workers = [Worker(number) for number in range(self.threads)]
        for number, worker in enumerate(self.workers):
            worker.thread = threading.Thread(target=self.run, args=(worker, number == 0), daemon=True)
            worker.thread.start()

    def abort(self):
        """Stop every thread."""
        self.stop.set()
        self.ready.set()
        self.done.set()
        with self.changed:
            self.changed.notify_all()
        for worker in self.workers:
            if worker.conn is not None:
                worker.conn.abort()

    def join(self, seconds):
        """Wait for the threads, ignoring further Ctrl-C presses.

        A thread that is still opening a connection cannot be interrupted. It
        has no part of the file in hand, so it is left behind after `seconds`.
        """
        deadline = time.monotonic() + seconds
        for worker in self.workers:
            while worker.thread is not None and worker.thread.is_alive():
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                try:
                    worker.thread.join(min(left, 0.2))
                except KeyboardInterrupt:
                    pass

    def fail(self, error):
        with self.changed:
            if self.finished or self.stop.is_set():
                return
            if self.error is None:
                self.error = error
        self.abort()

    def flush(self):
        """Write what the threads still have in memory."""
        for worker in self.workers:
            if worker.out is not None:
                worker.out.flush()

    def flush_or_fail(self):
        """The same for the thread of the journal, where nobody would catch an error."""
        try:
            self.flush()
        except Fatal as exc:
            self.fail(exc)

    def complete(self):
        """Every byte has been written. Called with the lock held."""
        self.finished = True
        for worker in self.workers:
            if worker.state == "active":
                worker.state = "done"
        self.changed.notify_all()
        self.done.set()

    def total_done(self):
        return self.base_done + self.downloaded

    def measure(self):
        """Update the speeds; the caller does this several times per second."""
        now = time.monotonic()
        self.speed = self.rate.update(now, self.downloaded)
        for worker in self.workers:
            worker.speed = worker.rate.update(now, worker.bytes)

    def run(self, worker, opener):
        conn = None
        try:
            conn = worker.conn = Connection(self.url, self.timeout, self.visit)
            try:
                conn.connect()
            except (OSError, HTTPException):
                conn.close()
            if opener:
                response, chunk = self.open(worker, conn)
            else:
                self.ready.wait()
                if self.stop.is_set() or not self.ranged:
                    return
                conn.retarget(self.final_url)
                response, chunk = None, self.take(worker)
            if chunk is not None:
                worker.out = Buffer(self.part, BUFFER_SIZE // self.threads, self.record)
                self.pump(worker, conn, response, chunk)
        except Exception as exc:  # noqa: BLE001 (handed to the main thread, which reports it)
            if not self.stop.is_set():
                worker.state = "failed"
            self.fail(exc)
        finally:
            if conn is not None:
                conn.close()
            if worker.out is not None:
                worker.out.close()

    def open(self, worker, conn):
        """First request: learn the size and range support, then set up the file.

        Returns the open response and the chunk that this thread starts with.
        """
        for attempt in range(self.retries + 1):
            if self.stop.is_set():
                raise Retryable("stopped")
            try:
                response, size = self._resolve(conn)
                break
            except (Retryable, OSError, HTTPException) as exc:
                conn.close()
                if attempt == self.retries:
                    raise
                wait = getattr(exc, "wait", None)
                self.stop.wait(backoff(attempt + 1) if wait is None else wait)
        self.prepare(size, response, conn.url)
        chunk = self.take(worker)
        self.ready.set()
        return response, chunk

    def _first_response(self, conn, byte_range):
        response = conn.get(byte_range)
        if response.status not in ((200, 206, 416) if byte_range else (200,)):
            conn.close()
            if denied(response):
                raise Fatal(reason(response))
            raise Retryable(reason(response), retry_after(response))
        return response

    def _resolve(self, conn):
        """Return (response, size); the response is the body of the file from byte 0, if any."""
        last = self.chunk_size - 1 if self.chunk_size else ""
        response = self._first_response(conn, f"bytes=0-{last}")
        if response.status == 416:
            # Either the file is empty or the server rejects an open-ended range.
            conn.close()
            response = self._first_response(conn, "bytes=0-0")
            if response.status == 416:
                conn.close()
                return None, 0
            if response.status == 206:
                size = content_range(response)[1]
                response.read()
                conn.release(response)
                last = min(self.chunk_size or size, size) - 1 if size else None
                response = self._first_response(conn, f"bytes=0-{last}" if size else None)
        if response.status == 206:
            first, size = content_range(response)
            if first == 0 and size is not None:
                return response, size
            # Without a total there is nothing to cut into chunks: ask for the whole file.
            conn.close()
            response = self._first_response(conn, None)
        if response.status == 416:
            conn.close()
            raise Retryable(reason(response))
        return response, content_length(response)

    def prepare(self, size, response, final_url):
        """Lay out the chunks and create or resume the .part file and its journal."""
        if self.visit is not None and response is not None:
            kind = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
            if kind == "text/html" and self.visit.mime not in ("", "text/html"):
                raise Fatal("the server sent a web page instead of the file that the browser got; "
                            "you may have to sign in again")
        self.size, self.final_url, self.origin = size, final_url, endpoint(final_url)
        if response is not None:
            self.etag = response.getheader("ETag")
            self.modified = response.getheader("Last-Modified")
        self.ranged = response is not None and response.status == 206
        if not self.ranged:
            self.why = ("empty file" if size == 0 else "size unknown" if size is None
                        else "server does not support ranges")
            if self.saved is not None and self.saved[1]:
                # Often not the file at all but the login page of a network.
                raise Fatal("the server no longer offers the file in parts, so the saved download "
                            "cannot be resumed", "use --restart to discard the saved download")
        meta = {"url": public_url(self.url), "size": size, "etag": self.etag,
                "modified": self.modified}
        resume = self.ranged and self.saved is not None and same_remote(self.saved[0], meta)
        spans = self.saved[1] if resume else []
        self.base_done = sum(end - start for start, end in spans)
        try:
            if not resume:
                if self.saved is not None:
                    self.notice = "saved partial download no longer matches the server"
                remove(self.journal_path)
                open(self.part, "wb").close()
            self.check_space()
            if not resume and size:
                os.truncate(self.part, size)
            if self.ranged:
                self.journal = Journal(self.journal_path, self.part, meta, append=resume,
                                       flush=self.flush_or_fail)
        except OSError as exc:
            raise Fatal(f"cannot write {self.part}: {exc.strerror or exc}") from exc
        with self.changed:
            self.lay_out(missing(spans, size) if self.ranged else [(0, size)])
            if size == 0 or not self.pending:
                self.pending.clear()
                self.count = 0
                self.complete()

    def check_space(self):
        """Make sure the rest of the file fits, also where the output goes."""
        if not self.size:
            return
        folder, target = os.path.dirname(self.part), os.path.dirname(os.path.abspath(self.output))
        try:
            require_space(folder, self.size - self.base_done)
            if os.stat(folder).st_dev != os.stat(target).st_dev:
                require_space(target, self.size)
        except Fatal:
            if not self.base_done:
                remove(self.part)
            raise

    def lay_out(self, gaps):
        """Queue the ranges that still have to be downloaded."""
        if not self.ranged:
            self.pending.extend(Chunk(start, end) for start, end in gaps)
            self.count = 1
        elif self.chunk_size:
            # take() cuts these up, so that small chunks of a huge file cost no memory.
            self.pending.extend(Chunk(start, end) for start, end in gaps)
            self.count = sum(-(-(end - start) // self.chunk_size) for start, end in gaps)
        else:
            total = sum(end - start for start, end in gaps)
            wanted = max(MIN_CHUNK, -(-total // self.threads))
            for start, end in gaps:
                pieces = max(1, round((end - start) / wanted))
                edges = [start + (end - start) * piece // pieces for piece in range(pieces + 1)]
                self.pending.extend(Chunk(*pair) for pair in pairwise(edges))
            self.count = len(self.pending)

    def take(self, worker):
        """Wait for a chunk to work on; None once there is nothing left to do."""
        with self.changed:
            if worker.state == "active":
                worker.state = "done"
            while not self.stop.is_set() and not self.finished:
                now = time.monotonic()
                wait = worker.resume - now
                if wait <= 0:
                    chunk = self.next_chunk()
                    if chunk is not None:
                        worker.chunk, worker.state, worker.used = chunk, "active", True
                        return chunk
                    wait = 0.2
                self.changed.wait(wait)
        return None

    def next_chunk(self):
        """Pop a chunk off the queue. Called with the lock held."""
        if not self.pending:
            return None
        chunk = self.pending.popleft()
        if chunk.number is None:
            self.taken += 1
            chunk.number = self.taken
            if self.ranged and self.chunk_size and chunk.size > self.chunk_size:
                cut = chunk.start + self.chunk_size
                self.pending.appendleft(Chunk(cut, chunk.end))
                chunk.end = cut
        return chunk

    def pump(self, worker, conn, response, chunk):
        """Download chunk after chunk, starting with a response that may already be open."""
        while chunk is not None:
            if response is not None and chunk.position:
                conn.close()
                response = None
            had, before, error = chunk.done, self.downloaded, None
            try:
                if response is None:
                    response = self.request(conn, chunk)
                self.copy(worker, chunk, response)
                conn.release(response)
            except (Retryable, OSError, HTTPException) as exc:
                conn.close()
                error = exc
            response = None
            if self.stop.is_set():
                return
            if error is not None:
                if not self.ranged:
                    self.rewind(worker, chunk)
                if not self.put_back(worker, chunk, error, chunk.done > had, before):
                    return
                conn.retarget(self.final_url)
            elif not self.ranged:
                with self.changed:
                    self.size = chunk.end = chunk.done
                    self.complete()
            chunk = self.take(worker)

    def request(self, conn, chunk):
        """Ask for the rest of a chunk.

        A redirect often leads to a link that expires. When such a link is
        turned down, the original URL is asked for a new one.
        """
        start = chunk.position
        wanted = f"bytes={start}-{chunk.end - 1}" if self.ranged else None
        used = conn.url
        response = conn.get(wanted)
        for url in (self.final_url, self.url):
            if not denied(response) or used == self.url:
                break
            if url != used:
                conn.close()
                conn.retarget(url)
                response = conn.get(wanted)
        self.check(response, start, conn.url)
        if conn.url != used:
            self.final_url = conn.url
        return response

    def check(self, response, start, url):
        """Reject a response that is not the content that was asked for."""
        first, total = content_range(response)
        if not self.ranged:
            first, total = 0, content_length(response) if response.status == 200 else None
        if response.status in (200, 206, 416) and None not in (total, self.size) and total != self.size:
            raise Fatal("the file changed on the server during the download")
        if self.ranged and response.status == 200:
            raise Retryable("server ignored the Range request")
        if response.status != (206 if self.ranged else 200):
            raise Retryable(reason(response), retry_after(response))
        if first != start:
            raise Retryable("server sent a different byte range than requested")
        if self.ranged and not self.same_version(response, url):
            raise Fatal("the file changed on the server during the download")

    def same_version(self, response, url):
        """Compare the ETag, or else the date. Another server may use other ETags."""
        etag, modified = response.getheader("ETag"), response.getheader("Last-Modified")
        if self.etag and etag and endpoint(url) == self.origin:
            return etag.removeprefix("W/") == self.etag.removeprefix("W/")
        if self.modified and modified:
            return modified == self.modified
        return True

    def copy(self, worker, chunk, response):
        """Write the body of a response to the .part file, up to the end of the chunk."""
        position = window_begin = chunk.position
        window = time.monotonic()
        try:
            while not self.stop.is_set():
                end = chunk.end
                if end is not None and position >= end:
                    return
                data = response.read1(READ_SIZE if end is None else min(READ_SIZE, end - position))
                if not data:
                    if end is None:
                        return
                    raise Retryable("connection closed early")
                worker.out.add(position, data)
                position += len(data)
                now = time.monotonic()
                self.account(worker, chunk, len(data))
                if self.ranged and now - window >= STALL_SECONDS:
                    if position - window_begin < STALL_SPEED * (now - window):
                        raise Retryable("connection too slow")
                    window, window_begin = now, position
        finally:
            worker.out.flush()

    def account(self, worker, chunk, count):
        with self.changed:
            if chunk.end is not None:
                count = min(count, chunk.left)
            chunk.done += count
            worker.bytes += count
            self.downloaded += count
            if not self.ranged or self.total_done() != self.size:
                return
        # Everything has arrived, but part of it may still be in memory, also in
        # that of a thread whose connection went silent.
        self.flush()
        with self.changed:
            self.complete()

    def record(self, start, end):
        if self.journal is not None:
            self.journal.add(start, end)

    def rewind(self, worker, chunk):
        """Start a file over that the server only sends as a whole."""
        with self.changed:
            self.downloaded -= chunk.done
            chunk.done = 0
        worker.out.rewind(self.size or 0)

    def put_back(self, worker, chunk, error, moved, before):
        """Return a chunk to the queue after a failed request.

        The thread pauses and then goes on with whatever is next. When it keeps
        getting nothing while other threads do, the server is probably limiting
        connections: the thread quits, and False is returned. When nobody gets
        anything, the download has failed.
        """
        with self.changed:
            if self.finished:
                return False
            name = f"chunk {chunk.number}/{self.count}"
            worker.chunk, worker.state = None, "wait"
            if chunk.end is None or chunk.left > 0:
                if moved:
                    self.pending.appendleft(chunk)
                else:
                    self.pending.append(chunk)
            self.changed.notify_all()
            if moved:
                worker.failures = 0
                worker.resume = time.monotonic() + 0.2
                return True
            worker.failures += 1
            if worker.failures == 1:
                worker.mark = before
            if worker.failures > self.retries:
                if self.downloaded == worker.mark:
                    raise Fatal(f"{name} failed: {error}")
                if any(other.state != "off" for other in self.workers if other is not worker):
                    worker.state = "off"
                    return False
                worker.failures, worker.mark = 1, self.downloaded
            wait = getattr(error, "wait", None)
            worker.resume = time.monotonic() + (backoff(worker.failures) if wait is None
                                                else max(wait, 0.2))
            return True

    def describe(self):
        """One or two lines saying what is being downloaded and how."""
        label = human(self.size) if self.size is not None else "unknown size"
        if self.ranged:
            what = f"in {self.count} chunk{'s' if self.count != 1 else ''}"
            if self.chunk_size:
                what += f" of {human(self.chunk_size)}"
        else:
            what = f"over 1 connection ({self.why})"
        text = f"Downloading {self.output} ({label}) {what}..."
        if self.base_done:
            text += f"\n:: Resuming: {human(self.base_done)} already downloaded"
        if self.notice:
            text += f"\n:: {self.notice}; starting over"
        return text

    def close_journal(self):
        if self.journal is not None:
            self.journal.close()
            self.journal = None

    def close(self):
        """Save what is needed to resume and let other runs have the partial file."""
        self.close_journal()
        self.part_lock.release()

    def resumable(self):
        return os.path.exists(self.journal_path)

    def layout(self):
        """Where the download stands, for drawing a map of the file.

        Returns the [start, end) ranges that are still missing and the positions
        that the threads are writing at.
        """
        with self.changed:
            active = [worker.chunk for worker in self.workers if worker.state == "active"]
            gaps = [(chunk.position, chunk.end) for chunk in (*self.pending, *active)
                    if chunk.end is None or chunk.left > 0]
            return gaps, [chunk.position for chunk in active]

    def publish(self):
        """Move the finished .part file to the output name."""
        try:
            os.replace(self.part, self.output)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise Fatal(f"cannot write {self.output}: {exc}") from exc
        # ~/.chunkdl is on another filesystem: copy next to the output first, so
        # that the file still appears under its final name in one step.
        temporary = self.output + ".chunkdl-tmp"
        try:
            shutil.copyfile(self.part, temporary)
            os.replace(temporary, self.output)
        except OSError as exc:
            remove(temporary)
            raise Fatal(f"cannot write {self.output}: {exc}") from exc
        remove(self.part)

    def conclude(self):
        """Verify the finished download and move it to the output.

        Returns a line that sums it up. Raises Fatal when the download is not
        complete, not what was expected or cannot be moved.
        """
        self.close_journal()
        if not self.finished:
            hints = [getattr(self.error, "hint", None)]
            if self.resumable():
                hints.append(f"kept {self.part}; run the same command again to resume")
            else:
                remove(self.part)
            raise Fatal(str(self.error or "download incomplete"), "\n".join(filter(None, hints)))
        if self.sha256:
            digest = sha256_file(self.part)
            if digest != self.sha256:
                remove(self.journal_path)
                raise Fatal(f"SHA-256 mismatch\n  expected {self.sha256}\n  got      {digest}",
                            f"kept {self.part} for inspection; run again to download it afresh")
        self.publish()
        remove(self.journal_path)
        if self.downloaded:
            elapsed = max(time.monotonic() - self.started, 1e-9)
            return (f"Saved {self.output} ({human(self.size)}) in {clock(elapsed)}, "
                    f"{human(self.downloaded / elapsed)}/s average")
        if self.size == 0:
            return f"Saved {self.output} (empty file)"
        return f"Saved {self.output} (already downloaded)"

    def finish(self):
        """Conclude the download and report on the terminal; returns the exit code."""
        try:
            print(f":: {self.conclude()}")
            return 0
        except Fatal as exc:
            print(f"error: {exc}", file=sys.stderr)
            if exc.hint:
                print(exc.hint, file=sys.stderr)
            return 1


class Progress:
    """Draws a bar per thread plus a total, in place when stdout is a terminal."""

    def __init__(self, download, style, color, stream=None):
        self.download = download
        self.style = style
        self.out = stream or sys.stdout
        self.tty = self.out.isatty()
        self.color = color and self.tty
        self.drawn = 0
        self.last_log = time.monotonic()
        self.name_width = len("total")
        self.muncher, self.dot = "ᗧ", "·"
        try:
            self.muncher.encode(getattr(self.out, "encoding", None) or "utf-8")
        except (LookupError, UnicodeEncodeError):
            self.muncher, self.dot = "C", "."

    def paint(self, text, code):
        return f"\x1b[{code}m{text}\x1b[0m" if self.color and code else text

    def bar(self, percent, width):
        if percent is None:
            return f"[{' ' * width}]"
        filled = percent * width // 100
        if self.style == "pacman":
            eaten = " " * min(filled, width)
            if filled < width:
                return f"[{eaten}{self.muncher}{self.dot * (width - filled - 1)}]"
            return f"[{eaten}]"
        return f"[{'#' * filled}{' ' * (width - filled)}]"

    def line(self, name, done, size, speed, state, columns, total=False):
        percent = None if not size else min(100, done * 100 // size)
        eta = max(0, size - done) / speed if size and speed > 0 else None
        if state == "failed":
            tail, tone = "  ERR", RED
        elif state in ("wait", "off"):
            tail, tone = f"{state:>5}", DIM
        elif state == "done":
            tail, tone = " done", GREEN
        elif percent is None:
            tail, tone = "  --%", DIM
        else:
            tail, tone = f"{percent:>3}%", GREEN if percent == 100 else ""
        cells = [f"{name:<{self.name_width}}", f"{human(done):>10}",
                 f"{human(speed) + '/s':>11}", f"{clock(eta):>6}"]
        left = "  ".join(cells)
        width = columns - len(left) - len(tail) - 5
        if width < MIN_BAR:
            left = cells[0]
            width = columns - len(left) - len(tail) - 5
        complete = state == "done" or percent == 100
        bar = self.bar(100 if state == "done" else percent, max(width, MIN_BAR))
        tone = tone or (GREEN if complete else CYAN if total else "")
        if total:
            left = self.paint(left, BOLD)
        return f"{left}  {self.paint(bar, tone)}{self.paint(tail, tone)}"

    def describe(self, worker):
        chunk = worker.chunk
        if chunk is None:
            return f"thread {worker.number + 1}", 0, None, 0.0, worker.state
        name = f"chunk {chunk.number}/{self.download.count}"
        return name, chunk.done, chunk.size, worker.speed, worker.state

    def summary(self, workers):
        states = [worker.state for worker in workers]
        parts = [f"{states.count(state)} {state}"
                 for state in ("active", "wait", "done", "off", "failed") if state in states]
        return f"+{len(workers)} more threads: " + ", ".join(parts)

    def status(self, done, speed):
        size = self.download.size
        if not size:
            return f"{human(done)} at {human(speed)}/s"
        left = max(0, size - done) / speed if speed > 0 else None
        return (f"{min(100, done * 100 // size):3d}%  {human(done)} of {human(size)}  "
                f"at {human(speed)}/s, {clock(left)} left")

    def draw(self):
        download = self.download
        now = time.monotonic()
        done = download.total_done()
        if not self.tty:
            if now - self.last_log >= 1.0 and done != download.size:
                self.last_log = now
                print(f":: {self.status(done, download.speed)}", file=self.out)
            return
        columns, rows = shutil.get_terminal_size((80, 24))
        workers = [worker for worker in download.workers if worker.used]
        self.name_width = max(len(f"thread {len(download.workers)}"),
                              len(f"chunk {download.count}/{download.count}"))
        lines = [self.line("total", done, download.size, download.speed, "active", columns,
                           total=True)]
        shown = workers if len(workers) <= rows - 2 else workers[:max(1, rows - 3)]
        lines += [self.line(*self.describe(worker), columns) for worker in shown]
        if len(shown) < len(workers):
            lines.append(self.paint(self.summary(workers[len(shown):]), DIM))
        if self.drawn:
            self.out.write(f"\x1b[{self.drawn}A")
        for text in lines:
            self.out.write(f"\r\x1b[K{text}\n")
        self.out.write("\x1b[J")
        self.out.flush()
        self.drawn = len(lines)


def whole_number(minimum):
    """An argparse type for integers of at least `minimum`."""
    def parse(text):
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
        if value < minimum:
            raise argparse.ArgumentTypeError(f"must be at least {minimum}")
        return value
    return parse


def timeout_arg(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not 0 < value <= 86400:
        raise argparse.ArgumentTypeError("must be more than 0 and at most 86400 seconds")
    return value


def want_color(disabled):
    return not (disabled or os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="chunkdl",
        description="Download a file in parallel chunks over one connection per thread, "
                    "with a pacman-style progress bar for each thread.",
        epilog="An interrupted download is resumed by the next run. Partial files are "
               "kept in ~/.chunkdl; use --restart to discard one.")
    parser.add_argument("url", nargs="?", default=None,
                        help="http:// or https:// URL of the file")
    parser.add_argument("--gui", action="store_true",
                        help="open the chunkdl window instead of downloading")
    parser.add_argument("-o", "--output", metavar="FILE",
                        help="write to FILE (default: the name in the URL)")
    parser.add_argument("-j", "--threads", type=whole_number(1), metavar="N",
                        default=min(cpu_threads(), MAX_DEFAULT_THREADS),
                        help="parallel connections (default: logical CPUs, at most "
                             f"{MAX_DEFAULT_THREADS}; here %(default)s)")
    parser.add_argument("-c", "--chunk-size", type=parse_size, metavar="SIZE",
                        help="fetch the file in pieces of SIZE, such as 250M or 16MiB, that "
                             "the threads pull from a queue (default: one piece per thread, "
                             f"of at least about {human(MIN_CHUNK)})")
    parser.add_argument("--sha256", type=sha256_arg, metavar="HEX",
                        help="verify the finished file against this SHA-256")
    parser.add_argument("-f", "--force", action="store_true",
                        help="overwrite the output file if it already exists")
    parser.add_argument("--restart", action="store_true",
                        help="ignore a saved partial download and start over")
    parser.add_argument("--style", choices=("hash", "pacman"), default="hash",
                        help="bar style: '#' like the pacman package manager (default), "
                             "or a Pac-Man eating dots")
    parser.add_argument("--no-color", action="store_true",
                        help="draw the bars without color")
    parser.add_argument("--retries", type=whole_number(0), default=3, metavar="N",
                        help="times to try again in a row without receiving any data "
                             "before giving up (default: 3)")
    parser.add_argument("--timeout", type=timeout_arg, default=30.0, metavar="SECONDS",
                        help="socket timeout (default: 30)")
    parser.add_argument("--version", action="version", version=f"chunkdl {VERSION}")
    return parser


def check_output(output, force):
    """Find out before the download, not after it, that the output cannot be written."""
    folder = os.path.dirname(output) or "."
    if os.path.isdir(output):
        raise Fatal(f"{output} is a folder; give the name of a file")
    if os.path.lexists(output) and not force:
        raise Fatal(f"{output} already exists (use --force to overwrite)")
    if not os.path.isdir(folder):
        raise Fatal(f"folder {folder} does not exist")
    if not os.access(folder, os.W_OK | os.X_OK):
        raise Fatal(f"cannot write to folder {folder}")


def nap(event, seconds):
    """Wait for an event without touching its lock; returns whether it is set.

    Ctrl-C raises an exception in the main thread at any point. If that happens
    just as Event.wait() takes the lock, nobody would ever release it again.
    """
    deadline = time.monotonic() + seconds
    while not event.is_set() and time.monotonic() < deadline:
        time.sleep(0.01)
    return event.is_set()


def fetch(download, style, color):
    """Run a download to its end while drawing its progress; returns the exit code."""
    print(f":: Connecting to {urlsplit(download.url).hostname}...")
    view = Progress(download, style, color)
    try:
        download.started = time.monotonic()
        download.start()
        while not nap(download.ready, 1):
            pass
        if download.error is None:
            print(f":: {download.describe()}")
        while not nap(download.done, 0.1):
            download.measure()
            view.draw()
    except KeyboardInterrupt:
        download.abort()
        download.join(2.0)
        view.draw()
        download.close_journal()
        if download.resumable():
            print("interrupted: run the same command again to resume", file=sys.stderr)
        else:
            remove(download.part)
            print("interrupted", file=sys.stderr)
        return 130
    download.abort()
    download.join(0.5)
    view.draw()
    return download.finish()


def open_window():
    here = os.path.dirname(os.path.abspath(__file__))
    window = os.path.join(here, "chunkdl_gui.py")
    if not os.path.exists(window):
        die("chunkdl_gui.py is not next to chunkdl.py, so there is no window to open")
    try:
        return subprocess.call([sys.executable, window])
    except KeyboardInterrupt:
        return 130


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.gui:
        if args.url is not None:
            parser.error("--gui opens the window; leave the URL out")
        return open_window()
    if args.url is None:
        parser.error("the following arguments are required: url")
    try:
        endpoint(args.url)
        output = args.output or filename_from_url(args.url)
        check_output(output, args.force)
        download = Download(args.url, output, threads=args.threads, chunk_size=args.chunk_size,
                            retries=args.retries, timeout=args.timeout, restart=args.restart,
                            sha256=args.sha256)
    except Fatal as exc:
        die(str(exc))
    try:
        if download.finished:
            return download.finish()
        return fetch(download, args.style, want_color(args.no_color))
    finally:
        download.close()


def on_sigterm(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, on_sigterm)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
