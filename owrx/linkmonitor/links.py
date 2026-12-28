"""Groups packets into radio links, by rhythm and hop pattern.

Nothing here reads the content of a packet: only when it was sent, on what
frequency, how wide it was and how long it lasted.
"""

import statistics
from collections import Counter, defaultdict

import numpy as np

from owrx.linkmonitor import elrs, sik

SIK_CHANNELS = sik.CHANNELS
# time from one hop to the next, for the air rates people use, the usual one first
SIK_STEPS = [sum(sik.timing(rate)[:2]) for rate in (64, 128, 192, 250, 96, 48, 32)]

# ExpressLRS EU868: first channel frequency, spacing, channel count (lib/FHSS/FHSS.cpp)
ELRS_868_BAND = (863275000, 525000, 13)
ELRS_HOP = {200: 4, 100: 4, 50: 4, 25: 2}
# packets a second, seconds on air, packets per hop
ELRS_RATES = ((200, 0.00438, 4), (100, 0.00877, 4), (100, 0.00669, 4), (50, 0.01856, 4), (25, 0.02995, 2))


def band_code(hz):
    """The band part of a link's name."""
    for code, top in (("433", 800e6), ("868", 890e6), ("915", 1.2e9), ("2.4", 4e9)):
        if hz < top:
            return code
    return "5.8"


