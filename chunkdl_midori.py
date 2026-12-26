#!/usr/bin/env python3
"""chunkdl-midori - connects the Midori browser to chunkdl.

Run it once (setup.py does it for you):

    python3 chunkdl_midori.py                        connect Midori to chunkdl
    python3 chunkdl_midori.py --extension            and have Midori install the extension
    python3 chunkdl_midori.py --extension-remove     undo the last of these
    python3 chunkdl_midori.py --remove               undo all of it

After that, Midori starts it by itself whenever the chunkdl extension has
something to say: a browser extension cannot start programs, but it can talk to
one that was registered like this. It opens the chunkdl window when needed and
passes the download on. Run it again after moving this folder.

With --extension Midori is also told to install the extension from the xpi
next to this file, by way of a policy file; where the rights of the
administrator are missing, the exact command to finish it is printed.
"""

import json
import os
import shlex
import struct
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

sys.dont_write_bytecode = True  # keep the folder free of __pycache__

HERE = os.path.dirname(os.path.abspath(__file__))
WINDOW = os.path.join(HERE, "chunkdl_gui.py")
PACKAGE = os.path.join(HERE, "chunkdl-midori.xpi")
NAME = "chunkdl"
EXTENSION = "chunkdl@midori"
# Midori uses the folder of Firefox for this.
MANIFEST = os.path.expanduser(f"~/.mozilla/native-messaging-hosts/{NAME}.json")
OLD_STARTER = os.path.expanduser("~/.chunkdl/firefox-bridge")  # from before the rename
STARTER = os.path.expanduser("~/.chunkdl/midori-bridge")
# Where Midori reads its policy file from. An entry there tells it to install
# the extension from the xpi by itself. Midori follows Firefox here, so its
# policy sits in the folder of Firefox; the one under /etc/midori is for the
# builds that read a folder of their own. Both need the rights of the
# administrator.
POLICIES = (
    ("Midori", "/etc/firefox/policies/policies.json", None),
    ("Midori", "/etc/midori/policies/policies.json", "~/.config/midori"),
)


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
    except SystemExit as exc:  # chunkdl or Tk is missing or too old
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
          "Keep this folder where it is. If you move it, run setup.py or this file again.")
    if not os.path.exists(PACKAGE):
        print(f"\nwarning: {os.path.basename(PACKAGE)} is not in this folder", file=sys.stderr)


def disconnect():
    for path in (MANIFEST, STARTER, OLD_STARTER):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            sys.exit(f"error: {exc}")
    forget_extension()
    print("Midori can no longer start chunkdl. Remove the extension in about:addons.")


# Installing the extension by way of a policy of the browser

def edit_policy(path, extension):
    """Add the extension to the policy file, or take it out when `extension` is None.

    Whatever else the file holds stays as it is. Returns True when the file was
    written, False when the rights to write it are missing.
    """
    try:
        with open(path) as file:
            document = json.load(file)
        if not isinstance(document, dict):
            document = {}
    except FileNotFoundError:
        document = {}
    except ValueError:
        print(f"warning: {path} is not valid JSON; leaving it alone", file=sys.stderr)
        return None
    settings = document.setdefault("policies", {}).setdefault("ExtensionSettings", {})
    if not isinstance(settings, dict):
        print(f"warning: ExtensionSettings in {path} is not a table; leaving it alone",
              file=sys.stderr)
        return None
    if extension is None:
        if settings.pop(EXTENSION, None) is None:
            return False  # it was never there
    else:
        settings[EXTENSION] = {"installation_mode": "normal_installed",
                               "install_url": "file://" + quote(os.path.join(HERE, PACKAGE))}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".new", "w") as file:
            json.dump(document, file, indent=1)
        os.replace(path + ".new", path)
    except PermissionError:
        return False
    except OSError as exc:
        sys.exit(f"error: cannot write {path}: {exc.strerror or exc}")
    return True


def install_extension():
    """Tell Midori to install the extension from the xpi, through policies."""
    if not os.path.exists(os.path.join(HERE, PACKAGE)):
        sys.exit(f"error: {PACKAGE} is not in {HERE}; run setup.py first")
    installed, without_rights = [], []
    for browser, path, marker in POLICIES:
        path, marker = os.path.expanduser(path), marker and os.path.expanduser(marker)
        if marker is not None and not os.path.isdir(marker):
            continue  # this Midori has never run here
        result = edit_policy(path, True)
        if result:
            installed.append((browser, path))
        elif result is False:
            without_rights.append((browser, path))
    if installed:
        print("Midori installs the extension by itself now:")
        for browser, path in installed:
            print(f"  {browser:<8} {path}")
        print("The extension is there after Midori starts the next time.")
    if without_rights:
        print("The policy file needs the rights of the administrator:")
        for browser, path in without_rights:
            print(f"  {browser:<8} {path}")
        print("Run this once as the administrator, and it is done:\n"
              f"  sudo python3 {os.path.abspath(__file__)} --extension")
    print("\nThe extension is not signed by Mozilla; Midori runs it as it is. If it is\n"
          "not in Midori after its next start, install it by hand:\n"
          "  1. Open about:addons in Midori.\n"
          "  2. Click the gear, then \"Install Add-on From File...\"\n"
          f"  3. Choose {PACKAGE}")


def forget_extension():
    """Take the extension back out of the policy files of Midori."""
    for browser, path, marker in POLICIES:
        path = os.path.expanduser(path)
        if not os.path.exists(path):
            continue
        if edit_policy(path, None):
            print(f"  {browser:<8} {path}")


def main():
    arguments = sys.argv[1:]
    if arguments[-1:] == [EXTENSION]:  # this is how the browser starts it
        while (message := read()) is not None:
            write(answer(message))
    elif not arguments:
        connect()
    elif arguments == ["--extension"]:
        connect()
        install_extension()
    elif arguments == ["--remove"]:
        disconnect()
    elif arguments == ["--extension-remove"]:
        forget_extension()
    else:
        print(__doc__)
        sys.exit(arguments not in (["-h"], ["--help"]))


if __name__ == "__main__":
    main()
