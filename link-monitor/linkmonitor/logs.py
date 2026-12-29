"""Keeps what is heard on disk, as one log after another, and joins logs to look back over a day.

A log is one SQLite file, so it stays whole if the power goes. A new one begins every hour or when asked.
Nothing falls between two logs, and links keep their names, so that joined logs are the same as one long log.
"""

import json
import os
import re
import shutil
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict
from datetime import datetime, timezone

import numpy as np

from linkmonitor.live import SCALES, SILENT, STEP
from linkmonitor.packets import BINS

SUFFIX, VERSION = ".rflog", 1
NAME = re.compile(r"\d{4}-\d\d-\d\d \d\d-\d\d-\d\d UTC(?: \d+)?\.rflog")
TILES = {level: (step * STEP, tile) for level, step, tile in SCALES}


def pack(x):
    return zlib.compress(json.dumps(x, separators=(",", ":")).encode(), 6)


def unpack(data):
    return json.loads(zlib.decompress(data))


class LogFile:
    """One log on disk. Its times count from the start of the program that wrote it, as `about` says."""

    def __init__(self, path, about=None):
        """Opens a log, or begins one if `about` is given."""
        self.path, self.about = path, about
        self.db = sqlite3.connect("file:%s?mode=%s" % (_quoted(path), "rw" if about is None else "rwc"), uri=True, timeout=10, check_same_thread=False)
        self.lock = threading.Lock()
        if about is None:
            try:
                self.about = json.loads(self.db.execute("SELECT data FROM about").fetchone()[0])
                if self.about["version"] > VERSION:
                    raise ValueError("%s was written by a newer version of the monitor" % path)
            except Exception:
                self.db.close()
                raise
            return
        self.db.executescript("""
            PRAGMA synchronous = NORMAL;
            CREATE TABLE about (one INTEGER PRIMARY KEY CHECK (one = 1), data TEXT);
            CREATE TABLE tile (band TEXT, level TEXT, number INTEGER, data BLOB, PRIMARY KEY (band, level, number));
            CREATE TABLE minute (band TEXT, number INTEGER, data BLOB, PRIMARY KEY (band, number));
            CREATE TABLE link (band TEXT, number INTEGER, data TEXT, PRIMARY KEY (band, number));
            CREATE TABLE event (band TEXT, data TEXT);
        """)
        self.save({}, about)

    def save(self, bands, about, marks=()):
        with self.lock, self.db:
            for band, x in bands.items():
                self.db.executemany("REPLACE INTO tile VALUES (?, ?, ?, ?)", [(band, *t) for t in x["tiles"]])
                self.db.executemany("REPLACE INTO minute VALUES (?, ?, ?)", [(band, n, pack(m)) for n, m in x["minutes"].items()])
                # these are few, and any of them may have changed
                self.db.execute("DELETE FROM link WHERE band = ?", (band,))
                self.db.executemany("INSERT INTO link VALUES (?, ?, ?)", [(band, l["number"], json.dumps(l)) for l in x["links"]])
                self.db.execute("DELETE FROM event WHERE band = ?", (band,))
                self.db.executemany("INSERT INTO event VALUES (?, ?)", [(band, json.dumps(e)) for e in x["events"]])
            if marks:
                self.db.execute("DELETE FROM event WHERE band = ''")
                self.db.executemany("INSERT INTO event VALUES ('', ?)", [(json.dumps(e),) for e in marks])
            self.db.execute("REPLACE INTO about VALUES (1, ?)", (json.dumps(about),))
        self.about = about

    def links(self, band):
        return [json.loads(x) for x, in self._all("SELECT data FROM link WHERE band = ? ORDER BY number", band)]

    def events(self, band):
        return [json.loads(x) for x, in self._all("SELECT data FROM event WHERE band = ? ORDER BY rowid", band)]

    def minute(self, band, number):
        found = self._all("SELECT data FROM minute WHERE band = ? AND number = ?", band, number)
        return unpack(found[0][0]) if found else {"packets": [], "states": []}

    def tile(self, band, level, number):
        found = self._all("SELECT data FROM tile WHERE band = ? AND level = ? AND number = ?", band, level, number)
        return zlib.decompress(found[0][0]) if found else b""

    def _all(self, *query):
        with self.lock:
            return self.db.execute(query[0], query[1:]).fetchall()

    def close(self):
        with self.lock:
            self.db.close()


def _quoted(path):
    path = os.path.abspath(path).replace(os.sep, "/").replace("%", "%25").replace("?", "%3f").replace("#", "%23")
    return path if path.startswith("/") else "/" + path         # C:/ becomes /C:/


