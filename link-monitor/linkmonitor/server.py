"""Serves the monitor page, and what the receivers find, to browsers on this computer or nearby."""

import gzip
import ipaddress
import json
import os
import socket
import sqlite3
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from linkmonitor.live import CENTRES, SCALES
from linkmonitor.logs import listing

PAGE = os.path.join(os.path.dirname(__file__), "page")
FILES = {"/": ("index.html", "text/html"), "/monitor.js": ("monitor.js", "text/javascript"), "/monitor.css": ("monitor.css", "text/css")}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows would let a second monitor take the same port, and then both seem to work
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, store, move=None, book=None, reviews=None):
        """`move(receiver, band)` puts a receiver on another band. `book` keeps the log, and `reviews` joins old ones."""
        self.store, self.move, self.book, self.reviews = store, move, book, reviews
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
            parts, levels = url.path.split("/")[1:], [level for level, _, _ in SCALES]
            if len(parts) == 4 and parts[0] == "live" and parts[1] in CENTRES and parts[2] in levels:
                rows = self.server.store.tile(parts[1], parts[2], int(parts[3]), max(0, int(ask.get("from", 0))))
                return self._send(HTTPStatus.OK, rows, "application/octet-stream")
            if self.server.reviews and url.path == "/logs.json":
                logs = [{k: v for k, v in x.items() if k != "numbers"} for x in listing(self.server.reviews.folder)]
                return self._json({"folder": self.server.reviews.folder if self._here() else None, "logs": logs,
                                   "current": self.server.book and self.server.book.current.name})
            if self.server.reviews and url.path == "/review.json":
                if self.server.book:
                    self.server.book.save_now()         # so that it reaches up to this moment
                return self._json(self.server.reviews.begin(self._asked_for(ask)))
            review = self.server.reviews and len(parts) == 5 and parts[0] == "review" and self.server.reviews.get(parts[1])
            if review and parts[2] in review.bands and int(parts[4]) >= 0:
                if parts[3] == "minute":
                    return self._json(review.minute(parts[2], int(parts[4])))
                if parts[3] in levels:
                    return self._send(HTTPStatus.OK, review.tile(parts[2], parts[3], int(parts[4])), "application/octet-stream")
        except ValueError:
            return self._send(HTTPStatus.BAD_REQUEST)
        except (OSError, sqlite3.Error):
            return self._send(HTTPStatus.NOT_FOUND)     # the log has been moved or deleted, or a review was closed meanwhile
        self._send(HTTPStatus.NOT_FOUND)

    def _asked_for(self, ask):
        """The names of the logs that a review is of: some, or all of a day."""
        if "day" in ask:
            return [x["id"] for x in listing(self.server.reviews.folder) if x["day"] == ask["day"]]
        return ask.get("logs", "").split(",")

    def _json(self, x):
        self._send(HTTPStatus.OK, json.dumps(x, separators=(",", ":")).encode(), "application/json")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(length, 1000))
        # only a page of ours, on this computer, may change anything
        origin = self.headers.get("Origin")
        if not self._here() or origin is None or urlsplit(origin).netloc != self.headers.get("Host"):
            return self._send(HTTPStatus.FORBIDDEN)
        try:
            if not self._obey(json.loads(body)):
                return self._send(HTTPStatus.BAD_REQUEST)
        except (ValueError, KeyError, TypeError):
            return self._send(HTTPStatus.BAD_REQUEST)
        self._send(HTTPStatus.NO_CONTENT)

    def _here(self):
        return ipaddress.ip_address(self.client_address[0]).is_loopback and ours(self.headers.get("Host"))

    def _obey(self, ask):
        """Do what the page asks. False if that makes no sense."""
        server = self.server
        if self.path == "/receiver" and server.move:
            return server.move(int(ask["receiver"]), ask["band"])
        if self.path == "/mark":
            server.store.mark(float(ask["t"]))
            return True
        if self.path == "/log" and server.book:
            if "every" not in ask:
                server.book.new()
                return True
            every = float(ask["every"])
            if every == 0 or 1 <= every <= 1440:
                server.book.set_every(every)
                return True
        return False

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
