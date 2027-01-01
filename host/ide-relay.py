#!/usr/bin/env python3
"""ide-relay: what is selected in the host's IDE, for the Claude in the sandbox. Runs on the HOST.

The IDE plugin (IntelliJ's; VS Code's speaks the same protocol) tells Claude Code which file is open and
which lines are selected, over a websocket on the host's loopback, guarded by a token in ~/.claude/ide. The
sandbox gets neither the token nor a route to that port: a client that has both can also CALL the IDE (open
files, show diffs, reformat). Instead this script is the plugin's client. It listens to it and writes the
latest selection to <state directory>/state.json, which the sandbox mounts READ-ONLY, and
image/final/ide-bridge.mjs passes it to Claude in there. So it only ever goes one way: nothing here reads
anything the sandbox can write, and all it sends the IDE is the protocol's greeting and its ping replies.

Only files inside the project are passed on (symlinks resolved, so a link in the project to a file outside
it doesn't count): the sandbox has those already. Any other file clears the selection.

No dependencies: the websocket client is the small part of RFC 6455 this needs.

  ide-relay.py --check <project>                  prints the name of the IDE that has the project open
  ide-relay.py <project> <path in the sandbox> <state directory> <parent pid>
                                                  relays until the parent (sandbox.sh) is gone
"""
import base64
import contextlib
import json
import os
import shutil
import signal
import socket
import struct
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

RETRY_SECONDS = 3  # between looks for the IDE, when it is closed or restarting
TICK_SECONDS = 1  # how often a quiet connection checks that the launcher is still there
MAX_MESSAGE = 16 * 1024 * 1024  # a larger selection is not worth relaying: the connection is dropped

# The websocket protocol's numbers (RFC 6455, section 5.2): what a frame is, and how its length is written. A length
# up to MAX_LENGTH_7 is in the head itself; LENGTH_16 and LENGTH_64 there say that it follows, in 2 or 8 bytes.
CONTINUATION, TEXT, CLOSE, PING, PONG = 0, 1, 8, 9, 10
MAX_LENGTH_7, LENGTH_16, LENGTH_64 = 125, 126, 127
MAX_LENGTH_16 = 65535
HEAD, HEAD_16, HEAD_64 = 2, 4, 10  # the head's size with each, in bytes

CLOSED = "the IDE closed the connection"
TOO_LARGE = "a message too large to relay"
REFUSED = "the IDE refused the connection"


def lock_files() -> list[str]:
    """Return the IDEs' lock files, newest first: <port>.lock in ~/.claude/ide (and $CLAUDE_CONFIG_DIR/ide)."""
    dirs = [Path("~/.claude/ide").expanduser()]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        dirs.append(Path(os.environ["CLAUDE_CONFIG_DIR"], "ide"))
    found = []
    for directory in dirs:
        with contextlib.suppress(OSError):  # no such directory, or a lock file went as it was being read
            found += [(e.stat().st_mtime, e.path) for e in os.scandir(directory) if e.name.endswith(".lock")]
    return [path for _, path in sorted(found, reverse=True)]


def alive(pid: int) -> bool:
    """Return whether the process is running, whoever it belongs to."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        pass
    return True


def find_ide(project: str) -> tuple[int, str, str] | None:
    """Return (port, token, name) of the IDE that has the project, or a directory above it, open; else None."""
    best = None
    for path in lock_files():
        try:
            port = int(Path(path).stem)
            lock = json.loads(Path(path).read_text(encoding="utf-8"))
            folders = [os.path.realpath(folder) for folder in lock.get("workspaceFolders") or []]
            if lock.get("transport") != "ws" or lock.get("runningInWindows") or not alive(int(lock["pid"])):
                continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        for folder in folders:
            if os.path.commonpath([folder, project]) != folder:
                continue
            # The closest directory wins, then the IDE whose terminal this is, then the newest.
            rank = (len(folder), str(port) == os.environ.get("CLAUDE_CODE_SSE_PORT"))
            if best is None or rank > best[0]:
                best = (rank, (port, lock.get("authToken") or "", str(lock.get("ideName") or "IDE")))
    return best[1] if best else None


class WebSocket:
    """A connection to the IDE's plugin, as its client."""

    def __init__(self, port: int, token: str) -> None:
        """Connect, and greet the plugin with its token."""
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buffer = b""
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: mcp\r\n"
                f"X-Claude-Code-Ide-Authorization: {token}\r\n\r\n"
            ).encode(),
        )
        while b"\r\n\r\n" not in self.buffer:
            self._fill()
        head, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0] + b" ":
            raise ConnectionError(REFUSED)
        self.sock.settimeout(TICK_SECONDS)

    def _fill(self) -> None:
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError(CLOSED)
        self.buffer += data

    def send(self, payload: bytes, opcode: int = TEXT) -> None:
        """Send one message, in one frame."""
        mask = os.urandom(4)
        size = len(payload)
        if size <= MAX_LENGTH_7:
            head = struct.pack("!BB", 0x80 | opcode, 0x80 | size)
        elif size <= MAX_LENGTH_16:
            head = struct.pack("!BBH", 0x80 | opcode, 0x80 | LENGTH_16, size)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 0x80 | LENGTH_64, size)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _frame(self) -> tuple[int, int, bytes] | None:
        """Take one whole frame off the buffer, or None when it isn't all there yet."""
        data = self.buffer
        if len(data) < HEAD:
            return None
        size, at = data[1] & 0x7F, HEAD
        if size == LENGTH_16:
            if len(data) < HEAD_16:
                return None
            size, at = struct.unpack("!H", data[HEAD:HEAD_16])[0], HEAD_16
        elif size == LENGTH_64:
            if len(data) < HEAD_64:
                return None
            size, at = struct.unpack("!Q", data[HEAD:HEAD_64])[0], HEAD_64
        if size > MAX_MESSAGE:
            raise ConnectionError(TOO_LARGE)
        if len(data) < at + size:
            return None
        self.buffer = data[at + size :]
        return data[0] & 0x80, data[0] & 0x0F, data[at : at + size]

    def messages(self) -> Iterator[bytes | None]:
        """Yield each text message, and None about every TICK_SECONDS without one."""
        parts = b""
        while True:
            frame = self._frame()
            if frame is None:
                try:
                    self._fill()
                except TimeoutError:
                    yield None
                continue
            final, opcode, payload = frame
            if opcode == CLOSE:
                raise ConnectionError(CLOSED)
            if opcode == PING:
                self.send(payload, opcode=PONG)
            elif opcode in {CONTINUATION, TEXT}:
                parts += payload
                if len(parts) > MAX_MESSAGE:
                    raise ConnectionError(TOO_LARGE)
                if final:
                    yield parts
                    parts = b""

    def close(self) -> None:
        """Close the connection, if it is still open."""
        with contextlib.suppress(OSError):
            self.sock.close()


