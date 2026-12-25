"""Tests for chunkdl_gui: presses the buttons of the real window.

Run with:  python3 test_chunkdl_gui.py
Without a screen:  xvfb-run -a python3 test_chunkdl_gui.py
"""

import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
import zipfile
from unittest import mock
from urllib.parse import quote

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chunkdl
import chunkdl_gui as gui
import chunkdl_midori as midori
from test_chunkdl import MB, OLD, Server

try:
    tk.Tk().destroy()
    SCREEN = True
except tk.TclError:
    SCREEN = False


class Startup(unittest.TestCase):
    """The window next to a chunkdl.py that is missing, too old or good."""

    def start(self, engine):
        with tempfile.TemporaryDirectory() as folder:
            shutil.copy(gui.__file__, folder)
            if engine is not None:
                with open(os.path.join(folder, "chunkdl.py"), "w") as handle:
                    handle.write(engine)
            result = subprocess.run(
                [sys.executable, "-c", "import chunkdl_gui; print('fine')"], cwd=folder,
                capture_output=True, text=True, check=False)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout + result.stderr

    def test_missing(self):
        self.assertIn("chunkdl.py is missing", self.start(None))

    def test_too_old(self):
        for engine in ("", "VERSION = '0.3.0'", "VERSION = '0.4.0'\nclass Fatal(Exception): pass"):
            with self.subTest(engine=engine):
                self.assertIn("too old", self.start(engine))

    def test_new_enough(self):
        with open(chunkdl.__file__) as handle:
            engine = handle.read()
        self.assertEqual(self.start(engine), "fine\n")
        self.assertEqual(self.start(engine.replace(chunkdl.VERSION, "0.10.0")), "fine\n")


@unittest.skipUnless(SCREEN, "needs a screen (use xvfb-run)")
class Case(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="chunkdl-gui-")
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        before = {name: os.environ.get(name) for name in ("HOME", "NO_PROXY")}
        self.addCleanup(lambda: [os.environ.pop(name, None) if value is None
                                 else os.environ.__setitem__(name, value)
                                 for name, value in before.items()])
        os.environ.update(HOME=self.home, NO_PROXY="127.0.0.1,localhost")
        self.folder = os.path.join(self.home, "Downloads")
        os.makedirs(self.folder)
        self.server = Server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.errors, self.window = [], None
        self.open()
        self.addCleanup(self.close)
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

    def open(self):
        self.window = gui.Window()
        self.window.root.report_callback_exception = lambda *error: self.errors.append(error)
        self.window.root.update()

    def alive(self):
        try:
            return bool(self.window.root.winfo_exists())
        except tk.TclError:
            return False

    def close(self):
        if self.alive():
            self.window.interrupted = True
            self.wait(lambda: not self.alive())

    def wait(self, condition, seconds=20):
        end = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), end, "waited too long")
            if self.alive():
                self.window.root.update()
            time.sleep(0.005)

    def spin(self, seconds):
        end = time.monotonic() + seconds
        self.wait(lambda: time.monotonic() >= end)

    def add(self, query="", path="/file.bin", threads=4, secret=""):
        self.window.url.set(f"http://{secret}127.0.0.1:{self.server.server_port}{path}?{query}")
        self.window.threads.set(str(threads))
        self.window.add()
        return self.window.cards[0] if self.window.cards else None

    def buttons(self, card):
        return {button.cget("text"): button for button in card.buttons.winfo_children()}

    def press(self, card, text):
        self.buttons(card)[text].invoke()

    def state(self, card, state, seconds=20):
        self.wait(lambda: card.job.state == state and card.shown and card.shown[0] == state, seconds)

    def answer(self, choice):
        """Answer the next question by pressing a button of its window."""
        asked = []

        def press():
            boxes = [box for box in self.window.root.winfo_children() if isinstance(box, tk.Toplevel)]
            if not boxes:
                self.window.root.after(20, press)
                return
            asked.append(boxes[0].title())
            for frame in boxes[0].winfo_children():
                for button in frame.winfo_children():
                    if button.cget("text").startswith(choice):
                        button.invoke()
                        return
            boxes[0].destroy()

        self.window.root.after(20, press)
        return asked

    def check(self, name="file.bin", size=8 * MB):
        with open(os.path.join(self.folder, name), "rb") as handle:
            self.assertTrue(handle.read() == OLD[:size], "content differs")

    def leftovers(self):
        return [name for name in os.listdir(chunkdl.state_dir()) if name not in ("gui.json", "gui.lock", "inbox")]


