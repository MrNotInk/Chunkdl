# chunkdl

chunkdl downloads a file in parallel chunks: one connection per thread, with a
bar for each thread, and a window that draws every connection as a Pac-Man
eating its way through the file. An interrupted download is picked up again by
the next run, on the command line and in the window alike.

A small extension hands the downloads of Firefox-based browsers to chunkdl, so
that big files land where you want them, fetched with all the connections your
machine can spare.

## What it can do

- Parallel downloads: the file comes in chunks, one connection per thread, up
  to 64 connections.
- Pause and resume: stop a download and run the same command again later; what
  came down stays.
- A window with a card for every download, its connections, speed, size and
  time left, in a light and a dark look.
- Integrity: check the finished file against a SHA-256 you give.
- Cheap on the server: `Range` requests and `ETag` guards, retries with the
  server's own `Retry-After`, and chunks that a slow connection gives up go to
  one that has nothing to do.
- A browser extension for Firefox-based browsers, with your cookies and login
  so that files behind an account still work.

## Requirements

- Python 3.10 or newer. Nothing else: the downloader needs only the standard
  library.
- Tk for the window: `python3-tk` on Debian, Ubuntu and derivatives,
  `python3-tkinter` on Fedora, `tk` on Arch, `python-tk` on macOS with brew.
- Linux for the connection between the browsers and chunkdl. The downloader
  and the window run anywhere that Python and Tk run.
- For the extension: a Firefox-based browser. The same extension works in
  Firefox, LibreWolf, Waterfox, Floorp, Zen, and Midori, among others.

## Install

    git clone https://github.com/MrNotInk/Chunkdl.git
    cd Chunkdl
    python3 setup.py

setup.py does four things:

1. Saves every file into `~/.chunkdl` (`--target DIR` saves into DIR instead).
2. Packs the extension into `chunkdl-firefox.xpi`.
3. Makes the `chunkdl` command runnable and puts its folder on the PATH of
   your shell, by appending one line to `~/.zshrc` or `~/.bashrc`, whichever
   `$SHELL` names. Open a new shell afterwards, or run `source ~/.bashrc`.
4. Runs `chunkdl_firefox.py`, which connects every Firefox-based browser it
   finds, so they can start chunkdl and hand their downloads over.

Rerunning setup.py is safe: files in the target are replaced, the PATH line is
never written twice, and partial downloads in `~/.chunkdl` stay where they
are.

### The extension in the browser

1. Open `about:addons` in the browser.
2. Click the gear, then "Install Add-on From File...".
3. Choose `~/.chunkdl/chunkdl-firefox.xpi`.

When a download starts, the extension asks whether chunkdl should take it
over. Say yes and the browser lets go of the file; chunkdl starts where the
browser left off, with the cookies of that site. To undo the connection:

    python3 ~/.chunkdl/chunkdl_firefox.py --remove

## Use

### The window

    chunkdl --gui

Paste a link, choose the folder and the name, and press Enter. Every download
gets a card: the map of the file with what came down and what is missing, a
bar for every connection, the speed and the time left. Pause a download with
its button; the window remembers the list for the next time. The button in the
header switches between the light and the dark look.

### The command line

    chunkdl http://example.com/big.iso

| Option | What it does |
| --- | --- |
| `-o FILE` | write to FILE instead of the name in the URL |
| `-j N` | parallel connections (default: the logical CPUs, at most 16) |
| `-c SIZE` | fetch the file in pieces of SIZE, such as `250M` or `16MiB` |
| `--sha256 HEX` | check the finished file against this SHA-256 |
| `-f` | overwrite the output file if it is there already |
| `--restart` | throw a saved partial download away and start over |
| `--style` | bar style: `hash` (default) or `pacman` |
| `--no-color` | draw the bars without color |
| `--retries N` | how often a connection may try again (default 3) |
| `--timeout SECONDS` | give up on a silent connection after this (default 30) |
| `--gui` | open the window instead of downloading |
| `--version` | print the version |

Partial files live in `~/.chunkdl`, next to a journal that says what is
missing, so a run that is interrupted by a network cut or by Ctrl-C resumes
where it stopped. The window and the command line share them.

## What is in the folder

| File | What it is |
| --- | --- |
| `chunkdl` | the downloader; the command, without the `.py` suffix |
| `chunkdl_gui.py` | the window |
| `chunkdl_firefox.py` | connects Firefox-based browsers to chunkdl |
| `firefox/` | the extension, packed by setup.py into `chunkdl-firefox.xpi` |
| `fonts/` | the fonts of the window |
| `setup.py` | the installer |
| `LICENSE` | the GNU General Public License, version 3 |

## License

chunkdl is free software; it is licensed under the
[GNU General Public License, version 3](https://www.gnu.org/licenses/gpl-3.0.html).
There is no warranty; see the LICENSE file for the terms.