class Relay:
    """What the IDE last said, kept in the state file the sandbox reads."""

    def __init__(self, project: str, sandbox_path: str, state_dir: str, parent: int) -> None:
        """Start with nothing selected."""
        self.project, self.sandbox_path = project, sandbox_path
        self.state_dir, self.parent = state_dir, parent
        self.selection: dict[str, Any] | None = None
        self.mention: dict[str, Any] | None = None
        self.mentions = 0
        self.write()

    def write(self) -> None:
        """Replace state.json in one step, so the sandbox never reads half of one."""
        temporary = Path(self.state_dir, "state.json.tmp")
        state = {"selection": self.selection, "mention": self.mention, "mentions": self.mentions}
        temporary.write_text(json.dumps(state), encoding="utf-8")
        temporary.replace(Path(self.state_dir, "state.json"))

    def in_sandbox(self, path: object) -> str | None:
        """Return the file's path in the sandbox, or None when it isn't in the project."""
        if not isinstance(path, str) or not Path(path).is_absolute():
            return None
        real = os.path.realpath(path)
        if os.path.commonpath([real, self.project]) != self.project or real == self.project:
            return None
        return str(Path(self.sandbox_path, os.path.relpath(real, self.project)))

    def select(self, params: dict[str, Any]) -> None:
        """Keep what is selected now, or that nothing is, and nothing of a file outside the project."""
        path = self.in_sandbox(params.get("filePath"))
        selection = None
        if path is not None:
            selection = {"selection": params.get("selection"), "text": params.get("text") or "", "filePath": path}
        if selection != self.selection:
            self.selection = selection
            self.write()

    def mentioned(self, params: dict[str, Any]) -> None:
        """Keep the lines sent to Claude from the IDE, unless their file is outside the project."""
        path = self.in_sandbox(params.get("filePath"))
        if path is None:
            return
        self.mentions += 1
        self.mention = {**params, "filePath": path}
        self.write()

    def check_parent(self) -> None:
        """End this script once the launcher is gone."""
        if os.getppid() != self.parent:  # sandbox.sh was killed before its teardown could stop this
            raise SystemExit(0)

    def session(self, port: int, token: str) -> None:
        """Listen to one IDE until it closes the connection."""
        with contextlib.closing(WebSocket(port, token)) as ws:

            def send(**message: object) -> None:
                ws.send(json.dumps({"jsonrpc": "2.0", **message}).encode())

            send(
                id=1,
                method="initialize",
                params={
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "ai-sandbox-ide-relay", "version": "1.0.0"},
                },
            )
            for raw in ws.messages():
                self.check_parent()
                if raw is None:
                    continue
                message = json.loads(raw)
                method, params = message.get("method"), message.get("params") or {}
                if message.get("id") == 1 and "result" in message:
                    send(method="notifications/initialized")
                    # The pid is the launcher's, as it is what runs in the IDE's terminal tab: the plugin uses
                    # it to find that tab (to focus it, and to hand it the Escape key).
                    send(method="ide_connected", params={"pid": self.parent})
                elif method == "selection_changed":
                    self.select(params)
                elif method == "at_mentioned":
                    self.mentioned(params)
                elif method == "ping":
                    send(id=message["id"], result={})

    def run(self) -> None:
        """Listen to the IDE that has the project open, whenever there is one."""
        while True:
            self.check_parent()
            ide = find_ide(self.project)
            if ide is not None:
                # The IDE closed, restarted, or sent what this doesn't understand: look again.
                with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
                    self.session(ide[0], ide[1])
                self.select({})
            time.sleep(RETRY_SECONDS)


def check(project: str) -> None:
    """Print the name of the IDE that has the project open, or fail when none has."""
    ide = find_ide(os.path.realpath(project))
    if ide is None:
        raise SystemExit(1)
    sys.stdout.write("".join(char for char in ide[2] if char.isprintable())[:80] + "\n")


def relay(project: str, sandbox_path: str, state_dir: str, parent: int) -> None:
    """Relay until the parent is gone, and remove the state directory."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # a Ctrl+C in the terminal is for the sandbox
    try:
        Relay(os.path.realpath(project), sandbox_path, state_dir, parent).run()
    finally:
        shutil.rmtree(state_dir, ignore_errors=True)


def main() -> None:
    """Do what the arguments ask for."""
    match sys.argv[1:]:
        case ["--check", project]:
            check(project)
        case [project, sandbox_path, state_dir, parent]:
            relay(project, sandbox_path, state_dir, int(parent))
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
