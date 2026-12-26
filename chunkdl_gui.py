#!/usr/bin/env python3
"""chunkdl-gui - a window for chunkdl.

Every download is a card with a map of the file: the solid part is downloaded,
the dots are not, and each connection is a Pac-Man eating its way through. When
a connection runs out of work and splits the chunk of another one, a new
Pac-Man appears in the middle of that chunk.

The button in the header switches the window between a light and a dark look,
which is remembered for the next time.

The downloading itself is done by chunkdl, which has to be in the same
folder. Downloads can be paused, and are still there when the window is opened
again. Partial files are shared with the command line version.

Only one window is open at a time. Other programs, such as the bridge for
Firefox-based browsers, hand it downloads with send().
"""

import base64
import importlib.machinery
import importlib.util
import json
import math
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib

# Nothing in this folder, and nothing that this program imports, should leave
# __pycache__ behind.
sys.dont_write_bytecode = True

try:
    import tkinter as tk
    from tkinter import filedialog, ttk
    from tkinter import font as tkfont
except ImportError:
    sys.exit("error: this needs Tk for Python. Install it with:\n"
             "  Arch:           sudo pacman -S tk\n"
             "  Debian, Ubuntu: sudo apt install python3-tk\n"
             "  Fedora:         sudo dnf install python3-tkinter\n"
             "  macOS (brew):   brew install python-tk")

NEEDS = "0.7.0"  # the oldest chunkdl that this window works with
HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, "chunkdl")  # the downloader, without the .py suffix

# The downloader is a plain file without the .py suffix, so it needs a loader
# of its own to be importable.
loader = importlib.machinery.SourceFileLoader("chunkdl", ENGINE)
try:
    spec = importlib.util.spec_from_loader(loader.name, loader)
    chunkdl = importlib.util.module_from_spec(spec)
    sys.modules["chunkdl"] = chunkdl
    loader.exec_module(chunkdl)
except OSError:
    sys.exit(f"error: chunkdl is missing. Put it in the same folder as this file:\n  {HERE}")


def version_key(version):
    return [int(number) for number in re.findall(r"\d+", version)]


if version_key(getattr(chunkdl, "VERSION", "0")) < version_key(NEEDS):
    sys.exit(f"error: this chunkdl is too old for the window:\n  {chunkdl.__file__}\n"
             f"It is version {getattr(chunkdl, 'VERSION', 'unknown')}, and {NEEDS} or newer is "
             "needed. Replace it with the one that came with this file.\n")

from chunkdl import Fatal, clock, human

LIGHT = {"PAGE": "#f3f4f8", "CARD": "#ffffff", "LINE": "#e3e6ee", "FIELD": "#f7f8fb",
         "INK": "#1b1e2b", "MUTED": "#6f7488", "TRACK": "#e8eaf2", "BORDER": "#c9cede",
         "HOVER": "#bcc2d2", "BLUE": "#4a5cf0", "BLUE_DARK": "#3848d8",
         "RED": "#d63355", "GREEN": "#12855c",
         "SCREEN": "#10131f", "EATEN": "#4a5cf0", "PELLET": "#e9bd98", "PACMAN": "#ffd91a"}
DARK = {"PAGE": "#0f1117", "CARD": "#171a22", "LINE": "#272c38", "FIELD": "#1b1f29",
        "INK": "#e9ebf4", "MUTED": "#98a0b3", "TRACK": "#2a3040", "BORDER": "#333a49",
        "HOVER": "#3d4557", "BLUE": "#5a67f2", "BLUE_DARK": "#7488ff",
        "RED": "#ff7285", "GREEN": "#3ecf8e",
        "SCREEN": "#0a0c14", "EATEN": "#5a67f2", "PELLET": "#e9bd98", "PACMAN": "#ffd91a"}
THEMES = {"light": LIGHT, "dark": DARK}
PREFERRED_FONTS = ("Inter", "SF Pro Text", "Segoe UI Variable Text", "Segoe UI",
                   "Helvetica Neue", "Cantarell", "Ubuntu", "Noto Sans", "DejaVu Sans")
globals().update(LIGHT)     # the look the window starts with; see Window.apply_theme
MAX_THREADS = 64
RUNNING = ("connecting", "downloading", "pausing", "finishing")


def settings_path():
    return os.path.join(chunkdl.state_dir(), "gui.json")


def tidy(path):
    """Write a path the short way, with ~ for the home folder."""
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def downloads_folder():
    """The folder the desktop uses for downloads, or the home folder."""
    home = os.path.expanduser("~")
    try:
        with open(os.path.join(home, ".config", "user-dirs.dirs")) as handle:
            match = re.search(r'^XDG_DOWNLOAD_DIR="(.+)"', handle.read(), re.MULTILINE)
        folder = match[1].replace("$HOME", home) if match else ""
    except OSError:
        folder = ""
    for candidate in (folder, os.path.join(home, "Downloads")):
        if candidate and os.path.isdir(candidate):
            return os.path.normpath(candidate)
    return home


def free_name(path, taken=()):
    """The first of 'name (1).ext', 'name (2).ext', ... that does not exist and is not `taken`."""
    folder, name = os.path.split(path)
    stem, dot, end = name.partition(".")
    if not stem:
        stem, dot, end = name, "", ""
    number = 1
    while (os.path.lexists(candidate := os.path.join(folder, f"{stem} ({number}){dot}{end}"))
           or candidate in taken):
        number += 1
    return candidate


