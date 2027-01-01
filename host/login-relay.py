#!/usr/bin/env python3
"""login-relay: Claude's browser sign-in (/login), from the sandbox, in the host's browser. Runs on the HOST.

On the host, Claude signs in by opening the browser at the sign-in page, with a redirect to a server of its
own on http://localhost:<port>/callback: the browser brings the code back by itself. In the sandbox there is
no browser, so Claude falls back to a link to open by hand and a code to paste back. This makes it the same
as on the host, in two halves:

  - in the sandbox, BROWSER is image/final/open-browser.sh, which writes the URL Claude wants opened into
    <request directory>/ (mounted read-write at /opt/ai-sandbox/login);
  - here, each URL that is Claude Code's own sign-in (CLIENT_IDS, AUTHORIZE_URLS, a localhost callback) is
    opened in the host's browser, after this listens on that callback port on the host's loopback. The
    browser's /callback request is passed on to Claude's server in the container with `docker exec` (it is
    on the container's own loopback, and a running container can't publish another port), and the browser
    is sent where Claude sends it (a sign-in page of Anthropic's) or shown a page of this script's own.

The sandbox only ever gets the sign-in pages opened: any other URL is refused, so the fallback (the link and
the pasted code) is what it gets instead. The request directory is the one thing read here that the sandbox
writes: each file is read without following a link, at most MAX_REQUEST bytes, and deleted. Nothing the
sandbox sends reaches the browser but the sign-in URL and a redirect to an Anthropic page.

No dependencies.

  login-relay.py <request directory> <container's cidfile> <parent pid>
                                                  relays until the parent (sandbox.sh) is gone
"""
import contextlib
import http.server
import os
import re
import shutil
import signal
import socket
import stat
import subprocess  # ruff: ignore[suspicious-subprocess-import] only for `docker exec`, in Relay.forward()
import sys
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

POLL_SECONDS = 0.5  # how often the request directory is looked at
WAIT_SECONDS = 15 * 60  # how long a callback port stays open for the browser to come back
OPEN_GAP_SECONDS = 3  # the least time between two browser opens, so a loop can't flood it with tabs
MAX_REQUEST = 8192  # bytes: a sign-in URL is well under 1 KiB
REQUEST_NAME = re.compile(r"^open\.[A-Za-z0-9]{1,32}$")

# Claude Code's OAuth client, and the pages it signs in at (a Claude subscription, or the Console). Pinned:
# with any client id, the sandbox could have the host's browser authorize some other application of
# Anthropic's for it. If a Claude release changes these, its sign-in is refused here and falls back to the
# link and the pasted code, until they are added.
CLIENT_IDS = {"9d1c250a-e61b-44d9-88ed-5944d1962f5e"}
AUTHORIZE_URLS = {
    "https://claude.com/cai/oauth/authorize",
    "https://claude.ai/oauth/authorize",
    "https://platform.claude.com/oauth/authorize",
    "https://console.anthropic.com/oauth/authorize",
}
# Where the browser may be redirected once Claude has the code: its "signed in" pages.
REDIRECT_HOSTS = {"claude.com", "claude.ai", "platform.claude.com", "console.anthropic.com"}
# What the browser's callback query may hold (OAuth's code and state are URL-safe); anything else is refused.
SAFE_QUERY = re.compile(r"^[A-Za-z0-9._~%&=+-]{1,4096}$")
UNPRIVILEGED_PORTS = range(1024, 65536)
REDIRECTS = range(300, 400)  # the HTTP statuses


def log(message: str) -> None:
    """Write a line to the terminal the sandbox was launched in."""
    sys.stderr.write(f"[sandbox] login: {message}\n")
    sys.stderr.flush()


