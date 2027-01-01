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
"""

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
        self.to_terminal = bytearray()
        self.to_child = bytearray()
        self.status: int | None = None

    def holding(self) -> bool:
        """Return whether Claude's output is being held, rather than written."""
        return self.settle_at is not None and len(self.to_terminal) < MAX_HELD_BYTES

    def check_size(self) -> None:
        """Look at the real terminal's size, and pass it on once it has settled."""
        size = get_size(STDIN)
        if size != self.seen:
            self.seen = size
            self.typing = False
            self.settle_at = time.monotonic() + SETTLE_SECONDS
        if self.settle_at is None or time.monotonic() < self.settle_at:
            return
        if rows_of(size) < MIN_ROWS and not self.typing and self.holding():
            return
        self.settle_at = None
        # What was held was drawn for the old size, so it goes first.
        while self.to_terminal:
            select.select([], [STDOUT], [])
            write_some(STDOUT, self.to_terminal)
        if size != self.size:
            self.size = size
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, size)  # Sends Claude its SIGWINCH too.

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
        self.to_terminal += data
        return bool(data)

    def run(self, wakeup: int) -> int:  # ruff: ignore[too-many-branches] one loop around one select()
        """Relay until Claude has ended, and return its exit code. The wakeup descriptor is readable after a signal."""
        stdin_open = child_open = True
        while child_open and self.status is None:
            readers = [wakeup]
            if stdin_open and len(self.to_child) < MAX_PENDING_BYTES:
                readers.append(STDIN)
            if self.holding() or len(self.to_terminal) < MAX_PENDING_BYTES:
                readers.append(self.master)
            writers = [self.master] if self.to_child else []
            if self.to_terminal and not self.holding():
                writers.append(STDOUT)
            timeout = None
            if self.settle_at is not None:
                left = self.settle_at - time.monotonic()
                # Settled but still held means too few rows: only a resize or a key ends that.
                timeout = left if left > 0 else None
            readable, writable, _ = select.select(readers, writers, [], timeout)

            if wakeup in readable:
                os.read(wakeup, 4096)
                self.reap()
            if STDIN in readable:
                data = os.read(STDIN, 65536)
                stdin_open = bool(data)
                self.to_child += data
                if self.settle_at is not None and TERMINAL_REPORT.sub(b"", data):
                    self.typing = True
            # Before reading more output, so that what is drawn after a resize is held.
            self.check_size()
            if self.master in readable:
                child_open = self.read_child()
            if self.master in writable:
                write_some(self.master, self.to_child)
            if STDOUT in writable and self.to_terminal and not self.holding():
                write_some(STDOUT, self.to_terminal)

        # Its last output (the terminal modes it resets, the "resume with" hint), held or not. A process
        # it left behind may keep the terminal open, so only what is there already is read.
        while child_open and select.select([self.master], [], [], 0)[0]:
            child_open = self.read_child()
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
