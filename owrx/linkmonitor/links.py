"""Groups packets into radio links, by rhythm and hop pattern.

Nothing here reads the content of a packet: only when it was sent, on what
frequency, how wide it was and how long it lasted.
"""

import statistics
from collections import Counter, defaultdict

from owrx.linkmonitor import elrs, sik

SIK_CHANNELS = sik.CHANNELS
# time from one hop to the next, for the air rates people use, the usual one first
SIK_STEPS = [sum(sik.timing(rate)[:2]) for rate in (64, 128, 192, 250, 96, 48, 32)]

# ExpressLRS EU868: first channel frequency, spacing, channel count (lib/FHSS/FHSS.cpp)
ELRS_868_BAND = (863275000, 525000, 13)
ELRS_HOP = {200: 4, 100: 4, 50: 4, 25: 2}
# packets a second, seconds on air, packets per hop
ELRS_RATES = ((200, 0.00438, 4), (100, 0.00877, 4), (100, 0.00669, 4), (50, 0.01856, 4), (25, 0.02995, 2))


class Link:
    def __init__(self, number, kind, detail, found_at, first):
        self.number, self.kind, self.detail = number, kind, detail
        self.found_at, self.first, self.last = found_at, first, first
        self.active = True
        self.count = 0
        self.levels = []
        self.frequencies = Counter()

    def take(self, packet):
        packet.link = self.number
        self.count += 1
        self.last = max(self.last, packet.end)
        self.first = min(self.first, packet.start)
        if packet.clean:
            self.levels.append((packet.start, packet.level))
            self.frequencies[self.channel(packet.frequency)] += 1

    def channel(self, frequency):
        return round(frequency / 10000) * 10000

    def strength(self, now, span=2.0):
        """The stronger end of the link, in dB over the noise, or None."""
        self.levels = [x for x in self.levels if x[0] > now - 10]
        recent = sorted(level for t, level in self.levels if t > now - span)
        return recent[int(len(recent) * 0.9)] if recent else None

    def rate(self, now, span=2.0):
        return sum(1 for t, _ in self.levels if t > now - span) / span


