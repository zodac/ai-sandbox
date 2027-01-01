#!/usr/bin/env python3
"""Run a command (Claude) in a terminal of its own, whose size only changes when it is worth redrawing for.

Usage: sandbox-steady-terminal.py <command> [argument...]

Why: Claude's classic renderer redraws the end of the conversation whenever the terminal's size changes,
and can't erase what has already scrolled off the screen. So every resize leaves a second copy of some
of it in the scrollback, and a terminal shrunk to a few rows (an IDE's tool window dragged or collapsed
out of the way while Claude works) fills it with repeated messages and empty input boxes, which only a
new session clears.

So this sits between the real terminal and Claude's, passes everything through unchanged, and:
  - while the real terminal is being resized, holds Claude's output until the size has settled;
  - while it has fewer than MIN_ROWS rows, holds the output until it is bigger again - or until a key is
    pressed, as someone is then using it at that size;
  - then writes what it held, and passes the new size on only if it differs from the one Claude has.
A terminal that is collapsed and opened again at the same size is therefore never redrawn at all.

Once it has settled, what the terminal shows is still not what Claude thinks it does. A shrinking terminal
moves its top lines into the scrollback, and IntelliJ's doesn't take them back when it grows: it adds blank
rows at the bottom. Claude then redraws a whole screenful, so the lines that are in the scrollback already
appear a second time. So this asks the terminal where its cursor really is, keeps track of the text on the
screen and in the last of the scrollback (see Screen), and leaves the first lines out of a redraw if they
are the same as those in the scrollback. A line that differs is always drawn: repeated text is a nuisance,
but missing text is worse.
"""

import collections
import errno
import fcntl
import os
import re
import select
import signal
import sys
import termios
import time
import tty
import unicodedata

MIN_ROWS = 10
SETTLE_SECONDS = 0.3
# Held output beyond this is written out whatever the size: hours of a busy session, not a normal case.
MAX_HELD_BYTES = 64 * 1024 * 1024
# Unwritten output beyond this stops the reading of more, so a slow terminal slows Claude, as without this.
MAX_PENDING_BYTES = 1024 * 1024
# What a terminal sends by itself, so not a key press: focus in/out, and replies to queries (cursor
# position, device attributes, modes, colours, version).
TERMINAL_REPORT = re.compile(
    rb"\x1b\[[IO]|\x1b\[[?>=]?[\d;]*\$?[Rcnyu]|\x1b[\]P_][^\x07\x1b]*(?:\x07|\x1b\\)",
)

# How long the terminal gets to say where its cursor is. One that never answers is left as it is.
REPLY_SECONDS = 0.5
CURSOR_QUERY = b"\x1b[6n"
CURSOR_REPLY = re.compile(rb"\x1b\[(\d+);\d+R")

# One piece of terminal output: a control sequence, a string (title, link), another escape, a control
# character, or text.
TOKEN = re.compile(
    rb"\x1b\[(?P<args>[0-?]*)[ -/]*(?P<final>[@-~])"
    rb"|(?P<string>\x1b[\]PX^_][^\x07\x1b]*(?:\x07|\x1b\\))"
    rb"|\x1b(?P<escape>[ -/]*[0-OQ-WYZ\\`-~])"
    rb"|(?P<control>[\x00-\x1a\x1c-\x1f])"
    rb"|(?P<text>[^\x00-\x1f]+)",
)
FRAME_START, FRAME_END = b"\x1b[?2026h", b"\x1b[?2026l"  # Claude draws each update between these.
HOME = b"\x1b[H"  # Only in a redraw of the whole screen: every other update moves relative to the cursor.
CUT_CHARACTER = re.compile(rb"(?:[\xc0-\xff]|[\xe0-\xff][\x80-\xbf]|[\xf0-\xff][\x80-\xbf]{2})\Z")  # UTF-8.
HISTORY_LINES = 500  # How much of the scrollback to remember: a few of the tallest screens.
MIN_KNOWN_LINES = 3
INPUT_ROWS = 5  # The last rows of a redraw, which are always drawn: Claude's input box, with the cursor in it.
# How long Claude gets to redraw for a size that it is only given to make it redraw.
REDRAW_SECONDS = 1.0
# A longer unfinished sequence or frame than this is not one: it is passed on as it is.
MAX_UNFINISHED_BYTES = 4 * 1024 * 1024