class Downloads(Case):
    def test_download(self):
        card = self.add()
        self.state(card, "done")
        self.check()
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(card.title.cget("text"), "file.bin")
        self.assertIn("Done: 8.0 MiB", card.note.cget("text"))
        self.assertEqual(set(self.buttons(card)), {"Open", "Show in folder", "Remove"})

    def test_several_at_once(self):
        for number in range(4):
            self.add("rate=2000000", f"/file{number}.bin")
        self.wait(lambda: all(card.job.state == "done" for card in self.window.cards))
        for number in range(4):
            self.check(f"file{number}.bin")

    def test_pause_and_resume_quickly(self):
        card = self.add("rate=700000")
        for _ in range(4):
            self.state(card, "downloading")
            self.spin(0.3)
            before = card.job.received()
            self.press(card, "Pause")
            self.state(card, "paused")
            self.assertGreaterEqual(card.job.received(), before)
            self.press(card, "Resume")
        self.state(card, "done")
        self.check()
        self.assertLess(self.server.sent(), 11 * MB)

    def test_a_slow_connection_is_split(self):
        card = self.add("rate=2000000&slow=3&slowrate=100000")
        self.wait(lambda: card.job.splits() > 0)
        self.state(card, "done")
        self.check()

    def test_cancel_deletes_and_can_be_added_again(self):
        card = self.add("rate=700000")
        self.wait(lambda: card.job.received() > MB)
        self.answer("Keep")
        self.press(card, "Cancel")
        self.assertIn(card, self.window.cards)
        asked = self.answer("Delete")
        self.press(card, "Cancel")
        self.assertEqual(asked, ["Delete this download?"])
        self.assertEqual(self.window.cards, [])
        card = self.add("rate=8000000")
        self.state(card, "done")
        self.check()
        self.assertEqual(self.leftovers(), [])

    def test_unexpected_error_is_shown(self):
        def broken(*_):
            raise KeyError("oops")

        reports = []
        self.addCleanup(setattr, threading, "excepthook", threading.excepthook)
        threading.excepthook = reports.append
        self.addCleanup(setattr, gui.Job, "_work", gui.Job._work)
        gui.Job._work = broken
        card = self.add("")
        self.state(card, "failed")
        self.assertIn("unexpected error, KeyError", card.job.message)
        self.assertEqual(len(reports), 1)

    def test_failure_and_try_again(self):
        card = self.add("rate=900000")
        self.wait(lambda: card.job.received() > MB)
        self.press(card, "Pause")
        self.state(card, "paused")
        self.server.portal = True
        self.press(card, "Resume")
        self.state(card, "failed")
        self.assertIn("cannot be resumed", card.note.cget("text"))
        self.assertIn("Start over", self.buttons(card))
        self.server.portal = False
        self.press(card, "Try again")
        self.state(card, "done")
        self.check()

    def test_server_that_cannot_resume(self):
        card = self.add("norange=1&rate=700000")
        self.state(card, "downloading")
        self.assertIn("Stop", self.buttons(card))
        self.press(card, "Stop")
        self.state(card, "paused")
        self.assertEqual(card.job.received(), 0)
        self.assertIn("Start", self.buttons(card))

    def test_size_not_known(self):
        card = self.add("norange=1&nosize=1&rate=4000000")
        self.state(card, "downloading")
        self.spin(0.5)
        self.assertEqual(card.percent.cget("text"), "")
        self.assertIn("MiB", card.amount.cget("text"))
        self.state(card, "done")
        self.check()

    def test_empty_file(self):
        card = self.add("size=0", "/empty.bin")
        self.state(card, "done")
        self.assertEqual(os.path.getsize(os.path.join(self.folder, "empty.bin")), 0)

    def test_wrong_checksum(self):
        self.window.sha256.set("0" * 64)
        card = self.add()
        self.state(card, "failed")
        self.assertIn("SHA-256 mismatch", card.note.cget("text"))