class HopLink(Link):
    """SiK telemetry: evenly spaced channels, one hop per time window.

    Whichever radio owns a window sends its first packet as soon as the window
    opens. Those first packets are the rhythm that tells two links apart.
    """

    OPENING = 0.001     # seconds from the window opening to the first packet
    SHARP = 0.0015      # seconds the first packet may stray
    EDGE = 0.005        # seconds a packet may overrun its window
    NEEDED = 5          # windows that must agree before a link is believed
    UNUSUAL = 14        # the same, for radios not on the usual air rate

    def __init__(self, number, found_at, spacing, offset, step, origin, first):
        super().__init__(number, "SiK telemetry", "", found_at, first)
        self.spacing, self.offset, self.step, self.origin = spacing, offset, step, origin
        self.order, self.trust = {}, {}
        # each radio's crystal is slightly off, so allow more room on wider channels
        self.reach = max(12000, 0.075 * spacing)
        self.tones = {}
        self.network, self.identified, self.doubt = None, None, 0

    def channel(self, frequency):
        return round((frequency - self.offset) / self.spacing)

    def spread(self):
        used = [k for k, n in self.frequencies.items() if n > 1] or list(self.frequencies) or [0]
        return self.offset + min(used) * self.spacing, self.offset + max(used) * self.spacing

    def slot(self, packet):
        """(window number, seconds into it), or None if it straddles two."""
        n, into = divmod(packet.start - self.origin, self.step)
        if into > self.step - self.EDGE:
            n, into = n + 1, into - self.step
        if into + packet.length > self.step + self.EDGE:
            return None
        return int(n), into

    def expects(self, packet):
        """True if this is exactly where and when the link's next window opens."""
        k = self.channel(packet.frequency)
        place = self.slot(packet)
        return (place is not None and packet.begins and self.order.get(place[0] % SIK_CHANNELS) == k
                and abs(place[1] - self.OPENING) < self.SHARP
                and abs(packet.frequency - self.offset - k * self.spacing) < self.reach)

    def matches(self, packet):
        k = self.channel(packet.frequency)
        # a packet cut by another signal has a less certain centre
        away = packet.frequency - self.offset - k * self.spacing
        if abs(away) > self.reach * (1 if packet.clean else 2):
            return False
        place = self.slot(packet)
        if place is None:
            return False
        n, into = place[0] % SIK_CHANNELS, place[1]
        sharp = packet.begins and abs(into - self.OPENING) < self.SHARP
        known = self.order.get(n)
        if known != k:
            # learn an empty slot, or one that has been wrong more often than right
            self.trust[n] = self.trust.get(n, 0) - (1 if sharp else 0)
            if not sharp or (known is not None and self.trust[n] > 0):
                return False
            holder = next((m for m, c in self.order.items() if c == k), None)
            if holder is not None and self.trust.get(holder, 0) > 1:
                # that channel already has a well-proven place in the hop order
                self.trust[holder] -= 0.5
                return False
            self.order = {m: c for m, c in self.order.items() if c != k}
            self.order[n], self.trust[n] = k, 1
        elif sharp:
            self.trust[n] = min(6, self.trust.get(n, 0) + 1)
        if sharp:
            # follow the slow drift of the radio's clock
            self.origin += 0.1 * (into - self.OPENING)
            if packet.clean:
                self.offset += 0.05 * away
                seen, tone = self.tones.get(n, (0, packet.frequency))
                if abs(tone - packet.frequency) > self.spacing / 2:
                    seen, tone = 0, packet.frequency
                self.tones[n] = seen + 1, tone + (packet.frequency - tone) / min(seen + 1, 10)
        return True

    def identify(self, now, on_air=()):
        """Work out the network ID from the hop order, and keep checking it."""
        proven = {}
        for n, k in self.order.items():
            if self.trust.get(n, 0) >= 2:
                seen, tone = self.tones.get(n, (0, 0))
                on_grid = self.offset + k * self.spacing
                proven[n] = tone if seen and self.channel(tone) == k else on_grid
        found = sik.network_id(proven, self.spacing, on_air)
        if found is not None and self.network is None:
            self.network, self.identified, self.doubt = found, now, 0
        elif found != self.network and len(proven) >= 7:
            # one bad look proves nothing: three in a row do
            self.doubt += 1
            if self.doubt >= 3:
                self.network, self.identified, self.doubt = found, now if found is not None else None, 0
        else:
            self.doubt = 0

    @classmethod
    def form(cls, pool, number, now):
        """Look for one consistent link among unexplained packets."""
        if len(pool) < cls.NEEDED:
            return None
        near = statistics.median(p.frequency for p in pool)
        best = None
        for low, high in sik.RANGES:
            if not low - 2e6 < near < high + 2e6:
                continue
            spacing = sik.spacing(low, high)
            for group in cls._clusters(pool, spacing):
                for step in SIK_STEPS:
                    fit = cls._fit(group, spacing, step)
                    if fit and (best is None or fit[0] > best[0]):
                        best = fit + (spacing, step)
                        break
        if best is None:
            return None
        _, origin, sharp, spacing, step = best
        base = sharp[0].frequency % spacing
        away = [(p.frequency - base + spacing / 2) % spacing - spacing / 2 for p in sharp]
        link = cls(number, now, spacing, base + sum(away) / len(away), step, origin, sharp[0].start)
        for p in sharp:
            place = link.slot(p)
            if place:
                link.order[place[0] % SIK_CHANNELS] = link.channel(p.frequency)
                link.trust[place[0] % SIK_CHANNELS] = 2
        mine = [p for p in sharp if link.matches(p)]
        return (link, mine) if len(mine) >= cls.NEEDED - 1 else None

    @classmethod
    def _clusters(cls, pool, spacing, reach=9000):
        """Packets whose distance from the channel grid agrees."""
        ordered = sorted((p.frequency % spacing, i, p) for i, p in enumerate(pool))
        twice = ordered + [(r + spacing, i, p) for r, i, p in ordered]
        seen = set()
        for start in range(len(ordered)):
            group = []
            for r, i, p in twice[start:]:
                if r > ordered[start][0] + 2 * reach:
                    break
                group.append((i, p))
            key = frozenset(i for i, _ in group)
            if len(key) >= cls.NEEDED and key not in seen:
                seen.add(key)
                yield [p for _, p in group]

    @classmethod
    def _fit(cls, group, spacing, step):
        """Score the best rhythm in a group: (windows that agree, origin, packets)."""
        best = None
        base = group[0].frequency
        needed = cls.NEEDED if step == SIK_STEPS[0] else cls.UNUSUAL
        if len(group) < needed:
            return None
        for anchor in group:
            origin = anchor.start - cls.OPENING
            seats, sharp = {}, []
            for p in group:
                n = round((p.start - anchor.start) / step)
                if abs(p.start - anchor.start - n * step) < cls.SHARP:
                    sharp.append((n, round((p.frequency - base) / spacing), p))
            if len(sharp) < needed:
                continue
            votes = defaultdict(Counter)
            for n, k, p in sharp:
                votes[n % SIK_CHANNELS][k] += 1
            for slot, count in sorted(votes.items(), key=lambda v: -max(v[1].values())):
                k = next((k for k, _ in count.most_common() if k not in seats.values()), None)
                if k is not None:
                    seats[slot] = k
            agree = [(n, p) for n, k, p in sharp if seats.get(n % SIK_CHANNELS) == k]
            windows = {n for n, _ in agree}
            span = max(windows) - min(windows) + 1 if windows else 1
            if (len(windows) >= needed and len(agree) >= 0.8 * len(sharp) and len(seats) >= 4
                    and len(windows) >= 0.35 * span and (best is None or len(windows) > best[0])):
                best = len(windows), origin, sorted((p for _, p in agree), key=lambda p: p.start)
        if best:
            earlier = cls._opening(group, spacing, step, best[1], best[2])
            if earlier:
                best = best[0], best[1] - earlier, best[2]
        return best

    @classmethod
    def _opening(cls, group, spacing, step, origin, agreed):
        """How much earlier the windows really open, or 0.

        If most agreed packets follow another on the same channel by the same
        few milliseconds, they are the second speaker in a window, not the first.
        """
        leads = []
        for p in agreed:
            leads += [p.start - q.start for q in group
                      if cls.SHARP < p.start - q.start < 0.05 and abs(p.frequency - q.frequency) < spacing / 4]
        best = 0
        for lead in leads:
            near = [x for x in leads if abs(x - lead) < cls.SHARP]
            if len(near) >= 3 and len(near) >= 0.4 * len(agreed) and lead > best:
                best = lead
        return best

    def _turn(self, other):
        """How many windows and channels apart two links number the same thing."""
        return (round((other.origin - self.origin) / self.step),
                round((other.offset - self.offset) / self.spacing))

    def in_step(self, other):
        """True if two links are one pair of radios, seen twice.

        When one end has little to say, the other fills the rest of the window.
        That starts late and looks like a second rhythm, but it is on the same
        channel in the same window.
        """
        if self.spacing != other.spacing or self.step != other.step:
            return False
        apart = abs((self.offset - other.offset + self.spacing / 2) % self.spacing - self.spacing / 2)
        if apart > max(10000, 0.07 * self.spacing):
            return False
        turn, shift = self._turn(other)
        both = [(self.order.get((n + turn) % SIK_CHANNELS), k + shift) for n, k in other.order.items()]
        both = [x == y for x, y in both if x is not None]
        return len(both) >= 2 and sum(both) >= (0.7 * len(both) if len(both) > 3 else len(both))

    def absorb(self, other):
        """Take on what a second look at the same radio found."""
        turn, shift = self._turn(other)
        early = (other.origin - self.origin + self.step / 2) % self.step - self.step / 2
        self.origin += min(0.0, early)
        for n, k in other.order.items():
            n, k = (n + turn) % SIK_CHANNELS, k + shift
            self.order = {m: c for m, c in self.order.items() if c != k}
            self.order[n], self.trust[n] = k, 2

    def same_radio(self, other):
        """True if both have the same channel grid and the same hop order."""
        if self.spacing != other.spacing:
            return False
        apart = abs((self.offset - other.offset + self.spacing / 2) % self.spacing - self.spacing / 2)
        if apart > max(9000, 0.06 * self.spacing):
            return False
        shift = round((other.offset - self.offset) / self.spacing)
        a = {n: c - shift for n, c in self.order.items()}
        b = other.order
        for turn in range(SIK_CHANNELS):
            both = [(a[n], b[(n + turn) % SIK_CHANNELS]) for n in a if (n + turn) % SIK_CHANNELS in b]
            if len(both) >= 4 and all(x == y for x, y in both):
                return True
        return False


