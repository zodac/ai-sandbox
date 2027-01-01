#!/usr/bin/env python3
"""Run a command (Claude) in a terminal of its own, and put the real one right after each resize.

Usage: sandbox-steady-terminal.py <command> [argument...]

Why: Claude's classic renderer writes into the ordinary scrollback, and can't change what has gone there. When the
terminal is resized, IntelliJ's moves lines into its scrollback or adds blank rows, and Claude redraws a screenful. So
each resize leaves repeated messages, old input boxes and, if Claude was writing, lost or mixed up lines. What is
written at that moment can't be kept right either, as a resize reaches this some time after the terminal has done it.

So this sits between the real terminal and Claude's, and keeps a copy of all that Claude has drawn: its screen (Screen)
and the lines that have left it at the top (Display.log). Output is passed on unchanged, and:
  - while the real terminal is being resized, or has fewer than MIN_ROWS rows (until a key is pressed, as someone is then
    using it at that size, but not under USABLE_ROWS), output only goes into the copy;
  - meanwhile only the visible rows are drawn from the copy, as the terminal moves them about;
  - then the real terminal is erased, with its scrollback, and written again from the copy. So whatever the resize has
    done to it is gone. That takes IntelliJ about 30 ms for a full scrollback. What was there before Claude started is
    not in the copy, and is gone after the first resize.
"""

import bisect
import collections
import errno
import fcntl
import itertools
import operator
import os
import re
import select
import signal
import struct
import sys
import termios
import time
import tty
import unicodedata

MIN_ROWS = 10
# Fewer rows than this don't even fit Claude's input box.
USABLE_ROWS = 7
SETTLE_SECONDS = 0.3
# How long Claude gets to redraw for a new size: it always does for another width, and not always for another height.
# Until then nothing but the visible rows is drawn, and it gets no other size, as its output is still for the old one.
REDRAW_SECONDS = 1.0
REDRAW_WIDTH_SECONDS = 2.0
# How long Claude has to write nothing (its spinner moves while it works) before it gets a smaller height. It then
# redraws only as many lines as fit, and never prints those that it had written in between.
QUIET_SECONDS = 1.0
# How long the terminal stays erased, but for the visible rows, before all is written again. If its view isn't at the
# end, IntelliJ moves it up by each line that is written, so to the top. It goes to the end when it sees no scrollback.
ERASED_SECONDS = 0.1
# How often the visible rows are drawn while the terminal is being resized.
PREVIEW_SECONDS = 0.1
# How many answers may still be on their way when the terminal is asked for its cursor's row, which is before each of
# Claude's updates. If a panel gets a row less and then that row back at once, IntelliJ has moved its lines, but no other
# size ever arrives here. Only the cursor gives it away, and only until Claude's next line.
MAX_QUESTIONS = 16
# After this many wrong rows in a row, it isn't a resize, and writing all of it again won't help: it isn't asked any more.
MAX_SURPRISES = 3
# How long the last answer may take when Claude has ended. Later, the shell would get it as if it was typed.
LAST_ANSWER_SECONDS = 0.3
CURSOR_QUERY = b"\x1b[6n"
CURSOR_REPLY = re.compile(rb"\x1b\[(\d+);\d+R")
# How many lines to keep: IntelliJ's own scrollback, unless its "terminal.buffer.max.lines.count" was changed.
LOG_LINES = 5000
# Unwritten output beyond this stops the reading of more, so a slow terminal slows Claude, as without this.
MAX_PENDING_BYTES = 1024 * 1024
# What a terminal sends by itself, so not a key press: focus in/out, and replies to queries (cursor
# position, device attributes, modes, colours, version).
TERMINAL_REPORT = re.compile(
    rb"\x1b\[[IO]|\x1b\[[?>=]?[\d;]*\$?[Rcnyu]|\x1b[\]P_][^\x07\x1b]*(?:\x07|\x1b\\)",
)

# How long Claude has to write nothing (its spinner moves while it works) before it gets a smaller size.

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
# Claude redraws the whole screen in one of two ways, and which one differs per session: from the home position, or by
# moving up to the first row, clearing all rows one by one, and moving up again. Every other update is for a few rows.
HOME = b"\x1b[H"
CLEARED_ROWS = re.compile(rb"\r\x1b\[\d+A(?:\x1b\[2K\x1b\[1?B)+(?:\x1b\[2K)?\r?\x1b\[(\d+)A\r?")
ENTER_ALTERNATE = re.compile(rb"\x1b\[\?(?:\d+;)*1049(?:;\d+)*h")
LEAVE_ALTERNATE = re.compile(rb"\x1b\[\?(?:\d+;)*1049(?:;\d+)*l")
# The start of a sequence or of a UTF-8 character, whose end isn't there yet.
CUT_TOKEN = re.compile(
    rb"\x1b(?:\[[0-?]*[ -/]*|[\]PX^_][^\x07\x1b]*\x1b?|[ -/]*)?\Z"
    rb"|(?:[\xc0-\xff]|[\xe0-\xff][\x80-\xbf]|[\xf0-\xff][\x80-\xbf]{2})\Z",
)

