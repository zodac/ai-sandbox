#!/usr/bin/env python3
"""Run the container's first session, and keep the container up until the last Claude session has ended.

Usage: sandbox-supervisor.py <command> [argument...]

Why: this is the container's PID 1 (launch.sh execs it), and when PID 1 ends the kernel kills everything
else in the container at once. Were the first session PID 1 itself, ending it would cut off a second one
(`sandbox.sh claude`) in the middle of its work, maybe while it writes ~/.claude's login files. So:
  - when the first session ends, this waits for the joined ones, and exits after the last;
  - when the container is told to stop (`docker stop`: the first session's tab was closed, or Stop), it
    passes that on to EVERY session and gives them time to end by themselves.
The first tab can't be closed without stopping the container, as its launcher also runs the relays to the
host's IDE and browser, and the checks at teardown.

A joined session is found by the pid session.sh leaves in SESSION_FILES. A shell opened with `attach` is
not waited for.
"""

import contextlib
import os
import signal
import sys
import time
from pathlib import Path

SESSION_DIR = Path("/tmp")  # ruff: ignore[hardcoded-temp-file] where session.sh writes them; the container's own
SESSION_FILES = "sandbox-join-*.pid"
# Less than the 10 seconds `docker stop -t 10` gives before it kills everything (sandbox.sh).
GRACE_SECONDS = 8
POLL_SECONDS = 0.5

STOP = {signal.SIGTERM, signal.SIGHUP}
KEYS = {signal.SIGINT, signal.SIGQUIT}
WATCHED = STOP | KEYS | {signal.SIGCHLD}


def is_joined_session(pid: int) -> bool:
    """Return whether the pid is still a process `docker exec` started: those alone have no parent in here."""
    try:
        # The fields after the command's name, which is in brackets and may hold anything.
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        state, parent = text.rpartition(")")[2].split()[:2]
    except (OSError, ValueError):
        return False
    return parent == "0" and state not in "ZX"


def joined_sessions() -> set[int]:
    """Return the pids of the joined sessions that are still running."""
    pids = set()
    for path in SESSION_DIR.glob(SESSION_FILES):
        try:
            pid = int(path.read_text(encoding="ascii"))
        except (OSError, ValueError):
            continue
        if pid != os.getpid() and is_joined_session(pid):
            pids.add(pid)
    return pids


def send(pid: int, number: int) -> None:
    """Send the process a signal, if it is still there."""
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, number)


class Supervisor:
    """The container's PID 1, once it has started the first session."""

    def __init__(self, child: int) -> None:
        """Watch over the first session, whose pid is child."""
        self.child = child
        self.status: int | None = None

    def reap(self) -> None:
        """Collect ended children: the first session, and every orphan in the container."""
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
                    send(pid, signal.SIGCONT)
            elif pid == self.child:
                self.status = os.waitstatus_to_exitcode(status)

    def run(self) -> int:
        """Wait until the last session has ended, or the container is stopped. Return the first session's exit code."""
        deadline = None  # Set once the container is stopping.
        announced = False
        while True:
            self.reap()
            if self.status is not None:
                sessions = joined_sessions()
                if not sessions:
                    break
                if deadline is None and not announced:
                    announced = True
                    sys.stderr.write(
                        f"\r\n[sandbox] this session has ended. The sandbox stays up for {len(sessions)} other"
                        " Claude session(s), and stops after the last.\r\n"
                        "[sandbox] keep this tab open until then: closing it ends them too.\r\n",
                    )
                    sys.stderr.flush()
            if deadline is not None and time.monotonic() >= deadline:
                break

            # Only the joined sessions need polling: the first one's end is a SIGCHLD.
            waiting = self.status is not None or deadline is not None
            received = signal.sigtimedwait(WATCHED, POLL_SECONDS if waiting else 3600)
            if received is None:
                continue
            number = received.si_signo
            if number in STOP and deadline is None:
                deadline = time.monotonic() + GRACE_SECONDS
                for pid in joined_sessions():
                    send(pid, signal.SIGTERM)
                if self.status is None:
                    send(self.child, number)
            elif number in KEYS and self.status is None and not os.isatty(0):
                # On a terminal the key press reached the session already, as it is in the same process group.
                send(self.child, number)
        if self.status is None:
            return 128 + signal.SIGTERM
        return self.status if self.status >= 0 else 128 - self.status


def main() -> int:
    """Start the first session, and supervise it. Return the exit code for the container."""
    command = sys.argv[1:]
    if not command:
        sys.stderr.write("usage: sandbox-supervisor.py <command> [argument...]\n")
        return 2
    # Blocked, so that they queue up for sigtimedwait() rather than interrupt anything.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, WATCHED)
    child = os.fork()
    if child == 0:
        # Python ignores these two, which the session would inherit.
        for number in (signal.SIGPIPE, signal.SIGXFSZ):
            signal.signal(number, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        try:
            os.execvp(command[0], command)  # ruff: ignore[start-process-with-no-shell] the command is run as it was given
        except OSError as error:
            sys.stderr.write(f"{command[0]}: {error.strerror}\n")
            os._exit(127)
    return Supervisor(child).run()


if __name__ == "__main__":
    sys.exit(main())
