"""The link monitor: samples in, links and events out."""

import math

from owrx.linkmonitor.links import LinkTracker
from owrx.linkmonitor.packets import PacketFinder, Spectrum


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
        self.now += len(power) * self.spectrum.step
        events = self.tracker.feed(packets, self.now, 10 * math.log10(rise))
        if self.history is not None:
            self.history.add(power)
        self.packets += packets
        self.events += events
        self.states.append((self.now, rise, [
            (x.number, x.strength(self.now), x.rate(self.now)) for x in self.tracker.links if x.active
        ]))
        return events