# A cell is the sequence that sets its colours, and its character ("" for the second half of a wide one).
Line = list[tuple[bytes, str]]
Logged = tuple[str, bytes]  # A line's text, and what draws it.
NO_LINK = b"\x1b]8;;\x1b\\"
PLAIN = b"\x1b[0m" + NO_LINK
BLANK = (PLAIN, " ")
# The SGR codes that set something other than a colour, and those that end something.
STYLE_KINDS = {"1": "bold", "2": "dim", "3": "italic", "4": "underline", "21": "underline", "5": "blink", "6": "blink"}
STYLE_KINDS |= {"7": "reverse", "8": "hidden", "9": "strike", "53": "overline", "58": "underline color"}
BACKGROUNDS = {str(code) for code in (*range(40, 49), *range(100, 108))}
STYLE_ENDS = {"22": ("bold", "dim"), "23": ("italic",), "24": ("underline",), "25": ("blink",), "27": ("reverse",)}
STYLE_ENDS |= {"28": ("hidden",), "29": ("strike",), "39": ("color",), "49": ("background",), "55": ("overline",)}
STYLE_ENDS |= {"59": ("underline color",)}
# A longer unfinished sequence or frame than this is not one: it is passed on as it is.
MAX_UNFINISHED_BYTES = 4 * 1024 * 1024

ERASE_SCROLLBACK = b"\x1b[3J"
ERASE_ALL = b"\x1b[0m\x1b[H\x1b[2J\x1b[3J"  # The screen and the scrollback.
ERASE_SAVED = 3  # What the J sequence has for erasing the scrollback.
RECENT_LINES = 300  # How many lines of the log can be put back: more than the tallest terminal has.
MIN_MATCH = 3  # How many lines in a row have to be the same to be taken for the same place.
MATCH_LINES = 600  # How far back such a place is looked for.
# How many letters of a line are looked for among lines that were wrapped in another width, and how few will do.
WRAPPED_MATCH, MIN_WRAPPED_MATCH = 24, 6
WIDEST = 10_000  # More columns than a terminal has.

STDIN, STDOUT = 0, 1
ANY_ROW, PASS_ON = -1, -2


def get_size(fd: int) -> bytes:
    """Return the terminal's size as the kernel's struct winsize (rows, columns, and two unused pixel sizes)."""
    return fcntl.ioctl(fd, termios.TIOCGWINSZ, bytes(8))


def rows_of(size: bytes) -> int:
    """Return the rows of a struct winsize."""
    return int.from_bytes(size[:2], sys.byteorder)


def write_some(fd: int, data: bytearray) -> None:
    """Write what the descriptor (known to be writable) takes, and drop that much from data."""
    del data[: os.write(fd, data[:4096])]


def usable(size: bytes) -> bytes:
    """Return the size to start Claude with: this one, with more rows if it has too few. 0 is one that isn't known yet."""
    return MIN_ROWS.to_bytes(2, sys.byteorder) + size[2:] if 0 < rows_of(size) < USABLE_ROWS else size


def width_of(char: str) -> int:
    """Return how many columns the character takes."""
    if char.isascii():
        return 1
    if unicodedata.category(char) in {"Mn", "Me", "Cf"}:
        return 0
    return 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1


def text_of(line: Line) -> str:
    """Return the text of a line, without its colours."""
    return "".join(char for _, char in line).rstrip()


def paint_line(line: Line) -> bytes:
    """Return what draws this line, from its first column."""
    out = bytearray()
    style = PLAIN
    for cell_style, char in line:
        if cell_style != style:
            # Ending a link that there isn't would only make this longer.
            out += cell_style if NO_LINK not in cell_style or NO_LINK not in style else cell_style.removesuffix(NO_LINK)
            style = cell_style
        out += char.encode()
    if style != PLAIN:
        out += PLAIN if NO_LINK not in style else PLAIN.removesuffix(NO_LINK)
    return bytes(out)


def cut_line(line: Line, columns: int) -> Line:
    """Return as much of the line as fits."""
    used = 0
    for at, (_, char) in enumerate(line):
        used += sum(map(width_of, char))
        if used > columns:
            return line[:at]
    return line


def logged(line: Line) -> Logged:
    """Return the line as it is kept in the log."""
    return text_of(line), paint_line(line)