STDIN, STDOUT = 0, 1


def get_size(fd: int) -> bytes:
    """Return the terminal's size as the kernel's struct winsize (rows, columns, and two unused pixel sizes)."""
    return fcntl.ioctl(fd, termios.TIOCGWINSZ, bytes(8))


def rows_of(size: bytes) -> int:
    """Return the rows of a struct winsize."""
    return int.from_bytes(size[:2], sys.byteorder)


def write_some(fd: int, data: bytearray) -> None:
    """Write what the descriptor (known to be writable) takes, and drop that much from data."""
    del data[: os.write(fd, data[:4096])]


def width_of(char: str) -> int:
    """Return how many columns the character takes."""
    if char.isascii():
        return 1
    if unicodedata.category(char) in {"Mn", "Me", "Cf"}:
        return 0
    return 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1


class Screen:
    """Follows what the real terminal shows, and leaves out of a redraw what its scrollback has already.

    The row is the real one, except that it goes below 0 where Claude moves up to a line that it thinks is on
    the screen, but that is in the scrollback. Nothing can be drawn there, and the terminal would stop at its
    top row instead, so that everything after it would land on the wrong lines.
    """

    def __init__(self) -> None:
        """Start without knowing where the cursor is, which passes everything on unchanged."""
        self.row: int | None = None
        self.column = 0
        self.rows = self.columns = 0
        self.saved = (0, 0)
        self.lines: list[list[str]] = []  # The characters of each row.
        self.history: collections.deque[str] = collections.deque(maxlen=HISTORY_LINES)
        self.alternate = False  # Showing another program's full screen (an editor), which has no scrollback.
        self.redraws = 0
        self.lost = False  # Text was drawn above the top, so it is nowhere to be seen.
        self.unfinished = b""

    def place(self, row: int | None, size: bytes) -> bool:
        """Return whether the terminal moved lines into the scrollback for this size and cursor row (None: unknown)."""
        columns = int.from_bytes(size[2:4], sys.byteorder)
        if row is not None and not (columns and row < rows_of(size)):
            row = None  # A size that isn't known yet (Docker starts at 0x0), or one that has changed since.
        moved = 0
        if row is None or self.row is None or self.row < 0 or columns != self.columns:
            # Lines are wrapped differently in another width, so none of them can be recognised.
            self.history.clear()
            self.lines = []
        else:
            moved = self.row - row
            for _ in range(moved):
                self.history.append(self.text(0))
                del self.lines[:1]
            for _ in range(-moved):  # Other terminals than IntelliJ's take lines back when they grow.
                self.lines.insert(0, list(self.history.pop()) if self.history else [])
        self.row, self.rows, self.columns = row, rows_of(size), columns
        self.lines = self.lines[: self.rows] + [[] for _ in range(self.rows - len(self.lines))]
        return moved > 0

    def text(self, row: int) -> str:
        """Return the text of a row."""
        return "".join(self.lines[row]).rstrip() if row < len(self.lines) else ""

    def feed(self, data: bytes) -> bytes:
        """Return what to write to the terminal for this output."""
        data = self.unfinished + data
        self.unfinished = b""
        if self.row is None:
            return data
        out = bytearray()
        # What a redraw consists of has to be known before its first line is written, so whole frames only.
        while (start := data.find(FRAME_START)) >= 0:
            out += self.draw(data[:start])
            end = data.find(FRAME_END, start)
            if end < 0:
                return bytes(out) + self.keep(data[start:])
            frame = data[start:end]
            out += self.redraw(frame) if HOME in frame and not self.alternate else self.draw(frame)
            data = data[end:]
        return bytes(out) + self.draw(data, more=True)

    def keep(self, data: bytes) -> bytes:
        """Keep an unfinished piece for when the rest of it is there. Return what to write now: all, if it is too long."""
        if len(data) > MAX_UNFINISHED_BYTES:
            return self.draw(data)
        self.unfinished = data
        return b""

    def redraw(self, frame: bytes) -> bytes:
        """Draw the whole screen again, without the first lines if those are in the scrollback."""
        start = frame.rfind(HOME) + len(HOME)
        out = self.draw(frame[:start])
        sketch = Screen()
        sketch.row, sketch.rows, sketch.columns = 0, frame.count(b"\n", start) + 1, self.columns
        sketch.lines = [[] for _ in range(sketch.rows)]
        sketch.draw(frame[start:])
        self.row = -self.known([sketch.text(row) for row in range(sketch.rows - INPUT_ROWS)])
        out += self.draw(frame[start:])
        self.redraws += 1
        self.lost = False
        return out

    def known(self, lines: list[str]) -> int:
        """Return how many of these lines, from the first one, are in the scrollback in the same order."""
        history = list(self.history)
        best = 0
        for start in range(len(history)):
            count = 0
            for old, new in zip(history[start:], lines, strict=False):
                if old != new:
                    break
                count += 1
            # A line or two in the middle can be the same by chance, such as an empty one.
            if count >= MIN_KNOWN_LINES or start + count == len(history):
                best = max(best, count)
        return best

    def draw(self, data: bytes, *, more: bool = False) -> bytes:
        """Follow the output, and return it without what is above the screen."""
        out = bytearray()
        position = 0
        while position < len(data):
            token = TOKEN.match(data, position)
            if token is None or (more and token["text"] and token.end() == len(data) and CUT_CHARACTER.search(data)):
                rest = data[position:]  # A sequence or a character that isn't all there yet.
                return bytes(out) + (self.keep(rest) if more else rest)
            position = token.end()
            hidden = self.above()
            moved = self.follow(token)
            if not (hidden or self.above()):
                out += token[0]
            elif hidden and not self.above():
                out += b"\x1b[%d;%dH" % (self.row + 1, min(self.column, self.columns - 1) + 1)
            elif not moved and (token["string"] or token["final"] in {b"m", b"h", b"l"}):
                out += token[0]  # Colours, modes and titles count for what comes after too.
        return bytes(out)

    def above(self) -> bool:
        """Return whether the cursor is above the top of the screen."""
        return not self.alternate and self.row < 0

    def follow(self, token: re.Match[bytes]) -> bool:
        """Do what the terminal does for this token. Return whether it moves the cursor."""
        if token["final"]:
            return self.follow_sequence(token["final"], token["args"])
        if self.alternate:
            return False
        if token["text"]:
            self.write(token["text"].decode(errors="replace"))
        elif token["control"] == b"\r":
            self.column = 0
        elif token["control"] == b"\n":
            self.down()
        elif token["escape"] == b"7":
            self.saved = (self.row, self.column)
        elif token["escape"] == b"8":
            self.row, self.column = min(self.saved[0], self.rows - 1), self.saved[1]  # Saved at another size, maybe.
        else:
            return False
        return True

    def follow_sequence(self, final: bytes, args: bytes) -> bool:
        """Do what the terminal does for a control sequence. Return whether it moves the cursor."""
        if args.startswith(b"?"):
            if b"1049" in args[1:].split(b";") and final in {b"h", b"l"}:
                self.alternate = final == b"h"
            return False
        if self.alternate or args.strip(b"0123456789;"):
            return False
        numbers = [int(number or 0) for number in args.split(b";")]
        if final in {b"J", b"K"}:
            self.erase(final, numbers[0])
            return False
        return self.move(final, max(numbers[0], 1), max(numbers[1], 1) if len(numbers) > 1 else 1)

    def move(self, final: bytes, count: int, second: int) -> bool:
        """Move the cursor for a control sequence with these numbers. Return whether it is one that moves it."""
        if final in {b"A", b"F"}:
            self.row -= count
        elif final in {b"B", b"E"}:
            self.row = min(self.row + count, self.rows - 1)
        elif final in {b"d", b"H", b"f"}:
            self.row = min(count, self.rows) - 1
        elif final not in {b"C", b"D", b"G", b"r"}:
            return False
        if final == b"C":
            self.column = min(self.column + count, self.columns - 1)
        elif final == b"D":
            self.column = max(min(self.column, self.columns - 1) - count, 0)
        elif final == b"G":
            self.column = min(count, self.columns) - 1
        elif final in {b"H", b"f"}:
            self.column = min(second, self.columns) - 1
        elif final in {b"E", b"F"}:
            self.column = 0
        elif final == b"r":
            self.row = self.column = 0
        return True

    def write(self, text: str) -> None:
        """Write text at the cursor."""
        for char in text:
            width = width_of(char)
            if width == 0:  # It belongs to the character before it, and comes with it in every redraw.
                continue
            if self.column + width > self.columns:
                self.column = 0
                self.down()
            if self.row >= 0:
                line = self.lines[self.row]
                line.extend(" " * (self.column + width - len(line)))
                line[self.column : self.column + width] = [char, ""][:width]
            elif char != " ":
                self.lost = True
            self.column += width

    def erase(self, final: bytes, how: int) -> None:
        """Erase the line (K) or the screen (J) from the cursor (0), up to it (1) or as a whole (2)."""
        if self.row < 0:
            return
        line = self.lines[self.row]
        if final == b"J" and how in {0, 2}:
            self.lines[self.row + 1 :] = [[] for _ in range(self.rows - self.row - 1)]
        if final == b"J" and how in {1, 2}:
            self.lines[: self.row] = [[] for _ in range(self.row)]
        if how in {0, 2}:
            del line[self.column :]
        if how in {1, 2}:
            line[: self.column + 1] = [" "] * min(self.column + 1, len(line))

    def down(self) -> None:
        """Move the cursor to the next row, which scrolls the screen at its last one."""
        if self.row < self.rows - 1:
            self.row += 1
            return
        self.history.append(self.text(0))
        del self.lines[0]
        self.lines.append([])