class ElrsLink(Link):
    """ExpressLRS on 868/915 MHz: wide chirps on a strict timetable."""

    TOLERANCE = 0.0004

    def __init__(self, number, found_at, rate, length, origin, first):
        super().__init__(number, "ExpressLRS 868", "%d packets a second" % rate, found_at, first)
        self.packet_rate, self.length, self.interval, self.origin = rate, length, 1.0 / rate, origin
        self.hop_interval = ELRS_HOP.get(rate, 4)
        self.reference = first
        self.hops = {}
        self.uid4, self.team, self.identified = None, None, None

    def take(self, packet):
        super().take(packet)
        if packet.begins:
            # number the hop, and which 868 channel it was on
            n = round((packet.start - self.reference) / self.interval)
            hop = n // self.hop_interval
            start_f, spread, count = ELRS_868_BAND
            channel = round((packet.frequency - start_f) / spread)
            if 0 <= channel < count:
                self.hops.setdefault(hop, {})
                self.hops[hop][channel] = self.hops[hop].get(channel, 0) + 1

    def identify(self, teams, need=12):
        """Match the observed hop pattern against the registered teams' IDs."""
        if self.uid4 is not None or len(self.hops) < need:
            return None
        obs = [(hop, max(v, key=v.get)) for hop, v in self.hops.items()]
        return elrs.match_offset(obs, ELRS_868_BAND[2], [u for _, u in teams], need=need)

    def label(self):
        return "%s · %s" % (":".join("%02x" % b for b in self.uid4), self.team) if self.uid4 else None

    def late(self, packet):
        x = (packet.start - self.origin) / self.interval
        return (x - round(x)) * self.interval

    def matches(self, packet):
        late = self.late(packet)
        if abs(late) > self.TOLERANCE:
            return False
        if packet.clean:
            if abs(packet.length - self.length) > 0.0012:
                return False
            self.origin = packet.start - late * 0.9
        return True

    @classmethod
    def form(cls, pool, number, now):
        for rate, length, _ in ELRS_RATES:
            group = [p for p in pool if p.clean and abs(p.length - length) < 0.0008]
            if len(group) < 8:
                continue
            interval = 1.0 / rate
            ordered = sorted(((p.start % interval, p) for p in group), key=lambda x: x[0])
            twice = ordered + [(x + interval, p) for x, p in ordered]
            best = []
            for x, _ in ordered:
                mine = [p for y, p in twice if x <= y <= x + 0.0005]
                if len(mine) > len(best):
                    best = mine
            channels = {round(p.frequency / 100000) for p in best}
            span = max(p.start for p in best) - min(p.start for p in best) if best else 0
            if len(best) >= 8 and len(channels) >= 2 and span > 0.15:
                first = min(p.start for p in best)
                return cls(number, now, rate, length, max(p.start for p in best), first), best
        return None

    def same_radio(self, other):
        # only the same four-byte ID is the same link; rate alone is not enough
        return self.uid4 is not None and self.uid4 == other.uid4