def overlap(before: list[str], lines: list[str]) -> int | None:
    """Return how many lines come before the ones that a redraw starts with, or None if it starts with other ones."""
    first = max(len(before) - MATCH_LINES, 0)
    for skip in range(max(len(lines) - MIN_MATCH, 0)):
        if not any(lines[skip : skip + MIN_MATCH]):
            continue
        best, found = MIN_MATCH - 1, None
        for start in range(first + skip, len(before)):
            if before[start] != lines[skip]:
                continue
            count = sum(1 for _ in itertools.takewhile(lambda pair: pair[0] == pair[1], zip(before[start:], lines[skip:], strict=False)))
            # The same lines can be there twice. The place that goes on the longest is the right one, or the last one.
            if count >= max(best, MIN_MATCH):
                best, found = count, start - skip
        if found is not None:
            return found
    return None


def overlap_wrapped(before: list[str], lines: list[str]) -> tuple[int, int] | None:
    """Return the same for lines that were wrapped in another width, by their letters alone.

    A redraw can start halfway a line that was wider before. So there is a second number: how many letters of the line
    after those come before the redraw too.

    Returns:
        Both numbers, or None if the redraw starts with other lines.

    """
    first = max(len(before) - MATCH_LINES, 0)
    text, ends = "", []
    for line in before[first:]:
        text += letters_of(line)
        ends.append(len(text))
    earlier = ""
    for line in lines:
        start = letters_of(line)[:WRAPPED_MATCH]
        if len(start) >= MIN_WRAPPED_MATCH and start in text:
            found = longest_match(text, "".join(map(letters_of, lines))[len(earlier) :], start)
            found = max(found - len(earlier), 0)
            place = bisect.bisect_right(ends, found)
            letters = found - (ends[place - 1] if place else 0)
            place += first
            if not letters:  # Empty lines have no letters to be found by.
                for _ in itertools.takewhile(operator.not_, lines):
                    place -= 1 if place and not before[place - 1] else 0
            return place, letters
        earlier += letters_of(line)
    return None


def longest_match(text: str, wanted: str, start: str) -> int:
    """Return where this start of what is wanted is in the text. If it is there more than once, the longest one counts."""
    places = [match.start() for match in re.finditer(f"(?={re.escape(start)})", text)]

    def length(place: int) -> int:
        """Return how far the text goes on as wanted from this place."""
        pairs = zip(text[place:], wanted, strict=False)
        return sum(1 for _ in itertools.takewhile(lambda pair: pair[0] == pair[1], pairs))

    return max(places, key=lambda place: (length(place), place))


def first_letters(line: Logged, count: int) -> Line:
    """Return the start of a line of the log, up to this many letters and digits."""
    screen = Screen(1, WIDEST)
    for token in TOKEN.finditer(line[1]):
        screen.follow(token)
    cells = screen.lines[0]
    for at, (_, char) in enumerate(cells):
        if not count:
            return cells[:at]
        count -= len(letters_of(char))
    return cells


def letters_of(text: str) -> str:
    """Return the letters and digits of a text."""
    return "".join(char for char in text if char.isalnum())


class Style:
    """The colours and the link that text is written with."""

    def __init__(self) -> None:
        """Start with the terminal's own colours."""
        self.parts: dict[str, str] = {}
        self.link = b""
        self.sequence = PLAIN

    def change(self, args: bytes) -> None:
        """Change it as the SGR sequence with these arguments does."""
        numbers = args.decode().split(";")
        while numbers:
            number = numbers.pop(0)
            code = number.split(":")[0].lstrip("0")
            if code in {"38", "48", "58"} and ":" not in number:
                size = {"5": 2, "2": 4}.get(numbers[0] if numbers else "", 0)
                number = ";".join([code, *numbers[:size]])
                del numbers[:size]
            if not code:
                self.parts.clear()
            elif code in STYLE_ENDS:
                for part in STYLE_ENDS[code]:
                    self.parts.pop(part, None)
            else:
                self.parts[STYLE_KINDS.get(code, "background" if code in BACKGROUNDS else "color")] = number
        self.update()

    def link_to(self, string: bytes) -> bool:
        """Change the link, if that is what this string does, and return whether it is."""
        if not string.startswith(b"\x1b]8;"):
            return False
        self.link = b"" if re.fullmatch(rb"\x1b\]8;[^;]*;(?:\x07|\x1b\\)", string) else string
        self.update()
        return True

    def update(self) -> None:
        """Make the sequence that sets all of it."""
        colors = ";".join(["0", *self.parts.values()]).encode()
        self.sequence = b"\x1b[" + colors + b"m" + (self.link or NO_LINK)