class Form(Case):
    def test_mistakes_are_explained(self):
        window = self.window
        for link, field, value, text in (
                ("", None, "", "Paste the link"), ("ftp://host/file", None, "", "not a link"),
                ("ftp:/file", None, "", "not a link"), ("hello", None, "", "not a link"),
                ("http://[bad/x", None, "", "not a link"), ("http://h/f", "threads", "0", "at least 1"),
                ("http://h/f", "threads", "x", "whole number"), ("http://h/f", "threads", "999", "at most"),
                ("http://h/f", "chunk_size", "big", "invalid size"),
                ("http://h/f", "sha256", "abc", "64 hex"), ("http://h/f", "timeout", "0", "more than 0"),
                ("http://h/f", "name", "../x", "slash"), ("http://h/f", "folder", "/nowhere", "does not exist")):
            with self.subTest(link=link, field=field, value=value):
                window.url.set(link)
                variable = getattr(window, field) if field else None
                before = variable.get() if variable else None
                if variable:
                    variable.set(value)
                window.add()
                self.assertIn(text, window.problem.cget("text"))
                self.assertEqual(window.cards, [])
                if variable:
                    variable.set(before)

    def test_name_follows_the_link_until_it_is_changed(self):
        window = self.window
        window.url.set("example.com/a%20b.iso?x=1")
        self.assertEqual((window.link(), window.name.get()), ("https://example.com/a%20b.iso?x=1", "a b.iso"))
        window.url.set("http://h/..%2F..%2Fevil")
        self.assertEqual(window.name.get(), "evil")
        window.name.set("mine.iso")
        window.url.set("http://h/other.iso")
        self.assertEqual(window.name.get(), "mine.iso")

    def test_threads_follow_the_cores(self):
        self.assertEqual(self.window.threads.get(), str(min(chunkdl.cpu_threads(), 16)))

    def test_existing_file(self):
        path = os.path.join(self.folder, "file.bin")
        with open(path, "w") as handle:
            handle.write("mine")
        asked = self.answer("Cancel")
        self.assertIsNone(self.add())
        self.assertEqual(asked, ["Replace file.bin?"])
        self.answer("Save as")
        self.state(self.add(), "done")
        self.check("file (1).bin")
        with open(path) as handle:
            self.assertEqual(handle.read(), "mine")
        self.answer("Replace")
        self.state(self.add(), "done")
        self.check()

    def test_same_download_twice(self):
        card = self.add("rate=700000")
        self.state(card, "downloading")
        self.add("rate=700000")
        self.assertEqual(self.window.cards, [card])
        self.assertIn("already being downloaded", self.window.problem.cget("text"))

    def test_free_name(self):
        for name, wanted in (("a.tar.gz", "a (1).tar.gz"), ("a", "a (1)"), (".conf", ".conf (1)")):
            self.assertEqual(gui.free_name(os.path.join(self.folder, name)),
                             os.path.join(self.folder, wanted))