class Relay:
    """Passes everything on between the real terminal and Claude's, and decides when its size changes."""

    def __init__(self, child: int, master: int) -> None:
        """Start with the size the real terminal has now."""
        self.child = child
        self.master = master
        self.size = get_size(STDIN)  # The size Claude has.
        self.seen = self.size  # The real terminal's, at the last look.
        self.settle_at: float | None = None  # When self.seen counts as settled, or None when it has been dealt with.
        self.typing = False  # A key was pressed at a size below MIN_ROWS.
        self.held = bytearray()  # Claude's output that waits for the size to settle and the cursor to be known.
        self.to_terminal = bytearray()
        self.to_child = bytearray()
        self.status: int | None = None
        self.screen = Screen()
        self.reply_by: float | None = None  # Until when to wait for the terminal to say where its cursor is.
        self.nudge_by: float | None = None  # Until when to wait for Claude's redraw (see nudge).
        self.redraws = 0  # How many there had been before it.
        self.replies = 0  # How many such answers are still to come.

    def ask(self) -> None:
        """Ask the terminal where its cursor is. Claude's output is held until it has answered."""
        self.to_terminal += CURSOR_QUERY
        self.replies += 1
        self.reply_by = time.monotonic() + REPLY_SECONDS

    def take_replies(self, data: bytes) -> bytes:
        """Take the terminal's answers to ask() out of its input, and return the rest, which is Claude's."""
        while self.replies and (reply := CURSOR_REPLY.search(data)):
            self.replies -= 1
            data = data[: reply.start()] + data[reply.end() :]
            if self.reply_by is not None and not self.replies:
                self.settle(int(reply[1]) - 1)
        return data

    def settle(self, row: int | None) -> None:
        """Go on with the cursor on this row (None if the terminal didn't say), and give Claude its new size."""
        self.reply_by = None
        moved = self.screen.place(row, self.seen)
        # What was held was drawn before the lines above the top had gone there.
        self.to_terminal += self.screen.feed(bytes(self.held))
        self.held.clear()
        if self.seen != self.size:
            self.resize(self.seen)
        elif moved:
            self.nudge()

    def resize(self, size: bytes) -> None:
        """Give Claude this size, which makes it redraw the screen."""
        self.size = size
        self.nudge_by = None
        self.screen.lost = False
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, size)  # Sends Claude its SIGWINCH too.

    def nudge(self) -> None:
        """Make Claude redraw the screen at the size it has, by giving it one row less until it has redrawn for that."""
        rows = max(rows_of(self.seen) - 1, 1)
        self.resize(rows.to_bytes(2, sys.byteorder) + self.seen[2:])
        self.redraws = self.screen.redraws
        self.nudge_by = time.monotonic() + REDRAW_SECONDS

    def check_drawing(self) -> None:
        """End a nudge, or start one if Claude has changed lines that are in the scrollback."""
        if self.settle_at is not None or self.reply_by is not None:
            return
        if self.nudge_by is not None:
            if self.screen.redraws > self.redraws or time.monotonic() >= self.nudge_by:
                self.resize(self.seen)
        elif self.screen.lost:
            self.nudge()

    def holding(self) -> bool:
        """Return whether Claude's output is being held, rather than written."""
        return self.settle_at is not None and len(self.held) < MAX_HELD_BYTES

    def check_size(self) -> None:
        """Look at the real terminal's size, and pass it on once it has settled."""
        size = get_size(STDIN)
        if size != self.seen:
            self.seen = size
            self.typing = False
            self.reply_by = None  # An answer that is still to come is about the size before this one.
            self.settle_at = time.monotonic() + SETTLE_SECONDS
        if self.settle_at is None or time.monotonic() < self.settle_at:
            return
        if rows_of(size) < MIN_ROWS and not self.typing and self.holding():
            return
        self.settle_at = None
        self.ask()

    def reap(self) -> None:
        """Collect the ended child, and undo a Ctrl+Z."""
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG | os.WUNTRACED)
            except ChildProcessError:
                return
            if pid == 0:
                return
            if os.WIFSTOPPED(status):
                # Ctrl+Z: there is no shell here to bring it back with `fg`.
                if pid == self.child:
                    os.killpg(pid, signal.SIGCONT)
            elif pid == self.child:
                self.status = os.waitstatus_to_exitcode(status)

    def read_child(self) -> bool:
        """Read what Claude has written. False once its terminal is closed."""
        try:
            data = os.read(self.master, 65536)
        except OSError as error:
            if error.errno != errno.EIO:  # EIO: every process has closed the terminal.
                raise
            data = b""
        if self.settle_at is not None or self.reply_by is not None:
            self.held += data
        else:
            self.to_terminal += self.screen.feed(data)
        return bool(data)

    def timeout(self) -> float | None:
        """Return how long to wait for anything to read or write, or None if there is nothing to do by itself."""
        if self.settle_at is not None:
            left = self.settle_at - time.monotonic()
            # Settled but still held means too few rows: only a resize or a key ends that.
            return left if left > 0 else None
        until = self.reply_by if self.reply_by is not None else self.nudge_by
        return None if until is None else max(until - time.monotonic(), 0)

    def run(self, wakeup: int) -> int:  # ruff: ignore[too-many-branches] one loop around one select()
        """Relay until Claude has ended, and return its exit code. The wakeup descriptor is readable after a signal."""
        stdin_open = child_open = True
        self.ask()
        while child_open and self.status is None:
            readers = [wakeup]
            if stdin_open and len(self.to_child) < MAX_PENDING_BYTES:
                readers.append(STDIN)
            if self.holding() or len(self.to_terminal) < MAX_PENDING_BYTES:
                readers.append(self.master)
            writers = [self.master] if self.to_child else []
            if self.to_terminal and not self.holding():
                writers.append(STDOUT)
            readable, writable, _ = select.select(readers, writers, [], self.timeout())

            if wakeup in readable:
                os.read(wakeup, 4096)
                self.reap()
            if STDIN in readable:
                data = os.read(STDIN, 65536)
                stdin_open = bool(data)
                data = self.take_replies(data)
                self.to_child += data
                if self.settle_at is not None and TERMINAL_REPORT.sub(b"", data):
                    self.typing = True
            # Before reading more output, so that what is drawn after a resize is held.
            self.check_size()
            if self.reply_by is not None and time.monotonic() >= self.reply_by:
                self.settle(None)
            if self.master in readable:
                child_open = self.read_child()
            self.check_drawing()
            if self.master in writable:
                write_some(self.master, self.to_child)
            if STDOUT in writable and self.to_terminal and not self.holding():
                write_some(STDOUT, self.to_terminal)

        # Its last output (the terminal modes it resets, the "resume with" hint), held or not. A process
        # it left behind may keep the terminal open, so only what is there already is read.
        while child_open and select.select([self.master], [], [], 0)[0]:
            child_open = self.read_child()
        self.to_terminal += self.screen.feed(bytes(self.held)) + self.screen.unfinished
        while self.to_terminal:
            select.select([], [STDOUT], [])
            write_some(STDOUT, self.to_terminal)
        while self.status is None:
            pid, status = os.waitpid(-1, 0)
            if pid == self.child:
                self.status = os.waitstatus_to_exitcode(status)
        return self.status if self.status >= 0 else 128 - self.status