class FixedLink(Link):
    """Repeated signals that stay on one frequency."""

    def __init__(self, number, found_at, frequency, first):
        super().__init__(number, "Unknown", "stays on one frequency", found_at, first)
        self.frequency = frequency

    def matches(self, packet):
        return abs(packet.frequency - self.frequency) < 12000

    def channel(self, frequency):
        return self.frequency

    def same_radio(self, other):
        return abs(self.frequency - other.frequency) < 12000


class LinkTracker:
    KEEP = 4.0          # seconds an unexplained packet is remembered
    SILENT = 3.0        # seconds without a packet before a link has stopped
    SETTLING = 5.0      # links found this early were already on the air

    def __init__(self, low, high, network_ids=True, teams=()):
        self.low, self.high = low, high
        # working out an ID says something about who is transmitting: get consent
        self.network_ids = network_ids
        self.teams = list(teams)       # (name, four-byte ID) of registered ExpressLRS links
        self.checked, self.warned, self.seen = 0.0, set(), set()
        self.links, self.pool, self.events = [], [], []
        self.number = 0
        self.raised = False
        self.pending = []
        self.brief = []

    def feed(self, packets, now, rise_db=0.0):
        for p in sorted(packets, key=lambda p: p.start):
            if p.frequency - p.width / 2 < self.low or p.frequency + p.width / 2 > self.high:
                p.link = 0      # only partly in view
                continue
            narrow, wide = 70e3 <= p.width <= 200e3, 380e3 <= p.width <= 600e3
            # the link that expected it comes first
            order = sorted(self.links, key=lambda x: not (narrow and x.active and isinstance(x, HopLink) and x.expects(p)))
            for link in order:
                if link.active and (
                        isinstance(link, HopLink) and narrow or
                        isinstance(link, ElrsLink) and wide or
                        isinstance(link, FixedLink) and p.width < 200e3) and link.matches(p):
                    link.take(p)
                    break
            else:
                self.pool.append(p)
        self._form(now)
        self._stop(now)
        if self.network_ids and now >= self.checked + 0.5:
            self.checked = now
            self._identify(now)
            if self.teams:
                self._identify_elrs(now)
        self._noise(now, rise_db)
        expired = [p for p in self.pool if p.start < now - self.KEEP]
        self.pool = [p for p in self.pool if p.start >= now - self.KEEP]
        self._briefly(expired, now)
        events, self.events = self.events, []
        return events

    def _form(self, now):
        while True:
            recent = [p for p in self.pool if p.begins and p.start > now - 3.2]
            clean = [p for p in recent if p.clean]
            narrow = [p for p in recent if 80e3 <= p.width <= 140e3]
            wide = [p for p in clean if 420e3 <= p.width <= 600e3]
            found = HopLink.form(narrow, self.number + 1, now) or ElrsLink.form(wide, self.number + 1, now)
            if not found:
                found = self._fixed(clean, now)
            if not found:
                return
            link, mine = found
            twin = next((x for x in self.links if x.active and isinstance(link, HopLink)
                         and isinstance(x, HopLink) and x.in_step(link)), None)
            if twin is not None:
                twin.absorb(link)
                taken = {id(p) for p in mine}
                for p in mine:
                    twin.take(p)
                self.pool = [p for p in self.pool if id(p) not in taken]
                continue
            again = next((x for x in self.links if type(x) is type(link) and not x.active and x.same_radio(link)), None)
            if again is not None:
                # keep the old number, name and first-heard time
                link.number, link.first, link.count = again.number, again.first, again.count
                if isinstance(link, HopLink):
                    link.network, link.identified = again.network, again.identified
                self.links.remove(again)
                kind = "resumed"
            else:
                self.number += 1
                kind = "present" if now < self.SETTLING else "started"
            began = min(p.start for p in mine)
            for p in mine:
                link.take(p)
            taken = {id(p) for p in mine}
            self.pool = [p for p in self.pool if id(p) not in taken]
            # sweep up anything else that now fits
            for p in list(self.pool):
                if p.start > began - 0.3 and (p.width <= 200e3) != isinstance(link, ElrsLink) and link.matches(p):
                    link.take(p)
                    self.pool.remove(p)
                    began = min(began, p.start)
            self.links.append(link)
            self.links.sort(key=lambda x: x.number)
            self.events.append({"kind": kind, "t": began, "raised": now, "link": link.number})

    def _identify(self, now):
        hops = [x for x in self.links if x.active and isinstance(x, HopLink)]
        for link in hops:
            link.identify(now, self.seen - {link.network})
        self.seen.update(x.network for x in hops if x.network is not None)
        for i, a in enumerate(hops):
            for b in hops[i + 1:]:
                if a.network is None or a.network != b.network or (a.number, b.number) in self.warned:
                    continue
                if a.in_step(b):
                    # one pair of radios seen twice, not two pairs
                    a.absorb(b)
                    a.count += b.count
                    self.links.remove(b)
                    self.events.append({"kind": "merged", "t": now, "raised": now, "link": b.number, "into": a.number})
                    return
                self.warned.add((a.number, b.number))
                self.events.append({"kind": "shared-id", "t": b.first, "raised": now, "link": b.number,
                                    "links": [a.number, b.number], "network": a.network})

    def _identify_elrs(self, now):
        found = {}
        for link in self.links:
            if isinstance(link, ElrsLink) and link.uid4 is not None:
                found.setdefault(link.uid4, []).append(link.number)
        for link in self.links:
            if not (isinstance(link, ElrsLink) and link.active and link.uid4 is None):
                continue
            got = link.identify(self.teams)
            if got:
                link.uid4 = got[0]
                link.team = next((name for name, uid in self.teams if uid == got[0]), None)
                link.identified = now
                self.events.append({"kind": "identified", "t": link.first, "raised": now,
                                    "link": link.number, "label": link.label()})
                mates = found.get(link.uid4, [])
                if mates and (mates[0], link.number) not in self.warned:
                    self.warned.add((mates[0], link.number))
                    self.events.append({"kind": "shared-id", "t": link.first, "raised": now,
                                        "link": link.number, "links": [mates[0], link.number], "network": link.label()})
                found.setdefault(link.uid4, []).append(link.number)

    def _fixed(self, clean, now):
        groups = defaultdict(list)
        hops = [x for x in self.links if x.active and isinstance(x, HopLink)]
        for p in clean:
            # leftovers on a hopping link's own channels are not a new signal
            if any(p.width > 60e3 and abs(p.frequency - x.offset - x.channel(p.frequency) * x.spacing) < 15000
                   for x in hops):
                continue
            if p.width < 135e3:
                groups[round(p.frequency / 20000)].append(p)
        for group in groups.values():
            span = max(p.end for p in group) - min(p.start for p in group)
            if len(group) >= 6 and span > 2.6:
                middle = statistics.median(p.frequency for p in group)
                return FixedLink(self.number + 1, now, middle, group[0].start), group
        return None

    def _stop(self, now):
        for link in self.links:
            if link.active and link.last < now - self.SILENT:
                link.active = False
                self.events.append({"kind": "stopped", "t": link.last, "raised": now, "link": link.number})

    def _noise(self, now, rise_db):
        self.pending = (self.pending + [(now, rise_db)])[-4:]
        if len(self.pending) == 4:
            if not self.raised and min(x[1] for x in self.pending) > 4:
                self.raised = True
                self.events.append({"kind": "noise-up", "t": self.pending[0][0], "raised": now, "db": round(rise_db)})
            elif self.raised and max(x[1] for x in self.pending) < 2:
                self.raised = False
                self.events.append({"kind": "noise-down", "t": self.pending[0][0], "raised": now})

    def _briefly(self, expired, now):
        """Report short, unexplained signals once, after they have finished."""
        for p in expired:
            if p.level < 12 or p.width > 60e3:
                continue
            for b in self.brief:
                if abs(b["f"] - p.frequency) < 15000 and p.start - b["end"] < 1.5:
                    b["end"], b["n"] = p.end, b["n"] + 1
                    break
            else:
                self.brief.append({"f": p.frequency, "t": p.start, "end": p.end, "n": 1})
        for b in [b for b in self.brief if b["end"] < now - self.KEEP - 1.5]:
            self.brief.remove(b)
            if b["n"] >= 3:
                self.events.append({"kind": "brief", "t": b["t"], "raised": now,
                                    "frequency": round(b["f"]), "seconds": round(b["end"] - b["t"], 2)})