def callback_port(url: str) -> int | None:
    """Return the localhost port of a sign-in URL of Claude Code's own, else None."""
    try:
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parts.query, strict_parsing=True)
    except ValueError:
        return None
    if f"{parts.scheme}://{parts.netloc}{parts.path}" not in AUTHORIZE_URLS or parts.fragment:
        return None
    if query.get("client_id") not in [[client] for client in CLIENT_IDS]:
        return None
    redirect = query.get("redirect_uri") or [""]
    match = re.fullmatch(r"http://localhost:([0-9]{4,5})/callback", redirect[0]) if len(redirect) == 1 else None
    if match is None or int(match.group(1)) not in UNPRIVILEGED_PORTS:
        return None
    return int(match.group(1))


class Callback(http.server.BaseHTTPRequestHandler):
    """The browser's return to http://localhost:<port>/callback, passed on to Claude in the container."""

    server: "Server"
    server_version = "ai-sandbox-login-relay"

    def log_message(self, *_: object) -> None:
        """Log no requests: the terminal is Claude's."""

    def page(self, status: int, text: str) -> None:
        """Answer with a page of this script's own."""
        body = (
            "<!DOCTYPE html><meta charset='utf-8'><title>Claude Code sign-in</title>"
            f"<p style='font:16px sans-serif;margin:3em'>{text}</p>"
        ).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Pass the sign-in's callback on to Claude, and refuse any other request."""
        relay = self.server.relay
        path, _, query = self.path.partition("?")
        port = self.server.server_address[1]
        # The Host check keeps out a page of another site that has its name resolve to 127.0.0.1.
        if path != "/callback" or self.headers.get("Host") not in {f"localhost:{port}", f"127.0.0.1:{port}"}:
            self.page(404, "Not found.")
            return
        if not SAFE_QUERY.match(query):
            self.page(400, "This sign-in can't be passed to the sandbox.")
            return
        status, location = relay.forward(port, query)
        if status is None:
            self.page(502, "The sandbox didn't answer. Sign in again with <b>/login</b> in the sandbox.")
        elif status in REDIRECTS and urllib.parse.urlsplit(location).scheme == "https" and \
                urllib.parse.urlsplit(location).hostname in REDIRECT_HOSTS:
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            # Claude answers a failed sign-in with a 200 too ("Sign-in was canceled or failed"), and a good one
            # with a redirect: only that says it worked, and its text is not passed on.
            self.page(200, "The sign-in went back to Claude in the sandbox: its terminal says whether it worked.")
        if status is not None:
            relay.done(port)  # Claude has answered, and stopped listening


class Server(http.server.ThreadingHTTPServer):
    """Listens on the host's loopback for the browser's return."""

    daemon_threads = True

    def __init__(self, family: socket.AddressFamily, port: int, relay: "Relay") -> None:
        """Listen on the port, with IPv4's or IPv6's loopback address."""
        self.address_family = family
        self.relay = relay
        super().__init__(("::1" if family == socket.AF_INET6 else "127.0.0.1", port), Callback)