def main() -> int:
    """Run the command in a terminal of its own, or as it is when there is no real one. Return its exit code."""
    command = sys.argv[1:]
    if not command:
        sys.stderr.write("usage: sandbox-steady-terminal.py <command> [argument...]\n")
        return 2
    if not (os.isatty(STDIN) and os.isatty(STDOUT)):
        os.execvp(command[0], command)  # ruff: ignore[start-process-with-no-shell] the command is run as it was given

    settings = termios.tcgetattr(STDIN)
    master, slave = os.openpty()
    termios.tcsetattr(slave, termios.TCSANOW, settings)
    fcntl.ioctl(slave, termios.TIOCSWINSZ, get_size(STDIN))
    child = os.fork()
    if child == 0:
        os.close(master)
        os.login_tty(slave)
        try:
            os.execvp(command[0], command)  # ruff: ignore[start-process-with-no-shell] the command is run as it was given
        except OSError as error:
            sys.stderr.write(f"{command[0]}: {error.strerror}\n")
            os._exit(127)
    os.close(slave)
    os.set_blocking(master, False)

    # Signals only wake the select() up: a resize and an ended child are looked for there. The ones that
    # end a session (docker stop, a closed terminal) go on to Claude, which then ends by itself.
    wakeup, wakeup_write = os.pipe()
    os.set_blocking(wakeup, False)
    os.set_blocking(wakeup_write, False)
    signal.set_wakeup_fd(wakeup_write, warn_on_full_buffer=False)
    for number in (signal.SIGWINCH, signal.SIGCHLD):
        signal.signal(number, lambda *_: None)
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT):
        signal.signal(number, lambda received, _: os.kill(child, received))

    tty.setraw(STDIN)
    try:
        return Relay(child, master).run(wakeup)
    finally:
        termios.tcsetattr(STDIN, termios.TCSADRAIN, settings)


if __name__ == "__main__":
    sys.exit(main())