def open_path(path):
    """Open a file or folder with whatever the desktop uses for it."""
    if sys.platform == "win32":
        os.startfile(path)
        return
    command = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([command, path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def write_private(path, data):
    """Write JSON that only this user can read, in one step."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    handle = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w") as file:
        json.dump(data, file, indent=1)
    os.replace(path + ".new", path)


def inbox():
    return os.path.join(chunkdl.state_dir(), "inbox")


def send(request, seconds):
    """Give the open window a request. Returns its answer, or None when no window took it.

    A request is a file, which the window deletes as soon as it has read it: it
    may contain cookies.
    """
    path = os.path.join(inbox(), f"{time.time_ns()}-{os.getpid()}.json")
    write_private(path, request)
    end, taken = time.monotonic() + seconds, False
    while True:
        try:
            with open(path + ".answer") as handle:
                answer = json.load(handle)
            os.remove(path + ".answer")
            return answer
        except FileNotFoundError:
            time.sleep(0.03)
        if time.monotonic() > end:
            if taken:
                return None
            try:
                os.remove(path)
                return None
            except FileNotFoundError:  # it is being worked on
                end, taken = time.monotonic() + 10, True


def read_visit(data):
    """Make a chunkdl.Visit from what a browser says, after checking all of it."""
    def text(value):
        if not isinstance(value, str) or re.search(r"[\x00-\x08\x0a-\x1f\x7f]", value):
            raise Fatal("the browser sent something that chunkdl does not understand")
        return value

    cookies = data.get("cookies") or []
    if not isinstance(cookies, list) or not all(isinstance(cookie, dict) for cookie in cookies):
        raise Fatal("the browser sent something that chunkdl does not understand")
    return chunkdl.Visit(
        *(text(data.get(key) or "") for key in ("agent", "referrer")),
        [{**{key: text(cookie.get(key) or "") for key in ("name", "value", "domain", "path")},
          **{key: bool(cookie.get(key)) for key in ("secure", "hostOnly")}} for cookie in cookies],
        text(data.get("mime") or "").partition(";")[0].strip().lower())


def sprite(root, size, color, mouth=0.0):
    """A smooth disc, with a mouth of `mouth` radians to either side for Pac-Man.

    Tk draws jagged circles, so this computes how much of each pixel is covered
    and hands Tk the result as a PNG image.
    """
    rgb = bytes.fromhex(color[1:])
    radius, fine = size / 2, 4
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            hits = 0
            for part in range(fine * fine):
                dx = x + (part % fine + 0.5) / fine - radius
                dy = y + (part // fine + 0.5) / fine - radius
                hits += dx * dx + dy * dy <= radius * radius and abs(math.atan2(dy, dx)) >= mouth
            rows += rgb + bytes([hits * 255 // (fine * fine)])

    def block(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    data = (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + block(b"IDAT", zlib.compress(bytes(rows))) + block(b"IEND", b""))
    return tk.PhotoImage(master=root, data=base64.b64encode(data))


def capsule(canvas, window, x1, x2, height, fill, tags="live"):
    """A filled bar with smooth rounded ends, from x1 to x2 on the map of a card.

    The round ends are sprites, because Tk draws jagged ovals; see sprite().
    """
    middle, radius = height // 2, height // 2
    if x2 - x1 <= height:
        canvas.create_image((x1 + x2) / 2, middle, image=window.disc(fill), tags=tags)
        return
    canvas.create_rectangle(x1 + radius, 0, x2 - radius, height, fill=fill, width=0, tags=tags)
    canvas.create_image(x1 + radius, middle, image=window.disc(fill), tags=tags)
    canvas.create_image(x2 - radius, middle, image=window.disc(fill), tags=tags)


class Job:
    """One download in the list.

    A thread of its own runs the download. It never touches the window; the
    window looks at the job several times per second instead.
    """

    SAVED = ("url", "output", "threads", "chunk_size", "sha256", "retries", "timeout",
             "size", "message", "secret", "signed_in")

    def __init__(self, url, output, threads, chunk_size=None, sha256=None, retries=3, timeout=30.0):
        self.url, self.output = url, output
        self.threads, self.chunk_size, self.sha256 = threads, chunk_size, sha256
        self.retries, self.timeout = retries, timeout
        self.state = "paused"       # paused, failed, done or one of RUNNING
        self.message = ""
        self.size = None
        self.gaps = None            # what is missing; None when nothing has been downloaded
        self.secret = False         # the URL had a password, which is not saved
        self.visit = None           # how a browser asked for the file, with its cookies
        self.signed_in = False      # there were cookies, which are not saved
        self.replace = False        # the user agreed to replace an existing file
        self.download = None
        self.first_count = None     # chunks before the first one was split
        self.thread = None
        self.after = None           # a thread that is still busy with the same partial file
        self._pause = False

    @property
    def running(self):
        return self.state in RUNNING

    @property
    def name(self):
        return os.path.basename(self.output)

    def start(self, restart=False):
        if self.running:
            return
        self.state, self.message, self._pause = "connecting", "", False
        self.download = self.first_count = None
        if restart:
            self.gaps = None
        self.thread = threading.Thread(target=self._run, args=(restart,), daemon=True)
        self.thread.start()

    def pause(self):
        if self.state in ("connecting", "downloading"):
            self.state, self._pause = "pausing", True
            if self.download is not None:
                self.download.abort()

    def _run(self, restart):
        if self.after is not None:
            self.after.join()
            self.after = None
        state = "failed"
        try:
            state = self._work(restart)
        except (Fatal, OSError) as exc:
            self.message = re.sub(r"\[Errno -?\d+\] ", "", str(exc)) or type(exc).__name__
        except Exception as exc:
            self.message = f"unexpected error, {type(exc).__name__}: {exc}"
            raise  # a bug, so the terminal gets the traceback
        finally:
            # Only now, with the partial file closed and unlocked, may it be started again.
            self.state = state

    def _work(self, restart):
        """Run the download until it is done, paused or failed; returns which."""
        download = chunkdl.Download(self.url, self.output, self.threads, self.chunk_size,
                                    self.retries, self.timeout, restart, self.sha256, self.visit)
        try:
            if not download.finished:
                self._transfer(download)
                if self._pause and not download.finished:
                    if not download.resumable():
                        chunkdl.remove(download.part)
                        self.gaps = None
                    return "paused"
            self.size = download.size if download.size is not None else self.size
            if download.finished:
                self.state = "finishing"
            elapsed = max(time.monotonic() - download.started, 1e-9)
            download.conclude()
            self.message = human(self.size)
            if download.downloaded:
                self.message += (f" in {clock(elapsed)}, "
                                 f"{human(download.downloaded / elapsed)}/s on average")
            self.gaps = []
            return "done"
        finally:
            download.close()

    def _transfer(self, download):
        self.download = download
        download.started = time.monotonic()
        download.start()
        while not self._pause and not chunkdl.nap(download.done, 0.1):
            if download.ready.is_set() and self.state == "connecting":
                self.first_count, self.size = download.count, download.size
                self.state = "downloading"
            download.measure()
        download.abort()
        download.join(2.0)
        if download.ready.is_set() and download.count:
            self.size = download.size
            self.gaps = download.layout()[0]

    def layout(self):
        """(missing ranges, positions of the connections) for the map."""
        if self.state == "downloading":
            self.gaps, heads = self.download.layout()
            return self.gaps, heads
        return self.gaps, []

    def received(self):
        """How many bytes there are, or None when it is not known."""
        if self.gaps is None:
            return 0
        if self.size is None:
            return self.download.total_done() if self.download is not None else None
        return self.size - sum(end - start for start, end in self.gaps)

    def splits(self):
        if self.download is None or self.first_count is None:
            return 0
        return max(0, self.download.count - self.first_count)

    def resumable(self):
        """True when pausing keeps what has been downloaded."""
        if self.state == "downloading":
            return self.download.ranged
        return os.path.exists(chunkdl.part_paths(self.output)[1])

    def discard(self):
        """Delete the partial file, once this download has stopped using it."""
        if self.thread is not None:
            self.thread.join()
        if self.state == "done":
            return
        part, journal = chunkdl.part_paths(self.output)
        try:
            lock = chunkdl.PartLock(part + ".lock")
        except Fatal:
            return  # another chunkdl is using it
        chunkdl.remove(part)
        chunkdl.remove(journal)
        lock.release()

    def save(self):
        data = {key: getattr(self, key) for key in self.SAVED}
        data["state"] = "paused" if self.running else self.state
        shown = chunkdl.public_url(self.url)
        if chunkdl.urlsplit(self.url).username:
            data["url"], data["secret"] = shown, True
        if self.visit is not None:
            data["visit"] = {"agent": self.visit.agent, "mime": self.visit.mime}
        return data

    @classmethod
    def restore(cls, data):
        job = cls(data["url"], data["output"], int(data["threads"]))
        for key in cls.SAVED:
            setattr(job, key, data.get(key, getattr(job, key)))
        chunkdl.endpoint(job.url)
        if data.get("visit"):
            job.visit = read_visit(data["visit"])
        job.state = data["state"] if data["state"] in ("done", "failed") else "paused"
        if job.state == "done":
            job.gaps = []
            return job
        part, journal = chunkdl.part_paths(job.output)
        saved = chunkdl.Journal.load(journal)
        if saved is not None and os.path.exists(part):
            job.size = saved[0]["size"]
            job.gaps = chunkdl.missing(saved[1], job.size)
        return job


class Card(tk.Frame):
    """Shows one download."""

    def __init__(self, parent, window, job):
        super().__init__(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        self.window, self.job = window, job
        self.open = True            # show the connections
        self.shown = None           # the state that the buttons are made for
        self.map_width = 0
        self.frame = 0
        px = window.px
        pad = px(16)
        self.columnconfigure(0, weight=1)

        top = tk.Frame(self, bg=CARD)
        top.grid(row=0, column=0, sticky="ew", padx=pad, pady=(px(12), px(8)))
        top.columnconfigure(0, weight=1)
        self.title = tk.Label(top, bg=CARD, fg=INK, font=window.bold, anchor="w")
        self.title.grid(row=0, column=0, sticky="ew")
        self.source = tk.Label(top, bg=CARD, fg=MUTED, font=window.small, anchor="w")
        self.source.grid(row=1, column=0, sticky="ew")
        self.buttons = tk.Frame(top, bg=CARD)
        self.buttons.grid(row=0, column=1, rowspan=2, padx=(px(12), 0))
        # An empty label that takes the width of the window and not of its text.
        for label in (self.title, self.source):
            label.configure(width=1)
        self.title.bind("<Configure>", lambda event: self.write_title())

        self.map = tk.Canvas(self, bg=SCREEN, height=px(34), highlightthickness=0)
        self.map.grid(row=1, column=0, sticky="ew", padx=pad)
        self.map.bind("<Configure>", self.lay_pellets)

        line = tk.Frame(self, bg=CARD)
        line.grid(row=2, column=0, sticky="ew", padx=pad, pady=(px(8), px(12)))
        line.columnconfigure(4, weight=1)
        self.percent = tk.Label(line, bg=CARD, fg=BLUE, font=window.bold, anchor="w", width=5)
        self.amount = tk.Label(line, bg=CARD, fg=INK, font=window.normal, anchor="w", width=22)
        self.speed = tk.Label(line, bg=CARD, fg=MUTED, font=window.normal, anchor="w", width=13)
        self.left = tk.Label(line, bg=CARD, fg=MUTED, font=window.normal, anchor="w", width=12)
        self.numbers = (self.percent, self.amount, self.speed, self.left)
        self.note = tk.Label(line, bg=CARD, fg=INK, font=window.normal, anchor="w", justify="left")
        self.note.bind("<Configure>", lambda event: self.note.configure(wraplength=event.width))
        self.toggle = ttk.Button(line, style="Link.TButton", command=self.flip)

        self.rows = tk.Canvas(self, bg=CARD, height=1, highlightthickness=0)
        self.update_now()

    def flip(self):
        self.open = not self.open
        self.update_now()

    def write_title(self):
        width = self.title.winfo_width()
        if width < 20:
            return
        job, window = self.job, self.window
        self.title.configure(text=window.elide(job.name, window.bold, width))
        host = chunkdl.urlsplit(job.url).hostname
        folder = tidy(os.path.dirname(job.output))
        place = f"Saved in {folder}, from {host}" if job.state == "done" else f"From {host}, to {folder}"
        self.source.configure(text=window.elide(place, window.small, width))

    # The map

    def lay_pellets(self, event=None):
        """Put down a dot every few pixels; they are covered up as they are eaten."""
        self.map_width = self.map.winfo_width()
        self.map.delete("pellet")
        if self.window.style.get() == "pacman":
            step, middle = self.window.px(11), self.map.winfo_height() // 2
            for x in range(step, self.map_width, step):
                self.map.create_image(x, middle, image=self.window.pellet, tags="pellet")
        self.map.tag_lower("pellet")
        self.draw_map()

    def draw_map(self):
        canvas, window, job, width = self.map, self.window, self.job, self.map_width
        canvas.delete("live")
        if width < 2:
            return
        height, pacman = canvas.winfo_height(), window.style.get() == "pacman"
        gaps, heads = job.layout()
        self.frame += 1
        radius = window.pacmen[0].width() // 2
        if job.size:
            position = 0
            missing = [(0, job.size)] if gaps is None else sorted(gaps)
            for start, end in [*missing, (job.size, job.size)]:
                if start > position:
                    capsule(canvas, window, position * width / job.size,
                            start * width / job.size, height, EATEN)
                position = end
            spots = [head * width / job.size for head in heads]
        elif job.state == "done":
            capsule(canvas, window, 0, width, height, EATEN)
            spots = []
        else:
            # The size is not known: run along the map without leaving a trace.
            spots = [time.monotonic() * window.px(90) % width] if heads else []
        for x in spots:
            if pacman:
                mouth = window.pacmen[(0, 1, 2, 1)[self.frame // 2 % 4]]
                canvas.create_image(min(max(x, radius), width - radius), height // 2, image=mouth,
                                    tags="live")
            else:
                capsule(canvas, window, x - window.px(3), x + window.px(3), height, PACMAN)

    # The connections

    def draw_rows(self):
        job, window, canvas = self.job, self.window, self.rows
        workers = []
        if job.state in ("downloading", "pausing") and job.download is not None:
            workers = [worker for worker in job.download.workers if worker.used]
        if workers:
            count = len(workers)
            self.toggle.configure(text=f"{'Hide' if self.open else 'Show'} {count} "
                                       f"connection{'s' if count > 1 else ''}")
            self.toggle.grid(row=0, column=5, sticky="e")
        else:
            self.toggle.grid_remove()
        if not workers or not self.open:
            canvas.grid_remove()
            return
        px = window.px
        canvas.grid(row=3, column=0, sticky="ew", padx=px(16), pady=(0, px(12)))
        width = self.map_width
        columns = 2 if len(workers) > 4 and width > px(620) else 1
        height, gutter = px(22), px(28)
        cell = (width - gutter * (columns - 1)) // columns
        lines = -(-len(workers) // columns)
        splits = job.splits()
        total = lines * height + (px(24) if splits else 0)
        if canvas.winfo_reqheight() != total:
            canvas.configure(height=total)
        canvas.delete("all")
        for place, worker in enumerate(workers):
            x, y = place // lines * (cell + gutter), place % lines * height + height // 2
            chunk, state = worker.chunk, worker.state
            size = chunk.size if chunk is not None else None
            part = min(1.0, chunk.done / size) if size else 0.0
            right = {"active": f"{human(worker.speed)}/s", "done": "waiting for work",
                     "wait": "trying again", "off": "refused by server",
                     "failed": "failed"}[state]
            tone = INK if state == "active" else MUTED
            canvas.create_text(x, y, text=str(worker.number + 1), anchor="w", fill=MUTED,
                               font=window.small)
            begin, end = x + px(24), x + cell - px(172)
            if end > begin:
                canvas.create_rectangle(begin, y - px(3), end, y + px(3), fill=TRACK, width=0)
                if state == "active" and part:
                    canvas.create_rectangle(begin, y - px(3), begin + (end - begin) * part, y + px(3),
                                            fill=BLUE, width=0)
            if state == "active" and size:
                canvas.create_text(x + cell - px(120), y, text=f"{int(part * 100)}%", anchor="e",
                                   fill=tone, font=window.small)
            canvas.create_text(x + cell, y, text=right, anchor="e", fill=tone, font=window.small)
        if splits:
            text = ("Split 1 slow chunk" if splits == 1 else f"Split slow chunks {splits} times")
            canvas.create_text(0, lines * height + px(14), anchor="w", fill=MUTED, font=window.small,
                               text=f"{text} so that idle connections could help.")

    # Text and buttons

    def say(self, text, color=INK):
        for label in self.numbers:
            label.grid_remove()
        self.note.grid(row=0, column=0, columnspan=5, sticky="ew")
        self.note.configure(text=text, fg=color)

    def write_status(self):
        job = self.job
        received = job.received()
        if job.size:
            share = f"{received * 100 // job.size}%"
            amount = f"{human(received)} of {human(job.size)}"
        else:
            share, amount = "", human(received)
        if job.state == "connecting":
            self.say(f"Connecting to {chunkdl.urlsplit(job.url).hostname}…")
        elif job.state == "pausing":
            self.say("Pausing…")
        elif job.state == "finishing":
            self.say("Checking the SHA-256…" if job.sha256
                     else f"Moving the file to {tidy(os.path.dirname(job.output))}…")
        elif job.state == "done":
            self.say(f"Done: {job.message}", GREEN)
        elif job.state == "failed":
            self.say(f"Stopped: {job.message}", RED)
        elif job.state == "paused":
            text = f"Paused at {share}, {amount}" if received else "Paused, nothing downloaded yet"
            if job.secret:
                text += ". Passwords are not saved: to go on, add the link with its password again."
            elif job.signed_in and not (job.visit and job.visit.cookies):
                text += ". If the site needs your login, download it in the browser again to go on."
            self.say(text)
        else:
            speed = job.download.speed
            eta = (job.size - received) / speed if job.size and speed > 0 else None
            self.note.grid_remove()
            texts = (share, amount, f"{human(speed)}/s", f"{clock(eta)} left" if job.size else "")
            for column, (label, text) in enumerate(zip(self.numbers, texts)):
                label.configure(text=text)
                label.grid(row=0, column=column, sticky="w")

    def make_buttons(self):
        job, window = self.job, self.window
        ranged = job.state != "downloading" or job.resumable()
        key = (job.state, ranged)
        if key == self.shown:
            return
        had_focus = self.focus_get() in self.buttons.winfo_children()
        self.shown = key
        for child in self.buttons.winfo_children():
            child.destroy()
        choices = {
            "connecting": [("Pause", job.pause), ("Cancel", self.cancel)],
            "downloading": [("Pause" if ranged else "Stop", job.pause), ("Cancel", self.cancel)],
            "pausing": [], "finishing": [],
            "paused": [("Resume" if job.received() else "Start", self.resume), ("Cancel", self.cancel)],
            "failed": [("Try again", self.resume), ("Start over", self.start_over),
                       ("Remove", self.cancel)],
            "done": [("Open", self.open_file), ("Show in folder", self.open_folder),
                     ("Remove", self.cancel)],
        }[job.state]
        if job.state == "failed" and not job.resumable():
            del choices[1]
        for column, (text, command) in enumerate(choices):
            look = "Primary.TButton" if column == 0 else "Quiet.TButton"
            button = ttk.Button(self.buttons, text=text, command=command, style=look)
            button.grid(row=0, column=column, padx=(window.px(6) if column else 0, 0))
            if had_focus and not column:
                button.focus_set()
        self.write_title()

    def update_now(self):
        self.make_buttons()
        self.write_status()
        self.draw_map()
        self.draw_rows()

    # What the buttons do

    def resume(self, restart=False):
        job = self.job
        if self.window.may_write(job):
            job.start(restart)
            self.update_now()
            self.window.save()

    def start_over(self):
        self.resume(restart=True)

    def cancel(self):
        job, received = self.job, self.job.received()
        if job.state != "done" and received:
            answer = self.window.ask("Delete this download?",
                                     f"The {human(received)} of {job.name} downloaded so far "
                                     "will be deleted.", "Delete", "Keep it")
            if answer != "Delete":
                return
        self.window.drop(self)

    def open_file(self, path=None):
        path = path or self.job.output
        if not os.path.exists(path):
            self.window.ask("File not found", f"{tidy(path)} was moved or deleted.", "OK")
            return
        try:
            open_path(path)
        except OSError as exc:
            self.window.ask("Cannot open it", f"No program could be started for {tidy(path)}: {exc}", "OK")

    def open_folder(self):
        self.open_file(os.path.dirname(self.job.output))


class Window:
    """The main window: the form for a new download and the list of cards."""

    def __init__(self):
        self.root = root = tk.Tk(className="chunkdl")
        root.title("chunkdl")
        root.configure(bg=PAGE)
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        self.normal = tkfont.nametofont("TkDefaultFont").copy()
        self.normal.configure(size=10, family=self.modern_font())
        self.small, self.bold = self.normal.copy(), self.normal.copy()
        self.small.configure(size=9)
        self.bold.configure(size=11, weight="bold")
        self.headline = self.bold.copy()
        self.headline.configure(size=16)
        self.pacmen = [sprite(root, self.px(22), PACMAN, mouth) for mouth in (0.08, 0.4, 0.75)]
        self.pellet = sprite(root, self.px(4), PELLET)
        self.icon = sprite(root, 64, PACMAN, 0.65)
        root.iconphoto(True, self.icon)
        self.cards = []
        self.leaving = None
        self.interrupted = False

        saved = self.load()
        self.look = saved["look"]
        globals().update(THEMES[self.look])
        root.configure(bg=PAGE)
        self.discs = {}
        self.url = tk.StringVar()
        self.folder = tk.StringVar(value=tidy(saved["folder"]))
        self.name = tk.StringVar()
        self.chunk_size, self.sha256 = tk.StringVar(), tk.StringVar()
        self.retries, self.timeout = tk.StringVar(value="3"), tk.StringVar(value="30")
        self.style = tk.StringVar(value=saved["style"])
        self.suggested = ""
        self.more = False
        self.states = {}
        self.discards = {}          # threads that delete partial files, by output
        self.default_threads = min(chunkdl.cpu_threads(), chunkdl.MAX_DEFAULT_THREADS)
        self.threads = tk.StringVar(value=str(saved["threads"] or self.default_threads))

        self.make_styles()
        self.make_form()
        self.make_list()
        for data in reversed(saved["jobs"]):
            try:
                self.add_card(Job.restore(data))
            except (Fatal, KeyError, TypeError, ValueError, AttributeError):
                continue
        self.show_empty()

        self.url.trace_add("write", self.suggest_name)
        root.protocol("WM_DELETE_WINDOW", self.leave)
        root.minsize(self.px(640), self.px(420))
        root.geometry(f"{self.px(900)}x{self.px(640)}")
        self.url_field.focus_set()
        self.tick()

    def px(self, length):
        return round(length * self.scale)

    def modern_font(self):
        """A modern system font when there is one, else the font Tk already uses."""
        known = set(tkfont.families(self.root))
        return next((name for name in PREFERRED_FONTS if name in known),
                    tkfont.nametofont("TkDefaultFont").actual("family"))

    def disc(self, color):
        """A smooth disc in `color`, for the rounded ends of the bars on the map."""
        if color not in self.discs:
            self.discs[color] = sprite(self.root, self.px(34), color)
        return self.discs[color]

    def elide(self, text, font, width):
        """Shorten a text in the middle until it fits."""
        if font.measure(text) <= width:
            return text
        keep = len(text)
        while keep > 4 and font.measure(shorter := text[:keep // 2] + "…" + text[-(keep // 2):]) > width:
            keep -= 2
        return shorter

    # Building the window

    def make_styles(self):
        style, px = ttk.Style(self.root), self.px
        style.theme_use("clam")
        style.configure(".", font=self.normal, background=PAGE, foreground=INK, focuscolor=BLUE)
        style.configure("Primary.TButton", background=BLUE, foreground="#ffffff", bordercolor=BLUE,
                        lightcolor=BLUE, darkcolor=BLUE, padding=(px(20), px(8)), focuscolor="#ffffff")
        style.map("Primary.TButton", background=[("active", BLUE_DARK), ("pressed", BLUE_DARK)],
                  lightcolor=[("active", BLUE_DARK), ("pressed", BLUE_DARK)],
                  darkcolor=[("active", BLUE_DARK), ("pressed", BLUE_DARK)],
                  bordercolor=[("active", BLUE_DARK), ("pressed", BLUE_DARK)])
        style.configure("Quiet.TButton", background=CARD, foreground=INK, bordercolor=BORDER,
                        lightcolor=CARD, darkcolor=CARD, padding=(px(14), px(5)))
        style.map("Quiet.TButton", background=[("active", FIELD)], lightcolor=[("active", FIELD)],
                  darkcolor=[("active", FIELD)], bordercolor=[("active", BORDER)])
        for name, back in (("Link.TButton", CARD), ("PageLink.TButton", PAGE)):
            style.configure(name, background=back, foreground=BLUE, bordercolor=back, lightcolor=back,
                            darkcolor=back, padding=(px(4), px(1)), relief="flat")
            style.map(name, background=[("active", back)], foreground=[("active", BLUE_DARK)])
        for name in ("TEntry", "TSpinbox"):
            style.configure(name, fieldbackground=CARD, bordercolor=BORDER, lightcolor=CARD,
                            darkcolor=CARD, padding=px(7), arrowcolor=MUTED, background=CARD)
            style.map(name, bordercolor=[("focus", BLUE)], lightcolor=[("focus", BLUE)])
        style.configure("TRadiobutton", background=PAGE, indicatorbackground=CARD)
        style.map("TRadiobutton", background=[("active", PAGE)],
                  indicatorforeground=[("selected", BLUE)])
        style.configure("Vertical.TScrollbar", background=TRACK, troughcolor=PAGE, bordercolor=PAGE,
                        lightcolor=TRACK, darkcolor=TRACK, arrowcolor=MUTED)
        style.map("Vertical.TScrollbar", background=[("disabled", PAGE), ("active", HOVER)],
                  lightcolor=[("disabled", PAGE)], darkcolor=[("disabled", PAGE)],
                  arrowcolor=[("disabled", PAGE)])

    def labelled(self, parent, text, column, make, row=0, span=1, last=False):
        """A field with its name above it."""
        gap = 0 if last else self.px(14)
        tk.Label(parent, text=text, bg=PAGE, fg=MUTED, font=self.small, anchor="w").grid(
            row=row, column=column, columnspan=span, sticky="w", padx=(0, gap))
        field = make()
        field.grid(row=row + 1, column=column, columnspan=span, sticky="ew", padx=(0, gap),
                   pady=(self.px(2), self.px(10)))
        field.bind("<Return>", self.add)
        return field

    def make_form(self):
        px = self.px
        form = tk.Frame(self.root, bg=PAGE)
        form.pack(fill="x", padx=px(20), pady=(px(16), px(4)))
        form.columnconfigure(0, weight=1)

        head = tk.Frame(form, bg=PAGE)
        head.grid(row=0, column=0, sticky="ew", pady=(0, px(12)))
        head.columnconfigure(1, weight=1)
        brand = tk.Frame(head, bg=PAGE)
        brand.grid(row=0, column=1, sticky="ew")
        brand.columnconfigure(0, weight=1)
        tk.Label(head, image=self.pacmen[0], bg=PAGE).grid(row=0, column=0, sticky="w",
                                                           padx=(0, px(10)))
        tk.Label(brand, text="chunkdl", bg=PAGE, fg=INK, font=self.headline, anchor="w").grid(
            row=0, column=0, sticky="ew")
        tk.Label(brand, text="Download files in parallel chunks", bg=PAGE, fg=MUTED,
                 font=self.small, anchor="w").grid(row=1, column=0, sticky="ew")
        self.toggle_look = ttk.Button(head, style="PageLink.TButton", command=self.switch_look,
                                      text="Dark mode" if self.look == "light" else "Light mode")
        self.toggle_look.grid(row=0, column=2, sticky="e")

        first = tk.Frame(form, bg=PAGE)
        first.grid(row=1, column=0, sticky="ew")
        first.columnconfigure(0, weight=1)
        self.url_field = self.labelled(first, "Link", 0, lambda: ttk.Entry(first, textvariable=self.url))
        ttk.Button(first, text="Download", style="Primary.TButton", command=self.add).grid(
            row=1, column=1, sticky="ns", pady=(px(2), px(10)))

        second = tk.Frame(form, bg=PAGE)
        second.grid(row=2, column=0, sticky="ew")
        second.columnconfigure(0, weight=3)
        second.columnconfigure(2, weight=2)
        self.labelled(second, "Save in", 0, lambda: ttk.Entry(second, textvariable=self.folder, width=10))
        ttk.Button(second, text="Choose…", style="Quiet.TButton", command=self.choose_folder).grid(
            row=1, column=1, sticky="ns", padx=(0, px(14)), pady=(px(2), px(10)))
        self.labelled(second, "File name", 2, lambda: ttk.Entry(second, textvariable=self.name, width=10))
        self.labelled(second, "Connections", 3, lambda: ttk.Spinbox(
            second, from_=1, to=MAX_THREADS, textvariable=self.threads, width=6))
        self.more_button = ttk.Button(second, style="PageLink.TButton", command=self.show_more)
        self.more_button.grid(row=1, column=4, pady=(px(2), px(10)))

        self.extra = extra = tk.Frame(form, bg=PAGE)
        extra.columnconfigure(1, weight=1)
        self.labelled(extra, "Chunk size (like 16M, or empty)", 0,
                      lambda: ttk.Entry(extra, textvariable=self.chunk_size, width=22))
        self.labelled(extra, "Check against this SHA-256 (optional)", 1,
                      lambda: ttk.Entry(extra, textvariable=self.sha256, width=10))
        self.labelled(extra, "Retries", 2, lambda: ttk.Spinbox(
            extra, from_=0, to=99, textvariable=self.retries, width=5))
        self.labelled(extra, "Timeout in seconds", 3, lambda: ttk.Spinbox(
            extra, from_=1, to=600, textvariable=self.timeout, width=8), last=True)
        look = tk.Frame(extra, bg=PAGE)
        look.grid(row=2, column=0, columnspan=4, sticky="w", pady=(0, px(8)))
        tk.Label(look, text="Draw progress as", bg=PAGE, fg=MUTED, font=self.small).pack(side="left")
        for text, value in (("Pac-Man", "pacman"), ("Plain bar", "hash")):
            ttk.Radiobutton(look, text=text, value=value, variable=self.style,
                            command=self.restyle).pack(side="left", padx=(px(12), 0))

        self.problem = tk.Label(form, bg=PAGE, fg=RED, font=self.normal, anchor="w", justify="left")
        self.problem.bind("<Configure>", lambda event: self.problem.configure(wraplength=event.width))
        self.write_more()

    def make_list(self):
        px = self.px
        outer = tk.Frame(self.root, bg=PAGE)
        outer.pack(fill="both", expand=True, padx=(px(20), px(4)), pady=(px(4), px(8)))
        self.scroll = tk.Canvas(outer, bg=PAGE, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=self.scroll.yview)
        self.scroll.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.scroll.pack(side="left", fill="both", expand=True, padx=(0, px(4)))
        self.list = tk.Frame(self.scroll, bg=PAGE)
        self.list.columnconfigure(0, weight=1)
        inside = self.scroll.create_window(0, 0, window=self.list, anchor="nw")
        self.scroll.bind("<Configure>", lambda event: self.scroll.itemconfigure(inside, width=event.width))
        self.list.bind("<Configure>", self.fit)
        for event, step in (("<Button-4>", -2), ("<Button-5>", 2)):
            self.root.bind_all(event, lambda _, step=step: self.wheel(step))
        self.root.bind_all("<MouseWheel>", lambda event: self.wheel(
            -event.delta if sys.platform == "darwin" else -event.delta // 60))
        self.empty = tk.Label(self.list, bg=PAGE, fg=MUTED, font=self.normal, justify="center",
                              text="Nothing here yet.\nPaste a link above and press Enter.")

    def fit(self, event=None):
        self.scroll.configure(scrollregion=(0, 0, 1, self.list.winfo_reqheight()))

    def wheel(self, step):
        if self.list.winfo_reqheight() > self.scroll.winfo_height():
            self.scroll.yview_scroll(step, "units")

    def write_more(self):
        self.more_button.configure(text="Fewer options" if self.more else "More options")

    def show_more(self):
        self.more = not self.more
        if self.more:
            self.extra.grid(row=3, column=0, sticky="ew")
        else:
            self.extra.grid_remove()
        self.write_more()

    def restyle(self):
        for card in self.cards:
            card.lay_pellets()
        self.save()

    def switch_look(self):
        """The button in the header: change between the light and the dark look."""
        self.apply_theme("dark" if self.look == "light" else "light")
        self.save()

    def apply_theme(self, name):
        """Move the whole window to the look called `name`, without closing it."""
        previous = THEMES[self.look]
        self.look = name
        globals().update(THEMES[name])
        shift = {value: THEMES[name][key] for key, value in previous.items()
                 if value != THEMES[name][key]}
        self.discs.clear()
        self.make_styles()
        self.recolor(self.root, shift)
        for card in self.cards:
            card.update_now()
        self.toggle_look.configure(text="Light mode" if name == "dark" else "Dark mode")

    def recolor(self, widget, shift):
        """Hand every plain Tk widget its new colour; ttk widgets follow the styles."""
        for option in ("background", "foreground", "highlightbackground", "highlightcolor"):
            try:
                value = widget.cget(option)
            except tk.TclError:
                continue
            if value in shift:
                widget[option] = shift[value]
        for child in widget.winfo_children():
            self.recolor(child, shift)

    def show_empty(self):
        if self.cards:
            self.empty.grid_remove()
        else:
            self.empty.grid(row=0, column=0, sticky="ew", pady=self.px(28))

    # Dialogs

    def ask(self, title, text, *choices):
        """Ask a question; returns the text of the button, or None. The last button is the safe one."""
        px, answer = self.px, []
        box = tk.Toplevel(self.root, bg=CARD, padx=px(20), pady=px(16), highlightthickness=1,
                          highlightbackground=LINE)
        box.title(title)
        box.transient(self.root)
        box.resizable(False, False)
        tk.Label(box, text=title, bg=CARD, fg=INK, font=self.bold, anchor="w").pack(fill="x")
        tk.Label(box, text=text, bg=CARD, fg=INK, font=self.normal, anchor="w", justify="left",
                 wraplength=px(420)).pack(fill="x", pady=(px(6), px(16)))
        line = tk.Frame(box, bg=CARD)
        line.pack(anchor="e")

        def choose(choice=None):
            if choice:
                answer.append(choice)
            box.destroy()

        for choice in choices:
            button = ttk.Button(line, text=choice, style="Quiet.TButton",
                                command=lambda choice=choice: choose(choice))
            button.bind("<Return>", lambda event, choice=choice: choose(choice))
            button.pack(side="left", padx=(px(6), 0))
        button.focus_set()
        box.bind("<Escape>", lambda event: choose())
        box.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - box.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - box.winfo_reqheight()) // 3
        box.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        box.wait_visibility()
        box.grab_set()
        self.root.wait_window(box)
        return answer[0] if answer else None

    def choose_folder(self):
        start = os.path.expanduser(self.folder.get())
        folder = filedialog.askdirectory(parent=self.root, title="Save in", mustexist=True,
                                         initialdir=start if os.path.isdir(start) else None)
        if folder:
            self.folder.set(tidy(os.path.normpath(folder)))

    def complain(self, text=""):
        self.problem.configure(text=text)
        if text:
            self.problem.grid(row=4, column=0, sticky="ew", pady=(0, self.px(6)))
        else:
            self.problem.grid_remove()

    # Adding downloads

    def link(self):
        """The link as typed, with https:// in front when it starts with a host name."""
        url = self.url.get().strip()
        bare = re.match(r"([\w-]+\.)+[\w-]+(:\d+)?(/|$)", url)
        return "https://" + url if bare else url

    def suggest_name(self, *_):
        """Fill in the file name from the link, unless another name was typed."""
        if self.name.get() not in ("", self.suggested):
            return
        try:
            url = self.link()
            chunkdl.endpoint(url)
            self.suggested = chunkdl.filename_from_url(url)
        except (Fatal, ValueError):
            self.suggested = ""
        self.name.set(self.suggested)

    def read_form(self):
        """Make a Job from the form, or raise Fatal with what is wrong with it."""
        url = self.link()
        if not url:
            raise Fatal("Paste the link of the file first.")
        try:
            chunkdl.endpoint(url)
        except Fatal:
            raise Fatal("That is not a link to a file. It should start with http:// or https://.") from None

        def read(name, text, parse):
            try:
                return parse(text.strip())
            except (chunkdl.argparse.ArgumentTypeError, ValueError) as exc:
                raise Fatal(f"{name}: {exc}.") from None

        threads = read("Connections", self.threads.get(), chunkdl.whole_number(1))
        if threads > MAX_THREADS:
            raise Fatal(f"Connections: at most {MAX_THREADS}.")
        size, digest = self.chunk_size.get().strip(), self.sha256.get().strip()
        size = read("Chunk size", size, chunkdl.parse_size) if size else None
        digest = read("SHA-256", digest, chunkdl.sha256_arg) if digest else None
        retries = read("Retries", self.retries.get(), chunkdl.whole_number(0))
        timeout = read("Timeout", self.timeout.get(), chunkdl.timeout_arg)
        name = self.name.get().strip() or chunkdl.filename_from_url(url)
        if os.path.basename(name) != name or name in (".", ".."):
            raise Fatal("The file name cannot contain a slash. Choose the folder in “Save in”.")
        folder = os.path.abspath(os.path.expanduser(self.folder.get().strip() or "."))
        output = os.path.join(folder, name)
        try:
            chunkdl.check_output(output, force=True)
        except Fatal as exc:
            text = str(exc)
            raise Fatal(f"{text[0].upper()}{text[1:]}.") from None
        return Job(url, output, threads, size, digest, retries, timeout)

    def add(self, event=None):
        try:
            job = self.read_form()
            self.go_on(job)
        except Fatal as exc:
            self.complain(str(exc))
            return
        self.complain()
        if not self.may_write(job):
            return
        self.launch(job)
        for field in (self.url, self.name, self.sha256):
            field.set("")
        self.suggested = ""
        self.url_field.focus_set()

    def go_on(self, job):
        """When the list has a part of the same file, let the job go on with that."""
        for card in self.cards:
            if card.job.output == job.output and card.job.state != "done":
                if card.job.running:
                    raise Fatal(f"{job.name} is already being downloaded to this folder.")
                job.replace, job.gaps, job.size = card.job.replace, card.job.gaps, card.job.size
                self.drop(card, keep=True)
                return

    def launch(self, job):
        """Put the job on top of the list and start it."""
        self.cards = [card for card in self.cards if not self.replaced(card, job)]
        card = self.add_card(job)
        job.after = self.discards.pop(job.output, None)
        job.start()
        card.update_now()
        self.scroll.yview_moveto(0)
        self.save()

    def replaced(self, card, job):
        """Take a finished download off the list when its file is about to be replaced."""
        if card.job.state == "done" and card.job.output == job.output:
            card.destroy()
            return True
        return False

    def may_write(self, job):
        """Ask what to do when the file already exists. May change the name of the job."""
        if job.replace or not os.path.lexists(job.output):
            return True
        other = free_name(job.output)
        both = f"Save as {self.elide(os.path.basename(other), self.normal, self.px(220))}"
        choices = ["Replace", "Cancel"] if job.gaps else ["Replace", both, "Cancel"]
        answer = self.ask(f"Replace {self.elide(job.name, self.bold, self.px(320))}?",
                          f"There already is a file with this name in {tidy(os.path.dirname(job.output))}. "
                          "It is replaced once the download is complete.", *choices)
        if answer == "Replace":
            job.replace = True
        elif answer == both:
            job.output = other
        else:
            return False
        return True

    def add_card(self, job):
        card = Card(self.list, self, job)
        self.cards.insert(0, card)
        self.arrange()
        return card

    def arrange(self):
        for row, card in enumerate(self.cards):
            card.grid(row=row, column=0, sticky="ew", pady=(0, self.px(10)))
        self.show_empty()

    def drop(self, card, keep=False):
        """Take a card off the list, and delete its partial file unless `keep` is set."""
        job = card.job
        job.pause()
        self.cards.remove(card)
        card.destroy()
        self.arrange()
        self.save()
        if not keep and job.state != "done":
            self.discards[job.output] = thread = threading.Thread(target=job.discard, daemon=True)
            thread.start()

    # Requests from other programs

    def read_inbox(self):
        try:
            names = sorted(name for name in os.listdir(inbox()) if name.endswith(".json"))
        except (OSError, Fatal):
            return
        for name in names:
            path = os.path.join(inbox(), name)
            try:
                with open(path) as handle:
                    request = json.load(handle)
                old = time.time() - os.path.getmtime(path) > 60
                os.remove(path)
            except ValueError:
                chunkdl.remove(path)
                continue
            except OSError:
                continue  # whoever sent it has given up
            if old:
                continue
            try:
                self.answer(request)
                answer = {"ok": True}
            except Fatal as exc:
                answer = {"error": str(exc)}
            try:
                write_private(path + ".answer", answer)
            except OSError:
                pass

    def answer(self, request):
        """Do what another program asks for, or raise Fatal."""
        kind = request.get("type") if isinstance(request, dict) else None
        if self.leaving is not None:
            raise Fatal("chunkdl is being closed")
        if kind == "add":
            job = self.read_request(request)
            if not any(card.job.running and card.job.output == job.output for card in self.cards):
                self.go_on(job)
                self.launch(job)
        elif kind != "show":
            raise Fatal("this chunkdl does not know what to do with that; is it too old?")
        self.root.deiconify()
        self.root.lift()

    def read_request(self, request):
        """Make a Job from a download of a browser. Never replaces a file.

        It has the output of a job in the list only when it is for the same file.
        """
        url, wanted, size = request.get("url"), request.get("filename") or "", request.get("size") or 0
        if not isinstance(url, str) or not isinstance(wanted, str) or not isinstance(size, int):
            raise Fatal("the browser sent something that chunkdl does not understand")
        chunkdl.endpoint(url)
        visit = read_visit(request)
        folder, name = os.path.split(wanted)
        # A browser keeps files that it wants to open in the folder for temporary files.
        temporary = os.path.realpath(folder).startswith(os.path.realpath(tempfile.gettempdir()) + os.sep)
        if not os.path.isabs(folder) or not os.path.isdir(folder) or temporary:
            folder = os.path.abspath(os.path.expanduser(self.folder.get().strip() or "."))
        output = os.path.join(folder, name or chunkdl.filename_from_url(url))
        chunkdl.check_output(output, force=True)

        def place(address):
            return chunkdl.endpoint(address), chunkdl.urlsplit(address).path

        def same(job):
            """A new link to the same file often has another query, but so does another file."""
            if job.url == url or job.running or place(job.url) != place(url):
                return job.url == url
            return size <= 0 or not job.size or job.size == size

        taken = {card.job.output for card in self.cards
                 if card.job.state != "done" and not same(card.job)}
        if os.path.lexists(output) or output in taken:
            output = free_name(output, taken)
        try:
            threads = min(max(int(self.threads.get()), 1), MAX_THREADS)
        except ValueError:
            threads = self.default_threads
        job = Job(url, output, threads)
        job.visit, job.signed_in = visit, bool(visit.cookies)
        return job

    # Saving and leaving

    def load(self):
        """The saved list and settings, with defaults for whatever is missing or damaged."""
        try:
            with open(settings_path()) as handle:
                saved = json.load(handle)
        except (OSError, ValueError, Fatal):
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        folder, threads, jobs = saved.get("folder"), saved.get("threads"), saved.get("jobs")
        return {"folder": folder if isinstance(folder, str) and os.path.isdir(folder)
                else downloads_folder(),
                "threads": threads if isinstance(threads, int) and 0 < threads <= MAX_THREADS else None,
                "style": "hash" if saved.get("style") == "hash" else "pacman",
                "look": saved.get("look") if saved.get("look") in THEMES else "light",
                "jobs": jobs if isinstance(jobs, list) else []}

    def save(self):
        """Remember the list and the settings for the next time."""
        folder = os.path.abspath(os.path.expanduser(self.folder.get().strip() or "."))
        try:
            threads = min(max(int(self.threads.get()), 1), MAX_THREADS)
        except ValueError:
            threads = None
        if threads == self.default_threads:
            threads = None  # keep following the number of cores
        data = {"folder": folder, "threads": threads, "style": self.style.get(),
                "look": self.look, "jobs": [card.job.save() for card in self.cards]}
        try:
            write_private(settings_path(), data)
        except (OSError, Fatal):
            pass  # the downloads themselves do not depend on it

    def leave(self):
        """Pause everything, then close once the partial files are safely on disk."""
        if self.leaving is not None:
            return
        lost = [card.job.name for card in self.cards
                if card.job.state == "downloading" and not card.job.resumable()]
        if lost and not self.interrupted:
            answer = self.ask("Close and lose progress?",
                              f"The server of {', '.join(lost)} cannot resume, so "
                              f"{'it' if len(lost) == 1 else 'they'} would start over next time.",
                              "Close", "Keep downloading")
            if answer != "Close":
                return
        self.leaving = time.monotonic() + 10
        for card in self.cards:
            card.job.pause()

    def tick(self):
        """Redraw what is going on. Runs all the time, more often while there is something to see."""
        self.read_inbox()
        busy = False
        for card in list(self.cards):
            job, state = card.job, card.job.state
            if job.running or self.states.get(job) != state:
                card.update_now()
                busy = True
            if self.states.get(job) != state:
                if state in ("done", "failed", "paused") and job in self.states:
                    self.save()
                self.states[job] = state
        self.write_window_title()
        if self.interrupted:
            self.leave()
        if self.leaving is not None and (time.monotonic() > self.leaving
                                         or not any(card.job.running for card in self.cards)):
            self.save()
            self.root.destroy()
            return
        self.root.after(70 if busy else 200, self.tick)

    def write_window_title(self):
        jobs = [card.job for card in self.cards if card.job.state == "downloading" and card.job.size]
        title = "chunkdl"
        if jobs:
            share = sum(job.received() for job in jobs) * 100 // sum(job.size for job in jobs)
            what = jobs[0].name if len(jobs) == 1 else f"{len(jobs)} downloads"
            title = f"{share}% of {what} - chunkdl"
        if title != self.root.title():
            self.root.title(title)


def only_window():
    """The lock that keeps a second window from opening, or None when one is open already."""
    path = os.path.join(chunkdl.state_dir(), "gui.lock")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    try:
        return chunkdl.PartLock(path)
    except Fatal:
        if send({"type": "show"}, 5) is None:
            sys.exit("error: chunkdl is open already, but its window does not answer")
        return None


def main():
    try:
        lock = only_window()
    except (OSError, Fatal) as exc:
        sys.exit(f"error: {exc}")
    if lock is None:
        print("chunkdl is open already")
        return
    try:
        run()
    finally:
        lock.release()


def run():
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    try:
        window = Window()
    except tk.TclError as exc:
        sys.exit(f"error: cannot open a window: {exc}")

    def interrupt(signum, frame):
        window.interrupted = True

    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    window.root.mainloop()


if __name__ == "__main__":
    main()