class LogBook:
    """Writes what a store learns to the log of the hour, and begins a new one when it is time."""

    EVERY = 60.0            # minutes after which a new log begins by itself
    FLUSH = 10.0            # seconds between writes: what a power cut can cost
    PARTIAL = 60.0          # the same for tiles of the waterfall that are still growing
    LATE = 200.0            # seconds for which a log may still change after it ended: see Follower.KEEP
    LOW, FULL = 1e9, 2e8    # bytes free on the disk, below which the finer waterfall is left out, and then everything

    def __init__(self, store, folder, every=None):
        os.makedirs(folder, exist_ok=True)
        self.store, self.folder = store, folder
        self.lock = threading.RLock()
        self.every = self._settings().get("every", self.EVERY) if every is None else every
        self.current, self.ending = None, []        # logs that have ended, but may still change
        self.partial_at, self.problem = 0.0, None
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    # ---- settings that outlast the program ----
    def _settings(self):
        try:
            with open(os.path.join(self.folder, "settings.json"), encoding="utf-8") as f:
                every = float(json.load(f)["every"])
                return {"every": every} if every >= 0 else {}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def set_every(self, minutes):
        """Begin a new log this often, or never if 0."""
        with self.lock:
            self.every = minutes
            try:
                with open(os.path.join(self.folder, "settings.json"), "w", encoding="utf-8") as f:
                    json.dump({"every": minutes}, f)
            except OSError:
                pass            # it holds until the program stops
            self._say()

    # ---- the life of a log ----
    def start(self):
        with self.lock:
            self._begin(0.0)
        self.thread.start()

    def _run(self):
        while not self.stopped.wait(1.0):
            try:
                self.tick()
            except Exception as e:      # whatever it is, the next hours must still be saved
                with self.lock:
                    self.problem = "The log cannot be saved: %r" % e
                    self._say()

    def tick(self):
        """Write what is new, if it is time, and begin a new log if that is due."""
        with self.lock:
            now = self.store.clock()
            if self.every and now >= self.current.since + self.every * 60:
                self.new()
            elif now >= self.flushed + self.FLUSH:
                self._flush(now >= self.partial_at + self.PARTIAL)
            if self.ending and now >= self.ending[0].until + self.LATE:
                self._flush(True)
                self._finish(self.ending.pop(0))
                self.store.forget_before(min(x.since for x in self.ending + [self.current]))

    def new(self):
        """End the log at this moment and begin the next one."""
        with self.lock:
            now = self.current.until = self.store.clock()
            self._flush(True)
            self.ending.append(self.current)
            self._begin(now)

    def stop(self):
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(5)
        with self.lock:
            self.current.until = self.store.clock()
            self._flush(True)
            for log in self.ending + [self.current]:
                self._finish(log)
            self.ending = []

    def _begin(self, since):
        self.current = _Open(since)
        self.flushed = since
        self.store.begin_log(since)
        self._say()

    @staticmethod
    def _finish(log):
        """This log can no longer change."""
        try:
            if log.file:
                log.file.save({}, dict(log.file.about, closed=True))
                log.file.close()
        except sqlite3.Error:
            pass                # it is as good as it was

    def _say(self):
        nexts = self.current.since + self.every * 60 if self.every else None
        self.store.keeping = {"every": self.every, "next": nexts, "problem": self.problem}

    # ---- writing ----
    def save_now(self):
        with self.lock:
            self._flush(True)

    def _flush(self, partial):
        now = self.flushed = self.store.clock()
        if partial:
            self.partial_at = now
        try:
            free = shutil.disk_usage(self.folder).free
        except OSError:
            free = float("inf")
        problem = None
        logs = self.ending + [self.current]
        with self.store.changed:
            for name, band in self.store.bands.items():
                for log in logs:
                    mine = log.pending.setdefault(name, (set(), set()))
                    mine[0].update(band.minutes)
                    mine[1].update((level, i) for level, tiles in band.tiles.items() for i in tiles.done)
                band.minutes = set()
                for tiles in band.tiles.values():
                    tiles.done = set()
            taken = [(log, self._collect(log, partial)) for log in logs]
            marks = list(self.store.marks)
        for log, bands in taken:
            until = min(now, log.until)
            if free < self.FULL:
                problem = "The disk is full, so nothing more is being saved"
                break
            if free < self.LOW:
                problem = "The disk is nearly full, so the waterfall is saved without its finest detail"
                for x in bands.values():
                    x["tiles"] = [t for t in x["tiles"] if t[0] not in ("fine", "middle")]
            if not any(x["minutes"] or x["tiles"] for x in bands.values()) and not log.file:
                continue        # nothing has been received yet, so there is nothing to keep
            try:
                self._write(log, bands, [m for m in marks if log.since <= m["t"] < log.until], until)
            except (sqlite3.Error, OSError) as e:
                problem = "The log cannot be saved: %s" % e
        if problem != self.problem:
            self.problem = problem
            self._say()

    def _write(self, log, bands, marks, until):
        for x in bands.values():
            # this takes a while, so it waits until the store is free again
            x["tiles"] = [(level, i, data if packed else zlib.compress(data, 6)) for level, i, (data, packed) in x["tiles"]]
        about = {"version": VERSION, "run": self.store.run, "start": self.store.start, "from": log.since, "to": until,
                 "simulated": self.store.simulated, "closed": False, "bands": {n: x["about"] for n, x in bands.items()},
                 "names": {n: x["names"] for n, x in bands.items()}, "numbers": {n: x["numbers"] for n, x in bands.items()}, "links": sum(len(x["links"]) for x in bands.values())}
        if log.file is None:
            log.name = free_name(self.folder, self.store.start + log.since)
            log.file = LogFile(os.path.join(self.folder, log.name), about)
        log.file.save(bands, about, marks)
        for name in bands:
            log.pending[name][0].clear()
            log.pending[name][1].clear()

    def _collect(self, log, partial):
        """What has to be written about each band. The store must be locked."""
        out = {}
        for name, band in self.store.bands.items():
            minutes, tiles = log.pending[name]
            wanted = {m: {"packets": [], "states": []} for m in minutes if (m + 1) * 60 > log.since and m * 60 < log.until}
            if wanted:
                early, least, most = (min(wanted) * 60 - 5), log.since * 1e4, log.until * 1e4
                for p in reversed(band.packets):        # roughly in order of time
                    if p[1] < early * 1e4:
                        break
                    if least <= p[1] < most and p[1] // 600000 in wanted:
                        wanted[p[1] // 600000]["packets"].append(p[1:])
                for s in reversed(band.states):
                    if s[0] < early:
                        break
                    if log.since <= s[0] < log.until and int(s[0] // 60) in wanted:
                        wanted[int(s[0] // 60)]["states"].append(s)
                for m in wanted.values():
                    m["packets"].sort(key=lambda p: p[0])
                    m["states"].sort(key=lambda s: s[0])
            # every row belongs to the log in which it began
            rows = []
            for level, i in tiles | ({(level, i) for level, t in band.tiles.items() for i in t.open} if partial else set()):
                step, size = TILES[level]
                a, b = -int(-log.since // step), min(1e15, log.until / step)
                if i * size < b and (i + 1) * size > a:
                    data = self._tile(band.tiles[level], i, a - i * size, b - i * size)
                    if data[1] or data[0].count(0) < len(data[0]):
                        rows.append((level, i, data))
            links = []
            for link in band.links.values():
                if link["first"] < log.until and (link["active"] or link["last"] >= log.since):
                    spells = [[max(a, log.since), min(b, log.until)] for a, b in band.spells.get(link["number"], ()) if b > log.since and a < log.until]
                    links.append(dict(link, last=min(link["last"], log.until), spells=spells))
            out[name] = {"about": band.about, "numbers": band.numbers, "names": dict(band.names), "minutes": wanted, "tiles": rows, "links": links,
                         "events": [e for e in band.events if log.since <= e["raised"] < log.until]}
        return out

    @staticmethod
    def _tile(tiles, i, a, b):
        """Rows `a` to `b` of a tile, the others dark, and if that is packed already."""
        if a <= 0 and b >= tiles.tile and i in tiles.packed:
            return tiles.packed[i], True
        rows = tiles.read(i)
        a, b = max(0, int(a)), int(-(-b // 1))
        return bytes(min(a * BINS, len(rows))) + rows[a * BINS:b * BINS], False

    def carry(self):
        """How many links there have been today, by band, so that names go on after the program was started again."""
        today, numbers = _day(time.time()), {}
        for log in listing(self.folder):
            if log["day"] == today:
                for band, x in log["numbers"].items():
                    if x and x[0] >= numbers.get(band, [0])[0]:
                        numbers[band] = x
        return numbers


class _Open:
    """A log that is still being written."""

    def __init__(self, since):
        self.since, self.until = since, float("inf")
        self.file, self.name = None, None
        self.pending = {}       # band: (minutes, tiles) that are not on disk yet


def _day(when):
    return datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%d")


def free_name(folder, when):
    base = datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%d %H-%M-%S UTC")
    name, n = base + SUFFIX, 2
    while os.path.exists(os.path.join(folder, name)):
        name, n = "%s %d%s" % (base, n, SUFFIX), n + 1
    return name


_seen = {}


def listing(folder):
    """The logs in a folder, earliest first."""
    out = []
    for name in os.listdir(folder):
        if not NAME.fullmatch(name):
            continue
        path = os.path.join(folder, name)
        try:
            stat = os.stat(path)
            key = stat.st_mtime_ns, stat.st_size
            if _seen.get(path, (None,))[0] != key:
                log = LogFile(path)
                log.close()
                _seen[path] = key, log.about
            about = _seen[path][1]
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            continue            # not one of ours, or damaged
        out.append({"id": name, "from": about["start"] + about["from"], "to": about["start"] + about["to"], "day": _day(about["start"] + about["from"]),
                    "links": about["links"], "bands": sorted(about["bands"]), "size": stat.st_size, "closed": about["closed"],
                    "simulated": about["simulated"], "numbers": about["numbers"]})
    return sorted(out, key=lambda x: x["from"])


class Review:
    """Some logs, joined into one. Its times count from the beginning of the first one."""

    def __init__(self, folder, names):
        self.logs = []
        try:
            for name in dict.fromkeys(names):
                if not NAME.fullmatch(name):
                    raise ValueError(name)
                self.logs.append(LogFile(os.path.join(folder, name)))
            if not self.logs:
                raise ValueError("no logs")
        except Exception:
            self.close()
            raise
        begins = lambda x: x.about["start"] + x.about["from"]
        self.logs.sort(key=begins)
        self.start = begins(self.logs[0])
        for log in self.logs:
            # what to add to a time in this log
            log.shift = log.about["start"] - self.start
        self.seconds = max(x.about["to"] + x.shift for x in self.logs)
        self.numbers = {}               # (band, run, number in that run): number here
        self.bands = {band: self._band(band) for band in sorted({b for x in self.logs for b in x.about["bands"]})}

    def close(self):
        for log in self.logs:
            log.close()

    def about(self):
        marks, until = [], None
        for x in self.logs:
            begins = x.about["from"] + x.shift
            if until is not None and begins > until + 2:
                marks.append({"kind": "break", "t": round(until, 3), "raised": round(begins, 3), "seconds": round(begins - until, 1)})
            until = max(until or 0, x.about["to"] + x.shift)
            marks += [dict(e, t=round(e["t"] + x.shift, 3), raised=round(e["raised"] + x.shift, 3)) for e in x.events("")]
        return {"start": self.start, "seconds": round(self.seconds, 3), "simulated": any(x.about["simulated"] for x in self.logs), "marks": marks,
                "logs": [{"id": os.path.basename(x.path), "from": round(x.about["from"] + x.shift, 3), "to": round(x.about["to"] + x.shift, 3)} for x in self.logs],
                "bands": self.bands}

    def _band(self, band):
        links, events, names, known = {}, [], {}, {}
        for log in self.logs:
            if band not in log.about["bands"]:
                continue
            run, s, about = log.about["run"], log.shift, log.about["bands"][band]
            for link in log.links(band):
                here = self._number(band, run, link, links, names, known)
                self._join(links, here, names[here], run, _shifted(link, s))
            of = lambda n: self._told(band, run, n, log.about["names"][band].get(str(n), "Link %d" % n), names)
            for e in log.events(band):
                e = dict(e, t=round(e["t"] + s, 3), raised=round(e["raised"] + s, 3))
                for key in ("link", "into", "was"):
                    if e.get(key) is not None:
                        e[key] = of(e[key])
                for key in ("links", "like"):
                    if e.get(key):
                        e[key] = [of(n) for n in e[key]]
                events.append(e)
        for link in links.values():
            packets, low, high = zip(*link.pop("runs").values())
            link.update(packets=sum(packets), low=min(low), high=max(high))
            link["like"] = link["like"] and [self.numbers.get((band, link["run"], n), n) for n in link["like"]]
            del link["run"]
        return {"about": about, "links": [links[n] for n in sorted(links)], "names": names, "events": sorted(events, key=lambda e: e["raised"])}

    def _number(self, band, run, link, links, names, known):
        """The number that a link has here: its own, unless a link of another run has that already."""
        key = band, run, link["number"]
        if key in self.numbers:
            return self.numbers[key]
        # a registered ID is proof that it is one and the same, whatever it was called later
        proof = link["team"] and (link["code"], link["idLabel"] or link["network"], link["team"])
        # but two links of one run are never one, even if they clash on one ID
        here = next((n for n in known.get(proof, ()) if (run, n) not in known), None) if proof else None
        if here is None:
            here = self._name(link["number"], link["name"], names)
            if proof:
                known.setdefault(proof, []).append(here)
        known[run, here] = True
        self.numbers[key] = here
        return here

    def _told(self, band, run, number, name, names):
        """The number here of a link that an event speaks of. It may have been one that was then matched to another."""
        key = band, run, number
        if key not in self.numbers:
            self.numbers[key] = self._name(number, name, names)
        return self.numbers[key]

    @staticmethod
    def _name(number, name, names):
        here = number if number not in names else max(names) + 1
        full, n = name, 2
        while full in names.values():
            full, n = "%s (%d)" % (name, n), n + 1
        names[here] = full
        return here

    @staticmethod
    def _join(links, here, name, run, link):
        """Add what one log knows about a link to what the earlier ones did."""
        old = links.get(here)
        # what a run learnt last about these takes the place of what it knew before
        link.update(number=here, name=name, run=run, runs={run: (link["packets"], link["low"], link["high"])})
        if old:
            link["runs"] = dict(old["runs"], **link["runs"])
            for key in ("first", "found"):
                link[key] = min(link[key], old[key])
            for key in ("identified", "suspected"):
                link[key] = min((x for x in (link[key], old[key]) if x is not None), default=None)
            for key in ("network", "team", "idLabel", "like", "sure"):
                link[key] = old[key] if link[key] is None else link[key]
            spells = []
            for a, b in sorted(old["spells"] + link["spells"]):
                if spells and a <= spells[-1][1] + SILENT:
                    spells[-1][1] = max(b, spells[-1][1])
                else:
                    spells.append([a, b])
            link["spells"] = spells
        links[here] = link

    def tile(self, band, level, number):
        """A tile as if all had been one log. Empty if nothing was saved: a coarser one may have been."""
        step, size = TILES[level]
        out, found = np.zeros((size, BINS), np.uint8), False
        for log in self.logs:
            # each log of another run is moved by less than half a row, which nobody can see at this zoom
            by = round(log.shift / step)
            first, a, b = number * size - by, int(log.about["from"] / step) - 1, int(log.about["to"] / step) + 1
            if band not in log.about["bands"] or first > b or first + size < a:
                continue
            for i in range(max(0, first) // size, (first + size - 1) // size + 1):
                rows = np.frombuffer(log.tile(band, level, i), np.uint8).reshape(-1, BINS)
                at = i * size - first
                c, d = max(0, at), min(size, at + len(rows))
                if c < d:
                    np.maximum(out[c:d], rows[c - at:d - at], out=out[c:d])
                    found = True
        return out.tobytes() if found else b""

    def minute(self, band, number):
        """The packets and states of one minute, as if all had been one log."""
        packets, states = [], []
        for log in self.logs:
            if band not in log.about["bands"]:
                continue
            s, run = log.shift, log.about["run"]
            a, b, by = number * 60 - s, number * 60 + 60 - s, round(s * 1e4)
            if b <= log.about["from"] - 1 or a >= log.about["to"] + 1:
                continue
            of = lambda n: n if n < 1 else self.numbers.get((band, run, n), -1)
            for m in range(int(a // 60), int(b // 60) + 1):
                if m < 0:
                    continue
                found = log.minute(band, m)
                packets += [[p[0] + by, *p[1:-1], of(p[-1])] for p in found["packets"] if number * 600000 <= p[0] + by < (number + 1) * 600000]
                states += [[round(t + s, 2), rise, [[of(n), db, rate] for n, db, rate in heard]] for t, rise, heard in found["states"] if a <= t < b]
        return {"packets": sorted(packets, key=lambda p: p[0]), "states": sorted(states, key=lambda x: x[0])}


def _shifted(link, s):
    out = dict(link, spells=[[round(a + s, 2), round(b + s, 2)] for a, b in link["spells"]])
    for key in ("first", "found", "last", "identified", "suspected"):
        if out[key] is not None:
            out[key] = round(out[key] + s, 4)
    return out


class Reviews:
    """The reviews that pages are looking at. Opening one again gives the same."""

    MOST = 6

    def __init__(self, folder):
        self.folder, self.lock = folder, threading.Lock()
        self.open, self.count = OrderedDict(), 0

    def begin(self, names):
        review = Review(self.folder, names)
        with self.lock:
            self.count += 1
            key = "%x-%d" % (int(time.time()), self.count)
            self.open[key] = review
            while len(self.open) > self.MOST:
                self.open.popitem(last=False)[1].close()
        return dict(review.about(), key=key)

    def get(self, key):
        with self.lock:
            review = self.open.get(key)
            if review:
                self.open.move_to_end(key)
            return review

    def close(self):
        with self.lock:
            while self.open:
                self.open.popitem()[1].close()