class Screen:
    """What Claude thinks is on its terminal: the cells of each row, and the cursor."""

    def __init__(self, rows: int, columns: int) -> None:
        """Start empty. A size that isn't known yet (Docker starts at 0x0) is taken as a tiny one."""
        self.rows, self.columns = max(rows, 1), max(columns, 2)
        self.row = self.column = 0
        self.saved = (0, 0)
        self.erased = False  # The scrollback was erased.
        self.used = 1  # How many rows it has used at most.
        self.style = Style()
        self.lines: list[Line] = [[] for _ in range(self.rows)]
        self.scrolled: list[Line] = []  # The lines that have left at the top, until they are taken from here.

    def content(self) -> list[Line]:
        """Return the rows down to the last one in use."""
        last = max([self.row, *(number for number, line in enumerate(self.lines) if text_of(line))])
        return self.lines[: last + 1]

    def follow(self, token: re.Match[bytes]) -> bool:
        """Do what a terminal does for this token. Return whether it draws: the rest has to reach the real one as it is."""
        if token["final"]:
            return self.follow_sequence(token["final"], token["args"])
        if token["text"]:
            self.write(token["text"].decode(errors="replace"))
        elif token["string"]:
            return self.style.link_to(token["string"])
        elif token["control"] == b"\r":
            self.column = 0
        elif token["control"] == b"\n":
            self.down()
        elif token["control"] == b"\b":
            self.column = max(self.column - 1, 0)
        elif token["control"] == b"\t":
            self.column = min((self.column // 8 + 1) * 8, self.columns - 1)
        elif token["escape"] == b"7":
            self.saved = (self.row, self.column)
        elif token["escape"] == b"8":
            self.row, self.column = min(self.saved[0], self.rows - 1), self.saved[1]
        else:
            return False
        return True

    def follow_sequence(self, final: bytes, args: bytes) -> bool:
        """Do what a terminal does for a control sequence. Return whether it draws."""
        if final == b"m" and not args.strip(b"0123456789;:"):
            self.style.change(args)
            return True
        if args.strip(b"0123456789;"):
            return False
        numbers = [int(number or 0) for number in args.split(b";")]
        if final in {b"J", b"K"}:
            self.erase(final, numbers[0])
            return True
        return self.move(final, max(numbers[0], 1), max(numbers[1], 1) if len(numbers) > 1 else 1)

    def move(self, final: bytes, count: int, second: int) -> bool:
        """Move the cursor for a control sequence with these numbers. Return whether it is one that moves it."""
        if final in {b"A", b"F"}:
            self.row = max(self.row - count, 0)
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
        style = self.style.sequence
        for char in text:
            width = width_of(char)
            if width == 0:
                self.combine(char)
                continue
            if self.column + width > self.columns:
                self.column = 0
                self.down()
            line = self.lines[self.row]
            line.extend([BLANK] * (self.column + width - len(line)))
            line[self.column : self.column + width] = [(style, char), (style, "")][:width]
            self.column += width

    def combine(self, char: str) -> None:
        """Add a character without a width of its own to the one before the cursor."""
        line = self.lines[self.row]
        at = min(self.column, len(line)) - 1
        while at > 0 and not line[at][1]:
            at -= 1
        if at >= 0:
            line[at] = (line[at][0], line[at][1] + char)

    def erase(self, final: bytes, how: int) -> None:
        """Erase the line (K) or the screen (J) from the cursor (0), up to it (1) or as a whole (2)."""
        line = self.lines[self.row]
        if final == b"J" and how in {0, 2}:
            self.lines[self.row + 1 :] = [[] for _ in range(self.rows - self.row - 1)]
        if final == b"J" and how in {1, 2}:
            self.lines[: self.row] = [[] for _ in range(self.row)]
        if final == b"J" and how == ERASE_SAVED:
            self.scrolled.clear()
            self.erased = True
        if how in {0, 2}:
            del line[self.column :]
        if how in {1, 2}:
            line[: self.column + 1] = [BLANK] * min(self.column + 1, len(line))

    def resize(self, rows: int) -> None:
        """Change the height. The caller fills up the rows that it has too few of."""
        self.rows = rows
        content = len(self.content())
        for _ in range(content - rows):
            self.scrolled.append(self.lines.pop(0))
            self.row = max(self.row - 1, 0)
        del self.lines[min(max(content, 0), rows) :]

    def put_back(self, line: Line) -> None:
        """Put a line back that had left at the top."""
        self.lines.insert(0, line)
        self.row += 1

    def down(self) -> None:
        """Move the cursor to the next row, which scrolls the screen at its last one."""
        if self.row < self.rows - 1:
            self.row += 1
            self.used = max(self.used, self.row + 1)
            return
        self.scrolled.append(self.lines.pop(0))
        self.lines.append([])


class Display:
    """The copy of what Claude has drawn, and what of it the real terminal shows."""

    def __init__(self, rows: int, columns: int) -> None:
        """Start with this size."""
        self.screen = Screen(rows, columns)
        self.log: collections.deque[Logged] = collections.deque(maxlen=LOG_LINES)  # What has left the screen.
        self.recent: collections.deque[Line] = collections.deque(maxlen=RECENT_LINES)  # The last of those, as cells.
        self.size = (rows, columns)  # Claude's size. The screen gets its width from Claude's next redraw.
        self.resized = False  # Claude hasn't redrawn for it yet, if it is going to.
        self.real = (rows, columns)  # The real terminal's.
        self.shown: list[Line | None] = []  # Its rows, while it is painted (None: not one of the screen's).
        self.top = 0  # Which of the screen's rows is at its top. Below 0, it still shows lines from the log above them.
        self.started = False  # Claude has written something.
        self.muted = False  # Nothing is drawn on the real terminal, as it is going to be written again.
        self.redrawn = False  # Claude has redrawn the screen for a new size.
        self.changed = False  # The copy has changed since its visible rows were drawn.
        self.lead = 0  # How many rows were used before Claude started.
        self.written = False  # The terminal was written again, so all that is on it is known.
        self.alternate = False  # Showing another program's full screen (an editor), which is only passed on.
        self.unfinished = b""

    def in_step(self) -> bool:
        """Return whether Claude's output can be passed on as it is."""
        return self.size == self.real

    def resize(self, rows: int, columns: int) -> None:
        """Take over Claude's new size. Claude doesn't always redraw for another height: it just goes on with it.

        It then thinks that the lines are back that had left the screen, so they are put back.
        """
        self.size = (rows, columns)
        self.resized = True
        self.redrawn = False
        screen = self.screen
        screen.resize(max(rows, 1))
        self.keep(self.take_scrolled())
        for _ in range(screen.rows - len(screen.lines)):
            if self.recent:
                self.log.pop()
                screen.put_back(self.recent.pop())
            else:
                screen.lines.append([])

    def keep(self, lines: list[Line]) -> None:
        """Add lines that have left the screen to the log."""
        self.log.extend(map(logged, lines))
        self.recent.extend(lines)

    def feed(self, data: bytes) -> bytes:
        """Return what to write to the terminal for this output."""
        self.started = self.started or bool(data)
        self.changed = True
        data = self.unfinished + data
        self.unfinished = b""
        out = bytearray()
        # Only a whole frame is worth painting, and a redraw has to be known as one before it is drawn.
        while (start := data.find(FRAME_START)) >= 0:
            out += self.draw(data[:start])
            end = data.find(FRAME_END, start)
            if end < 0:
                if len(data) - start > MAX_UNFINISHED_BYTES:
                    break
                self.unfinished = data[start:]
                return bytes(out)
            end += len(FRAME_END)
            frame, data = data[start:end], data[end:]
            start = None if self.alternate else self.redraw_start(frame)
            out += self.draw(frame) if start is None else self.redraw(frame, start)
        return bytes(out) + self.draw(data, more=True)

    def finish(self) -> bytes:
        """Return what is left to write when Claude has ended."""
        rest, self.unfinished = self.unfinished, b""
        out = self.draw(rest)
        return out + self.write_again() if self.muted or not self.in_step() else out

    def redraw_start(self, frame: bytes) -> int | None:
        """Return where in this frame a redraw of the whole screen starts to write, or None if it isn't one."""
        if HOME in frame:
            return frame.rfind(HOME) + len(HOME)
        cleared = CLEARED_ROWS.search(frame)
        return cleared.end() if cleared and int(cleared[1]) >= self.size[0] - 1 else None

    def redraw(self, frame: bytes, start: int) -> bytes:
        """Draw a redraw of the whole screen: as many of the last lines as fit, so some can be from the log."""
        old = self.screen
        resized, self.resized = self.resized, False
        self.screen = Screen(*self.size)
        self.screen.style = old.style
        passed = b"".join(token[0] for token in TOKEN.finditer(frame[:start]) if not Screen(1, 2).follow(token))
        passed += self.follow(frame[start:])
        self.screen.erased = self.screen.erased or ERASE_SCROLLBACK in frame[:start]
        content = [] if self.screen.erased else old.content()
        scrolled = self.take_scrolled()
        before = [*self.log, *map(logged, content)]
        lines = [text_of(line) for line in scrolled + self.screen.content()]
        texts = [text for text, _ in before]
        letters = 0
        if old.columns == self.size[1]:
            place = overlap(texts, lines)
        else:
            place, letters = overlap_wrapped(texts, lines) or (None, 0)
        if not resized:
            place = len(self.log) if place is None else place  # Something else, in the place of what was there.
            if place == len(self.log) and self.in_step() and self.top == 0:
                self.keep(scrolled)
                self.written = self.written or not self.muted  # It starts on the first row, whatever was there.
                return passed if self.muted else frame
        # If it is none of the lines that were there, all of them are kept: repeated text is better than missing text.
        self.log = collections.deque(before[:place], LOG_LINES)
        gone = 0 if place is None else len(before) - place
        recent = [*self.recent, *content]
        self.recent = collections.deque(recent[: max(len(recent) - gone, 0)], RECENT_LINES)
        if place is not None and letters:
            self.keep([first_letters(before[place], letters)])
        self.keep(scrolled)
        self.redrawn = self.muted = True
        return passed

    def draw(self, data: bytes, *, more: bool = False) -> bytes:
        """Draw output. What isn't all there yet is kept for later if there is more to come."""
        if more:
            cut = CUT_TOKEN.search(data)
            if cut and len(data) - cut.start() < MAX_UNFINISHED_BYTES:
                data, self.unfinished = data[: cut.start()], data[cut.start() :]
        out = bytearray()
        while data:
            switch = (LEAVE_ALTERNATE if self.alternate else ENTER_ALTERNATE).search(data)
            part, data = (data, b"") if switch is None else (data[: switch.end()], data[switch.end() :])
            out += part if self.alternate else self.draw_part(part)
            if switch:
                self.alternate = not self.alternate
        return bytes(out)

    def draw_part(self, data: bytes) -> bytes:
        """Draw output that is all for the screen with the scrollback."""
        passed = self.follow(data)
        erased = self.screen.erased
        scrolled = self.take_scrolled()
        self.keep(scrolled)
        if self.muted:
            return passed
        if self.in_step():
            return data
        if erased:
            self.redrawn = self.muted = True
            return passed
        painted = self.paint(scrolled)
        return passed.replace(FRAME_START, b"").replace(FRAME_END, b"") + FRAME_START + painted + FRAME_END

    def follow(self, data: bytes) -> bytes:
        """Draw output on the copy of the screen. Return what of it isn't drawing, and is for the terminal itself."""
        return b"".join(token[0] for token in TOKEN.finditer(data) if not self.screen.follow(token))

    def take_scrolled(self) -> list[Line]:
        """Return the lines that have left the screen at the top since the last time."""
        if self.screen.erased:
            self.screen.erased = False
            self.log.clear()
            self.recent.clear()
        lines, self.screen.scrolled = self.screen.scrolled, []
        return lines

    def cursor_row(self) -> int | None:
        """Return the row that the real terminal's cursor should be on, or None if nothing is drawn there now."""
        if self.muted or self.alternate:
            return None
        row = min(max(self.screen.row - self.top, 0), max(self.real[0] - 1, 0))
        if self.written or self.log:
            return row
        # What was there before Claude started isn't in the copy. It leaves as the rows below it get used.
        self.lead = min(self.lead, max(self.real[0] - self.screen.used, 0))
        return row + self.lead

    def preview(self, rows: int, columns: int) -> bytes:
        """Draw the end of the screen on a terminal that has this size for now."""
        self.changed = False
        content = self.screen.content()
        top = max(len(content) - rows, 0)
        out = bytearray(FRAME_START)
        for row in range(rows):
            line = content[top + row] if top + row < len(content) else []
            out += b"\x1b[%d;1H\x1b[0m\x1b[2K" % (row + 1) + paint_line(cut_line(line, columns))
        row = min(max(self.screen.row - top, 0), max(rows - 1, 0))
        return bytes(out) + b"\x1b[%d;%dH" % (row + 1, self.screen.column + 1) + FRAME_END

    def write_again(self) -> bytes:
        """Erase the real terminal and its scrollback, and write all of it from the copy."""
        self.muted = self.redrawn = self.resized = False
        self.written = True
        self.screen.columns = max(self.size[1], 2)
        rows = max(self.real[0], 1)
        # Once lines have left the screen it is full, and empty rows at its end count: Claude moves relative to them.
        content = self.screen.lines if self.log else self.screen.content()
        lines = [line for _, line in self.log] + [paint_line(line) for line in content]
        self.top = max(len(content) - rows, -len(self.log))
        self.shown = [list(content[at]) if 0 <= at < len(content) else None for at in range(self.top, self.top + rows)]
        return FRAME_START + ERASE_ALL + b"\r\n".join(lines) + self.cursor() + FRAME_END

    def paint(self, scrolled: list[Line]) -> bytes:
        """Show the end of the screen, which has more rows than the real terminal. These lines have just left it."""
        rows = max(self.real[0], 1)
        lines = scrolled + self.screen.content()
        last = max(self.top, len(lines) - rows)
        out = bytearray()
        while True:
            for row in range(rows):
                at = self.top + row
                line = lines[at] if 0 <= at < len(lines) else []
                if at >= 0 and line != self.shown[row]:
                    out += b"\x1b[%d;1H\x1b[0m\x1b[2K" % (row + 1) + paint_line(line)
                    self.shown[row] = list(line)
            if self.top == last:
                break
            step = min(last - self.top, rows)
            out += b"\x1b[%d;1H" % rows + b"\r\n" * step
            self.shown = self.shown[step:] + [None] * step
            self.top += step
        self.top -= len(scrolled)
        return bytes(out) + self.cursor()

    def cursor(self) -> bytes:
        """Return what puts the real terminal's cursor, and its colours, where Claude has them."""
        row = min(max(self.screen.row - self.top, 0), max(self.real[0] - 1, 0))
        return b"\x1b[%d;%dH" % (row + 1, self.screen.column + 1) + self.screen.style.sequence


class Relay:
    """Passes everything on between the real terminal and Claude's, and decides when its size changes."""

    def __init__(self, child: int, master: int) -> None:
        """Start with the size the real terminal has now."""
        self.child = child
        self.master = master
        self.seen = get_size(STDIN)  # The real terminal's size, at the last look.
        self.size = usable(self.seen)  # The size Claude has.
        self.display = Display(*struct.unpack("HH", self.size[:4]))
        # When self.seen counts as settled, or None when it has been dealt with. At first if it is too small to start in.
        self.settle_at = time.monotonic() if self.size != self.seen else None
        self.display.muted = self.settle_at is not None
        self.typing = False  # A key was pressed at a size below MIN_ROWS.
        self.redraw_by: float | None = None  # Until when to wait for Claude's redraw.
        self.rewrite = False  # The terminal is to be written again.
        self.erased_until: float | None = None  # When the terminal is written again, as it has been erased.
        self.preview_at = 0.0  # When the visible rows may be drawn next, while it is being resized.
        # The answers to come: the row that is expected, ANY_ROW, or PASS_ON if it was Claude who asked.
        self.questions: collections.deque[int] = collections.deque()
        self.answered = False  # There was an answer.
        self.surprises = 0  # How many answers in a row were another row than expected.
        self.quiet_at: float | None = None  # When Claude gets a smaller height, if it writes nothing until then.
        self.to_terminal = bytearray()
        self.to_child = bytearray()
        self.status: int | None = None

    def too_small(self) -> bool:
        """Return whether Claude's output waits for more rows than there are."""
        return 0 < rows_of(self.seen) < (USABLE_ROWS if self.typing else MIN_ROWS)

    def check_times(self) -> None:
        """Look at the real terminal's size, and do what its time has come for."""
        size = get_size(STDIN)
        now = time.monotonic()
        if size != self.seen:
            self.seen = size
            self.typing = False
            self.start_settling(now)
        if self.redraw_by is not None and (self.display.redrawn or self.display.alternate or now >= self.redraw_by):
            self.redraw_by = None
            self.rewrite = True
        if self.can_settle() and self.settle_at is not None and now >= self.settle_at:
            self.settle_at = None
            self.settle()
        self.check_writing(now)
        if self.redraw_by is None and self.quiet_at is not None and (now >= self.quiet_at or self.display.alternate):
            self.quiet_at = None
            self.resize(self.seen)

    def can_settle(self) -> bool:
        """Return whether Claude can get the size of the terminal once that stays the same."""
        return self.redraw_by is None and not self.too_small()

    def start_settling(self, now: float) -> None:
        """Write nothing but previews until the terminal has kept its size for a while."""
        self.settle_at = now + SETTLE_SECONDS
        self.quiet_at = self.erased_until = None
        self.rewrite = False
        self.display.muted = True
        self.display.changed = True
        self.questions = collections.deque(PASS_ON if row == PASS_ON else ANY_ROW for row in self.questions)

    def check_writing(self, now: float) -> None:
        """Erase the terminal and write it again when it is time to, and draw its visible rows before that."""
        display = self.display
        if display.alternate:
            return
        if self.settle_at is not None or self.redraw_by is not None:
            if display.started and display.changed and now >= self.preview_at and not self.to_terminal:
                self.preview_at = now + PREVIEW_SECONDS
                self.to_terminal += display.preview(*struct.unpack("HH", self.seen[:4]))
            return
        if self.erased_until is not None:
            if now >= self.erased_until:
                self.erased_until = None
                self.to_terminal += display.write_again()
        elif display.redrawn or self.rewrite:
            self.rewrite = False
            self.erased_until = now + ERASED_SECONDS
            self.to_terminal += ERASE_ALL + display.preview(*display.real)

    def ask(self) -> None:
        """Ask the terminal where its cursor is, if that is known here."""
        row = self.display.cursor_row()
        # What was there before Claude is only known once the first answer is there.
        most = MAX_QUESTIONS if self.answered else 1
        if row is not None and len(self.questions) < most and self.surprises < MAX_SURPRISES:
            self.questions.append(row)
            self.to_terminal += CURSOR_QUERY

    def take_answers(self, data: bytes) -> bytes:
        """Return what was typed without the terminal's answers. Another row than expected counts as a resize."""
        out = bytearray()
        end = 0
        for reply in CURSOR_REPLY.finditer(data):
            if not self.questions:
                break
            row = self.questions.popleft()
            out += data[end : reply.start()] + (reply[0] if row == PASS_ON else b"")
            end = reply.end()
            if row in {ANY_ROW, PASS_ON}:
                continue
            if not self.answered:
                self.answered = True
                self.display.lead = int(reply[1]) - 1 - row
                continue
            self.surprises = 0 if row == int(reply[1]) - 1 else self.surprises + 1
            if self.surprises:
                self.start_settling(time.monotonic())
        return bytes(out) + data[end:]

    def settle(self) -> None:
        """Give Claude the size that the terminal has settled at, and have the terminal written again."""
        self.display.real = struct.unpack("HH", self.seen[:4])
        size = self.seen
        if self.display.started and not self.display.alternate and rows_of(self.seen) < rows_of(self.size):
            size = self.size[:2] + self.seen[2:]
            self.quiet_at = time.monotonic() + QUIET_SECONDS
        if not self.display.started:
            # There is nothing to put right, and what the launcher has written stays.
            self.display = Display(*self.display.real)
            self.resize(size)
            self.redraw_by = None
        elif size == self.size:
            self.rewrite = True
        else:
            self.resize(size)

    def resize(self, size: bytes) -> None:
        """Give Claude this size, and write the terminal again once it has redrawn for it."""
        if size == self.size:
            return
        wait = REDRAW_SECONDS if size[2:4] == self.size[2:4] else REDRAW_WIDTH_SECONDS
        self.size = size
        self.display.resize(*struct.unpack("HH", size[:4]))
        self.display.muted = True
        self.redraw_by = time.monotonic() + wait
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, size)  # Sends Claude its SIGWINCH too.

    def timeout(self) -> float | None:
        """Return how long to wait for anything to read or write, or None if there is nothing to do by itself."""
        now = time.monotonic()
        times = [self.redraw_by, self.erased_until if not self.display.alternate else None]
        if self.redraw_by is None:
            times.append(self.quiet_at)
        if self.can_settle() or (self.settle_at is not None and self.settle_at > now):
            times.append(self.settle_at)
        previewing = self.settle_at is not None or self.redraw_by is not None
        if previewing and self.display.started and self.display.changed and not self.display.alternate:
            times.append(None if self.to_terminal else self.preview_at)
        times = [at for at in times if at is not None]
        return max(min(times) - now, 0) if times else None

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
        if data:
            self.ask()
        out = self.display.feed(data)
        self.to_terminal += out
        self.questions.extend([PASS_ON] * out.count(CURSOR_QUERY))
        if self.quiet_at is not None:
            self.quiet_at = time.monotonic() + QUIET_SECONDS
        return bool(data)

    def read_terminal(self) -> bool:
        """Read what was typed. False once the terminal is closed."""
        data = os.read(STDIN, 65536)
        if not data:
            return False
        data = self.take_answers(data)
        self.to_child += data
        if self.settle_at is not None and TERMINAL_REPORT.sub(b"", data):
            self.typing = True
        return True

    def run(self, wakeup: int) -> int:
        """Relay until Claude has ended, and return its exit code. The wakeup descriptor is readable after a signal."""
        stdin_open = child_open = True
        while child_open and self.status is None:
            readers = [wakeup]
            if stdin_open and len(self.to_child) < MAX_PENDING_BYTES:
                readers.append(STDIN)
            if len(self.to_terminal) < MAX_PENDING_BYTES:
                readers.append(self.master)
            writers = [self.master] if self.to_child else []
            if self.to_terminal:
                writers.append(STDOUT)
            readable, writable, _ = select.select(readers, writers, [], self.timeout())

            if wakeup in readable:
                os.read(wakeup, 4096)
                self.reap()
            if STDIN in readable:
                stdin_open = self.read_terminal()
            # Before reading more output, so that what is drawn after a resize isn't passed on.
            self.check_times()
            if self.master in readable:
                child_open = self.read_child()
                self.check_writing(time.monotonic())
            if self.master in writable:
                write_some(self.master, self.to_child)
            if STDOUT in writable and self.to_terminal:
                write_some(STDOUT, self.to_terminal)

        self.finish(child_open=child_open)
        while self.status is None:
            pid, status = os.waitpid(-1, 0)
            if pid == self.child:
                self.status = os.waitstatus_to_exitcode(status)
        return self.status if self.status >= 0 else 128 - self.status

    def finish(self, *, child_open: bool) -> None:
        """Write Claude's last output (the terminal modes it resets, the "resume with" hint)."""
        # A process that it left behind may keep the terminal open, so only what is there already is read.
        while child_open and select.select([self.master], [], [], 0)[0]:
            child_open = self.read_child()
        self.display.real = struct.unpack("HH", get_size(STDIN)[:4])
        self.to_terminal += self.display.finish()
        while self.to_terminal:
            select.select([], [STDOUT], [])
            write_some(STDOUT, self.to_terminal)
        end = time.monotonic() + LAST_ANSWER_SECONDS
        while self.questions and select.select([STDIN], [], [], max(end - time.monotonic(), 0))[0]:
            data = os.read(STDIN, 65536)
            if not data:
                break
            self.take_answers(data)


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
    fcntl.ioctl(slave, termios.TIOCSWINSZ, usable(get_size(STDIN)))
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