class Memory(Case):
    def test_downloads_are_there_next_time(self):
        self.state(self.add("", "/first.bin"), "done")
        self.server.log.clear()
        card = self.add("rate=700000")
        self.wait(lambda: card.job.received() > MB)
        self.window.leave()
        self.wait(lambda: not self.alive())
        received = card.job.received()
        self.open()
        second, first = self.window.cards
        self.assertEqual((first.job.state, second.job.state), ("done", "paused"))
        self.assertEqual(second.job.received(), received)
        self.press(second, "Resume")
        self.state(second, "done")
        self.check()
        self.assertLess(self.server.sent(), 10 * MB)

    def test_closing_asks_when_progress_would_be_lost(self):
        self.state(self.add("norange=1&rate=700000"), "downloading")
        asked = self.answer("Keep")
        self.window.leave()
        self.assertEqual(asked, ["Close and lose progress?"])
        self.assertIsNone(self.window.leaving)

    def test_password_is_not_saved(self):
        card = self.add("rate=700000", secret="bob:hunter2@")
        self.wait(lambda: card.job.received() > MB)
        self.window.leave()
        self.wait(lambda: not self.alive())
        with open(gui.settings_path()) as handle:
            text = handle.read()
        self.assertNotIn("hunter2", text)
        self.assertEqual(os.stat(gui.settings_path()).st_mode & 0o777, 0o600)
        self.open()
        self.assertIn("Passwords are not saved", self.window.cards[0].note.cget("text"))
        card = self.add("rate=700000", secret="bob:hunter2@")
        self.assertEqual(len(self.window.cards), 1)
        self.state(card, "done")
        self.check()
        self.assertLess(self.server.sent(), 10 * MB)

    def test_damaged_settings(self):
        self.window.leave()
        self.wait(lambda: not self.alive())
        for text in ("{", "[]", '{"jobs": 3}', '{"jobs": [1, {}, {"url": "x"}], "folder": 5, "threads": "x"}',
                     json.dumps({"jobs": [{"url": "ftp://x", "output": "/x", "threads": 1, "state": "done"}]})):
            with self.subTest(text=text):
                with open(gui.settings_path(), "w") as handle:
                    handle.write(text)
                self.open()
                self.assertEqual(self.window.cards, [])
                self.window.leave()
                self.wait(lambda: not self.alive())


class Site:
    """Addresses and cookies as a browser would send them."""

    def url(self, query="", path="/file.bin", host="127.0.0.1"):
        return f"http://{host}:{self.server.server_port}{path}?{query}"

    def cookie(self, value, domain="127.0.0.1"):
        return {"name": "sid", "value": value, "domain": domain, "path": "/", "secure": False,
                "hostOnly": True}


