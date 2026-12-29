"""Serves the monitor page, and what the receivers find, to browsers on this computer or nearby."""

import gzip
import ipaddress
import json
import os
import socket
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from linkmonitor.live import CENTRES

PAGE = os.path.join(os.path.dirname(__file__), "page")
FILES = {"/": ("index.html", "text/html"), "/monitor.js": ("monitor.js", "text/javascript"), "/monitor.css": ("monitor.css", "text/css")}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows would let a second monitor take the same port, and then both seem to work
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, store, move=None):
        """`move(receiver, band)` puts a receiver on another band."""
        self.store, self.move = store, move
        super().__init__(address, Handler)

    def handle_error(self, request, address):
        pass        # a browser that closes a page in the middle of an answer is no error


def ours(host):
    """True if a page may have been asked for under this name.

    Any website could point a name of its own at this computer, and read the answers. It cannot do so
    with a bare address or with this computer's own name.
    """
    try:
        name = urlsplit("//" + (host or "")).hostname or ""
        ipaddress.ip_address(name)
        return True
    except ValueError:
        own = socket.gethostname().lower()
        return name in ("localhost", own, own.split(".")[0], own.split(".")[0] + ".local")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def do_GET(self):
        if not ours(self.headers.get("Host")):
            return self._send(HTTPStatus.FORBIDDEN)
        url = urlsplit(self.path)
        if url.path in FILES:
            name, kind = FILES[url.path]
            with open(os.path.join(PAGE, name), "rb") as f:
                return self._send(HTTPStatus.OK, f.read(), kind + "; charset=utf-8")
        ask = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path == "/live.json":
                text = self.server.store.since(ask.get("run"), int(ask.get("since", -1)))
                return self._send(HTTPStatus.OK, text.encode(), "application/json")
            parts = url.path.split("/")
            if len(parts) == 5 and parts[1] == "live" and parts[2] in CENTRES and parts[3] in ("fine", "middle", "coarse"):
                rows = self.server.store.tile(parts[2], parts[3], int(parts[4]), max(0, int(ask.get("from", 0))))
                return self._send(HTTPStatus.OK, rows, "application/octet-stream")
        except ValueError:
            return self._send(HTTPStatus.BAD_REQUEST)
        self._send(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(length, 1000))
        # only a page of ours, on this computer, may change anything
        origin = self.headers.get("Origin")
        here = ipaddress.ip_address(self.client_address[0]).is_loopback and ours(self.headers.get("Host"))
        if not here or origin is None or urlsplit(origin).netloc != self.headers.get("Host"):
            return self._send(HTTPStatus.FORBIDDEN)
        try:
            ask = json.loads(body)
            if self.path != "/receiver" or self.server.move is None or not self.server.move(int(ask["receiver"]), ask["band"]):
                return self._send(HTTPStatus.BAD_REQUEST)
        except (ValueError, KeyError, TypeError):
            return self._send(HTTPStatus.BAD_REQUEST)
        self._send(HTTPStatus.NO_CONTENT)

    def _send(self, status, body=b"", kind="text/plain"):
        self.send_response(status)
        if len(body) > 20000 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body, 1)
            self.send_header("Content-Encoding", "gzip")
        if status != HTTPStatus.NO_CONTENT:
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass
