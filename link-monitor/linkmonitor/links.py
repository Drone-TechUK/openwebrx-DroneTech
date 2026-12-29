"""Groups packets into radio links, by rhythm and hop pattern.

Nothing here reads the content of a packet: only when it was sent, on what
frequency, how wide it was and how long it lasted.
"""

import statistics
from collections import Counter, defaultdict, deque

import numpy as np

from linkmonitor import elrs, mlrs, sik
from linkmonitor.packets import PacketFinder

# ExpressLRS EU868: first channel frequency, spacing, channel count (lib/FHSS/FHSS.cpp)
ELRS_868_BAND = (863275000, 525000, 13)
ELRS_HOP = {200: 4, 100: 4, 50: 4, 25: 2}
# packets a second, seconds on air, packets per hop
ELRS_24_BAND = (2400400000, 1000000, 80)
ELRS_RATES = ((200, 0.00438, 4), (100, 0.00877, 4), (100, 0.00669, 4), (50, 0.01856, 4), (25, 0.02995, 2))


def band_code(hz):
    """The band part of a link's name."""
    for code, top in (("433", 800e6), ("868", 890e6), ("915", 1.2e9), ("2.4", 4e9)):
        if hz < top:
            return code
    return "5.8"


class Link:
    CODE = "UNK"        # the protocol part of its name
    WIDTH = (0, 0)      # how wide a packet may be to start a link of this type, in Hz
    TAKES = (0, 0)      # and to be counted as one more from it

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

    def owns(self, packet):
        """True if this is part of a packet of the link's own, spoiled by another signal."""
        return False

    def near(self, packet):
        """True if this may well be the link's own, though not when it was expected: enough to make no new link of it."""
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
    opens. Those first packets are the rhythm that tells two links apart. It is
    measured for each link, because the radios time it with a poor oscillator.
    """

    CODE = "SiK"
    WIDTH = (min(x.width[0] for x in sik.SETTINGS), max(x.width[1] for x in sik.SETTINGS))
    OPENING = 0.0007    # seconds from the window opening to the first packet
    SHARP = 0.0015      # seconds the first packet may stray
    EDGE = 0.005        # seconds a packet may overrun its window
    LEAN = 0.0025       # seconds by which the two ends' windows may differ from an even beat
    NEEDED = 6          # windows that must agree before a link is believed
    UNUSUAL = 14        # the same, for radios not on the usual settings
    LATELY = 120        # packets that are looked at to find a rhythm
    WINDOWS = 40        # windows from which the radio's clock is worked out

    def __init__(self, number, found_at, plan, spacing, setting, first, step, offset, origin, lean):
        # some air speeds are as wide as each other and hop as fast
        rates = [x.rate for x in sik.SETTINGS if x.longest == setting.longest and abs(x.usual_step - step) < sik.CLOCK / 2 * step
                 and x.width[0] < (setting.width[0] + setting.width[1]) / 2 < x.width[1]] or [setting.rate]
        detail = "%s kbit/s" % " or ".join(map(str, sorted(rates))) + (", short windows" if setting.longest == 33 else "")
        super().__init__(number, "SiK telemetry", detail, found_at, first)
        self.plan, self.spacing, self.setting = plan, spacing, setting
        self.TAKES = 0.8 * setting.width[0], 1.2 * setting.width[1]
        # window number `base` opened at `origin`; odd windows open `lean` later than an even beat, and even ones earlier
        self.step, self.offset, self.origin, self.base, self.lean = step, offset, origin, 0, lean
        self.order, self.trust = {}, {}
        # each radio's crystal is slightly off, so allow more room on wider channels
        self.reach = max(12000, 0.075 * spacing)
        self.tones = {}
        self.network, self.identified, self.doubt = None, None, 0
        # the last packet to open a window on time and on its known channel, and any since that prove nothing
        self.proof, self.loose = first, []
        self.opened = deque(maxlen=self.WINDOWS)    # (window number, when its first packet started)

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
        n = self.base + int(n)
        into -= self.lean if n % 2 else -self.lean
        if into + packet.length > self.step + self.EDGE:
            return None
        return n, into

    def due(self, packet):
        into = (packet.start - self.origin) % self.step
        return min(abs(into - self.OPENING), self.step - into) < self.SHARP + abs(self.lean)

    def near(self, packet):
        away = packet.frequency - self.offset - self.channel(packet.frequency) * self.spacing
        return self.TAKES[0] <= packet.width <= self.TAKES[1] and abs(away) < 1.3 * self.reach

    def expects(self, packet):
        """True if this is exactly where and when the link's next window opens."""
        k = self.channel(packet.frequency)
        place = self.slot(packet)
        return (place is not None and packet.begins and self.order.get(place[0] % self.plan.channels) == k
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
        n, into = place[0] % self.plan.channels, place[1]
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
            self._follow(place[0], packet.start)
            if packet.clean:
                self.offset += 0.05 * away
                seen, tone = self.tones.get(n, (0, packet.frequency))
                if abs(tone - packet.frequency) > self.spacing / 2:
                    seen, tone = 0, packet.frequency
                self.tones[n] = seen + 1, tone + (packet.frequency - tone) / min(seen + 1, 10)
        return True

    def _follow(self, n, start):
        """Keep to the radio's own clock, which is never quite right and drifts as it warms."""
        if self.opened and n <= self.opened[-1][0]:
            return
        self.opened.append((n, start))
        numbers, starts = np.array(self.opened).T
        self.base = n
        self.origin, self.step, self.lean = self._clock(numbers, starts, self.setting, n)

    @classmethod
    def _clock(cls, numbers, starts, setting, at=0):
        """(when window `at` opens on an even beat, step, lean) from the windows heard.

        A few windows say little, so this leans on what is known beforehand: how far
        off the oscillator may be, and that both ends' windows are about as long.
        """
        usual = setting.usual_step
        doubt = np.array([1e3, sik.CLOCK / 2 * usual, 0.0006])
        table = np.stack((np.ones(len(numbers)), numbers - at, np.where(numbers % 2, 1.0, -1.0)), 1)
        late = starts - starts[-1] - (numbers - at) * usual
        prior = np.diag(0.0003 ** 2 / doubt ** 2)
        good = np.ones(len(numbers), bool)
        for _ in range(3):
            offset, extra, lean = found = np.linalg.solve(table[good].T @ table[good] + prior, table[good].T @ late[good])
            # another link's packet now and then is taken for one of these: leave out what does not fit
            miss = np.abs(late - table @ found)
            kept = miss <= max(0.0005, 2.5 * np.median(miss))
            if kept.sum() < 5 or (kept == good).all():
                break
            good = kept
        step = min(max(usual + extra, setting.shortest_step), setting.longest_step)
        lean = min(max(lean, -cls.LEAN), cls.LEAN)
        return float(starts[-1] + offset - cls.OPENING), float(step), float(lean)

    def identify(self, now, on_air=()):
        """Work out the network ID from the hop order, and keep checking it."""
        self.respace()
        proven = {}
        for n, k in self.order.items():
            if self.trust.get(n, 0) >= 2:
                seen, tone = self.tones.get(n, (0, 0))
                on_grid = self.offset + k * self.spacing
                proven[n] = tone if seen and self.channel(tone) == k else on_grid
        found = sik.network_id(proven, self.plan, self.spacing, on_air)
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
    def form(cls, pool, number, now, plans=sik.PLANS):
        """Look for one consistent link among unexplained packets."""
        if len(pool) < cls.NEEDED:
            return None
        best = None
        for setting in sik.SETTINGS:
            # the width gives the air speed, and that the rhythm
            alike = [p for p in pool if setting.width[0] <= p.width <= setting.width[1]][-cls.LATELY:]
            needed = cls.NEEDED if setting is sik.SETTINGS[0] else cls.UNUSUAL
            if len(alike) < needed:
                continue
            for plan in plans:
                within = [p for p in alike if plan.low - 50e3 < p.frequency < plan.high + 50e3]
                for spacing in sik.spacings(plan) if len(within) >= needed else ():
                    for group in cls._clusters(within, spacing):
                        fit = cls._fit(group, spacing, setting, plan.channels, needed)
                        if fit and (best is None or fit[0] > best[0][0]):
                            best = fit, plan, spacing, setting
        if best is None:
            return None
        (_, step, origin, lean, sharp), plan, spacing, setting = best
        base = sharp[0].frequency % spacing
        away = [(p.frequency - base + spacing / 2) % spacing - spacing / 2 for p in sharp]
        link = cls(number, now, plan, spacing, setting, sharp[0].start, step, base + sum(away) / len(away), origin, lean)
        for p in sharp:
            place = link.slot(p)
            if place:
                link.order[place[0] % plan.channels] = link.channel(p.frequency)
                link.trust[place[0] % plan.channels] = 2
                if not link.opened or place[0] > link.opened[-1][0]:
                    link.opened.append((place[0], p.start))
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
    def _beats(cls, starts, setting, needed, tries=3):
        """The steps at which most packets start together, as (step, when a window opened)."""
        m, span = len(starts), starts[-1] - starts[0]
        fine = cls.SHARP / max(1.0, span / setting.longest_step)
        steps = np.arange(setting.shortest_step, setting.longest_step + fine, fine)
        phase = np.sort(starts[None, :] % steps[:, None], axis=1)
        ring = np.concatenate((phase, phase + steps[:, None]), axis=1)
        # for each step, the most packets that start within one short span, and where that span begins
        most, at = np.zeros(len(steps), int), np.zeros(len(steps), int)
        for n in range(needed, m + 1):
            within = ring[:, n - 1:n - 1 + m] - phase <= 2 * cls.SHARP
            rows = within.any(axis=1)
            if not rows.any():
                break
            most[rows], at[rows] = n, within[rows].argmax(axis=1)
        found = []
        for k in np.nonzero(most >= max(needed, most.max() - 2))[0]:
            near = ring[k, at[k]:at[k] + most[k]]
            # as many packets, more closely together, is the better step
            found.append((most[k] - near.std() / cls.SHARP, float(steps[k]), float(near.mean() % steps[k])))
        found.sort(key=lambda x: -x[0])
        return [x[1:] for x in found[:tries]]

    @classmethod
    def _fit(cls, group, spacing, setting, channels, needed):
        """The best rhythm in a group: (windows that agree, step, origin, lean, packets)."""
        best = None
        if len(group) < needed:
            return None
        group = sorted(group, key=lambda p: p.start)
        base = group[0].frequency
        if len({round((p.frequency - base) / spacing) for p in group}) < 4:
            return None
        starts = np.array([p.start for p in group])
        for step, phase in cls._beats(starts, setting, needed):
            seats, sharp = {}, []
            for p in group:
                n = round((p.start - phase) / step)
                if abs(p.start - phase - n * step) < 1.4 * cls.SHARP:
                    sharp.append((n, round((p.frequency - base) / spacing), p))
            if len(sharp) < needed:
                continue
            votes = defaultdict(Counter)
            for n, k, p in sharp:
                votes[n % channels][k] += 1
            for slot, count in sorted(votes.items(), key=lambda v: -max(v[1].values())):
                k = next((k for k, _ in count.most_common() if k not in seats.values()), None)
                if k is not None:
                    seats[slot] = k
            agree = [(n, p) for n, k, p in sharp if seats.get(n % channels) == k]
            windows = {n for n, _ in agree}
            span = max(windows) - min(windows) + 1 if windows else 1
            if not (len(windows) >= needed and len(agree) >= 0.8 * len(sharp) and len(seats) >= 4
                    and len(windows) >= (0.5 if len(windows) < 10 else 0.35) * span and (best is None or len(windows) > best[0])):
                continue
            first = min(windows)
            number, opened = np.array([n - first for n, _ in agree]), np.array([p.start for _, p in agree])
            origin, beat, lean = cls._clock(number, opened, setting)
            miss = opened - cls.OPENING - origin - number * beat - np.where(number % 2, lean, -lean)
            if len(windows) < 10 and (np.sqrt(np.mean(miss ** 2)) > 0.00045 or abs(lean) > 0.0006
                                      or abs(beat / setting.usual_step - 1) > 0.012):
                continue        # so few that line up only roughly, or on an unlikely clock, are chance
            best = len(windows), beat, origin, lean, sorted((p for _, p in agree), key=lambda p: p.start)
        if best:
            earlier = cls._opening(group, spacing, best[4])
            if earlier:
                best = best[:2] + (best[2] - earlier,) + best[3:]
        return best

    @classmethod
    def _opening(cls, group, spacing, agreed):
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

    def _against(self, other):
        """How another link's windows line up with this one's: (how many further on they are numbered here,
        channels they are numbered apart, seconds later they open, [whether they agree on each window's channel])."""
        shift = round((other.offset - self.offset) / self.spacing)
        apart = other.origin - self.origin
        best = None
        # the second to speak in a window may start late in it, nearer to the next one
        for further in {round(apart / self.step), int(apart // self.step)}:
            turn = self.base + further - other.base
            both = [(self.order.get((n + turn) % self.plan.channels), k + shift) for n, k in other.order.items()]
            both = [x == y for x, y in both if x is not None]
            if best is None or sum(both) - len(both) / 2 > sum(best[3]) - len(best[3]) / 2:
                best = turn, shift, apart - further * self.step, both
        return best

    def in_step(self, other):
        """True if two links are one pair of radios, seen twice.

        When one end has little to say, the other fills the rest of the window.
        That starts late and looks like a second rhythm, but it is on the same
        channel in the same window.
        """
        if self.setting is not other.setting or self.plan != other.plan:
            return False
        if self.spacing != other.spacing:
            # one of them took the spacing wrongly, but they are on the same frequencies in the same windows
            turn = self._against(other)[0]
            both = [abs(self.tones[(n + turn) % self.plan.channels][1] - tone) < 25e3
                    for n, (_, tone) in other.tones.items() if (n + turn) % self.plan.channels in self.tones]
            return len(both) >= 2 and all(both)
        apart = abs((self.offset - other.offset + self.spacing / 2) % self.spacing - self.spacing / 2)
        if apart > max(10000, 0.07 * self.spacing):
            return False
        turn, shift, late, both = self._against(other)
        if len(both) < 2 and all(both):
            # each may be one end of the pair, heard in its own windows: then the beat is one, and no channel is used twice
            mine = set(self.order.values())
            return abs(late) < 2 * self.SHARP and sum(k + shift in mine for k in other.order.values()) == len(both)
        return len(both) >= 2 and sum(both) >= (0.7 * len(both) if len(both) > 3 else len(both))

    def one_pair(self, other):
        """True if a link found later is this pair of radios again, seen in another way, and not a second pair on its ID."""
        if not self.in_step(other):
            return False
        late = self._against(other)[2]
        if abs(late) < 2 * self.SHARP:
            return True     # one beat
        # If this one has lost the beat, the other has found it. Otherwise one of them is the second to
        # speak in each window, and both would have been heard from the start. If this one is, the real
        # openings may have taken a while to stand out.
        lost = other.opened and self.proof < other.opened[-1][1] - 2.5 * self.step
        return bool(lost) or other.first - self.began < (2.6 if late < 0 else 2.0)

    def absorb(self, other):
        """Take on what a second look at the same radio found."""
        turn, shift, late, _ = self._against(other)
        if other.opened and self.opened and other.opened[-1][1] > self.opened[-1][1] + 2.5 * self.step:
            # this one has lost the beat, and the other has it
            self.origin, self.step, self.base = other.origin, other.step, other.base + turn
            self.lean = -other.lean if turn % 2 else other.lean
            self.opened = deque(((n + turn, t) for n, t in other.opened), self.WINDOWS)
            self.proof = max(self.proof, other.proof)
        elif late < -self.SHARP:
            # the other heard the windows open: this one had only heard the second to speak
            self.origin += late
            self.opened = deque(((n, t + late) for n, t in self.opened), self.WINDOWS)
        if self.spacing != other.spacing:
            # what both heard together settles which spacing is right
            for n, (seen, tone) in other.tones.items():
                self.tones.setdefault((n + turn) % self.plan.channels, (max(2, seen), tone))
            self.respace()
            return
        for n, k in other.order.items():
            n, k = (n + turn) % self.plan.channels, k + shift
            self.order = {m: c for m, c in self.order.items() if c != k}
            self.order[n], self.trust[n] = k, 2

    def respace(self):
        """Change to another spacing that these radios can have, if it fits what was heard clearly better."""
        heard = [(n, tone) for n, (seen, tone) in self.tones.items() if seen >= 2]
        if len(heard) < 5:
            return
        best = None
        for spacing in sik.spacings(self.plan):
            base = heard[0][1]
            numbers = [round((tone - base) / spacing) for _, tone in heard]
            left = [tone - base - k * spacing for (_, tone), k in zip(heard, numbers)]
            middle = statistics.median(left)
            miss = max(abs(x - middle) for x in left)
            if best is None or miss < best[0]:
                best = miss, spacing, base + middle
        miss, spacing, offset = best
        if spacing != self.spacing and miss < 9000:
            first = round((offset - self.plan.low) / spacing)
            self.spacing, self.offset = spacing, offset - first * spacing
            self.reach = max(12000, 0.075 * spacing)
            self.order = {n: self.channel(tone) for n, tone in heard}
            self.trust = dict.fromkeys(self.order, 2)
            self.tones = {n: self.tones[n] for n in self.order}
            self.frequencies = Counter(self.order.values())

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
        for turn in range(self.plan.channels):
            both = [(a[n], b[(n + turn) % self.plan.channels]) for n in a if (n + turn) % self.plan.channels in b]
            if len(both) >= 4 and all(x == y for x, y in both):
                return True
        return False


class RepeatingLink(Link):
    """A link on a strict timetable, whose channels repeat in a fixed order that comes from its ID.

    `uid4` is the registered ID that explains the order, once one does: four bytes for
    ExpressLRS, a bind phrase for mLRS.
    """

    uid4, release, identified = None, None, None

    def period(self):
        """How many hops the order has before it repeats."""
        raise NotImplementedError

    def heard(self):
        """The hops heard so far, as arrays of hop numbers and channels, without any that say nothing."""
        raise NotImplementedError

    def identify(self, teams):
        """The registered ID that explains what was heard, as (ID, hops that agree, phase, variant), or None."""
        raise NotImplementedError

    def label(self):
        """What to show for the ID."""
        raise NotImplementedError

    def same_beat(self, other):
        """True if both keep one beat, so that they are one transmitter listed twice."""
        return False

    def same_radio(self, other):
        # Only the same ID is the same link; rate alone is not enough. A link that has just
        # appeared has no ID yet, so LinkTracker asks this again once the ID is known.
        return self.uid4 is not None and self.uid4 == other.uid4

    def same_pattern(self, other, need=12):
        """True if both follow one hop order, whoever it belongs to.

        The order repeats, so what the earlier link did at each place in it is
        lined up with the later one at every possible phase.
        """
        period = self.period()
        if other.period() != period:
            return False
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


class ElrsLink(RepeatingLink):
    """ExpressLRS on 868/915 MHz: wide chirps on a strict timetable."""

    CODE = "ELRS"
    WIDTH, TAKES = (420e3, 600e3), (380e3, 600e3)
    BAND = ELRS_868_BAND
    TOLERANCE = 0.0004
    HOPS = 400          # the most recent hops kept for working out the ID

    def __init__(self, number, found_at, rate, length, origin, first):
        super().__init__(number, "ExpressLRS 868", "%d packets a second" % rate, found_at, first)
        self.packet_rate, self.length, self.interval, self.origin = rate, length, 1.0 / rate, origin
        self.hop_interval = ELRS_HOP.get(rate, 4)
        self.reference = first
        self.hops = {}
        self.uid4, self.release, self.identified = None, None, None

    def take(self, packet):
        super().take(packet)
        if packet.begins:
            # number the hop, and which 868 channel it was on
            n = round((packet.start - self.reference) / self.interval)
            hop = n // self.hop_interval
            start_f, spread, count = self.BAND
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
        return elrs.match_offset(obs, self.BAND[2], [u for _, u in teams], need=need)

    def period(self):
        return elrs.sequence_count(self.BAND[2])

    def label(self):
        return "%s · %s" % (":".join("%02x" % b for b in self.uid4), self.team) if self.uid4 else None

    def heard(self):
        """The hops heard so far, as arrays of hop numbers and channels, without the sync channels."""
        return self.telling([(hop, max(v, key=v.get)) for hop, v in self.hops.items()])

    def telling(self, pairs):
        # Every ID has the sync channel at the same place, so it says nothing. Which channel that is
        # depends on the release, but only the sync channel comes round at one place in every block:
        # or at two next to each other, if the count of hops started part-way through one.
        count = self.BAND[2]
        for channel in elrs.sync_channels(count):
            places = Counter(hop % count for hop, ch in pairs if ch == channel)
            if places and max(n + places[(place + 1) % count] for place, n in list(places.items())) > 0.7 * sum(places.values()):
                pairs = [(hop, ch) for hop, ch in pairs if ch != channel]
        return np.array(pairs, int).reshape(-1, 2).T

    def near(self, packet):
        first, spread, _ = self.BAND
        away = (packet.frequency - first + spread / 2) % spread - spread / 2
        # mLRS uses the same channels, with longer packets
        return (self.TAKES[0] <= packet.width <= self.TAKES[1] and abs(away) < 30e3
                and (packet.length < self.length + 0.0012 or self.several(packet)))

    def several(self, packet):
        """True if this is a few of its packets in a row, with the gaps between them filled by another signal."""
        more = (packet.length - self.length) / self.interval
        return round(more) >= 1 and abs(more - round(more)) * self.interval < 0.0003 and self.due(packet)

    @classmethod
    def resembles(cls, packet):
        """True if a packet could be from an ExpressLRS link that has not been made out yet."""
        return cls.WIDTH[0] <= packet.width <= cls.WIDTH[1] and any(abs(packet.length - x[1]) < 0.0008 for x in ELRS_RATES)

    def late(self, packet):
        x = (packet.start - self.origin) / self.interval
        return (x - round(x)) * self.interval

    def sends(self, start, within=2 * TOLERANCE):
        """True if this link sends a packet at that moment, on whatever channel."""
        x = (start - self.origin) / self.interval
        return abs(x - round(x)) * self.interval <= within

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


# 2.4 GHz modes: name, seconds between packets, seconds on air, packets per hop (src/common.cpp).
# FLRC packets are all the same length, so the faster rhythm is tried first.
ELRS_24_MODES = (("FLRC 1000 Hz", 0.001, 0.000389, 2), ("FLRC 500 Hz", 0.002, 0.000389, 2), ("LoRa 500 Hz", 0.002, 0.001507, 4),
                 ("LoRa 333 Hz", 0.003003, 0.002374, 4), ("LoRa 250 Hz", 0.004, 0.0033, 4), ("LoRa 150 Hz", 0.006666, 0.005871, 4),
                 ("LoRa 100 Hz", 0.01, 0.007605, 4), ("LoRa 50 Hz", 0.02, 0.010798, 2))


class Elrs24Link(ElrsLink):
    """ExpressLRS at 2.4 GHz, heard through a slice of the 80 channels it hops over.

    A link is out of the slice most of the time, but its transmitter keeps a
    strict beat. So its packets are numbered, straight through the gaps, and
    links of one type are told apart by their beat: two transmitters are rarely
    in step to within a few hundredths of a millisecond. When they are, the hop
    order separates them, once it is known.
    """

    WIDTH = TAKES = (0.55e6, 1.4e6)
    BAND = ELRS_24_BAND
    TOLERANCE, DRIFT = 12e-6, 25e-6     # seconds a packet may stray, and more for each second without one
    ASTRAY = 150e-6     # seconds within which a packet on the expected channel is still the link's own
    FOLLOW = 0.3        # how far to move the beat towards each packet, as a share
    CRYSTAL = 30e-6     # how fast or slow a transmitter's clock may run, as a share
    WINDOW = 24e-6      # seconds within which the packets that start a link keep one beat
    SLACK = 120e-6      # seconds a packet's length may differ
    NEEDED = 8          # packets that must agree before a link is believed
    SPARSE = 0.006      # seconds between packets, above which strays are rarely in step
    AWAY = 12           # hops that a link rarely stays out of the slice
    KEPT = 1600         # packets remembered for working out the hop order
    ROUNDS = 3          # times the hop order must repeat before it is taken as learned

    def __init__(self, number, found_at, mode, origin, first):
        Link.__init__(self, number, "ExpressLRS 2.4 GHz", mode[0], found_at, first)
        _, self.interval, self.length, self.hop_interval = mode
        self.nominal = self.interval
        self.origin, self.n = origin, 0         # when the latest packet started, and its number
        self.recent = deque(maxlen=self.KEPT)   # (number, channel, time of the beat) of each packet
        self.stays = [0] * self.hop_interval    # how often a packet stayed on the channel of the one before
        self.known_turn = None
        self.learning = None    # the packet number from which the hop order was learned
        self.order, self.trust = {}, {}         # the channel at each place in the hop order
        self.uid4, self.release, self.identified = None, None, None

    @classmethod
    def on_grid(cls, frequency):
        """The channel number, or None if this is not on an ExpressLRS channel."""
        first, spread, count = cls.BAND
        channel = round((frequency - first) / spread)
        return channel if 0 <= channel < count and abs(frequency - first - channel * spread) < 0.25 * spread else None

    def place(self, packet):
        """(packet number, seconds late)."""
        steps = round((packet.start - self.origin) / self.interval)
        return self.n + steps, packet.start - self.origin - steps * self.interval

    def in_time(self, packet, late):
        return abs(late) <= self.TOLERANCE + self.DRIFT * abs(packet.start - self.origin)

    def due(self, packet):
        return self.in_time(packet, self.place(packet)[1])

    def turn(self):
        """Which packet number, counted within a hop, is a hop's first. None until that is clear."""
        if self.known_turn is not None:
            return self.known_turn
        least = min(self.stays)
        others = sum(self.stays) - least
        enough = others >= 4 * (self.hop_interval - 1) and least <= 0.1 * others / (self.hop_interval - 1)
        return self.stays.index(least) if enough else None

    def spot(self, n, turn):
        """The place in the repeating hop order that packet n belongs to."""
        return (n - turn) // self.hop_interval % elrs.sequence_count(self.BAND[2])

    def same_beat(self, other):
        # 50 and 100 Hz links stay as long on a channel, so clipped packets can pass one off as the other
        if self.nominal * self.hop_interval != other.nominal * other.hop_interval:
            return False
        beat = min(self.nominal, other.nominal)
        apart = (self.origin - other.origin + beat / 2) % beat - beat / 2
        return abs(apart) < 2 * self.TOLERANCE + self.CRYSTAL * abs(self.origin - other.origin)

    def matches(self, packet):
        if not packet.begins:
            return False
        n, late = self.place(packet)
        channel = self.on_grid(packet.frequency)
        if channel is None or not self.in_time(packet, late) or packet.length > self.length + self.SLACK:
            return False
        if packet.clean and packet.length < self.length - self.SLACK:
            return False
        turn = self.turn()
        if turn is None:
            return True
        if self.recent and (n - turn) // self.hop_interval == (self.recent[-1][0] - turn) // self.hop_interval:
            return channel == self.recent[-1][1]        # a hop has one channel
        spot = self.spot(n, turn)
        if spot not in self.order:
            # after a few rounds, a place where it was never heard is one outside the slice
            return self.learning is None or n - self.learning < self.ROUNDS * elrs.sequence_count(self.BAND[2]) * self.hop_interval
        if self.order[spot] != channel and self.trust[spot] >= 2:
            if self.uid4 is None:
                self.trust[spot] -= 1       # it may have been learned wrongly
            return False
        return True

    def near(self, packet):
        return False

    def owns(self, packet):
        """True if this link was sending about then and there.

        The packet ran into another, or was timed badly. Or it is only the last part of
        one: a burst of Wi-Fi can cut a packet in two.
        """
        turn = self.turn()
        if turn is None or not packet.begins:
            return False
        steps = int((packet.start - self.origin + self.ASTRAY) // self.interval)
        due = self.origin + steps * self.interval
        if packet.start > due + self.ASTRAY and packet.end > due + self.length + self.SLACK:
            return False
        spot, channel = self.spot(self.n + steps, turn), self.on_grid(packet.frequency)
        return channel is not None and self.order.get(spot) == channel and self.trust[spot] >= 2

    def take(self, packet):
        Link.take(self, packet)
        n, late = self.place(packet)
        channel, turn = self.on_grid(packet.frequency), self.turn()
        if self.recent:
            if n == self.recent[-1][0] + 1 and channel == self.recent[-1][1]:
                self.stays[n % self.hop_interval] += 1
                if sum(self.stays) > 40 * self.hop_interval:
                    self.stays = [x / 2 for x in self.stays]    # let old mistakes fade
        # follow the beat gently: now and then a packet's start is measured badly
        self.origin, self.n = packet.start - (1 - self.FOLLOW) * late, n
        if self.recent:
            t, m = self.recent[0][2], self.recent[0][0]
            if (n - m) * self.nominal > 2:
                # its crystal is a little fast or slow: measure the beat it really keeps
                self.interval = min(max((self.origin - t) / (n - m), self.nominal * (1 - self.CRYSTAL)), self.nominal * (1 + self.CRYSTAL))
        self.recent.append((n, channel, self.origin))
        if self.uid4 is None and self.turn() is not None:
            if self.turn() != turn:
                self.order, self.trust, self.learning = {}, {}, self.recent[0][0]
                for m, ch, _ in self.recent:
                    self.learn(m, ch)
            else:
                self.learn(n, channel)

    def learn(self, n, channel):
        spot = self.spot(n, self.turn())
        if self.trust.get(spot, 0) <= 0:
            self.order[spot], self.trust[spot] = channel, 1
        elif self.order[spot] == channel:
            self.trust[spot] = min(6, self.trust[spot] + 1)

    def gave(self, packets):
        """True if packets on this link's beat are its own, at places in its hop order it had not learned.

        Another link in step with it would mostly be on the wrong channel for places that it has.
        While this link has no clear hop order, it may be two in step. What is left over then says
        nothing sure, and the count is meant to be a minimum, so it makes no new link.
        """
        if self.uid4 is not None:
            return False
        turn = self.turn()
        if turn is None:
            return True
        known = [(self.order[spot], self.on_grid(p.frequency)) for p in packets
                 for spot in [self.spot(self.place(p)[0], turn)] if spot in self.order]
        return sum(a != b for a, b in known) < 0.25 * len(packets)

    def pairs(self):
        """The hops heard lately, as (hop number, channel)."""
        turn, hops = self.turn(), {}
        if turn is not None:
            for n, channel, _ in self.recent:
                hops.setdefault((n - turn) // self.hop_interval, Counter())[channel] += 1
        return [(hop, max(c, key=c.get)) for hop, c in hops.items()]

    def heard(self):
        return self.telling(self.pairs())

    def identify(self, teams, need=8):
        """The registered ID whose hop order these packets follow: (ID, hops that agree, phase, release), or None.

        Each ID is tried at every phase, in every release of ExpressLRS. It must explain
        a good share of what was heard, not all of it: two links in step look like one at
        first. Naming one of them fixes its hop order, and the other's packets no longer fit.
        """
        if self.uid4 is not None:
            return None
        packets = [(n, ch) for n, ch, _ in list(self.recent)[-160:]]
        if len(packets) < need or not teams:
            return None
        count = self.BAND[2]
        best = (0,)
        for turn in range(self.hop_interval):
            heard = Counter(((n - turn) // self.hop_interval, ch) for n, ch in packets)
            fits = elrs.agreements(heard, count, [uid for _, uid in teams])
            if fits.max() > best[0]:
                best = (int(fits.max()), turn) + tuple(int(x) for x in np.unravel_index(fits.argmax(), fits.shape))
        if not best[0]:
            return None
        _, turn, who, which, phase = best
        uid, release = teams[who][1], list(elrs.RELEASES)[which]
        order, period = elrs.hop_order(uid, count, release), elrs.sequence_count(count)
        sequence = order.tolist()
        n, heard = np.array(packets).T
        telling = heard != elrs.sync_channel(count, release)
        # Packets of one hop come together, and the order repeats. So the evidence is how many
        # different places in it agree: one coincidence that comes round again proves no more.
        spots = (phase + (n - turn) // self.hop_interval) % period
        agreeing = len(set(spots[(order[spots] == heard) & telling].tolist()))
        if agreeing < max(need, 0.35 * len(set(spots[telling].tolist()))):
            return None
        self.known_turn = turn
        self.order = {spot: sequence[(phase + spot) % period] for spot in range(period)}
        self.trust = dict.fromkeys(self.order, 6)
        # drop what another link in step with this one sent, and keep to this one's beat
        kept = [(n, ch, t) for n, ch, t in self.recent if self.order[self.spot(n, self.known_turn)] == ch]
        # a few of the other's packets fit by chance, so take the beat that most agree on
        self.interval = self.nominal
        beat = statistics.median(t - n * self.interval for n, _, t in kept[-24:])
        last = kept[-1][2]
        kept = [(n, ch, t) for n, ch, t in kept
                if abs(t - n * self.interval - beat) <= self.TOLERANCE + self.CRYSTAL * (last - t + 0.5)]
        if kept:
            self.recent = deque(kept, self.KEPT)
            self.n = kept[-1][0]
            self.origin = beat + self.n * self.interval
        return uid, agreeing, phase, release

    @classmethod
    def form(cls, pool, number, now):
        pool = [p for p in pool if cls.on_grid(p.frequency) is not None]
        for mode in ELRS_24_MODES:
            _, interval, length, per_hop = mode
            group = [p for p in pool if p.clean and abs(p.length - length) < cls.SLACK]
            if len(group) < 3:
                continue
            if interval > cls.SPARSE:
                # long packets are often cut short by others, but those that started well keep the beat too
                group += [p for p in pool if not p.clean and p.length < length + cls.SLACK]
            if len(group) < cls.NEEDED:
                continue
            group.sort(key=lambda p: p.start)
            # the beat that most packets share
            phase = np.array([p.start % interval for p in group])
            order = np.argsort(phase)
            ring = np.concatenate((phase[order], phase[order] + interval))
            inside = np.searchsorted(ring, ring[:len(group)] + cls.WINDOW + cls.DRIFT * cls.NEEDED * interval, "right") - np.arange(len(group))
            at = int(inside.argmax())
            mine = sorted((group[order[i % len(group)]] for i in range(at, at + int(inside[at]))), key=lambda p: p.start)
            # a stray in step before the link came on is not its first packet
            while len(mine) > 1 and mine[1].start - mine[0].start > cls.AWAY * interval * per_hop:
                mine.pop(0)
            if len(mine) < cls.NEEDED or mine[-1].start - mine[0].start < 0.1 or sum(p.clean for p in mine) < 3:
                continue
            numbers = [round((p.start - mine[0].start) / interval) for p in mine]
            channels = [cls.on_grid(p.frequency) for p in mine]
            # packets of one hop follow each other on one channel: strays that happen to be in step do not
            stays = sum(b == a + 1 and x == y for a, b, x, y in zip(numbers, numbers[1:], channels, channels[1:]))
            if stays < 0.5 * (per_hop - 1) / per_hop * len(mine) or len(set(channels)) < 3:
                continue
            if mode is ELRS_24_MODES[0] and len({n % 2 for n in numbers}) == 1:
                continue        # every second beat only: that is the slower mode
            return cls(number, now, mode, mine[0].start, mine[0].start), mine
        return None

    @classmethod
    def resembles(cls, packet):
        """True if a packet could be from an ExpressLRS link that has not been made out yet."""
        return (cls.WIDTH[0] <= packet.width <= cls.WIDTH[1] and cls.on_grid(packet.frequency) is not None
                and any(abs(packet.length - mode[2]) < cls.SLACK for mode in ELRS_24_MODES))


class MlrsLink(RepeatingLink):
    """mLRS: telemetry and control on one link, with both ends talking in every frame.

    A frame is one packet each way, on one channel. The next frame is on the next
    channel of a short round, so a full round is soon heard.
    """

    CODE = "mLRS"
    LATE = 0.0008       # seconds a packet may stray: the timing is done in software
    CRYSTAL = 40e-6     # how fast or slow the transmitter's clock may run, as a share
    NEEDED = 6          # frames that must agree before a link is believed
    AGAIN = 3           # times that a channel must have come round again as expected
    HIDDEN = 5.0        # seconds for which collisions may hide one of its channels
    APART = 4.0         # decibels between two links before their strength tells them apart
    ROUNDS = 4          # rounds after which a place that was never heard is one out of view
    SURE = 0.005        # the greatest chance of a wrong name that is accepted

    def __init__(self, number, found_at, band, mode, hops, origin, first):
        super().__init__(number, "mLRS", mode[0], found_at, first)
        self.band, self.mode, self.hops = band, mode, hops
        _, self.interval, self.length, _, width = mode
        self.TAKES = 0.6 * width, 1.5 * width
        self.reply = self.length + mlrs.REPLY
        self.origin, self.n = origin, 0         # when frame n began
        self.order, self.trust = {}, {}         # the channel at each place in the round
        self.view = None                        # the lowest and highest frequency that can be heard
        self.start_n = 0
        self.others = set()                     # (place, channel) of another link that keeps the same beat
        self.lately = {}                        # the last frame in which each place was heard
        self.merged = deque(maxlen=100)         # packets of its own that ran into another one
        self.answered = False                   # whether replies have been heard after the first packets

    @staticmethod
    def on_grid(band, frequency):
        """The channel number, or None if this is not on an mLRS channel."""
        near = min(range(len(mlrs.BANDS[band][0])), key=lambda k: abs(mlrs.BANDS[band][0][k] - frequency))
        return near if abs(mlrs.BANDS[band][0][near] - frequency) < (120e3 if band == "2.4" else 25e3) else None

    @classmethod
    def alike(cls, packet, mode):
        return abs(packet.length - mode[2]) < 0.02 * mode[2] + 0.0002 and 0.7 * mode[4] <= packet.width <= 1.35 * mode[4]

    @classmethod
    def starts(cls, packet, mode):
        """When packets of this mode may have started that are all, or the first or last part, of what was heard.

        Two radios that send on one channel at nearly the same moment are heard as one long packet. It
        starts when the first of them did, and ends with the other.
        """
        if not packet.clean or cls.alike(packet, mode):
            return [packet.start]
        if mode[2] < packet.length < 3 * mode[1] and 0.7 * mode[4] <= packet.width <= 1.35 * mode[4]:
            return [packet.start, packet.end - mode[2]]
        return []

    @classmethod
    def resembles(cls, packet, band):
        """True if a packet could be from an mLRS link that has not been made out yet."""
        return any(cls.alike(packet, mode) for mode in mlrs.MODES[band]) and cls.on_grid(band, packet.frequency) is not None

    def period(self):
        return self.hops

    def label(self):
        # the phrase itself would let someone else join the link, so it is not shown
        return "bind phrase · %s" % self.team if self.uid4 else None

    def place(self, start):
        """(frame number, seconds late as its first packet or as the reply, whichever is nearer)."""
        since = start - self.origin
        k = int((since + self.interval * 0.1) // self.interval)
        late = since - k * self.interval
        return self.n + k, late if abs(late) < abs(late - self.reply) else late - self.reply

    def in_time(self, start, late):
        return abs(late) <= self.LATE + self.CRYSTAL * abs(start - self.origin)

    def due(self, packet):
        return self.in_time(packet.start, self.place(packet.start)[1])

    def seat(self, packet):
        """(frame number, seconds late) if the packet, or an end of it, is where and when this link sends, or None."""
        channel = self.on_grid(self.band, packet.frequency)
        for start in self.starts(packet, self.mode):
            n, late = self.place(start)
            if self.in_time(start, late) and channel is not None and self.order.get(n % self.hops) == channel:
                return n, late
        return None

    def matches(self, packet):
        channel = self.on_grid(self.band, packet.frequency)
        if channel is None or not packet.begins:
            return False
        if packet.clean and not self.alike(packet, self.mode):
            return self.band != "2.4" and self.seat(packet) is not None
        n, late = self.place(packet.start)
        if not self.in_time(packet.start, late):
            return False
        place = n % self.hops
        if place not in self.order:
            return n - self.start_n < self.ROUNDS * self.hops and channel not in self.order.values() and (place, channel) not in self.others
        if self.order[place] != channel:
            # another link may keep the same beat, so this proves something only if the right channel is silent
            if packet.clean and n - self.lately.get(place, n) > 2 * self.hops:
                self.trust[place] -= 1
                if self.trust[place] <= 0:
                    del self.order[place]
            return False
        return True

    def near(self, packet):
        return self.TAKES[0] <= packet.width <= self.TAKES[1] and self.on_grid(self.band, packet.frequency) in self.order.values()

    def owns(self, packet):
        """True if this link was sending about then and there, though the packet looks different: it ran into another."""
        n, late = self.place(packet.start)
        inside = -0.0005 < late < self.length or abs(late) < 0.002
        channel = self.on_grid(self.band, packet.frequency)
        return inside and packet.length < self.length + 0.001 and channel is not None and self.order.get(n % self.hops) == channel

    def take(self, packet):
        super().take(packet)
        if packet.clean and not self.alike(packet, self.mode):
            self.merged.append(packet)
        self._heard(packet)

    def share(self, packet):
        """Count a packet that another link has taken, if this one sent a part of it."""
        if packet.link == self.number or packet.clean and self.alike(packet, self.mode) or self.seat(packet) is None:
            return
        self.count += 1
        self.last = max(self.last, packet.end)
        self.first, self.began = min(self.first, packet.start), min(self.began, packet.start)
        self._heard(packet)

    def _heard(self, packet):
        n, late = self.seat(packet) or self.place(packet.start)
        if packet.clean and self.alike(packet, self.mode):
            self.answered = self.answered or packet.start - self.origin - (n - self.n) * self.interval > self.reply / 2
        self.origin, self.n = self.origin + (n - self.n) * self.interval + 0.2 * late, n
        place, channel = n % self.hops, self.on_grid(self.band, packet.frequency)
        if self.order.get(place, channel) == channel:
            self.order[place] = channel
            self.trust[place] = min(8, self.trust.get(place, 0) + 1)
            self.lately[place] = n

    def precedes(self, link):
        """True if a link found later is the first speaker of this one, of which only the replies have been heard."""
        if self.mode is not link.mode or self.hops != link.hops or self.answered:
            return False
        frames = (self.origin - self.reply - link.origin) / self.interval
        turn = round(frames)
        if abs(frames - turn) * self.interval > 2 * self.LATE:
            return False
        # frame n of this link is frame n + turn of the other
        both = [(self.order.get((place - link.n - turn + self.n) % self.hops), channel) for place, channel in link.order.items()]
        return any(a == b for a, b in both) and all(a in (None, b) for a, b in both)

    def lacked(self, link):
        """What a link found on this one's beat adds to its order, if that is only a channel not heard before, or None.

        Collisions can hide a channel for a while. Two links rarely share a beat, and if they do they are
        likely to want one channel, or one place in the round, for themselves.
        """
        if self.mode is not link.mode or self.hops != link.hops or link.first - self.began > self.HIDDEN:
            return None
        for lag in (0.0, self.reply):
            frames = (link.origin - lag - self.origin) / self.interval
            turn = round(frames)
            if abs(frames - turn) * self.interval <= self.LATE + self.CRYSTAL * abs(link.origin - self.origin):
                break
        else:
            return None
        more = {(place - link.n + turn + self.n) % self.hops: channel for place, channel in link.order.items()}
        for place, channel in more.items():
            if (place, channel) in self.others or self.order.get(place, channel) != channel:
                return None
            if place not in self.order and channel in self.order.values():
                return None
        return more

    def same_beat(self, other):
        if self.mode is not other.mode:
            return False
        apart = (self.origin - other.origin + self.interval / 2) % self.interval - self.interval / 2
        return abs(apart) < 2 * self.LATE + self.CRYSTAL * abs(self.origin - other.origin)

    def known(self):
        return {place: channel for place, channel in self.order.items() if self.trust[place] >= 2}

    def heard(self):
        pairs = sorted(self.known().items())
        return np.array(pairs, int).reshape(-1, 2).T

    def in_view(self, channel):
        middle, half = mlrs.BANDS[self.band][0][channel], self.mode[4] / 2
        return self.view is None or self.view[0] <= middle - half and middle + half <= self.view[1]

    def chance(self, known, missing):
        """The chance that some other link's order would fit as well, at one phase or another."""
        free = len(mlrs.BANDS[self.band][0]) - 1
        seen = sum(self.in_view(c) for c in range(free + 1)) / (free + 1)
        odds = float(self.hops)
        for k in range(known):
            # each channel is new, and not next to the one before
            odds /= max(3, free - k - 2)
        return odds * (1 - seen) ** missing

    def fits(self, order, known, missing):
        """The phases at which an order puts every channel where it was heard, and the rest out of view."""
        return [turn for turn in range(self.hops)
                if all(order[(place + turn) % self.hops] == channel for place, channel in known.items())
                and sum(self.in_view(order[(place + turn) % self.hops]) for place in missing) <= len(missing) // 6]

    def identify(self, teams):
        """The registered bind phrase that explains the order: (phrase, places that agree, phase, options), or None.

        At 433 MHz every link uses the same two channels, so none can be named there.
        """
        phrases = [uid for _, uid in teams if isinstance(uid, str)]
        known = self.known()
        if self.uid4 is not None or not phrases or len(known) < 3 or self.n - self.start_n < self.ROUNDS * self.hops:
            return None
        missing = [place for place in range(self.hops) if place not in self.order]
        tried, found = 0, []
        for phrase in phrases:
            for order, options in mlrs.variants(phrase, self.band, self.mode[3]).items():
                if len(order) != self.hops:
                    continue
                tried += 1
                for turn in self.fits(order, known, missing)[:1]:
                    found.append((phrase, len(known), turn, options))
        if len({x[0] for x in found}) != 1 or tried * self.chance(len(known), len(missing)) > self.SURE:
            return None
        return found[0]

    def same_pattern(self, other, need=3):
        """True if both follow one round of channels, and it is unlikely that two radios would."""
        if other.mode is not self.mode or other.hops != self.hops:
            return False
        known = other.known()
        missing = [place for place in range(self.hops) if place not in other.order]
        for turn in range(self.hops):
            both = [(self.order.get((place + turn) % self.hops), channel) for place, channel in known.items()]
            agree = sum(a == b for a, b in both)
            extra = sum((place + turn) % self.hops in self.order for place in missing)
            if agree >= need and agree == len(both) and extra == 0 and self.chance(agree, len(missing)) < 0.05:
                return True
        return False

    @classmethod
    def form(cls, pool, number, now, band, known=(), steady=()):
        """Look for one link among these packets, and those that the `known` links took but do not explain.

        `steady` are the ExpressLRS links on the air.
        """
        best = None
        merged = [p for x in known for p in x.merged if p.start > now - 3.2]
        for mode in mlrs.MODES[band]:
            if band == "2.4":
                group = [(p.start, p, cls.on_grid(band, p.frequency)) for p in pool if cls.alike(p, mode)]
            else:
                group = [(start, p, cls.on_grid(band, p.frequency)) for p in pool + merged if p.clean or cls.alike(p, mode)
                         for start in cls.starts(p, mode)]
                group = [x for x in group if not any(y.explains(x[0], x[2]) for y in known)]
                # ExpressLRS runs in step with some modes, so what it does to their packets repeats as well
                group = [x for x in group if cls.alike(x[1], mode) or not any(
                    y.sends(x[0]) if x[0] == x[1].start else y.sends(x[1].end - y.length) for y in steady)]
            group = [x for x in group if x[2] is not None]
            if len(group) < cls.NEEDED:
                continue
            most = mode[3]
            for hops in sorted({min(most, x) for x in (24, 18, 12, 6, 2) if x == most or band == "2.4" and x >= 12}, reverse=True):
                found = cls._round(cls._seats(group, mode, hops), mode, hops, band)
                if found and (best is None or found[0] > best[0]):
                    best = found + (mode, hops)
        if best is None:
            return None
        _, origin, mine, others, order, mode, hops = best
        link = cls(number, now, band, mode, hops, origin, mine[0].start)
        link.others = others
        # it may show only as an end of packets that ran together, and those teach nothing new
        link.order, link.trust = order, dict.fromkeys(order, 1)
        return link, mine

    def explains(self, start, channel):
        n, late = self.place(start)
        return channel is not None and self.in_time(start, late) and self.order.get(n % self.hops) == channel

    @classmethod
    def _seats(cls, group, mode, hops):
        """Channels that are used again and again at one point in the round, as [[phase, channel, packets, answered]].

        `answered` is true if a reply follows on the same channel. Then the packets of both are there, and the
        phase is that of the first.
        """
        _, interval, length, _, _ = mode
        whole, reply = hops * interval, length + mlrs.REPLY
        places = defaultdict(list)
        for start, p, channel in group:
            places[channel].append((start % whole, start, p))
        seats = []
        for channel, heard in places.items():
            heard.sort(key=lambda x: x[0])
            runs = [[heard[0]]]
            for x in heard[1:]:
                if x[0] - runs[-1][0][0] <= 2 * cls.LATE:
                    runs[-1].append(x)
                else:
                    runs.append([x])
            if len(runs) > 1 and runs[0][0][0] + whole - runs[-1][0][0] <= 2 * cls.LATE:
                runs[0] = [(at - whole, *x) for at, *x in runs.pop()] + runs[0]
            again = [(sum(x[0] for x in run) / len(run), [x[1:] for x in run]) for run in runs if len(run) >= 2]
            used = set()
            for a, (at, packets) in enumerate(again):
                b = next((b for b, (other, _) in enumerate(again) if b != a and b not in used
                          and abs((other - at - reply + whole / 2) % whole - whole / 2) <= cls.LATE), None)
                if a not in used and b is not None:
                    used |= {a, b}
                    seats.append((at, channel, packets + again[b][1], True))
            seats += [(at, channel, packets, False) for a, (at, packets) in enumerate(again) if a not in used]
        return seats

    @classmethod
    def _round(cls, seats, mode, hops, band):
        """The best link among such channels, as (frames heard, when a frame began, packets, places of other links, order).

        Two links can happen to keep one beat. Each has one channel at a time and uses it once in a round, so what
        does not fit is another link's.
        """
        _, interval, length, _, _ = mode
        reply, best = length + mlrs.REPLY, None
        off = lambda x: abs((x + interval / 2) % interval - interval / 2)
        for beat, _, _, answered in seats:
            mine = []
            for at, channel, packets, both in seats:
                if off(at - beat) <= cls.LATE:
                    late = 0.0
                elif not both and off(at - beat - reply) <= cls.LATE:
                    late = reply        # only the reply was heard here
                else:
                    continue
                mine.append((round((at - late - beat) / interval) % hops, channel, late, packets))
            mine.sort(key=lambda x: -len(x[3]))
            chosen, level, beside = {}, None, 0
            rest = cls._weaker(mine, hops, band)
            mine = [x for x in mine if x not in rest]
            # a hop never goes to the next channel up or down, except perhaps from the last of a round to the first
            steps = lambda x: sum(abs(x[1] - chosen[near][0]) == 1 for near in ((x[0] - 1) % hops, (x[0] + 1) % hops) if near in chosen)
            while mine:
                fit = [x for x in mine if x[0] not in chosen and all(x[1] != c for c, *_ in chosen.values())
                       and (band == "433" or beside + steps(x) <= 1)]
                if not fit:
                    break
                # of two links on one beat, one is usually stronger
                take = fit[0] if level is None else min(fit, key=lambda x: abs(cls._level(x[3]) - level))
                level = cls._level(take[3]) if level is None else level
                beside += steps(take)
                chosen[take[0]] = take[1:]
                mine.remove(take)
            frames = {}
            for place, (channel, late, packets) in chosen.items():
                for start, p in packets:
                    k = round((start - late - beat) / interval - 0.02)
                    if (k - place) % hops:
                        k = round((start - reply - beat) / interval)
                    frames.setdefault(k, []).append(p)
            again = len(frames) - len(chosen)
            if len(frames) < cls.NEEDED or again < cls.AGAIN * (1 if answered else 2) or len(chosen) < (2 if band == "433" else 1):
                continue
            if best is None or len(frames) > best[0]:
                first = min(frames)
                best = (len(frames), beat + first * interval, sorted({p for x in frames.values() for p in x}, key=lambda p: p.start),
                        {((place - first) % hops, channel) for place, channel, *_ in mine + rest},
                        {(place - first) % hops: channel for place, (channel, *_) in chosen.items()})
        return best

    @classmethod
    def _weaker(cls, seats, hops, band):
        """The channels that are not the most-heard link's, if two links share this beat and one is clearly stronger."""
        level = [cls._level(x[3]) for x in seats]
        # one link is never on two channels at once, nor on one channel twice in a round
        pairs = [(a, b) for a in range(len(seats)) for b in range(a)]
        clash = [(a, b) for a, b in pairs if (seats[a][0] == seats[b][0]) != (seats[a][1] == seats[b][1])]
        # and it hops to the next channel up or down once in a round at most
        beside = [(a, b) for a, b in pairs if band != "433" and abs(seats[a][1] - seats[b][1]) == 1
                  and (seats[a][0] - seats[b][0]) % hops in (1, hops - 1)]
        if len(beside) > 1:
            clash += beside
        apart, middle = max(((abs(level[a] - level[b]), (level[a] + level[b]) / 2) for a, b in clash), default=(0, 0))
        return [x for x, y in zip(seats, level) if (y > middle) != (level[0] > middle)] if apart > cls.APART else []

    @staticmethod
    def _level(packets):
        return max(p.level for _, p in packets)


class LoraLink(Link):
    """A LoRa radio that stays on one channel: a serial module, a tracker or a sensor.

    LoRa sweeps steadily across its channel, which nothing else here does. The sweep
    gives the settings, but says nothing about whose radio it is.
    """

    CODE = "LoRa"
    NEEDED, SPAN = 3, 1.0       # packets, and the seconds they must cover

    def __init__(self, number, found_at, frequency, bandwidth, factor, first):
        super().__init__(number, "LoRa radio", "one channel, %g kHz, spreading factor %d" % (bandwidth / 1e3, factor), found_at, first)
        self.frequency, self.bandwidth, self.factor = frequency, bandwidth, factor
        self.TAKES = 0.5 * bandwidth, 1.6 * bandwidth

    def channel(self, frequency):
        return self.frequency

    def matches(self, packet):
        if abs(packet.frequency - self.frequency) > 0.15 * self.bandwidth:
            return False
        return not packet.clean or packet.lora in (None, (self.bandwidth, self.factor))

    def near(self, packet):
        return abs(packet.frequency - self.frequency) < 0.2 * self.bandwidth

    def same_radio(self, other):
        return (self.bandwidth, self.factor) == (other.bandwidth, other.factor) and abs(self.frequency - other.frequency) < 0.1 * self.bandwidth

    @classmethod
    def form(cls, pool, number, now):
        groups = defaultdict(list)
        for p in pool:
            if p.lora:
                groups[p.lora].append(p)
        for (bandwidth, factor), group in groups.items():
            for p in group:
                mine = [q for q in group if abs(q.frequency - p.frequency) < 0.1 * bandwidth]
                if len(mine) >= cls.NEEDED and max(q.start for q in mine) - min(q.start for q in mine) > cls.SPAN:
                    middle = statistics.median(q.frequency for q in mine)
                    return cls(number, now, middle, bandwidth, factor, min(q.start for q in mine)), mine
        return None


class XbeeLink(Link):
    """An XBee or another radio of the IEEE 802.15.4 standard: 2 MHz wide, on one channel of sixteen."""

    CODE = "XBee"
    FIRST, SPREAD, CHANNELS = 2405e6, 5e6, 16       # channel 11 is the first
    WIDTH, TAKES = (1.3e6, 2.7e6), (1.0e6, 3.2e6)
    LENGTH = (0.0003, 0.0045)
    NEEDED, SPAN = 8, 1.0

    def __init__(self, number, found_at, k, first):
        super().__init__(number, "XBee or similar", "802.15.4, channel %d" % (k + 11), found_at, first)
        self.k = k

    @classmethod
    def on_grid(cls, frequency, reach=120e3):
        k = round((frequency - cls.FIRST) / cls.SPREAD)
        return k if 0 <= k < cls.CHANNELS and abs(frequency - cls.FIRST - k * cls.SPREAD) < reach else None

    @classmethod
    def resembles(cls, packet):
        return (cls.WIDTH[0] <= packet.width <= cls.WIDTH[1] and cls.LENGTH[0] <= packet.length <= cls.LENGTH[1]
                and cls.on_grid(packet.frequency) is not None)

    def channel(self, frequency):
        return self.FIRST + self.k * self.SPREAD

    def matches(self, packet):
        return self.on_grid(packet.frequency, 120e3 if packet.clean else 400e3) == self.k and packet.length <= self.LENGTH[1]

    def near(self, packet):
        # a strong one can be heard faintly on either side of its channel
        return abs(packet.frequency - self.channel(packet.frequency)) < 3.2e6 and packet.width < self.TAKES[1]

    def same_radio(self, other):
        return self.k == other.k

    @classmethod
    def form(cls, pool, number, now):
        alike = [p for p in pool if p.clean and cls.WIDTH[0] <= p.width <= cls.WIDTH[1] and cls.LENGTH[0] <= p.length <= cls.LENGTH[1]]
        groups = defaultdict(list)
        for p in alike:
            k = cls.on_grid(p.frequency)
            if k is not None:
                groups[k].append(p)
        for k, group in groups.items():
            beside = sum(abs(p.frequency - cls.FIRST - k * cls.SPREAD) < 1.5e6 for p in alike)
            # nearly all of what is about there must be right on the channel
            if len(group) >= cls.NEEDED and len(group) >= 0.8 * beside and group[-1].start - group[0].start > cls.SPAN:
                return cls(number, now, k, min(p.start for p in group)), group
        return None


def size(width):
    return "%.1f MHz" % (width / 1e6) if width >= 950e3 else "%d kHz" % max(10, round(width / 1e4) * 10)


class UnlistedLink(Link):
    """A signal that comes again and again and that no supported type explains.

    It is listed so that nothing on the air is missed. All that is known is how it looks,
    so two that look alike share a row: it stands for at least one transmitter.
    """

    KEEP = 3.2          # seconds of packets kept, in case a supported type can make more of them
    ALIVE = 0.3         # the share of its usual packets a second that shows it is still there

    def __init__(self, number, found_at, detail, first):
        super().__init__(number, "Unknown", detail, found_at, first)
        self.recent, self.usual = [], 0.0

    def take(self, packet):
        self.recent = [p for p in self.recent if p.start > packet.start - self.KEEP] + [packet]
        lately = sum(p.start > packet.start - 1 for p in self.recent)
        if lately < self.ALIVE * self.usual:
            # a stray that looks like it now and then does not keep it on the air
            packet.link = None
            return
        self.usual = max(0.99 * self.usual, lately)
        super().take(packet)


class FixedLink(UnlistedLink):
    """Repeated signals on one frequency."""

    NEEDED, SPAN = 6, 2.6       # packets, and the seconds they must cover

    def __init__(self, number, found_at, frequency, width, steady, first):
        detail = "one frequency, never stops" if steady else "stays on one frequency"
        super().__init__(number, found_at, "%s, about %s wide" % (detail, size(width)), first)
        self.frequency, self.width, self.steady = frequency, width, steady
        self.reach = max(12000, 0.1 * width)

    def matches(self, packet):
        return abs(packet.frequency - self.frequency) < self.reach and (not packet.clean or 0.5 < packet.width / self.width < 2)

    def near(self, packet):
        # what runs into a signal that never stops comes out as a mixture of the two
        return abs(packet.frequency - self.frequency) < max(2 * self.reach, (self.width + packet.width) / 2 if self.steady else 0)

    def goes_on(self, now, level):
        """Still there: a signal that never stops has no packets to count."""
        self.last = now
        self.levels = [x for x in self.levels if x[0] > now - 10] + [(now, level)]
        if not self.frequencies:
            self.frequencies[self.frequency] = 1

    def channel(self, frequency):
        return self.frequency

    def same_radio(self, other):
        return abs(self.frequency - other.frequency) < self.reach and 0.7 < other.width / self.width < 1.4

    @classmethod
    def form(cls, pool, number, now):
        for p in pool[-12:]:
            reach = max(10000, 0.06 * p.width)
            group = [q for q in pool if abs(q.frequency - p.frequency) < reach and 0.7 < q.width / p.width < 1.4]
            span = max(q.end for q in group) - min(q.start for q in group)
            # a hopping signal comes back to each of its channels too
            alike = sum(0.8 < q.width / p.width < 1.25 for q in pool)
            if len(group) >= cls.NEEDED and span > cls.SPAN and len(group) >= 0.6 * alike:
                return cls(number, now, statistics.median(q.frequency for q in group), statistics.median(q.width for q in group),
                           False, min(q.start for q in group)), group
        return None


class UnknownLink(UnlistedLink):
    """Repeated signals of one width on several frequencies, all as long as each other or not."""

    NEEDED = 8          # packets before it is believed
    SPAN = 1.0          # seconds they must cover
    PATIENCE = 2.8      # the same, if a supported type sends such packets: it may yet make them out
    MIXED = 20, 60      # packets needed when their lengths differ, below 1 GHz and at 2.4 GHz, where Wi-Fi leaves fragments
    ALIKE = 0.2         # how much width and length may differ, as a share
    CHANNELS = 4        # a thin signal must hop: the rest are remotes and carriers

    def __init__(self, number, found_at, width, length, lora, first):
        super().__init__(number, found_at, "%s, about %s wide" % ("LoRa that hops" if lora else "hops", size(width)), first)
        self.width, self.length = width, length

    @classmethod
    def alike(cls, packet, width, length):
        """`packet` may also be another unknown link: it has a width and a length too."""
        if abs(packet.width - width) > cls.ALIKE * width:
            return False
        return not length or not packet.length or abs(packet.length - length) < cls.ALIKE * length

    def matches(self, packet):
        return packet.clean and self.alike(packet, self.width, self.length)

    @classmethod
    def form(cls, pool, number, now, familiar):
        """`familiar(packet)` is true if some supported type sends packets like it."""
        if len(pool) < cls.NEEDED:
            return None
        groups = []
        for mixed in (False, True):
            best = []
            for p in pool[-12:]:
                group = [q for q in pool if cls.alike(q, p.width, None if mixed else p.length)]
                if len(group) > len(best):
                    best = group
            groups.append((mixed, best))
        # if most packets of this width are of other lengths, their length says nothing
        if len(groups[1][1]) > 1.6 * len(groups[0][1]):
            groups.reverse()
        for mixed, best in groups:
            if len(best) < (cls.MIXED[1 if pool[0].frequency > 1e9 else 0] if mixed else cls.NEEDED):
                continue
            span = max(p.start for p in best) - min(p.start for p in best)
            wait = mixed or sum(map(familiar, best)) > 0.3 * len(best)
            if span < (cls.PATIENCE if wait else cls.SPAN) or (wait and len(best) < 2 * cls.NEEDED):
                continue
            width = statistics.median(p.width for p in best)
            channels = Counter(round(p.frequency / max(width / 2, 20e3)) for p in best)
            if width < 80e3 and len(channels) < cls.CHANNELS:
                continue
            # a radio comes back to its channels. Odds and ends do not
            if mixed and (len(channels) < 3 or sum(n for n in channels.values() if n > 1) < 0.7 * len(best)):
                continue
            length = None if mixed else statistics.median(p.length for p in best)
            lora = sum(p.lora is not None for p in best) > 0.6 * len(best)
            link = cls(number, now, width, length, lora, min(p.start for p in best))
            mine = [p for p in best if link.matches(p)]
            if len(mine) >= cls.NEEDED:
                return link, mine
        return None


class LinkTracker:
    KEEP = 4.0          # seconds an unexplained packet is remembered
    SILENT = 3.0        # seconds without a packet before a link has stopped
    SETTLING = 5.0      # links found this early were already on the air
    HOLD = 1.5          # seconds a new link's alert may wait for its ID: most have one by then
    WONDER = 6.0        # seconds to wait for an ID before comparing hop orders instead
    GIVE_UP = 15.0      # seconds after which a link is not compared with earlier ones any more
    MOST = 24           # links that may be found, or joined to others, in one go
    BROAD = 5e6         # wider than any link looked for here: Wi-Fi, mostly

    def __init__(self, low, high, network_ids=True, teams=()):
        self.low, self.high = low, high
        # working out an ID says something about who is transmitting: get consent
        self.network_ids = network_ids
        # Registered links, as (name, ID): four bytes for ExpressLRS, a number for a SiK network, a bind phrase for mLRS.
        # A SiK radio with channels of its own has a `sik.Plan` as well.
        # `teams.load` refuses an ID that two teams share. If one gets here all the same, both are named.
        owners = defaultdict(list)
        for name, uid, *_ in teams:
            if name not in owners[uid]:
                owners[uid].append(name)
        self.teams = [(" or ".join(names), uid) for uid, names in owners.items() if not isinstance(uid, int)]
        # any radio may be on the factory setting, so it names nobody
        self.networks = {uid: " or ".join(names) for uid, names in owners.items()
                         if isinstance(uid, int) and uid != sik.FACTORY_ID}
        self.checked, self.warned, self.seen = 0.0, set(), set()
        # IDs heard from two links at once, or registered by two teams
        self.shared = {uid for uid, names in owners.items() if len(names) > 1}
        self.links, self.pool, self.events = [], [], []
        self.settled = self.SETTLING    # links found before this were already on the air
        self.number = 0
        # names count from 1 for each protocol; `names` also keeps those of links that have since been joined
        self.band, self.counts, self.names = band_code((low + high) / 2), Counter(), {}
        # the link types to look for in this band
        self.types = (Elrs24Link, MlrsLink, XbeeLink) if self.band == "2.4" else (
            HopLink, ElrsLink, LoraLink) if self.band == "915" else (HopLink, ElrsLink, MlrsLink, LoraLink)
        self.plans = sik.PLANS + tuple(dict.fromkeys(plan for _, _, *more in teams for plan in more if plan and plan not in sik.PLANS))
        self.raised = False
        self.pending = []
        self.brief = []

    def feed(self, packets, now, rise_db=0.0, steady=()):
        for frequency, width, level in steady:
            self._goes_on(frequency, width, level, now)
        active = [x for x in self.links if x.active]        # over a day there may be many more that are not
        for p in sorted(packets, key=lambda p: p.start):
            if p.frequency - p.width / 2 < self.low or p.frequency + p.width / 2 > self.high:
                p.link = 0      # only partly in view
                continue
            # the link that expected it comes first, and unknown types come last
            order = sorted(active, key=lambda x: isinstance(x, UnlistedLink) or -(
                isinstance(x, HopLink) and self._fits(x, p) and x.expects(p)))
            for link in order:
                if link.active and self._fits(link, p) and link.matches(p):
                    link.take(p)
                    for x in self.links:
                        if x is not link and x.active and isinstance(x, MlrsLink):
                            x.share(p)
                    break
            else:
                owner = next((x for x in self.links if x.active and x.owns(p)), None)
                if owner is None:
                    self.pool.append(p)
                else:
                    p.link = owner.number       # two links' packets run together: not a new link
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

    def interrupt(self, now, seconds):
        """The receiver missed some seconds, up to `now`, so no link can be followed across them.

        Those that are still there are found again. That is no news, so it raises no alert.
        """
        for link in self.links:
            if link.active:
                link.stop()
        self.pool = []
        if seconds < now:       # there was something before it
            self.events.append({"kind": "gap", "t": now - seconds, "raised": now, "link": None, "seconds": seconds})
        self.settled = now + self.SETTLING
        events, self.events = self.events, []
        return events

    def _goes_on(self, frequency, width, level, now):
        """A signal that has not stopped for the last few seconds."""
        if width > self.BROAD or not self.low < frequency < self.high:
            return
        for x in self.links:
            if x.active and isinstance(x, FixedLink) and x.steady and abs(x.frequency - frequency) < 0.5 * (x.width + width):
                x.goes_on(now, level)
                return
        self.number += 1
        self.counts[FixedLink.CODE] += 1
        link = FixedLink(self.number, now, frequency, width, True, max(0.0, now - PacketFinder.SPELL * PacketFinder.SPELLS))
        link.name = self.names[self.number] = "%s-%s-%d" % (self.band, link.CODE, self.counts[link.CODE])
        link.goes_on(now, level)
        self.links.append(link)
        link.waiting = {"kind": "present" if link.first < 0.5 else "started", "t": link.first, "raised": now, "link": link.number}
        self._announce(link, now)

    def _fits(self, link, packet):
        """True if a packet is as wide as this type of link sends them."""
        return isinstance(link, UnlistedLink) or link.TAKES[0] <= packet.width <= link.TAKES[1]

    def _familiar(self, packet):
        """True for a packet that a link type looked for in this band could have sent."""
        if self.band == "2.4":
            return Elrs24Link.resembles(packet) or MlrsLink.resembles(packet, self.band) or XbeeLink.resembles(packet)
        return (HopLink.WIDTH[0] <= packet.width <= HopLink.WIDTH[1] or ElrsLink.resembles(packet)
                or MlrsLink in self.types and MlrsLink.resembles(packet, self.band))

    def _look(self, kind, pool, clean, now):
        """One link of a supported type among packets that no link explains, as (link, its packets), or None."""
        number = self.number + 1
        if kind is HopLink:
            return kind.form(pool, number, now, self.plans)
        if kind is MlrsLink:
            active = [x for x in self.links if x.active]
            found = kind.form(pool, number, now, self.band, [x for x in active if isinstance(x, MlrsLink)], [x for x in active if type(x) is ElrsLink])
            if found:
                found[0].view = self.low, self.high
            return found
        right = [p for p in (clean if kind is ElrsLink else pool) if kind.WIDTH == (0, 0) or kind.WIDTH[0] <= p.width <= kind.WIDTH[1]]
        if kind is ElrsLink:
            # two packets in a row can look like one of a slower link, whether both are one link's or not
            fast = [x for x in self.links if x.active and isinstance(x, ElrsLink)]
            right = [p for p in right if not any(x.several(p) for x in fast) and not (
                any(p.length > x.length + 0.0012 and x.sends(p.start, 0.00025) for x in fast)
                and any(p.length > x.length + 0.0012 and x.sends(p.end - x.length, 0.00025) for x in fast))]
        if kind is XbeeLink:
            # two links that send at once on neighbouring channels look like one packet as wide as this
            timed = [x for x in self.links if x.active and isinstance(x, (Elrs24Link, MlrsLink))]
            right = [p for p in right if not any(abs(p.length - x.length) < 0.0003 and x.due(p) for x in timed)]
        return kind.form(right, number, now)

    def _form(self, now):
        # a limit, so that nothing found again and again can hold up the monitor
        for _ in range(self.MOST):
            recent = [p for p in self.pool if p.begins and p.start > now - 3.2]
            clean = [p for p in recent if p.clean]
            # a supported type may still make out what has been listed as unknown
            listed = [p for x in self.links if x.active and isinstance(x, UnlistedLink) for p in x.recent if p.begins and p.start > now - 3.2]
            both = recent + listed
            found = None
            for kind in self.types:
                found = found or self._look(kind, both, [p for p in both if p.clean], now)
            if not found:
                left = self._unexplained(clean)
                found = FixedLink.form(left, self.number + 1, now) or UnknownLink.form(left, self.number + 1, now, self._familiar)
            if not found:
                return
            link, mine = found
            twin = next((x for x in self.links if x.active and isinstance(link, HopLink) and isinstance(x, HopLink)
                         and x.one_pair(link)), None)
            if twin is not None:
                twin.absorb(link)
                self._take_back(twin, mine, now)
                taken = {id(p) for p in mine}
                for p in mine:
                    twin.take(p)
                self.pool = [p for p in self.pool if id(p) not in taken]
                continue
            alike = [x for x in self.links if x.active and isinstance(x, MlrsLink)]
            replies = next((x for x in alike if isinstance(link, MlrsLink) and x.precedes(link)), None)
            if replies is not None:
                replies.origin -= replies.reply
            whole = next((x for x in alike if isinstance(link, MlrsLink) and x.lacked(link) is not None), None)
            if whole is not None:
                for place, channel in whole.lacked(link).items():
                    whole.order.setdefault(place, channel)
                    whole.trust.setdefault(place, 1)
                self._take_back(whole, mine, now)
                taken = {id(p) for p in mine}
                latest = whole.origin, whole.n
                for p in mine:
                    if any(x is not whole and x.number == p.link for x in alike):
                        whole.share(p)
                    else:
                        whole.take(p)
                if whole.n < latest[1]:
                    whole.origin, whole.n = latest
                self.pool = [p for p in self.pool if id(p) not in taken]
                continue
            owner = next((x for x in self.links if x.active and isinstance(x, Elrs24Link) and isinstance(link, Elrs24Link)
                          and x.same_beat(link) and x.gave(mine)), None)
            if owner is not None:
                if owner.turn() is not None:
                    owner.learning = owner.n        # there is more of its hop order to learn
                self._take_back(owner, mine, now)
                taken = {id(p) for p in mine}
                for p in mine:
                    owner.count += 1
                    p.link = owner.number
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
                kind = "present" if now < self.settled else "started"
            began = min(p.start for p in mine)
            for p in mine:
                if isinstance(link, MlrsLink) and any(x.number == p.link for x in alike):
                    link.share(p)       # another link sent the other part of it
                else:
                    link.take(p)
            taken = {id(p) for p in mine}
            self.pool = [p for p in self.pool if id(p) not in taken]
            # sweep up anything else that now fits
            for p in list(self.pool):
                if p.start > began - 0.3 and self._fits(link, p) and link.matches(p):
                    link.take(p)
                    self.pool.remove(p)
                    began = min(began, p.start)
            told = not isinstance(link, UnlistedLink) and self._take_back(link, mine, now)
            self.links.append(link)
            self.links.sort(key=lambda x: x.number)
            if told and kind != "resumed":
                continue        # people have heard of it already, as an unknown signal
            link.waiting = {"kind": kind, "t": began, "raised": now, "link": link.number}
            # an identified link has gone quiet: this may be it, so find out before raising an alarm
            if not (isinstance(link, RepeatingLink) and any(
                    type(x) is type(link) and x.uid4 is not None and x.last < link.began for x in self.links)):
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
            return link.network in self.networks and link.network not in self.shared
        if isinstance(link, RepeatingLink):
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
            elif isinstance(link, RepeatingLink):
                if link.uid4 is not None:
                    like, why = [x for x in away if x.same_radio(link)], "shared"
                else:
                    like, sure, why = [x for x in away if x.uid4 is None and x.same_pattern(link)], "likely", "pattern"
                    if not like and waited < self.GIVE_UP:
                        continue
            elif isinstance(link, (FixedLink, LoraLink, XbeeLink)):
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
                known = a.network is not None and a.network == b.network
                if (a.network is not None and b.network is not None and not known) or (a.number, b.number) in self.warned:
                    continue
                old, new = sorted((a, b), key=lambda x: x.began)
                if old.one_pair(new):
                    # one pair of radios seen twice, not two pairs
                    old.absorb(new)
                    old.count += new.count
                    self.links.remove(new)
                    self.events.append({"kind": "merged", "t": now, "raised": now, "link": new.number, "into": old.number})
                    return
                if not known:
                    continue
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
            if not (isinstance(link, RepeatingLink) and link.active and link.uid4 is None):
                continue
            got = link.identify([x for x in self.teams if isinstance(x[1], str) == isinstance(link, MlrsLink)])
            if got:
                link.uid4, link.release = got[0], got[3]
                link.team = next((name for name, uid in self.teams if uid == got[0]), None)
                same = [x for x in self.links if x is not link and isinstance(x, RepeatingLink) and x.same_radio(link)]
                twin = next((x for x in same if x.active and x.same_beat(link)), None)
                if twin is not None:
                    # one transmitter that was listed twice, not two that clash
                    self._announce(link, now)
                    self.events.append({"kind": "merged", "t": link.began, "raised": now, "link": link.number, "into": twin.number})
                    self._carry_over(twin, link)
                    self.links.sort(key=lambda x: x.number)
                    continue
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
        """Packets that are not one of the listed links', nor two of them heard as one.

        Links that send at the same moment on neighbouring channels look like
        one wide packet, which starts when one of them was due.
        """
        known = [x for x in self.links if x.active]
        return [p for p in clean if p.width <= self.BROAD and not any(x.due(p) or x.near(p) for x in known)]

    def _take_back(self, link, mine, now):
        """Packets that were listed as unknown turn out to be from `link`. True if that was the whole of the unknown row."""
        taken, told = {id(p) for p in mine}, False
        for old in [x for x in self.links if x.active and isinstance(x, UnlistedLink)]:
            if not any(id(p) in taken for p in old.recent):
                continue
            # it took only the packets that show its rhythm, but others there are plainly its own
            gone = [p for p in old.recent if id(p) in taken or link.near(p) or link.owns(p)]
            kept = {id(p) for p in gone}
            old.recent = [p for p in old.recent if id(p) not in kept]
            since = min(p.start for p in gone)
            if len(gone) < 0.5 * (len(gone) + sum(p.start >= since for p in old.recent)):
                continue
            told = True
            self.links.remove(old)
            link.first, link.count = min(link.first, old.first), link.count + old.count - len(gone)
            self.events.append({"kind": "merged", "why": "type", "t": old.first, "raised": now, "link": old.number, "into": link.number})
        return told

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