class Bridge(Site, Case):
    """Downloads that another program hands to the open window."""

    def hand_over(self, url, name="file.bin", **more):
        request, answers = {"type": "add", "url": url,
                            "filename": os.path.join(self.folder, name), **more}, []
        thread = threading.Thread(target=lambda: answers.append(gui.send(request, 5)))
        thread.start()
        self.wait(lambda: answers)
        thread.join()
        return answers[0]

    def test_asks_the_same_way_as_the_browser(self):
        end = self.url("needs=sid%3Dthere", host="localhost")
        first = self.url("to=" + quote(end, safe=""), "/redirect")
        page = self.url("a=1", "/page")
        self.assertEqual(self.hand_over(
            first, "nice name.bin", agent="Midori", referrer=page, mime="application/zip",
            cookies=[self.cookie("here"), self.cookie("there", "localhost")]), {"ok": True})
        self.state(self.window.cards[0], "done")
        self.check("nice name.bin")
        self.assertEqual({(entry["host"], entry["cookie"], entry["agent"], entry["referrer"])
                          for entry in self.server.log},
                         {("127.0.0.1", "sid=here", "Midori", page),
                          ("localhost", "sid=there", "Midori", self.url(path="/").rstrip("?"))})

    def test_login_page_is_not_taken_for_the_file(self):
        self.hand_over(self.url("needs=sid"), mime="application/zip")
        card = self.window.cards[0]
        self.state(card, "failed")
        self.assertIn("web page", card.job.message)
        self.assertEqual((os.listdir(self.folder), self.leftovers()), ([], []))

    def test_cookies_are_not_saved(self):
        self.hand_over(self.url("needs=sid&rate=300000"), cookies=[self.cookie("let-me-in")],
                       agent="Midori", mime="application/zip")
        self.state(self.window.cards[0], "downloading")
        self.spin(1)
        self.assertEqual(os.listdir(gui.inbox()), [])
        self.window.interrupted = True
        self.wait(lambda: not self.alive())
        for folder, _, names in os.walk(self.home):
            for name in names:
                with open(os.path.join(folder, name), "rb") as handle:
                    self.assertNotIn(b"let-me-in", handle.read(), name)
        self.open()
        card = self.window.cards[0]
        self.press(card, "Resume")
        self.state(card, "failed")
        self.assertIn("web page", card.job.message)
        self.assertNotEqual(self.leftovers(), [])  # what was downloaded is still there

    def test_never_replaces_a_file(self):
        with open(os.path.join(self.folder, "file.bin"), "w") as handle:
            handle.write("mine")
        for path in ("/a/file.bin", "/b/file.bin"):
            self.hand_over(self.url("rate=4000000", path))
        self.wait(lambda: all(card.job.state == "done" for card in self.window.cards))
        self.assertEqual(len(self.window.cards), 2)
        names = sorted(os.listdir(self.folder))
        self.assertEqual(len(names), 3)
        for name in set(names) - {"file.bin"}:
            self.check(name)
        with open(os.path.join(self.folder, "file.bin")) as handle:
            self.assertEqual(handle.read(), "mine")

    def test_same_link_again_goes_on_with_the_same_download(self):
        for _ in range(3):
            self.assertEqual(self.hand_over(self.url("rate=1500000")), {"ok": True})
            self.spin(0.3)
        self.assertEqual(len(self.window.cards), 1)
        self.state(self.window.cards[0], "done")
        self.assertEqual(os.listdir(self.folder), ["file.bin"])
        self.check()
        self.assertLess(self.server.sent(), 10 * MB)

    def test_files_that_differ_in_the_query_only(self):
        for number in range(3):
            if number == 2:  # also when the others are not running
                for card in self.window.cards:
                    self.press(card, "Pause")
                    self.state(card, "paused")
            size = (8 - number) * MB
            self.assertEqual(self.hand_over(self.url(f"rate=1000000&size={size}"), size=size), {"ok": True})
            self.state(self.window.cards[0], "downloading")
        self.assertEqual(len({card.job.output for card in self.window.cards}), 3)

    def test_new_link_goes_on_with_a_paused_download(self):
        self.hand_over(self.url("rate=700000&signature=1"), size=8 * MB)
        self.state(self.window.cards[0], "downloading")
        self.spin(1)
        self.press(self.window.cards[0], "Pause")
        self.state(self.window.cards[0], "paused")
        self.hand_over(self.url("signature=2"), size=8 * MB)
        self.assertEqual(len(self.window.cards), 1)
        self.state(self.window.cards[0], "done")
        self.check()
        self.assertLess(self.server.sent(), 9 * MB)

    def test_strange_requests(self):
        good = self.url()
        for request in ({"url": "file:///etc/passwd"}, {"url": 5}, {"url": good, "filename": 5}, {"url": good, "size": "x"},
                        {"url": good, "cookies": "x"}, {"url": good, "cookies": [5]},
                        {"url": good, "agent": "x\r\nEvil: 1"},
                        {"url": good, "cookies": [{**self.cookie("x"), "value": "x\nEvil: 1"}]},
                        {"url": good, "type": "dance"}):
            with self.subTest(request=request):
                self.assertIn("error", self.hand_over(**request))
        for text in ("", "{", "[]", "null"):
            with open(os.path.join(gui.inbox(), "x.json"), "w") as handle:
                handle.write(text)
            self.wait(lambda: not os.path.exists(os.path.join(gui.inbox(), "x.json")))
        self.assertEqual((self.window.cards, self.server.log), ([], []))

    def test_only_the_user_can_read_requests(self):
        path = os.path.join(gui.inbox(), "x.json")
        gui.write_private(path, {})
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(gui.inbox()).st_mode & 0o777, 0o700)

    def test_nobody_answers(self):
        self.assertIsNone(gui.send({"type": "show"}, 0.2))
        self.assertEqual(os.listdir(gui.inbox()), [])


