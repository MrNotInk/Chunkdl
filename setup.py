#!/usr/bin/env python3
"""setup.py - save chunkdl into ~/.chunkdl.

    python3 setup.py                save everything into ~/.chunkdl
    python3 setup.py --target DIR   save everything into DIR instead

Every file of this folder goes along: the programs, the fonts, the Midori
extension (packed as chunkdl-midori.xpi, which chunkdl_midori.py looks for)
and the docs. Files already in the target are replaced and nothing else there
is touched, so partial downloads kept in ~/.chunkdl stay where they are.

The command "chunkdl" is the downloader itself; it has no .py in its name, so
that the shell can run it straight away. setup.py makes sure that it may run
(chmod 755) and adds its folder to the PATH of your shell -- zsh or bash,
whichever $SHELL names -- by appending one line to ~/.zshrc or ~/.bashrc.
Rerunning setup.py never adds the line twice.

Last, setup.py runs chunkdl_midori.py once, so that Midori can start chunkdl
and hand its downloads over, and tells Midori to install the extension from
the xpi by itself, through its policy file; what needs the rights of the
administrator is printed as a command to run once.

Needs Python 3.10 or newer and nothing else.
"""

import argparse
import os
import shutil
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKIP = {".git", "__pycache__"}       # not part of the program
EXTENSION = "midori-extension"
PACKAGE = "chunkdl-midori.xpi"
COMMAND = "chunkdl"                  # the downloader itself, without the .py suffix


def die(message):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def target_folder(given):
    """The folder to save into: --target, or ~/.chunkdl."""
    if given:
        return os.path.abspath(os.path.expanduser(given))
    home = os.path.expanduser("~")
    if home == "~":
        die("cannot find the home directory; set HOME")
    return os.path.join(home, ".chunkdl")


def save(source, destination):
    """Copy a file or a whole folder, keeping dates and permissions."""
    if os.path.isdir(source):
        shutil.copytree(source, destination, dirs_exist_ok=True)
    else:
        shutil.copy2(source, destination)


def pack_extension(folder, package):
    """Zip the extension into the xpi that chunkdl_midori.py looks for."""
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(os.listdir(folder)):
            archive.write(os.path.join(folder, name), name)


def fix_command(target):
    """Make sure the command "chunkdl" may run: a shebang and chmod 755."""
    command = os.path.join(target, COMMAND)
    try:
        with open(command, "rb") as handle:
            head = handle.read(2)
        if head != b"#!":
            die(f"{COMMAND} does not start with a shebang, so it cannot run by itself")
        os.chmod(command, 0o755)
    except OSError as exc:
        die(f"cannot make {command} runnable: {exc.strerror or exc}")


def connect_browser(target):
    """Hand Midori its native-messaging manifest and the extension, by running the bridge."""
    bridge = os.path.join(target, "chunkdl_midori.py")
    try:
        if subprocess.call([sys.executable, bridge, "--extension"]) != 0:
            print(f"warning: Midori is not connected; run 'python3 {bridge}' later",
                  file=sys.stderr)
    except OSError as exc:
        die(f"cannot run {bridge}: {exc.strerror or exc}")


def shell_rc():
    """The rc file of the shell the user runs: zsh or bash, whichever $SHELL says."""
    shell = os.path.basename(os.environ.get("SHELL", ""))
    if "zsh" in shell:
        return os.path.expanduser("~/.zshrc"), ""
    if "bash" in shell:
        return os.path.expanduser("~/.bashrc"), ""
    zsh = os.path.expanduser("~/.zshrc")
    bash = os.path.expanduser("~/.bashrc")
    if os.path.exists(zsh) and not os.path.exists(bash):
        return zsh, ""
    note = "" if not shell else f"$SHELL is {shell}, which is not zsh or bash; "
    return bash, f"{note}the path goes into ~/.bashrc. "


def add_to_path(target):
    """Add the target folder to the PATH of the user's shell, once."""
    folder = target
    home = os.path.expanduser("~")
    shown = "$HOME" + folder[len(home):] if folder.startswith(home + os.sep) else folder
    if folder in os.environ.get("PATH", "").split(os.pathsep):
        return f"{shown} is already on your PATH; nothing was changed"
    rc, note = shell_rc()
    line = f'export PATH="{shown}:$PATH"  # added by setup.py for chunkdl'
    try:
        with open(rc, "r", encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        text = ""
    except OSError as exc:
        die(f"cannot read {rc}: {exc.strerror or exc}")
    if line in text:
        return f"{rc} already puts {shown} on the PATH; nothing was changed"
    try:
        parent = os.path.dirname(rc)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        with open(rc, "a", encoding="utf-8") as handle:
            if text and not text.endswith("\n"):
                handle.write("\n")
            handle.write(line + "\n")
    except OSError as exc:
        die(f"cannot write {rc}: {exc.strerror or exc}")
    return (f"{note}added {shown} to the PATH in {rc}; "
            "open a new shell or run: source " + rc)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="setup.py",
        description="save chunkdl into a folder (default: ~/.chunkdl)")
    parser.add_argument("command", nargs="?", default="install", choices=("install",),
                        help="the only command, and the default")
    parser.add_argument("--target", metavar="DIR",
                        help="folder to save into instead of ~/.chunkdl")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    target = target_folder(args.target)
    if target == HERE:
        die(f"{target} is this folder; there is nothing to save")
    try:
        os.makedirs(target, mode=0o700, exist_ok=True)
    except OSError as exc:
        die(f"cannot create {target}: {exc.strerror or exc}")
    saved = []
    for name in sorted(os.listdir(HERE)):
        source = os.path.join(HERE, name)
        if name in SKIP or name.endswith((".pyc", ".pyo")):
            continue
        if source == target or target.startswith(source + os.sep):
            continue  # the target sits inside this folder
        try:
            save(source, os.path.join(target, name))
        except OSError as exc:
            die(f"cannot save {name}: {exc.strerror or exc}")
        saved.append(name)
    if "chunkdl" not in saved:
        die("the chunkdl command is missing from this folder")
    extension = os.path.join(target, EXTENSION)
    if os.path.isdir(extension):
        try:
            pack_extension(extension, os.path.join(target, PACKAGE))
        except OSError as exc:
            die(f"cannot write {PACKAGE}: {exc.strerror or exc}")
        saved.append(PACKAGE)
    fix_command(target)
    note = add_to_path(target)
    print(f"chunkdl is ready in {target}:")
    for name in saved:
        print(f"  {name}")
    print(note)
    connect_browser(target)
    print(f"run the downloader: chunkdl --version   (the window: chunkdl --gui)")
    print(f"connect Midori:     python3 {os.path.join(target, 'chunkdl_midori.py')}   (again after moving the folder)")
    print(f"undo it:            python3 {os.path.join(target, 'chunkdl_midori.py')} --remove")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