class Link:
    CODE = "UNK"        # the protocol part of its name

    def __init__(self, number, kind, detail, found_at, first):
        # the number is only used inside one monitor: people see the name, such as 433-SiK-2
        self.number, self.name = number, None
        self.kind, self.detail = kind, detail
        self.found_at, self.first, self.last = found_at, first, first
        self.began = first      # the first packet since it last came on the air
        self.active = True
        self.waiting = None     # an alert held back while the link is identified
        self.team = None        # who registered its ID
        # earlier links this may be: [numbers], "likely" or "possibly", and when that was said
        self.like, self.sure, self.suspected, self.compared = None, None, None, False
        self.count = 0
        self.levels = []
        self.frequencies = Counter()

    def take(self, packet):
        packet.link = self.number
        self.count += 1
        self.last = max(self.last, packet.end)
        self.first = min(self.first, packet.start)
        self.began = min(self.began, packet.start)
        if packet.clean:
            self.levels.append((packet.start, packet.level))
            self.frequencies[self.channel(packet.frequency)] += 1

    def stop(self):
        self.active = False

    def channel(self, frequency):
        return round(frequency / 10000) * 10000

    def due(self, packet):
        """True if this packet starts just when the link was due to send one."""
        return False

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

    CODE = "SiK"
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
        # the last packet to open a window on time and on its known channel, and any since that prove nothing
        self.proof, self.loose = first, []

    def take(self, packet):
        """Count a packet, once it is sure that the link is still on the air.

        Other links' packets sometimes land where this one's could be. Alone they
        would keep a link alive long after its radio was switched off.
        """
        if packet.start > self.proof + self.step:
            packet.link = self.number
            self.loose.append(packet)
            return
        for p in self.loose:
            super().take(p)
        self.loose = []
        super().take(packet)

    def stop(self):
        super().stop()
        for p in self.loose:
            p.link = None
        self.loose = []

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

    def due(self, packet):
        into = (packet.start - self.origin) % self.step
        return abs(into - self.OPENING) < self.SHARP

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
            if known == k:
                self.proof = max(self.proof, packet.start)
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

    CODE = "ELRS"
    TOLERANCE = 0.0004
    HOPS = 400          # the most recent hops kept for working out the ID

    def __init__(self, number, found_at, rate, length, origin, first):
        super().__init__(number, "ExpressLRS 868", "%d packets a second" % rate, found_at, first)
        self.packet_rate, self.length, self.interval, self.origin = rate, length, 1.0 / rate, origin
        self.hop_interval = ELRS_HOP.get(rate, 4)
        self.reference = first
        self.hops = {}
        self.uid4, self.identified = None, None

    def take(self, packet):
        super().take(packet)
        if packet.begins:
            # number the hop, and which 868 channel it was on
            n = round((packet.start - self.reference) / self.interval)
            hop = n // self.hop_interval
            start_f, spread, count = ELRS_868_BAND
            channel = round((packet.frequency - start_f) / spread)
            if 0 <= channel < count:
                if hop not in self.hops:
                    self.hops[hop] = {}
                    if len(self.hops) > self.HOPS:
                        del self.hops[next(iter(self.hops))]
                self.hops[hop][channel] = self.hops[hop].get(channel, 0) + 1

    def identify(self, teams, need=12):
        """Match the observed hop pattern against the registered teams' IDs."""
        if self.uid4 is not None or len(self.hops) < need:
            return None
        obs = [(hop, max(v, key=v.get)) for hop, v in self.hops.items()]
        return elrs.match_offset(obs, ELRS_868_BAND[2], [u for _, u in teams], need=need)

    def label(self):
        return "%s · %s" % (":".join("%02x" % b for b in self.uid4), self.team) if self.uid4 else None

    def heard(self):
        """The hops heard so far, as arrays of hop numbers and channels, without the sync channel."""
        pairs = [(hop, max(v, key=v.get)) for hop, v in self.hops.items()]
        pairs = [(hop, ch) for hop, ch in pairs if ch != ELRS_868_BAND[2] // 2]
        return np.array(pairs, int).reshape(-1, 2).T

    def same_pattern(self, other, need=12):
        """True if both follow one hop order, whoever it belongs to.

        The order repeats, so what the earlier link did at each place in it is
        lined up with the later one at every possible phase.
        """
        period = elrs.sequence_count(ELRS_868_BAND[2])
        hops, channels = self.heard()
        order = np.full(period, -1)
        order[hops % period] = channels
        hops, channels = other.heard()
        if len(hops) < need:
            return False
        there = order[(np.arange(period)[:, None] + hops) % period]
        agree, known = (there == channels).sum(axis=1), (there >= 0).sum(axis=1)
        best = int(agree.argmax())
        return bool(agree[best] >= max(need, 0.6 * len(hops)) and agree[best] >= 0.85 * known[best])

    def late(self, packet):
        x = (packet.start - self.origin) / self.interval
        return (x - round(x)) * self.interval

    def due(self, packet):
        return abs(self.late(packet)) <= self.TOLERANCE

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
        # Only the same four-byte ID is the same link; rate alone is not enough.
        # A link that has just appeared has no ID yet, so LinkTracker asks this
        # again once the ID is known.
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


# packet widths that can start a link of a known type
SIK_WIDTH, ELRS_WIDTH = (80e3, 140e3), (420e3, 600e3)


def unfamiliar(width):
    """True for a bandwidth that no link type here is known to use."""
    return not any(low <= width <= high for low, high in (SIK_WIDTH, ELRS_WIDTH))


class UnknownLink(Link):
    """Repeated packets of one width and length that match no known type.

    Listed so that the signal is not missed. Two alike share one entry, because
    nothing here tells them apart, so it stands for at least one transmitter.
    """

    NEEDED = 8          # packets before it is believed
    SPAN = 1.0          # seconds they must cover
    ALIKE = 0.2         # how much width and length may differ, as a share
    CHANNELS = 4        # a thin signal must hop: the rest are remotes and carriers

    def __init__(self, number, found_at, width, length, hops, first):
        size = "%.1f MHz" % (width / 1e6) if width >= 950e3 else "%d kHz" % (round(width / 1e4) * 10)
        super().__init__(number, "Unknown", "%s, about %s wide" % (
            "hops" if hops else "stays on one frequency", size), found_at, first)
        self.width, self.length = width, length

    @classmethod
    def alike(cls, packet, width, length):
        """`packet` may also be another unknown link: it has a width and a length too."""
        return abs(packet.width - width) < cls.ALIKE * width and abs(packet.length - length) < cls.ALIKE * length

    def matches(self, packet):
        return packet.clean and self.alike(packet, self.width, self.length)

    @classmethod
    def form(cls, pool, number, now):
        best = []
        for p in pool[-12:]:
            group = [q for q in pool if cls.alike(q, p.width, p.length)]
            if len(group) > len(best):
                best = group
        if len(best) < cls.NEEDED or max(p.start for p in best) - min(p.start for p in best) < cls.SPAN:
            return None
        width = statistics.median(p.width for p in best)
        channels = {round(p.frequency / max(width / 2, 20e3)) for p in best}
        if width < SIK_WIDTH[0] and len(channels) < cls.CHANNELS:
            return None
        length = statistics.median(p.length for p in best)
        link = cls(number, now, width, length, len(channels) > 2, min(p.start for p in best))
        mine = [p for p in best if link.matches(p)]
        return (link, mine) if len(mine) >= cls.NEEDED else None



class LinkTracker:
    KEEP = 4.0          # seconds an unexplained packet is remembered
    SILENT = 3.0        # seconds without a packet before a link has stopped
    SETTLING = 5.0      # links found this early were already on the air
    HOLD = 1.5          # seconds a new link's alert may wait for its ID: most have one by then
    WONDER = 6.0        # seconds to wait for an ID before comparing hop orders instead
    GIVE_UP = 15.0      # seconds after which a link is not compared with earlier ones any more

    def __init__(self, low, high, network_ids=True, teams=()):
        self.low, self.high = low, high
        # working out an ID says something about who is transmitting: get consent
        self.network_ids = network_ids
        # registered links, as (name, ID): four bytes for ExpressLRS, a number for a SiK network
        self.teams = [(name, uid) for name, uid in teams if not isinstance(uid, int)]
        self.networks = {uid: name for name, uid in teams if isinstance(uid, int)}
        self.checked, self.warned, self.seen = 0.0, set(), set()
        # IDs heard from two links at once, or registered by two teams
        self.shared = {uid for uid, n in Counter(uid for _, uid in teams).items() if n > 1}
        self.links, self.pool, self.events = [], [], []
        self.number = 0
        # names count from 1 for each protocol; `names` also keeps those of links that have since been joined
        self.band, self.counts, self.names = band_code((low + high) / 2), Counter(), {}
        self.raised = False
        self.pending = []
        self.brief = []

    def feed(self, packets, now, rise_db=0.0):
        for p in sorted(packets, key=lambda p: p.start):
            if p.frequency - p.width / 2 < self.low or p.frequency + p.width / 2 > self.high:
                p.link = 0      # only partly in view
                continue
            narrow, wide = 70e3 <= p.width <= 200e3, 380e3 <= p.width <= 600e3
            # the link that expected it comes first, and unknown types come last
            order = sorted(self.links, key=lambda x: isinstance(x, UnknownLink) or -(
                narrow and x.active and isinstance(x, HopLink) and x.expects(p)))
            for link in order:
                if link.active and (
                        isinstance(link, HopLink) and narrow or
                        isinstance(link, ElrsLink) and wide or
                        isinstance(link, FixedLink) and p.width < 200e3 or
                        isinstance(link, UnknownLink) and unfamiliar(p.width)) and link.matches(p):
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
            self._suspect(now)
        for link in self.links:
            if link.waiting and now >= link.began + self.HOLD:
                self._announce(link, now)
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
            narrow = [p for p in recent if SIK_WIDTH[0] <= p.width <= SIK_WIDTH[1]]
            wide = [p for p in clean if ELRS_WIDTH[0] <= p.width <= ELRS_WIDTH[1]]
            found = HopLink.form(narrow, self.number + 1, now) or ElrsLink.form(wide, self.number + 1, now)
            if not found:
                found = self._fixed(clean, now) or UnknownLink.form(self._unexplained(clean), self.number + 1, now)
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
            again = next((x for x in self.links if type(x) is type(link) and not x.active
                          and self._tells_apart(x) and x.same_radio(link)), None)
            if again is not None:
                self._carry_over(again, link)
                kind = "resumed"
            else:
                self.number += 1
                self.counts[link.CODE] += 1
                link.name = self.names[self.number] = "%s-%s-%d" % (self.band, link.CODE, self.counts[link.CODE])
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
            link.waiting = {"kind": kind, "t": began, "raised": now, "link": link.number}
            # an identified link has gone quiet: this may be it, so find out before raising an alarm
            if not (isinstance(link, ElrsLink) and any(
                    isinstance(x, ElrsLink) and x.uid4 is not None and x.last < link.began for x in self.links)):
                self._announce(link, now)

    def _announce(self, link, now):
        if link.waiting:
            self.events.append(dict(link.waiting, raised=now))
            link.waiting = None

    def _tells_apart(self, link):
        """True if this link's ID can prove that a returning link is the same one.

        Only an ID that one team has registered does. The factory setting, or an
        ID that two links have used at once, only shows that the settings match.
        """
        if isinstance(link, HopLink):
            return link.network in self.networks and link.network != sik.FACTORY_ID and link.network not in self.shared
        if isinstance(link, ElrsLink):
            return link.uid4 is not None and link.uid4 not in self.shared
        return False

    def _suspect(self, now):
        """Say which earlier link a new one may be, when there is no proof."""
        for link in self.links:
            if not link.active or link.compared:
                continue
            away = [x for x in self.links if type(x) is type(link) and x.last < link.began]
            sure, waited = "possibly", now - link.began
            if isinstance(link, HopLink):
                if link.network is not None:
                    like = [x for x in away if x.network == link.network]
                    why = ("factory" if link.network == sik.FACTORY_ID else
                           "shared" if link.network in self.shared else "unregistered")
                    sure = "likely" if why == "unregistered" else sure
                    if not like:
                        # an earlier link may have gone before its ID was known
                        like, sure, why = [x for x in away if x.network is None and x.same_radio(link)], "possibly", "order"
                elif waited < self.WONDER:
                    continue
                else:
                    like, why = [x for x in away if x.same_radio(link)], "order"
            elif isinstance(link, ElrsLink):
                if link.uid4 is not None:
                    like, why = [x for x in away if x.same_radio(link)], "shared"
                else:
                    like, sure, why = [x for x in away if x.uid4 is None and x.same_pattern(link)], "likely", "pattern"
                    if not like and waited < self.GIVE_UP:
                        continue
            elif isinstance(link, FixedLink):
                like, why = [x for x in away if x.same_radio(link)], "frequency"
            else:
                like, why = [x for x in away if x.alike(link, x.width, x.length)], "shape"
            link.compared = True
            if like:
                link.like, link.sure, link.suspected = sorted(x.number for x in like), sure, now
                self.events.append({"kind": "suspected", "t": link.began, "raised": now, "link": link.number,
                                    "like": link.like, "sure": sure, "why": why})

    def _carry_over(self, old, link):
        """Give a link that has come back its old number, ID and history."""
        link.number, link.name, link.first, link.found_at = old.number, old.name, old.first, old.found_at
        link.count += old.count
        link.identified, link.team = getattr(old, "identified", None), old.team
        # the ID has settled it, so any earlier guess about this link goes
        link.compared, link.like, link.sure, link.suspected = True, old.like, old.sure, old.suspected
        if isinstance(link, HopLink):
            link.network = old.network
        self.links.remove(old)

    def _came_back(self, old, link, now):
        """A link listed as new has turned out to be one that went off the air."""
        was = link.number
        if old.active:
            # it was away for less time than it takes to call a link stopped
            self.events.append({"kind": "stopped", "t": old.last, "raised": now, "link": old.number})
        self._carry_over(old, link)
        self.links.sort(key=lambda x: x.number)
        if link.waiting and was == self.number:
            # nobody was told about that name, so the next new link can have it
            self.number -= 1
            self.counts[link.CODE] -= 1
        link.waiting = None
        self.events.append({"kind": "resumed", "t": link.began, "raised": now, "link": link.number, "was": was})

    def _identify(self, now):
        hops = [x for x in self.links if x.active and isinstance(x, HopLink)]
        for link in hops:
            link.identify(now, self.seen - {link.network})
            # too little of the hop order may have been heard to know it at first sight
            old = next((x for x in self.links if isinstance(x, HopLink) and not x.active and x.last < link.began
                        and x.network == link.network and self._tells_apart(x)), None)
            if old is not None:
                self._came_back(old, link, now)
            if link in self.links and link.team != self.networks.get(link.network):
                link.team = self.networks.get(link.network)
                if link.team:
                    self.events.append({"kind": "identified", "t": link.first, "raised": now, "link": link.number,
                                        "label": "%d · %s" % (link.network, link.team)})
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
                old, new = sorted((a, b), key=lambda x: x.began)
                if old.last < new.began:
                    # one after the other is a link that came back, not two that clash
                    if self._tells_apart(old):
                        self._came_back(old, new, now)
                        return
                    continue
                self.warned.add((a.number, b.number))
                self.shared.add(a.network)
                self.events.append({"kind": "shared-id", "t": b.first, "raised": now, "link": b.number,
                                    "links": [a.number, b.number], "network": a.network})

    def _identify_elrs(self, now):
        for link in list(self.links):
            if not (isinstance(link, ElrsLink) and link.active and link.uid4 is None):
                continue
            got = link.identify(self.teams)
            if got:
                link.uid4 = got[0]
                link.team = next((name for name, uid in self.teams if uid == got[0]), None)
                same = [x for x in self.links if x is not link and isinstance(x, ElrsLink) and x.same_radio(link)]
                clash = next((x for x in same if x.last >= link.began), None)
                if same and clash is None and self._tells_apart(link):
                    self._came_back(max(same, key=lambda x: x.last), link, now)
                    continue
                link.identified = now
                self._announce(link, now)
                self.events.append({"kind": "identified", "t": link.first, "raised": now,
                                    "link": link.number, "label": link.label()})
                if clash is not None:
                    self.shared.add(link.uid4)
                    self.warned.add((clash.number, link.number))
                    self.events.append({"kind": "shared-id", "t": link.first, "raised": now, "link": link.number,
                                        "links": [clash.number, link.number], "network": link.label()})

    def _unexplained(self, clean):
        """Packets of unfamiliar width that are not two known links heard as one.

        Links that send at the same moment on neighbouring channels look like
        one wide packet, which starts when one of them was due.
        """
        known = [x for x in self.links if x.active]
        return [p for p in clean if unfamiliar(p.width) and not any(x.due(p) for x in known)]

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
                link.stop()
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