@unittest.skipUnless(sys.platform.startswith("linux"), "only for Linux")
class Midori(Site, Case):
    """chunkdl_midori.py, started in the way that Midori starts it."""

    def open(self):  # the program has to open the window by itself
        self.addCleanup(self.stop)
        self.manifest = os.path.join(self.home, ".mozilla/native-messaging-hosts/chunkdl.json")
        self.program = os.path.join(self.home, "my chunkdl's")
        os.mkdir(self.program)
        for module in (chunkdl, gui, midori):
            shutil.copy(module.__file__, self.program)

    def alive(self):
        return False

    def windows(self):
        found = []
        for name in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{name}/cmdline") as command, open(f"/proc/{name}/environ") as around:
                    if "chunkdl_gui.py" in command.read() and f"HOME={self.home}\0" in around.read():
                        found.append(int(name))
            except OSError:
                pass
        return found

    def stop(self):
        for window in self.windows():
            os.kill(window, signal.SIGTERM)
        self.wait(lambda: not self.windows())

    def connect(self, *args):
        return subprocess.run([sys.executable, os.path.join(self.program, "chunkdl_midori.py"), *args],
                              capture_output=True, text=True, check=False)

    def ask(self, **message):
        with open(self.manifest) as handle:
            manifest = json.load(handle)
        self.assertEqual((manifest["name"], manifest["type"]), ("chunkdl", "stdio"))
        data = json.dumps(message).encode()
        result = subprocess.run([manifest["path"], self.manifest, *manifest["allowed_extensions"]],
                                input=struct.pack("=I", len(data)) + data, capture_output=True,
                                check=False, timeout=60)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        size, = struct.unpack("=I", result.stdout[:4])
        self.assertEqual(len(result.stdout), size + 4)
        return json.loads(result.stdout[4:])

    def test_download(self):
        self.assertEqual(self.connect().returncode, 0)
        self.assertEqual(self.ask(type="hello")["version"], chunkdl.VERSION)
        self.assertEqual(self.windows(), [])
        self.assertEqual(self.ask(type="open"), {"ok": True})
        opened = self.windows()
        self.assertEqual(len(opened), 1)
        for name in ("one.bin", "two.bin"):
            self.assertEqual(self.ask(type="add", url=self.url("needs=sid"), mime="application/zip",
                                      cookies=[self.cookie("1")],
                                      filename=os.path.join(self.folder, name)), {"ok": True})
            self.assertEqual(self.ask(type="open"), {"ok": True})
        self.wait(lambda: sorted(os.listdir(self.folder)) == ["one.bin", "two.bin"])
        self.check("one.bin")
        self.check("two.bin")
        self.assertEqual(self.windows(), opened)
        again = subprocess.run([sys.executable, os.path.join(self.program, "chunkdl_gui.py")],
                               capture_output=True, text=True, check=False, timeout=20)
        self.assertEqual((again.returncode, again.stdout), (0, "chunkdl is open already\n"))
        self.assertEqual(self.windows(), opened)

    def test_problems_are_explained(self):
        self.connect()
        self.assertIn("error", self.ask(type="add", url=self.url()))  # no window
        self.assertIn("newer", self.ask(type="dance")["error"])
        with mock.patch.dict(os.environ, DISPLAY=":987"):
            self.assertIn("cannot open a window", self.ask(type="open")["error"])
        with open(os.path.join(self.program, "chunkdl.py"), "w") as handle:
            handle.write("VERSION = '0.6.0'")
        self.assertIn("too old", self.ask(type="open")["error"])
        self.assertIn("too old", self.connect().stderr)
        os.remove(os.path.join(self.program, "chunkdl_gui.py"))
        self.assertIn("missing", self.ask(type="open")["error"])

    def test_remove(self):
        self.connect()
        for _ in range(2):
            self.assertEqual(self.connect("--remove").returncode, 0)
            self.assertFalse(os.path.exists(self.manifest))
        self.assertNotEqual(self.connect("--nonsense").returncode, 0)

    def test_package_is_up_to_date(self):
        here = os.path.dirname(os.path.abspath(midori.__file__))
        with zipfile.ZipFile(midori.PACKAGE) as package:
            self.assertEqual(sorted(package.namelist()),
                             sorted(os.listdir(os.path.join(here, "midori-extension"))))
            for name in package.namelist():
                with open(os.path.join(here, "midori-extension", name), "rb") as handle:
                    self.assertEqual(package.read(name), handle.read(), name)
            manifest = json.loads(package.read("manifest.json"))
        self.assertEqual(manifest["browser_specific_settings"]["gecko"]["id"], midori.EXTENSION)


if __name__ == "__main__":
    unittest.main(verbosity=2)
