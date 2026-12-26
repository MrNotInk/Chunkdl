"""Tests for chunkdl: runs it against a local server that misbehaves on purpose.

Run with:  python3 test_chunkdl.py
"""

import http.server
import io
import os
import pty
import random
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.environ.get("CHUNKDL", os.path.join(HERE, "chunkdl.py"))
sys.dont_write_bytecode = True
sys.path.insert(0, HERE)
import chunkdl

# A shell that starts this with & makes it, and thus chunkdl, ignore Ctrl-C.
signal.signal(signal.SIGINT, signal.default_int_handler)

MB = 1 << 20
OLD = random.Random(1).randbytes(16 * MB)
NEW = random.Random(2).randbytes(16 * MB)


class Handler(http.server.BaseHTTPRequestHandler):
    """The query string says how to misbehave; see the tests for the options."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status, body=b"", **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        server = self.server
        parts = urlsplit(self.path)
        options = {key: values[0] for key, values in parse_qs(parts.query).items()}
        wanted = self.headers.get("Range")
        with server.lock:
            server.log.append({"path": parts.path, "range": wanted, "sent": 0,
                               "auth": self.headers.get("Authorization"),
                               "host": self.headers.get("Host").partition(":")[0],
                               "cookie": self.headers.get("Cookie"),
                               "agent": self.headers.get("User-Agent"),
                               "referrer": self.headers.get("Referer")})
            entry, number = server.log[-1], len(server.log)
            server.active += 1
            active = server.active
        try:
            self.serve(server, parts, options, wanted, entry, number, active)
        except (OSError, ValueError):
            self.close_connection = True
        finally:
            with server.lock:
                server.active -= 1

    def serve(self, server, parts, options, wanted, entry, number, active):
        size = int(options.get("size", 8 * MB))
        if parts.path == "/redirect":
            return self.reply(302, Location=options["to"])
        if parts.path == "/signed":
            expires = time.time() + float(options["ttl"])
            return self.reply(302, Location=f"/file?size={size}&rate={options['rate']}&expires={expires}")
        if options.get("needs", "") not in (self.headers.get("Cookie") or ""):
            return self.reply(200, b"<html>please log in</html>", Content_Type="text/html")
        if time.time() > float(options.get("expires", "inf")):
            return self.reply(403, b"expired")
        if server.portal:
            return self.reply(200, b"<html>please log in</html>")
        if active > int(options.get("limit", 10 ** 6)):
            return self.reply(int(options.get("refuse", 503)))
        if number > int(options.get("die_after", 10 ** 6)):
            return self.reply(403)
        if server.chaos and random.random() < server.chaos:
            return random.choice((lambda: self.reply(503), lambda: self.reply(500),
                                  lambda: self.connection.close()))()
        data, etag = OLD, '"old"'
        if "swap" in options and number > 1:
            data, etag = NEW, '"new"'
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", wanted or "")
        if match and "norange" not in options:
            start, end = int(match[1]), min(int(match[2] or size - 1), size - 1)
            if start >= size:
                return self.reply(416, Content_Range=f"bytes */{size}")
            if "shift" in options and start:
                start -= 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            start, end = 0, size - 1
            self.send_response(200)
        if "noetag" not in options:
            self.send_header("ETag", etag)
        if "nosize" in options:
            self.send_header("Connection", "close")
        else:
            self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if "hang" in options and number == int(options["hang"]):
            time.sleep(60)
        rate, step = float(options.get("rate", 0)), int(options.get("step", 16384))
        if "slow" in options and number == int(options["slow"]):
            rate, step = float(options["slowrate"]), 1024
        limit = float(options.get("drop", "inf"))
        if "drops" in options and number > int(options["drops"]):
            limit = float("inf")
        if server.chaos and random.random() < 0.5:
            limit = random.randrange(MB)
        position = start
        while position <= end:
            if number == int(options.get("mute", 0)) and position - start >= 200000:
                time.sleep(60)
            if position - start >= limit:
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            block = data[position:min(position + step, end + 1)]
            self.wfile.write(block)
            position += len(block)
            entry["sent"] += len(block)
            if rate:
                time.sleep(len(block) / rate)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = threading.Lock()
        self.log, self.active, self.portal, self.chaos = [], 0, False, 0
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, address):
        pass

    def sent(self):
        return sum(entry["sent"] for entry in self.log)


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="chunkdl-test-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home, self.work = os.path.join(self.root, "home"), os.path.join(self.root, "a", "b")
        os.makedirs(self.home)
        os.makedirs(self.work)
        self.state = os.path.join(self.home, ".chunkdl")
        self.server = Server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def url(self, query="", path="/file"):
        return f"http://127.0.0.1:{self.server.server_port}{path}?{query}"

    def env(self):
        return {**os.environ, "HOME": self.home, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
                "COLUMNS": "100", "LINES": "40"}

    def start(self, url, *args, prefix=()):
        return subprocess.Popen([*prefix, sys.executable, TOOL, url, "-o", "out", *args],
                                cwd=self.work, env=self.env(), text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def get(self, url, *args, code=0, seconds=60, prefix=()):
        process = self.start(url, *args, prefix=prefix)
        try:
            text = process.communicate(timeout=seconds)[0]
        finally:
            process.kill()
        self.assertEqual(process.returncode, code, text)
        return text

    def stop_after(self, seconds, url, *args, how=signal.SIGINT):
        process = self.start(url, *args)
        time.sleep(seconds)
        process.send_signal(how)
        return process.communicate(timeout=30)[0]

    def check(self, size=8 * MB, data=OLD, name="out"):
        with open(os.path.join(self.work, name), "rb") as handle:
            self.assertTrue(handle.read() == data[:size], "content differs")

    def leftovers(self):
        return sorted(os.listdir(self.state))


class Basics(Case):
    def test_sizes_and_options(self):
        for size in (0, 1, 10, MB - 1, MB, MB + 1, 3 * MB + 7, 8 * MB):
            for args in (["-j1"], [], ["-j3", "-c", "300K"], ["-c", "16M"]):
                with self.subTest(size=size, args=args):
                    self.get(self.url(f"size={size}"), "-f", *args)
                    self.check(size)
                    self.assertEqual(self.leftovers(), [])

    def test_small_file_takes_one_request(self):
        self.get(self.url("size=10"))
        self.assertEqual(len(self.server.log), 1)

    def test_size_not_known(self):
        self.assertIn("size unknown", self.get(self.url("norange=1&nosize=1&noetag=1")))
        self.check()
        self.assertEqual(self.leftovers(), [])

    def test_bad_addresses(self):
        for url in ("http://[bad/x", "ftp://host/x", "file:///etc/passwd", "example.com/x", ""):
            with self.subTest(url=url):
                self.assertIn("unsupported URL", self.get(url, code=1))

    def test_default_threads_follow_the_cpu(self):
        real = chunkdl.cpu_threads
        self.addCleanup(setattr, chunkdl, "cpu_threads", real)
        for cores, threads in ((1, 1), (4, 4), (12, 12), (64, 16)):
            chunkdl.cpu_threads = lambda cores=cores: cores
            self.assertEqual(chunkdl.build_parser().parse_args(["http://h/f"]).threads, threads)
        self.assertEqual(chunkdl.build_parser().parse_args(["http://h/f", "-j", "9"]).threads, 9)

    def test_checksum(self):
        self.get(self.url(), "--sha256", chunkdl.hashlib.sha256(OLD[:8 * MB]).hexdigest())
        self.get(self.url(), "-f", "--sha256", "0" * 64, code=1)

    def test_bad_arguments(self):
        for args in (["--retries", "-1"], ["--timeout", "-1"], ["--timeout", "0"],
                     ["--timeout", "nan"], ["-j", "0"], ["-j", "x"]):
            with self.subTest(args=args):
                self.assertIn("argument", self.get(self.url(), *args, code=2))

    def test_gui_opens_the_window(self):
        with mock.patch.object(chunkdl.subprocess, "call", return_value=7) as call:
            self.assertEqual(chunkdl.main(["--gui"]), 7)
        command = call.call_args[0][0]
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[1], os.path.join(HERE, "chunkdl_gui.py"))

    def test_gui_rejects_a_url(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            with self.assertRaises(SystemExit) as raised:
                chunkdl.main(["--gui", self.url()])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--gui opens the window; leave the URL out", err.getvalue())

    def test_url_is_required(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            with self.assertRaises(SystemExit) as raised:
                chunkdl.main([])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("the following arguments are required: url", err.getvalue())

    def test_launcher_speaks_for_chunkdl(self):
        result = subprocess.run([os.path.join(HERE, "chunkdl"), "--version"],
                                env=self.env(), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"chunkdl {chunkdl.VERSION}")


class Safety(Case):
    def test_file_changes_during_download(self):
        text = self.get(self.url("swap=1"), code=1)
        self.assertIn("changed on the server", text)
        self.assertFalse(os.path.exists(os.path.join(self.work, "out")))

    def test_wrong_range_is_rejected(self):
        self.assertIn("different byte range", self.get(self.url("shift=1"), "--retries", "1", code=1))

    @unittest.skipUnless(shutil.which("unshare") and subprocess.run(
        ["unshare", "-Urm", "true"], capture_output=True, check=False).returncode == 0, "needs unshare")
    def test_disk_full_then_resume(self):
        for number in range(6):
            script = (f'mount -t tmpfs -o size=64m tmpfs "{self.home}"\n'
                      f'"$@" & sleep 0.4; head -c 60M /dev/zero > "{self.home}/ballast"\nwait $!\n'
                      f'echo "first $?"; rm "{self.home}/ballast"; exec "$@"')
            text = self.get(self.url("step=5003&rate=5000000"), "-j4", "-f",
                            prefix=["unshare", "-Urm", "bash", "-c", script, "bash"])
            self.assertIn("No space left", text)
            self.assertIn("first 1", text)
            self.assertIn("Resuming", text)
            self.check()

    def test_second_run_on_the_same_output(self):
        first = self.start(self.url("rate=700000"))
        time.sleep(1)
        self.assertIn("another chunkdl", self.get(self.url("rate=700000"), "--restart", code=1))
        self.assertEqual(first.wait(30), 0, first.communicate()[0])
        self.check()
        self.assertEqual(self.leftovers(), [])

    def test_login_page_does_not_destroy_partial(self):
        url = self.url("rate=500000")
        self.stop_after(1.5, url)
        before = self.leftovers()
        self.server.portal = True
        self.assertIn("cannot be resumed", self.get(url, code=1))
        self.assertEqual(self.leftovers(), before)
        self.server.portal = False
        self.assertIn("Resuming", self.get(url))
        self.check()

    def test_name_cannot_leave_the_folder(self):
        for path, name in (("/a/..%2F..%2Fevil", "evil"), ("/%2Ftmp%2Fevil", "evil"),
                           ("/a%00b%1B%5Bm", "a_b_[m"), ("/..", "download"), ("/x%2F..", "download"),
                           ("/", "download"), ("/good%20name.iso", "good name.iso")):
            with self.subTest(path=path):
                self.assertEqual(chunkdl.filename_from_url("http://h" + path), name)

    def test_password_stays_with_its_server(self):
        other = Server()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        to = f"http://127.0.0.1:{other.server_port}/file"
        self.get(self.url(f"to={to}", "/redirect").replace("//", "//bob:pw@", 1), "-j1")
        self.assertTrue(self.server.log[0]["auth"])
        self.assertEqual({entry["auth"] for entry in other.log}, {None})
        web, tls = ("http", "h", 80), ("https", "h", 443)
        self.assertTrue(chunkdl.may_send_auth(web, tls))
        self.assertFalse(chunkdl.may_send_auth(tls, web))
        self.assertFalse(chunkdl.may_send_auth(web, ("https", "g", 443)))

    def run_here(self, query, threads, watch):
        """Download in this process and call watch(download) all the time."""
        with mock.patch.dict(os.environ, self.env()):
            download = chunkdl.Download(self.url(query), os.path.join(self.work, "out"), threads)
            try:
                download.start()
                while not download.done.wait(0.02):
                    watch(download)
                download.abort()
                download.join(2)
                return download.conclude()
            finally:
                download.close()

    def test_power_cut(self):
        """A power cut takes all that was not synced. What the journal lists must be there."""
        real, disk, cuts = os.fsync, {"content": bytes(8 * MB), "next": 0}, []

        def fsync(fd):
            with open(disk["part"], "rb") as handle:
                disk["content"] = handle.read()
            real(fd)

        def cut(download):
            disk["part"] = download.part
            if download.journal is not None and time.monotonic() > disk["next"]:
                received = download.total_done()
                with open(download.journal_path) as handle:
                    journal = handle.read()
                cuts.append((received, journal, disk["content"]))
                disk["next"] = time.monotonic() + random.uniform(0.1, 0.5)

        with mock.patch.object(os, "fsync", fsync), mock.patch.object(chunkdl, "SYNC_EVERY", 0.5):
            self.run_here("rate=500000&mute=2", 4, cut)
        self.check()
        self.assertGreater(len(cuts), 5)
        part, journal_path = (os.path.join(self.state, os.path.basename(disk["part"]) + end)
                              for end in ("", ".journal"))
        for number, (received, journal, content) in enumerate(cuts):
            with self.subTest(cut=number), open(journal_path, "w") as handle:
                handle.write(journal)
                handle.flush()
                spans = chunkdl.Journal.load(journal_path)[1]
                self.assertTrue(all(content[start:end] == OLD[start:end] for start, end in spans))
                saved = sum(end - start for start, end in spans)
                # At most what came in since the last sync: 0.5 s, and some for a slow computer.
                self.assertLess(received - saved, 2 * MB)
        with open(part, "wb") as handle:
            handle.write(content)
        self.server.log.clear()
        self.get(self.url("rate=4000000"), "-f")
        self.check()
        self.assertLess(self.server.sent(), 8 * MB - saved + MB)

    def test_memory_is_limited_and_writes_are_large(self):
        for threads in (1, 5, 16):
            held, writes, real = [], [], chunkdl.Buffer._write

            def write(buffer, writes=writes, real=real):
                writes.append(len(buffer._data))
                real(buffer)

            def watch(download, held=held):
                held.append(sum(len(worker.out._data) for worker in download.workers if worker.out))

            with self.subTest(threads=threads), mock.patch.object(chunkdl.Buffer, "_write", write):
                self.run_here("size=16777216&rate=3000000", threads, watch)
                self.check(16 * MB)
                self.assertGreater(max(held), MB)
                self.assertLessEqual(max(held), 5 * MB)
                self.assertLess(sum(map(bool, writes)), 80)
            os.remove(os.path.join(self.work, "out"))

    def test_silent_connection_with_data_in_memory(self):
        """All bytes are in, but some are in the memory of a thread that waits forever."""
        real, contents = chunkdl.Download.complete, []

        def complete(download):
            with open(download.part, "rb") as handle:
                contents.append(handle.read())
            real(download)

        with (mock.patch.object(chunkdl, "SYNC_EVERY", 1000),
              mock.patch.object(chunkdl.Download, "complete", complete)):
            self.run_here("rate=1000000&mute=2", 4, lambda download: None)
        self.assertTrue(contents[0] == OLD[:8 * MB], "finished before all was written")
        self.check()

    def test_only_written_data_counts(self):
        path, told = os.path.join(self.root, "p"), []

        def written(start, end):
            with open(path, "rb") as handle:
                self.assertEqual(handle.read()[start:end], OLD[start:end])
            told.append((start, end))

        with open(path, "wb") as handle:
            handle.truncate(1000)
        buffer = chunkdl.Buffer(path, 100, written)
        for start in range(500, 580, 20):
            buffer.add(start, OLD[start:start + 20])
        self.assertEqual(told, [])
        buffer.add(580, OLD[580:610])  # does not fit any more
        self.assertEqual(told, [(500, 580)])
        buffer.add(200, OLD[200:210])  # somewhere else
        self.assertEqual(told, [(500, 580), (580, 610)])
        buffer.flush()
        self.assertEqual(told[2:], [(200, 210)])

        class Full:
            """A disk with room for 30 more bytes."""
            room = 30

            def seek(self, position):
                self.position = position

            def write(self, data):
                if not self.room:
                    raise OSError(28, "No space left on device")
                count = min(len(data), self.room, 20)
                with open(path, "r+b") as handle:
                    handle.seek(self.position)
                    handle.write(data[:count])
                self.position += count
                self.room -= count
                return count

        buffer._file.close()
        buffer._file = Full()
        buffer.add(700, OLD[700:790])
        with self.assertRaisesRegex(chunkdl.Fatal, "No space left"):
            buffer.flush()
        self.assertEqual(told[3:], [(700, 730)])
        buffer._file.room = 1000
        buffer.flush()  # there is room again, and nothing was forgotten
        self.assertEqual(told[4:], [(730, 790)])

    def test_password_is_not_saved(self):
        self.stop_after(1, self.url("rate=300000").replace("//", "//bob:hunter2@", 1))
        journal = next(name for name in self.leftovers() if name.endswith(".journal"))
        with open(os.path.join(self.state, journal)) as handle:
            self.assertNotIn("hunter2", handle.read())

    def test_journal_is_written_after_the_data_is_on_disk(self):
        part, path, events = os.path.join(self.root, "p"), os.path.join(self.root, "j"), []
        open(part, "wb").close()
        journal = chunkdl.Journal(path, part, {"size": 100})
        real = os.fsync
        self.addCleanup(setattr, os, "fsync", real)
        os.fsync = lambda fd: events.append(chunkdl.Journal.load(path)[1])
        journal.add(0, 10)
        journal.add(10, 20)
        journal.close()
        self.assertEqual(events, [[]])
        self.assertEqual(chunkdl.Journal.load(path)[1], [(0, 20)])


class Browser(unittest.TestCase):
    """What a download that comes from a browser tells to which server."""

    def cookies(self, url, **changes):
        cookie = {"name": "a", "value": "1", "domain": "shop.com", "path": "/", "secure": False,
                  "hostOnly": True, **changes}
        return dict(chunkdl.Visit(cookies=[cookie]).headers(url)).get("Cookie")

    def test_cookies_only_go_where_they_belong(self):
        shared = {"domain": ".shop.com", "hostOnly": False}
        for url, changes, sent in (
                ("http://shop.com/x", {}, True),
                ("http://SHOP.com:81/x", {}, True),
                ("http://cdn.shop.com/x", {}, False),
                ("http://other.com/x", {}, False),
                ("http://cdn.shop.com/x", shared, True),
                ("http://shop.com/x", shared, True),
                ("http://notshop.com/x", shared, False),
                ("http://shop.com.evil.com/x", shared, False),
                ("http://other.com/shop.com", shared, False),
                ("http://shop.com@other.com/x", shared, False),
                ("http://shop.com/x", {"secure": True}, False),
                ("https://shop.com/x", {"secure": True}, True),
                ("http://shop.com/files/x?y", {"path": "/files"}, True),
                ("http://shop.com/files", {"path": "/files"}, True),
                ("http://shop.com/files2/x", {"path": "/files"}, False),
                ("http://shop.com/?/files/", {"path": "/files"}, False),
                ("http://shop.com", {}, True)):
            with self.subTest(url=url, changes=changes):
                self.assertEqual(self.cookies(url, **changes), b"a=1" if sent else None)

    def test_referrer_for_other_sites_is_short(self):
        for page, url, sent in (
                ("https://a.com/secret?x=1#y", "https://a.com/f", b"https://a.com/secret?x=1"),
                ("https://a.com/secret?x=1", "https://b.com/f", b"https://a.com/"),
                ("https://me:pw@a.com/secret", "https://b.com/f", b"https://a.com/"),
                ("https://me:pw@a.com/page", "https://a.com/f", b"https://a.com/page"),
                ("https://a.com/secret", "http://a.com/f", None),
                ("http://a.com/secret", "https://b.com/f", b"http://a.com/"),
                ("about:blank", "https://b.com/f", None),
                ("", "https://b.com/f", None)):
            with self.subTest(page=page, url=url):
                self.assertEqual(dict(chunkdl.Visit(referrer=page).headers(url)).get("Referer"), sent)


class BadNetwork(Case):
    def test_drops_that_make_progress(self):
        self.get(self.url("drop=300000"), "-j4")
        self.check()

    def test_connection_limit(self):
        for refuse in (403, 429, 503):
            with self.subTest(refuse=refuse):
                self.get(self.url(f"limit=4&rate=250000&refuse={refuse}"), "-j8", "-f")
                self.check()

    def test_expired_link_is_renewed(self):
        self.get(self.url("ttl=1&rate=1000000", "/signed"), "-j2", "-c", "1M")
        self.check()
        self.assertGreater(sum(entry["path"] == "/signed" for entry in self.server.log), 1)

    def test_drop_without_range_support(self):
        self.get(self.url("norange=1&drop=300000&drops=2"))
        self.check()

    def test_hopeless_downloads_end(self):
        self.assertIn("failed", self.get(self.url("norange=1&drop=300000"), "--retries", "2", code=1))
        self.assertIn("403", self.get(self.url("die_after=1&rate=9000000"), "-c", "1M", code=1, seconds=40))

    def test_ctrl_c_during_a_stalled_handshake(self):
        silent = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        begin = time.monotonic()
        self.stop_after(1, f"https://127.0.0.1:{silent.getsockname()[1]}/f")
        self.assertLess(time.monotonic() - begin, 4)

    def test_ctrl_c_leaves_nothing_useless_behind(self):
        self.assertIn("interrupted", self.stop_after(1, self.url("norange=1&rate=300000")))
        self.assertEqual(self.leftovers(), [])

    def test_output_is_checked_first(self):
        base = [sys.executable, TOOL, self.url()]
        for output in ("nowhere/out", ".", "nowhere/"):
            with self.subTest(output=output):
                result = subprocess.run([*base, "-f", "-o", output], cwd=self.work, env=self.env(),
                                        capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.server.log, [])

    def test_too_little_disk_space(self):
        with self.assertRaises(chunkdl.Fatal):
            chunkdl.require_space(self.root, 1 << 60)

    def test_resume_with_other_settings(self):
        for before, after in ((["-j4"], ["-j3"]), (["-j2"], ["-j8"]), (["-j4"], ["-c", "700K"]),
                              (["-c", "1M", "-j3"], ["-j5"])):
            with self.subTest(before=before, after=after):
                self.stop_after(1.6, self.url("rate=500000"), *before, "-f")
                journal = next(name for name in self.leftovers() if name.endswith(".journal"))
                spans = chunkdl.Journal.load(os.path.join(self.state, journal))[1]
                left = 8 * MB - sum(end - start for start, end in spans)
                self.assertLess(left, 8 * MB)
                self.server.log.clear()
                text = self.on_terminal(self.url("rate=500000"), *after, "-f")
                self.check()
                self.assertNotRegex(text, r"-\d+:\d\d")
                shown = [float(size) for size in re.findall(r"total +([\d.]+) MiB", text)]
                self.assertLessEqual(max(shown), 8.0)
                asked = sum(self.length(entry["range"]) for entry in self.server.log[1:])
                self.assertLess(asked, left * 2.2)
                self.assertLess(self.server.sent(), left + 2 * MB)

    @staticmethod
    def length(text):
        start, end = text.removeprefix("bytes=").split("-")
        return int(end) + 1 - int(start)

    def on_terminal(self, url, *args):
        master, slave = pty.openpty()
        process = subprocess.Popen([sys.executable, TOOL, url, "-o", "out", *args], cwd=self.work,
                                   env=self.env(), stdout=slave, stderr=slave)
        os.close(slave)
        blocks = []
        try:
            while block := os.read(master, 65536):
                blocks.append(block)
        except OSError:
            pass
        os.close(master)
        self.assertEqual(process.wait(), 0)
        return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", b"".join(blocks).decode())

    def test_killed_and_resumed(self):
        url = self.url("rate=500000")
        self.stop_after(7, url, "-j2", how=signal.SIGKILL)
        self.assertIn("Resuming", self.get(url))
        self.check()


class Speed(Case):
    def timed(self, query, *args):
        begin = time.monotonic()
        self.get(self.url(query), *args)
        self.check()
        return time.monotonic() - begin

    def test_slow_connection_is_relieved(self):
        # The third connection would need 21 seconds for its 2 MiB.
        self.assertLess(self.timed("rate=2000000&slow=3&slowrate=100000", "-j4"), 6)

    def test_finished_threads_split_the_chunks_of_others(self):
        self.timed("rate=2000000&slow=3&slowrate=100000", "-j4")
        ranges = [entry["range"] for entry in self.server.log]
        self.assertGreater(len(ranges), 4, ranges)

    def test_silent_connection_is_relieved(self):
        # The third connection never sends a byte; the socket timeout is 30 seconds.
        self.assertLess(self.timed("rate=4000000&hang=3", "-j4"), 12)

    def test_trickling_connection_is_replaced(self):
        # Nobody can take over here, so only the speed limit can help.
        self.assertLess(self.timed("rate=4000000&slow=1&slowrate=300", "-j1"), 25)


class Chaos(Case):
    def test_random_faults_and_kills(self):
        for seed in range(int(os.environ.get("CHAOS", "4"))):
            with self.subTest(seed=seed):
                random.seed(seed)
                self.server.chaos = 0.3
                size = random.randrange(4 * MB, 12 * MB)
                url = self.url(f"size={size}&rate=1500000&step={random.randrange(1000, 40000)}")
                for _ in range(random.randrange(4)):
                    options = random.choice((["-j3"], ["-j8"], ["-c", "500K"], ["-j5", "-c", "99999"]))
                    self.stop_after(random.uniform(0.3, 2), url, "-f", *options,
                                    how=random.choice((signal.SIGINT, signal.SIGTERM, signal.SIGKILL)))
                    if os.path.exists(os.path.join(self.work, "out")):
                        break
                self.get(url, "-f", "--retries", "12", seconds=120)
                self.check(size)
                self.assertEqual(self.leftovers(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
