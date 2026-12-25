#!/usr/bin/env python3
"""chunkdl-midori - connects the Midori browser to chunkdl.

Run it once:

    python3 chunkdl_midori.py             connect Midori to the chunkdl in this folder
    python3 chunkdl_midori.py --remove    undo that

After that, Midori starts it by itself whenever the chunkdl extension has
something to say: a browser extension cannot start programs, but it can talk to
one that was registered like this. It opens the chunkdl window when needed and
passes the download on. Run it again after moving this folder.
"""

import json
import os
import shlex
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WINDOW = os.path.join(HERE, "chunkdl_gui.py")
PACKAGE = os.path.join(HERE, "chunkdl-midori.xpi")
NAME = "chunkdl"
EXTENSION = "chunkdl@midori"
# Midori uses the folder of Firefox for this.
MANIFEST = os.path.expanduser(f"~/.mozilla/native-messaging-hosts/{NAME}.json")
STARTER = os.path.expanduser("~/.chunkdl/midori-bridge")


# Talking to the extension: messages are JSON with their length in front.

def read():
    size = sys.stdin.buffer.read(4)
    if len(size) < 4:
        return None
    return json.loads(sys.stdin.buffer.read(struct.unpack("=I", size)[0]))


def write(message):
    data = json.dumps(message).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
    sys.stdout.buffer.flush()


def open_window(gui):
    """Make sure that the chunkdl window is open and answers."""
    answer = gui.send({"type": "show"}, 0.6)
    if answer is not None:
        return answer
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen([sys.executable, WINDOW], cwd=os.path.expanduser("~"),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=errors, start_new_session=True)
        end = time.monotonic() + 20
        while time.monotonic() < end:
            answer = gui.send({"type": "show"}, 1)
            if answer is not None:
                return answer
            if process.poll():
                errors.seek(0)
                lines = errors.read().decode(errors="replace").strip().splitlines()
                return {"error": lines[-1].removeprefix("error: ") if lines
                        else "chunkdl stopped right away"}
    return {"error": "the chunkdl window does not answer"}


def answer(message):
    try:
        import chunkdl_gui as gui
    except ImportError:
        return {"error": f"chunkdl_gui.py is missing from {HERE}"}
    except SystemExit as exc:  # chunkdl.py or Tk is missing or too old
        return {"error": str(exc).removeprefix("error: ")}
    kind = message.get("type")
    try:
        if kind == "hello":
            return {"ok": True, "version": gui.chunkdl.VERSION, "folder": HERE}
        if kind == "open":
            return open_window(gui)
        if kind == "add":
            return gui.send(message, 10) or {"error": "the chunkdl window does not answer"}
    except (OSError, gui.Fatal) as exc:
        return {"error": str(exc)}
    return {"error": "the extension is newer than chunkdl_midori.py"}


# Connecting

def connect():
    if not sys.platform.startswith("linux"):
        sys.exit("error: this only knows how to connect Midori on Linux")
    problem = answer({"type": "hello"}).get("error")
    if problem:
        sys.exit(f"error: {problem}")
    try:
        # A starter of its own, so that it does not matter whether this file is executable.
        os.makedirs(os.path.dirname(STARTER), mode=0o700, exist_ok=True)
        with open(STARTER, "w") as file:
            file.write(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} "
                       f"{shlex.quote(os.path.abspath(__file__))} \"$@\"\n")
        os.chmod(STARTER, 0o700)
        os.makedirs(os.path.dirname(MANIFEST), exist_ok=True)
        with open(MANIFEST, "w") as file:
            json.dump({"name": NAME, "description": "Hands downloads to chunkdl", "path": STARTER,
                       "type": "stdio", "allowed_extensions": [EXTENSION]}, file, indent=1)
    except OSError as exc:
        sys.exit(f"error: {exc}")
    print(f"Midori can now start the chunkdl in {HERE}\n\n"
          "If the extension is not in Midori yet:\n"
          "  1. Open about:addons in Midori.\n"
          "  2. Click the gear, then \"Install Add-on From File...\"\n"
          f"  3. Choose {PACKAGE}\n\n"
          "Keep this folder where it is. If you move it, run this again.")
    if not os.path.exists(PACKAGE):
        print("\nwarning: chunkdl-midori.xpi is not in this folder", file=sys.stderr)


def disconnect():
    for path in (MANIFEST, STARTER):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            sys.exit(f"error: {exc}")
    print("Midori can no longer start chunkdl. Remove the extension in about:addons.")


def main():
    arguments = sys.argv[1:]
    if arguments[-1:] == [EXTENSION]:  # this is how the browser starts it
        while (message := read()) is not None:
            write(answer(message))
    elif not arguments:
        connect()
    elif arguments == ["--remove"]:
        disconnect()
    else:
        print(__doc__)
        sys.exit(arguments not in (["-h"], ["--help"]))


if __name__ == "__main__":
    main()
