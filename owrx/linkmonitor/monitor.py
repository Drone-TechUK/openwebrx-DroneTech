"""The link monitor: samples in, links and events out."""

import math

from owrx.linkmonitor.links import LinkTracker
from owrx.linkmonitor.packets import PacketFinder, Spectrum


# What to listen to at 2.4 GHz: 20 MHz centred on the gap between Wi-Fi channels 6 and 11,
# and midway between two ExpressLRS channels, where the receiver's own spike does no harm.
SLICE_24, RATE_24 = 2448900000, 20000000


class Monitor:
    def __init__(self, centre, rate=2400000, history=None, network_ids=True, teams=()):
        self.spectrum = Spectrum(rate)
        self.finder = PacketFinder(rate, centre)
        self.tracker = LinkTracker(centre - rate * 0.47, centre + rate * 0.47, network_ids, teams)
        self.history = history
        self.packets = []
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
        self.events += events
        for e in events:
            if "was" in e:
                self._renumber(e["was"], e["link"], e["t"])
            elif e["kind"] == "merged":
                self._renumber(e["link"], e["into"], e["t"])
        self.states.append((self.now, rise, [
            (x.number, x.strength(self.now), x.rate(self.now)) for x in self.tracker.links if x.active
        ]))
        return events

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