class Relay:
    """Opens the sign-ins that the sandbox asks for, and passes their callbacks back to it."""

    def __init__(self, requests: str, cidfile: str, parent: int) -> None:
        """Start with no port open."""
        self.requests, self.cidfile, self.parent = requests, cidfile, parent
        self.lock = threading.Lock()
        self.listening: dict[int, tuple[list[Server], float]] = {}  # port -> (servers, deadline)
        self.last_open = 0.0

    def container(self) -> str | None:
        """Return the container's id, or None when it hasn't started."""
        try:
            cid = Path(self.cidfile).read_text(encoding="ascii").strip()
        except OSError:
            return None
        return cid if re.fullmatch(r"[0-9a-f]{12,64}", cid) else None

    def forward(self, port: int, query: str) -> tuple[int | None, str]:
        """Return (status, Location) of Claude's answer to the callback in the container; (None, "") when none."""
        cid = self.container()
        if cid is None:
            return None, ""
        try:
            # No shell, and the query has been checked against SAFE_QUERY. The docker on the PATH, as in sandbox.sh.
            result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
                ["docker", "exec", "-u", "dev", cid, "curl", "-sS", "-o", "/dev/null", "--max-time", "20",  # ruff: ignore[start-process-with-partial-path]
                 "-w", "%{http_code} %{redirect_url}", f"http://localhost:{port}/callback?{query}"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            code, _, location = result.stdout.strip().partition(" ")
            return (int(code) if code.isdigit() and code != "000" else None), location
        except (OSError, subprocess.SubprocessError, ValueError):
            return None, ""

    def listen(self, port: int) -> bool:
        """Listen on the host's loopback at the port, IPv4 and (where there is one) IPv6.

        Returns:
            Whether it is listening.

        """
        servers = []
        for family in (socket.AF_INET, socket.AF_INET6):
            with contextlib.suppress(OSError):  # no IPv6 loopback, or the port taken there
                servers.append(Server(family, port, self))
        if not any(server.address_family == socket.AF_INET for server in servers):
            for server in servers:
                server.server_close()
            return False
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        with self.lock:
            self.listening[port] = (servers, time.monotonic() + WAIT_SECONDS)
        return True

    def done(self, port: int, *, now: bool = False) -> None:
        """Stop listening on the port: after the callback (a moment later, so the reply goes out), or now."""
        with self.lock:
            servers, _ = self.listening.pop(port, ([], 0))

        def close() -> None:
            for server in servers:
                server.shutdown()
                server.server_close()

        if now:
            close()
        else:
            threading.Timer(1, close).start()

    def read_request(self, name: str) -> str | None:
        """Return the URL in a request file, which is deleted; None for anything that isn't a small regular file."""
        path = Path(self.requests, name)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            fd = None
        try:
            if fd is None or not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            data = os.read(fd, MAX_REQUEST + 1)
        except OSError:
            return None
        finally:
            if fd is not None:
                os.close(fd)
            with contextlib.suppress(OSError):
                path.unlink()
        if len(data) > MAX_REQUEST:
            return None
        return data.decode("utf-8", "replace").strip()

    def open(self, url: str) -> None:
        """Open a sign-in of Claude Code's own in the browser, once its callback port is listened on."""
        port = callback_port(url)
        if port is None:
            log("refused to open a URL that isn't Claude Code's sign-in - use the link Claude shows")
            return
        if time.monotonic() - self.last_open < OPEN_GAP_SECONDS:
            log("refused a second sign-in so soon after the last one")
            return
        if port in self.listening:
            self.done(port, now=True)
        if not self.listen(port):
            log(f"port {port} is taken on this host - use the link Claude shows, and paste the code")
            return
        self.last_open = time.monotonic()
        try:
            opened = webbrowser.open(url)
        except webbrowser.Error:
            opened = False
        if not opened:
            self.done(port, now=True)
            log("no browser to open on this host - use the link Claude shows, and paste the code")

    def run(self) -> None:
        """Look for requests, and close the ports nobody came back to, until the launcher is gone."""
        while True:
            if os.getppid() != self.parent:  # sandbox.sh was killed before its teardown could stop this
                raise SystemExit(0)
            try:
                names = sorted(path.name for path in Path(self.requests).iterdir())
            except OSError:
                names = []
            for name in names:
                url = self.read_request(name) if REQUEST_NAME.match(name) else None
                if url is not None:
                    self.open(url)
            now = time.monotonic()
            for port in [port for port, (_, deadline) in list(self.listening.items()) if deadline < now]:
                self.done(port, now=True)
            time.sleep(POLL_SECONDS)


def main() -> None:
    """Relay until the parent is gone, and remove the request directory."""
    match sys.argv[1:]:
        case [requests, cidfile, parent]:
            pass
        case _:
            raise SystemExit(__doc__)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # a Ctrl+C in the terminal is for the sandbox
    try:
        Relay(requests, cidfile, int(parent)).run()
    finally:
        shutil.rmtree(requests, ignore_errors=True)  # removes links in it, never what they point at


if __name__ == "__main__":
    main()
