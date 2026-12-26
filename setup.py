#!/usr/bin/env python3
"""setup.py - save chunkdl into ~/.chunkdl.

    python3 setup.py                save everything into ~/.chunkdl
    python3 setup.py --target DIR   save everything into DIR instead

Every file of this folder goes along: the three programs, the fonts, the Midori
extension (packed as chunkdl-midori.xpi, which chunkdl_midori.py looks for),
the tests and the docs. Files already in the target are replaced and nothing
else there is touched, so partial downloads kept in ~/.chunkdl stay where they
are.

Needs Python 3.10 or newer and nothing else.
"""

import argparse
import os
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKIP = {".git", "__pycache__"}       # not part of the program
EXTENSION = "midori-extension"
PACKAGE = "chunkdl-midori.xpi"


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
    extension = os.path.join(target, EXTENSION)
    if os.path.isdir(extension):
        try:
            pack_extension(extension, os.path.join(target, PACKAGE))
        except OSError as exc:
            die(f"cannot write {PACKAGE}: {exc.strerror or exc}")
        saved.append(PACKAGE)
    print(f"chunkdl is ready in {target}:")
    for name in saved:
        print(f"  {name}")
    print(f"run the downloader: python3 {os.path.join(target, 'chunkdl.py')} --version")
    print(f"connect Midori:     python3 {os.path.join(target, 'chunkdl_midori.py')}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
