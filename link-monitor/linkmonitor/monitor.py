"""The link monitor: samples in, links and events out."""

import math

from linkmonitor.links import LinkTracker
from linkmonitor.packets import PacketFinder, Spectrum


# What to listen to at 2.4 GHz: 20 MHz centred on the gap between Wi-Fi channels 6 and 11,
# and midway between two ExpressLRS channels, where the receiver's own spike does no harm.
SLICE_24, RATE_24 = 2448900000, 20000000


class Monitor:
    def __init__(self, centre, rate=2400000, history=None, network_ids=True, teams=(), keep=None):
        """`keep` is how many seconds of packets and states to hold on to. Without it, they all are."""
        self.spectrum = Spectrum(rate)
        self.finder = PacketFinder(rate, centre)
        self.tracker = LinkTracker(centre - rate * 0.47, centre + rate * 0.47, network_ids, teams)
        self.history, self.keep, self.pruned = history, keep, 0.0
        self.packets, self.latest = [], []      # all of them, and those of the last block
        self.events = []
        self.states = []
        self.now = 0.0

    def feed(self, raw):
        power, rise = self.spectrum.feed(raw)
        packets = self.finder.feed(power, rise)
        if self.history is not None:
            self.history.add(power)
        return self.track(packets, len(power) * self.spectrum.step, rise, self.finder.steady())

    def track(self, packets, seconds, rise=1.0, steady=()):
        """Take the packets found in the next `seconds` of signal, and any signals that do not stop."""
        self.now += seconds
        events = self.tracker.feed(packets, self.now, 10 * math.log10(rise), steady)
        self.packets += packets
        self.latest = packets
        self.events += events
        for e in events:
            if "was" in e:
                self._renumber(e["was"], e["link"], e["t"])
            elif e["kind"] == "merged":
                self._renumber(e["link"], e["into"], e["t"])
        self.states.append((self.now, rise, [
            (x.number, x.strength(self.now), x.rate(self.now)) for x in self.tracker.links if x.active
        ]))
        self._prune()
        return events

    def skip(self, seconds):
        """The receiver missed this much. The clock and the waterfall move on, and no link is followed across it."""
        if seconds <= 0:
            return []
        rows = round(seconds / self.spectrum.step)
        # whatever comes next may be at another gain
        self.spectrum.restart()
        self.finder.skip(rows)
        if self.history is not None:
            self.history.skip(rows)
        self.now += rows * self.spectrum.step
        events = self.tracker.interrupt(self.now, rows * self.spectrum.step)
        self.events += events
        self.states.append((self.now, 1.0, []))
        self.latest = []
        return events

    def _prune(self):
        """Forget what is older than `keep`, now and then."""
        if self.keep is None or self.now < self.pruned + self.keep / 4:
            return
        self.pruned, since = self.now, self.now - self.keep
        self.packets = [p for p in self.packets if p.end > since]
        self.states = [x for x in self.states if x[0] > since]
        self.events = [e for e in self.events if e["raised"] > since]

    def _renumber(self, was, number, since):
        """A link that came back was first listed as a new one: give its packets the old number."""
        for p in reversed(self.packets):
            if p.end < since - 1:       # packets are only roughly in order
                break
            if p.link == was:
                p.link = number
        for i in range(len(self.states) - 1, -1, -1):
            t, rise, links = self.states[i]
            if t < since:
                break
            self.states[i] = t, rise, [(number if n == was else n, s, r) for n, s, r in links]
