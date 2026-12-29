"""Follows receivers as they run: a process for each one, and a store of what they found lately."""

import json
import multiprocessing
import signal
import threading
import time
import zlib
from collections import deque

import numpy as np

from linkmonitor.history import COUNTS_PER_DB, LEVELS, Waterfall
from linkmonitor.monitor import Monitor
from linkmonitor.packets import AVERAGE, BINS
from linkmonitor.receiver import ReceiverError
from linkmonitor.recording import describe, event, packet, state

# what an RTL-SDR can listen to: the middle of the view for each band
CENTRES, RATE = {"433": 433920000, "868": 866500000}, 2400000
BLOCK = 0.25            # seconds of signal looked at together
STEP = BINS * AVERAGE / RATE
TILE = 2048             # rows of the waterfall that the page asks for at once


class LiveWaterfall(Waterfall):
    """Collects the new rows of each zoom level, numbered from the moment the program started."""

    def __init__(self):
        super().__init__(STEP)
        self.base, self.out = 0, []     # spectra before those in `rest`, and rows to send: (level, first row, rows)
        self.next = dict.fromkeys((name for name, _, _ in LEVELS), 0)

    def keep(self, name, rows):
        self.out.append((name, self.next[name], rows.tobytes()))
        self.next[name] += len(rows)

    def add(self, power):
        self.base += len(power)
        super().add(power)

    def skip(self, rows):
        most = LEVELS[-1][1]
        if len(self.rest) + rows >= most:
            if len(self.rest):
                super().add(np.zeros((most - len(self.rest), BINS), np.float32))
            whole = (self.base + rows) // most * most
            self.next = {name: whole // step for name, step, _ in LEVELS}
            self.rest = np.zeros((self.base + rows - whole, BINS), np.float32)
        else:
            self.rest = np.concatenate((self.rest, np.zeros((rows, BINS), np.float32)))
        self.base += rows


class Follower:
    """One band as heard by one receiver, and what has changed since it was last asked."""

    KEEP = 180.0        # seconds in which a packet may still turn out to belong to another link

    def __init__(self, band, teams=()):
        self.band, self.centre = band, CENTRES[band]
        self.waterfall = LiveWaterfall()
        self.monitor = Monitor(self.centre, RATE, self.waterfall, teams=teams, keep=self.KEEP)
        self.count, self.recent = 0, deque()        # packets so far, and the latest as [packet, number, link told]
        self.told, self.names = {}, {}
        self.ended = {}         # links that are off the air, once that has been told: they stay as they are

    def catch_up(self, now):
        """Leave a gap from the last sample to `now`."""
        return self.changes(self.monitor.skip(now - self.monitor.now)) if now - self.monitor.now >= STEP else None

    def feed(self, raw):
        return self.changes(self.monitor.feed(raw))

    def changes(self, events):
        m, out = self.monitor, {"band": self.band}
        out["t"] = round(m.now, 3)
        out["packets"], moved = [], []
        for entry in self.recent:
            link = -1 if entry[0].link is None else entry[0].link
            if link != entry[2]:
                entry[2] = link
                moved.append([entry[1], link])
        for p in m.latest:
            row = packet(p, self.centre)
            out["packets"].append([self.count] + row)
            self.recent.append([p, self.count, row[-1]])
            self.count += 1
        while self.recent and self.recent[0][0].end < m.now - self.KEEP:
            self.recent.popleft()
        if moved:
            out["moved"] = moved
        out["states"] = [state(m.states[-1])]
        if events:
            out["events"] = [event(e) for e in events]
            # a link that got its old number back had another one until now
            since = min((e["t"] for e in events if "was" in e or e["kind"] == "merged"), default=None)
            if since is not None:
                out["states"] = [state(x) for x in m.states if x[0] >= since - 1]
        links = {x.number: self.told[x.number] if self.ended.get(x.number) is x else describe(x) for x in m.tracker.links}
        self.ended = {x.number: x for x in m.tracker.links if not x.active}
        changed = [d for n, d in links.items() if self.told.get(n) != d]
        gone = [n for n in self.told if n not in links]
        self.told = links
        if changed:
            out["links"] = changed
        if gone:
            out["gone"] = gone
        names = {n: x for n, x in m.tracker.names.items() if self.names.get(n) != x}
        if names:
            self.names.update(names)
            out["names"] = names
        return out

    def rows(self):
        out, self.waterfall.out = self.waterfall.out, []
        return out


class Listener:
    """Runs in a process of its own: reads one receiver, and tells the main program what it finds."""

    RETRY = 2.0         # seconds between attempts to reach a receiver
    LATE = 6.0          # seconds of samples waiting before they are thrown away, to be up to date again
    LOST = 0.2          # seconds by which samples must suddenly come later to say that some were lost
    LOUD = 0.002        # share of samples at the limit above which the receiver is overloaded

    def __init__(self, pipe, source, band, start, teams=(), gain=None, ppm=0):
        self.pipe, self.source, self.band, self.teams = pipe, source, band, teams
        self.gain, self.ppm, self.start = gain, ppm, start
        self.followers, self.said = {}, {}

    def clock(self):
        """Seconds since the program started."""
        return time.time() - self.start

    def run(self):
        while True:
            connection = None
            try:
                connection = self.source.connect()
                connection.tune(CENTRES[self.band], RATE, self.gain, self.ppm)
                self.receive(connection)
            except ReceiverError as e:
                self.say(problem=str(e), overloaded=False)
            finally:
                if connection is not None:
                    connection.close()
            if self.pipe.poll(self.RETRY):
                self.obey()

    def obey(self):
        """The main program can ask for another band, or to stop. If it has gone, we stop too."""
        band = self.pipe.recv()
        if band is None:
            raise EOFError
        if band != self.band:
            self.say(problem="The receiver is on another band", overloaded=False)
            self.band = band
            return True
        return False

    def say(self, **status):
        if self.said.get(self.band) != status:
            self.said[self.band] = status
            self.pipe.send(({"band": self.band, "status": status}, []))

    def receive(self, connection):
        size = int(BLOCK * RATE) * 2
        while True:
            band = self.band
            follower = self.followers.get(band)
            if follower is None:
                follower = self.followers[band] = Follower(band, self.teams)
            # what was on its way when the receiver was tuned is of another band
            for _ in range(2):
                connection.read(size)
            began = self.clock()
            self.tell(follower, follower.catch_up(began))
            received, usual, lately = 0, None, []
            while True:
                asked = time.monotonic()
                raw = connection.read(size)
                waited = time.monotonic() - asked > 0.002
                received += 1
                # how much later than its samples say this block has come
                late = self.clock() - began - received * BLOCK
                self.tell(follower, follower.feed(raw))
                loud = float(np.mean((raw[::7] == 0) | (raw[::7] == 255))) > self.LOUD
                self.say(problem=None, overloaded=loud)
                if late > self.LATE and not waited:
                    raise ReceiverError("This computer cannot keep up with the receiver")
                if waited:
                    lately.append(late)
                if len(lately) == 20:
                    # samples lost on the way make all that follow late. A busy computer delays only a few
                    least, lately = min(lately), []
                    if usual is not None and least - usual > self.LOST:
                        gap = least - usual
                        self.tell(follower, follower.catch_up(follower.monitor.now + gap))
                        began += gap
                        least = usual
                    usual = least
                if self.pipe.poll():
                    if self.obey():
                        connection.tune(CENTRES[self.band], RATE, self.gain, self.ppm)
                        break

    def tell(self, follower, changes):
        if changes is not None:
            self.pipe.send((changes, follower.rows()))


def leave_stopping_to_main():
    """Ctrl+C reaches every process of the program. Only the main one acts on it, and then stops the others in turn."""
    for name in ("SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)


def listen(pipe, source, *args):
    """The whole life of a listening process."""
    leave_stopping_to_main()
    try:
        Listener(pipe, source, *args).run()
    except (EOFError, BrokenPipeError, ConnectionResetError):
        pass
    finally:
        source.stop()


class Store:
    """What all receivers found in the last `keep` seconds, for any number of pages to read."""

    RECENT = 30.0       # seconds of changes that a page can catch up on. After that it gets everything again

    def __init__(self, keep=1800.0, simulated=False):
        self.keep, self.simulated = keep, simulated
        self.start = time.time()
        self.run = "%x" % int(self.start * 1000)
        self.sequence = 0
        self.changed = threading.Condition()
        self.log = deque()              # (number, time, the change as JSON)
        self.bands, self.receivers = {}, []

    def clock(self):
        return time.time() - self.start

    def add(self, change, rows=()):
        with self.changed:
            band = self.bands.get(change["band"])
            if band is None:
                band = self.bands[change["band"]] = Band(change["band"])
                change = dict(change, about=band.about)     # pages that are open have not heard of it yet
            band.add(change)
            for level, first, data in rows:
                band.tiles[level].add(first, data)
            self.sequence += 1
            now = self.clock()
            self.log.append((self.sequence, now, json.dumps(change, separators=(",", ":"))))
            while self.log[0][1] < now - self.RECENT:
                self.log.popleft()
            band.prune(now - self.keep)
            self.changed.notify_all()

    def since(self, run, sequence, patience=5.0):
        """What a page that has seen everything up to `sequence` still lacks, as JSON. It waits for news if there is none."""
        with self.changed:
            known = run == self.run and (sequence == self.sequence or self.log and self.log[0][0] - 1 <= sequence < self.sequence)
            if known:
                self.changed.wait_for(lambda: self.sequence > sequence, patience)
                news = [text for number, _, text in self.log if number > sequence]
            head = {"run": self.run, "sequence": self.sequence, "clock": round(self.clock(), 3), "receivers": self.receivers}
            if not known:
                head.update({"start": self.start, "keep": self.keep, "simulated": self.simulated, "choices": list(CENTRES), "all": True})
                news = [json.dumps(b.everything(), separators=(",", ":")) for b in self.bands.values()]
        text = json.dumps(head, separators=(",", ":"))
        return '%s,"changes":[%s]}' % (text[:-1], ",".join(news))

    def tile(self, band, level, index, first=0):
        with self.changed:
            tiles = self.bands[band].tiles[level] if band in self.bands else None
            return tiles.read(index, first) if tiles is not None else b""


class Band:
    """The store's part for one band."""

    def __init__(self, name):
        self.name = name
        self.about = {"centre": CENTRES[name], "span": RATE, "tile": TILE, "countsPerDb": COUNTS_PER_DB,
                      "levels": [{"name": level, "step": step * STEP} for level, step, _ in LEVELS]}
        self.packets, self.first = deque(), 0       # the first one kept has this number
        self.states, self.events = deque(), []
        self.links, self.names, self.status, self.t = {}, {}, {}, 0.0
        self.tiles = {name: Tiles() for name, _, _ in LEVELS}
        self.pruned = 0.0

    def add(self, change):
        self.t = change.get("t", self.t)
        self.status = change.get("status", self.status)
        self.packets.extend(change.get("packets", ()))
        for number, link in change.get("moved", ()):
            if number >= self.first:
                self.packets[number - self.first][-1] = link
        for entry in change.get("states", ()):
            if self.states and entry[0] <= self.states[-1][0]:
                i = next((i for i in range(len(self.states) - 1, -1, -1) if self.states[i][0] <= entry[0]), 0)
                self.states[i] = entry
            else:
                self.states.append(entry)
        self.events += change.get("events", ())
        for number in change.get("gone", ()):
            self.links.pop(number, None)
        for link in change.get("links", ()):
            self.links[link["number"]] = link
        self.names.update(change.get("names", {}))

    def everything(self):
        return {"band": self.name, "about": self.about, "t": self.t, "status": self.status, "packets": list(self.packets),
                "states": list(self.states), "events": self.events, "links": list(self.links.values()), "names": self.names}

    def prune(self, since):
        if since < self.pruned + 5:
            return
        self.pruned = since
        while self.packets and self.packets[0][1] < since * 1e4:
            self.packets.popleft()
            self.first += 1
        while self.states and self.states[0][0] < since:
            self.states.popleft()
        for (name, step, _) in LEVELS:
            self.tiles[name].prune(int(since / (step * STEP)))


class Tiles:
    """One zoom level of the waterfall. Whole tiles are packed, since most of a waterfall is quiet."""

    def __init__(self):
        self.packed, self.open = {}, {}

    def add(self, first, data):
        while data:
            index, at = divmod(first, TILE)
            part = data[:(TILE - at) * BINS]
            for old in [i for i in self.open if i < index]:
                self.packed[old] = zlib.compress(bytes(self.open.pop(old)), 6)
            tile = self.open.setdefault(index, bytearray())
            tile += bytes(at * BINS - len(tile))        # rows that were missed
            tile += part
            first, data = first + len(part) // BINS, data[len(part):]

    def read(self, index, first=0):
        """The rows of a tile from number `first` on."""
        tile = self.open.get(index)
        if tile is None:
            tile = zlib.decompress(self.packed[index]) if index in self.packed else b""
        return bytes(tile[first * BINS:])

    def prune(self, row):
        for index in [i for i in self.packed if (i + 1) * TILE <= row]:
            del self.packed[index]

    def size(self):
        return sum(map(len, self.packed.values())) + sum(map(len, self.open.values()))


class Station:
    """A receiver on this end: starts the process that listens to it, and passes on what it says."""

    def __init__(self, store, source, band, teams=(), gain=None, ppm=0):
        self.store, self.source, self.band = store, source, band
        context = multiprocessing.get_context("spawn")      # the same on every system
        self.pipe, other = context.Pipe()
        self.process = context.Process(target=listen, args=(other, source, band, store.start, teams, gain, ppm), daemon=False)
        self.process.start()
        other.close()
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._follow, daemon=True)
        self.thread.start()

    def _follow(self):
        try:
            while True:
                self.store.add(*self.pipe.recv())
        except (EOFError, OSError):
            pass

    def move(self, band):
        with self.lock:
            self.band = band
            self.pipe.send(band)

    def stop(self):
        try:
            with self.lock:
                self.pipe.send(None)
        except OSError:
            pass                # it has stopped already
        self.process.join(6)
        if self.process.is_alive():
            self.process.terminate()
        self.thread.join(1)
