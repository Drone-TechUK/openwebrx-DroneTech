"""Finds individual packets in a stream of 8-bit I/Q samples."""

import numpy as np

BINS = 256
AVERAGE = 2


class Spectrum:
    """Turns raw samples into power per frequency bin, relative to the noise."""

    PIECE = 32          # rows worked on at once: few enough to stay in the processor's cache, which is far quicker

    def __init__(self, rate):
        self.rate = rate
        self.step = BINS * AVERAGE / rate
        self.window = np.repeat(np.hanning(BINS).astype(np.float32), 2)     # for I and Q
        self.restart()

    def restart(self):
        """Forget the noise floor, and any samples left over."""
        self.rest = np.zeros(0, np.uint8)
        self.floor = None
        self.recent = []
        self.rise = 1.0

    def feed(self, raw):
        """Return (power relative to the usual floor, current rise of the floor)."""
        raw = np.concatenate((self.rest, raw)) if len(self.rest) else raw
        size = BINS * AVERAGE * 2
        rows = len(raw) // size
        self.rest = raw[rows * size:].copy()
        if not rows:
            return np.zeros((0, BINS), np.float32), self.rise
        raw = raw[:rows * size].reshape(rows, size)
        power = np.empty((rows, BINS), np.float32)
        for first in range(0, rows, self.PIECE):
            power[first:first + self.PIECE] = self._power(raw[first:first + self.PIECE])
        # the dongle always shows a spike at the centre: fill it from both sides
        middle = BINS // 2
        for i in (-1, 0, 1):
            power[:, middle + i] = (power[:, middle - 3] + power[:, middle + 3]) / 2
        self._track_floor(power)
        power /= self.floor
        return power, self.rise

    def _power(self, raw):
        """The mean power in each bin, from the lowest frequency up, of `AVERAGE` spectra for each row."""
        x = raw.reshape(-1, 2 * BINS).astype(np.float32)
        x -= 127.5
        x *= self.window
        x = np.fft.fft(x.view(np.complex64), axis=1).astype(np.complex64, copy=False).view(np.float32)
        x *= x
        power = (x[:, 0::2] + x[:, 1::2]).reshape(len(raw), AVERAGE, BINS).sum(axis=1)
        power /= AVERAGE
        half = BINS // 2
        return np.concatenate((power[:, half:], power[:, :half]), axis=1)

    @staticmethod
    def _quarter(power):
        """The same as np.percentile(power, 25, axis=0), several times as fast."""
        if len(power) < 5:
            return np.percentile(power, 25, axis=0)
        whole, part = divmod(0.25 * (len(power) - 1), 1)
        k = int(whole)
        ordered = power.T.copy()        # along the memory, not across it
        ordered.partition(k, axis=1)
        low = ordered[:, k]
        return low + (ordered[:, k + 1:].min(axis=1) - low) * np.float32(part)

    def _track_floor(self, power):
        # A quarter of the way up from the quietest reading is almost always noise.
        # For two averaged spectra that point sits at 0.4805 of the mean.
        quiet = self._quarter(power) / 0.4805
        if self.floor is None:
            self.floor = self._smooth(self._level(quiet))
        self.rise = max(1.0, float(np.percentile(quiet / self.floor, 25)))
        # do not learn a raised floor as normal
        if self.rise < 1.6:
            self.recent = (self.recent + [quiet])[-40:]
            self.floor = self._smooth(self._level(np.percentile(self.recent, 25, axis=0)))

    @staticmethod
    def _level(quiet):
        """The floor without any signal that is nearly always there: that would soon pass for noise.

        A receiver's own noise differs by less than 3 dB or so across the view.
        """
        return np.minimum(quiet, 2 * np.percentile(quiet, 25))

    @staticmethod
    def _smooth(x):
        padded = np.pad(x, 4, mode="edge")
        return np.convolve(padded, np.ones(9) / 9, "valid")


class Packet:
    """One transmission.

    `clean` means nothing else overlapped it. `begins` means its start time can
    be trusted, even if another signal joined before it ended. `lora` is
    (bandwidth in Hz, spreading factor), if it sweeps as LoRa does.
    """

    __slots__ = ("start", "end", "frequency", "width", "level", "clean", "begins", "lora", "link")

    def __init__(self, start, end, frequency, width, level, clean, begins=None, lora=None):
        self.start, self.end, self.frequency = start, end, frequency
        self.width, self.level, self.clean = width, level, clean
        self.begins = clean if begins is None else begins
        self.lora = lora
        self.link = None

    @property
    def length(self):
        return self.end - self.start


class _Track:
    __slots__ = ("first", "last", "low", "high", "rows", "total", "waiting", "head", "tail", "clean", "recent", "peaks", "full", "across")

    def __init__(self, row, low, high, clean):
        self.first = self.last = row
        self.low, self.high = low, high
        self.rows, self.clean = 0, clean
        self.total = None   # the power in each bin, summed over its rows
        self.waiting = []   # rows of this block that are still to be added to it
        self.head = self.tail = 0.0
        self.recent = []
        self.peaks = []     # the strongest bin in each row
        self.full = 0       # rows in which it filled its whole width
        self.across = row   # the last row in which it reached across its channel, beside another signal


class PacketFinder:
    """Joins neighbouring bins and rows above the noise into packets."""

    THRESHOLD = 4.5     # power over the noise, averaged over seven bins
    DEPTH = 0.015       # ignore skirts this far below a signal's own peak
    SPLASH = 0.006      # ignore islands this far below a stronger signal nearby
    NEARBY = 50         # bins
    GAP, THIN_GAP = 1, 12   # rows that may be missing inside a packet
    THIN = 8            # bins: on-off keyed signals are this narrow
    SETTLE = 6          # rows for a chirp to show its full width
    WIDEST = 80, 110    # bins: more than any single link uses, at 2.4 GHz and below 1 GHz
    LONGEST = 1.0       # seconds: longer signals are reported in pieces
    SWEEPS = 5e6        # samples a second, above which a row is too short to show a LoRa sweep
    LORA = (62500, 125000, 250000, 500000)      # its usual bandwidths, in Hz
    SPELL, SPELLS = 0.25, 10                    # a signal never stops if it is there for so many spells of so many seconds
    # ExpressLRS and mLRS share these channels at 868 MHz: the first one's middle, the spacing and how many.
    # Each signal is 500 kHz wide, so two on neighbouring channels touch
    GRID, GRID_BAND = (863275000, 525000, 13), (863e6, 870e6)
    SINGLE = 68         # bins: a run wider than this holds more than one signal

    def __init__(self, rate, centre):
        self.sweeps = rate < self.SWEEPS
        self.widest = self.WIDEST[self.sweeps]
        self.bin = rate / BINS
        self.step = BINS * AVERAGE / rate
        self.centre = centre
        self.row = 0
        self.open = []
        self.there, self.power, self.rows = np.zeros(BINS), np.zeros(BINS), 0
        self.edges = []         # the bin at which each channel begins, and the last one ends
        if self.sweeps and self.GRID_BAND[0] < centre < self.GRID_BAND[1]:
            first, spread, count = self.GRID
            self.edges = [round((first + (k - 0.5) * spread - centre) / self.bin + BINS / 2) for k in range(count + 1)]
        # the channel at every half bin, or None
        self.at = [next((k for k in range(len(self.edges) - 1) if self.edges[k] <= x / 2 < self.edges[k + 1]), None) for x in range(2 * BINS + 2)]
        self.spells = []        # the share of each spell in which every bin held a signal, and the power there

    def skip(self, rows):
        """Go on after some rows that were not heard."""
        self.row += rows
        self.open = []
        self.there, self.power, self.rows, self.spells = np.zeros(BINS), np.zeros(BINS), 0, []

    def steady(self):
        """Signals that have not stopped for a while, as (frequency, width in Hz, level in dB)."""
        if len(self.spells) < self.SPELLS:
            return []
        always = np.zeros(BINS + 2, np.int8)
        always[1:-1] = np.min([share for share, _ in self.spells], axis=0) > 0.97
        power = np.mean([power for _, power in self.spells], axis=0)
        found, change = [], np.diff(always)
        for a, b in zip(np.nonzero(change == 1)[0].tolist(), np.nonzero(change == -1)[0].tolist()):
            if b - a < 5 or b - a > BINS // 2:
                continue
            shape = np.clip(power[a:b] - 1, 0, None)
            inside = np.nonzero(shape > shape.max() / 10)[0]
            middle = (np.arange(a, b) * shape).sum() / shape.sum()
            found.append((float(self.centre + (middle - BINS / 2) * self.bin), float((inside[-1] - inside[0] + 1) * self.bin),
                          float(10 * np.log10(shape.max()))))
        return found

    def _count(self, low, high, power):
        """Note how often each bin held a signal, from where the runs begin and end."""
        self.there += np.cumsum(np.bincount(low, minlength=BINS) - np.bincount(high, minlength=BINS))
        self.power += power.sum(axis=0)
        self.rows += len(power)
        if self.rows * self.step >= self.SPELL:
            self.spells = (self.spells + [(self.there / self.rows, self.power / self.rows)])[-self.SPELLS:]
            self.there, self.power, self.rows = np.zeros(BINS), np.zeros(BINS), 0

    def feed(self, power, rise):
        found = []
        rows = len(power)
        if not rows:
            return found
        total = np.cumsum(np.pad(power, ((0, 0), (4, 3)), mode="edge"), axis=1)
        smooth = (total[:, 7:] - total[:, :-7]) / 7
        mask = smooth > self.THRESHOLD * rise
        # a run never touches the edge of the view, so each begins and ends in one row
        mask[:, :3] = mask[:, -3:] = False
        mask = mask.ravel()
        change = np.flatnonzero(mask[1:] != mask[:-1]) + 1
        starts, ends = change[0::2], change[1::2]
        self._count(starts % BINS, ends % BINS, power)
        enough = ends - starts >= 3
        starts, ends = starts[enough], ends[enough]
        if len(starts):
            self._runs(starts, ends, smooth, power, rise, found)
        self.row += rows
        for t in self.open:
            self._sum(t, power)
        self._close(found, rise)
        return found

    def _runs(self, starts, ends, smooth, power, rise, found):
        """Add runs of bins above the noise to the packets. `starts` and `ends` count bins through all the rows."""
        flat = smooth.ravel()
        row, low, high = starts // BINS, starts % BINS, starts % BINS + ends - starts
        top = np.maximum.reduceat(flat, np.stack((starts, ends), axis=1).ravel())[::2]

        # leave out what splashes from the strongest run of the row
        begins = np.flatnonzero(np.diff(row, prepend=-1))
        group = np.cumsum(np.diff(row, prepend=-1) != 0) - 1
        peak = np.maximum.reduceat(top, begins)
        first = np.flatnonzero(top == peak[group])
        first = first[np.diff(group[first], prepend=-1) != 0][group]
        splash = (top < peak[group].astype(float) * self.SPLASH) & (low < high[first] + self.NEARBY) & (high > low[first] - self.NEARBY)
        if splash.any():
            kept = ~splash
            starts, row, low, high, top = starts[kept], row[kept], low[kept], high[kept], top[kept]

        # and the skirts of each run
        long = high - low
        owner = np.repeat(np.arange(len(long)), long)
        place = np.arange(len(owner)) + np.repeat(starts - np.cumsum(long) + long, long)
        above = np.flatnonzero(flat[place] > np.repeat(top * self.DEPTH, long))
        edge = np.flatnonzero(np.diff(owner[above], prepend=-1))
        inner = place[above[edge]], place[above[np.append(edge[1:], len(above)) - 1]] + 1
        strength = np.add.reduceat(power.ravel(), np.stack(inner, axis=1).ravel())[::2].tolist()
        inner = (inner[0] - row * BINS).tolist(), (inner[1] - row * BINS).tolist()

        for i, (r, a, b) in enumerate(zip(row.tolist(), low.tolist(), high.tolist())):
            parts = self._parts(a, b, smooth[r], self.row + r, power) if self.edges else None
            if parts is None:
                self._add(r, inner[0][i], inner[1][i], strength[i], power, rise, found)
                continue
            for a, b, k in parts:
                line = smooth[r, a:b]
                keep = np.flatnonzero(line > line.max() * self.DEPTH)
                a, b = a + int(keep[0]), a + int(keep[-1]) + 1
                self._add(r, a, b, float(power[r, a:b].sum()), power, rise, found, k)

    def _sum(self, t, power):
        """Add the power of the rows in which a packet was heard in this block."""
        if t.waiting:
            first, last = t.waiting[0], t.waiting[-1]
            rows = power[first:last + 1] if last - first + 1 == len(t.waiting) else power[t.waiting]
            total = rows.sum(axis=0).astype(float)
            t.total = total if t.total is None else t.total + total
            t.waiting = []

    def _channel(self, low, high):
        """The channel of the grid that such a signal is in, or None."""
        return self.at[low + high]

    def _fills(self, t):
        """The channel of the grid that a signal fills from edge to edge, or None. Other radios are not in the middle of one."""
        k = self._channel(t.low, t.high) if 45 <= t.high - t.low <= self.SINGLE else None
        return k if k is not None and abs(t.low + t.high - self.edges[k] - self.edges[k + 1]) <= 8 else None

    def _filled(self, row):
        """Channels of the grid that a signal has filled until just now, as {channel: its track}."""
        return {self._fills(t): t for t in self.open if t.last >= row - 2 and self._fills(t) is not None}

    def _parts(self, a, b, line, row, power):
        """Cut a run at the edges of the channels, if signals on neighbouring ones have grown together.

        Gives (low, high, channel) for each part, or None if the run may be a single signal.
        """
        inside = [k for k in range(len(self.edges) - 1) if min(b, self.edges[k + 1]) - max(a, self.edges[k]) >= 4]
        if len(inside) < 2:
            return None
        filled = self._filled(row)
        peak = float(line[a:b].max())
        strong = np.nonzero(line[a:b] > peak * self.DEPTH)[0]
        low, high = a + int(strong[0]), a + int(strong[-1]) + 1
        if not any(k in filled for k in inside):
            # at least one end must be about where a channel ends, or out of view. Strong signals spread a little
            on_grid = low <= 6 or high >= BINS - 6 or min(abs(low - e) for e in self.edges) <= 9 or min(abs(high - e) for e in self.edges) <= 9
            if high - low <= self.SINGLE or not on_grid:
                return None
        parts = []
        for k in inside:
            c, d = max(a, self.edges[k]), min(b, self.edges[k + 1])
            top = float(line[c:d].max())
            if top < peak * self.SPLASH:
                continue
            there = np.nonzero(line[c:d] > top * self.DEPTH)[0]
            # the skirt of a stronger neighbour stays near the edge
            reach = max(c + int(there[-1]) + 1 - self.edges[k] if k - 1 in inside else 0, self.edges[k + 1] - c - int(there[0]) if k + 1 in inside else 0)
            across = top == peak or reach > 0.6 * (self.edges[k + 1] - self.edges[k])
            if k in filled:
                # nor may it fill the gap after a packet. A slow sweep is on the near side for a row or two
                track, inner = filled[k], slice(max(0, self.edges[k] + 5), max(0, self.edges[k + 1] - 5))
                track.across = row if across else track.across
                self._sum(track, power)
                across = row - track.across <= 2 and line[inner].sum() > 0.2 * track.total[inner].sum() / track.rows
            if across:
                parts.append((c, d, k))
        return parts if len(parts) > 1 or any(k in filled for _, _, k in parts) else None

    def _gap(self, t):
        return self.THIN_GAP if t.high - t.low <= self.THIN else self.GAP

    def _add(self, r, a, b, strength, power, rise, found, channel=None):
        """Add bins `a` to `b` of row `r` in this block to the packet they belong to, or begin a new one."""
        row, track, clean, over, alone = self.row + r, None, True, None, channel is None
        if self.edges and alone and b - a <= self.SINGLE:
            channel = self._channel(a, b)
        for t in self.open:
            if t.last < row - 2 and t.last < row - 1 - self._gap(t):
                over = [t] if over is None else over + [t]
            elif a < t.high + 3 and b > t.low - 3:
                if channel is not None and min(b, t.high) - max(a, t.low) < 8 and self._fills(t) not in (None, channel):
                    continue        # they touch, but are on neighbouring channels
                track = t
                break
        if over is not None:
            for t in over:
                self.open.remove(t)
                self._finish(t, found, rise, power)
        if track is not None:
            wide, since = track.high - track.low, row - track.first
            low, high = min(track.low, a), max(track.high, b)
            joined = high - low > self.widest or since >= self.SETTLE and high - low > wide + (10 if wide > 30 else 5)
            track.recent.append((row, a, b))
            left = False
            if since > 16:
                lost = max(6, 0.4 * wide)
                # if it is still as wide as ever, nothing has left. Nor has any of a slow sweep, which is only
                # ever in one part of its channel
                if (a > track.low + lost or b < track.high - lost) and track.full > 0.5 * track.rows:
                    recent = [x for x in track.recent[-40:] if x[0] > row - 9]
                    left = min(x[1] for x in recent) > track.low + lost or max(x[2] for x in recent) < track.high - lost
            lasting = since * self.step > self.LONGEST
            if joined or left or lasting:
                # another signal has joined or left: start again from here
                self.open.remove(track)
                self._finish(track, found, rise, power, cut=joined or left)
                track, clean = None, not (joined or left)
            else:
                track.low, track.high = low, high
                track.full += b - a > 0.75 * (high - low)
        if track is None:
            track = _Track(row, a, b, clean)
            self.open.append(track)
        if alone:
            track.across = row
        if track.last != row or not track.rows:
            track.rows += 1
            track.tail = 0.0
            if alone:
                track.waiting.append(r)
            else:
                # without what its neighbours have on their channels
                inside = slice(max(0, self.edges[channel]), max(0, self.edges[channel + 1]))
                line = np.full(BINS, rise, float)
                line[inside] = power[r, inside]
                track.total = line if track.total is None else track.total + line
        track.tail += strength
        if track.rows == 1:
            track.head = track.tail
        track.last = row
        if self.sweeps:
            track.peaks.append((row, a + int(power[r, a:b].argmax())))

    def _lora(self, t):
        """(bandwidth, spreading factor) if the signal sweeps steadily as LoRa does, or None.

        The strongest frequency moves by the same amount from row to row, and jumps back when it
        reaches the edge of the channel. Any other signal stays, or jumps between a few frequencies.
        """
        if len(t.peaks) < 16:
            return None
        rows, peaks = np.array(t.peaks).T
        best = 0.0, None
        for bandwidth in self.LORA:
            across = bandwidth / self.bin
            if abs(t.high - t.low - across - 13) > 4 + 0.35 * across:       # the smoothing adds about 13
                continue
            for factor in range(5, 13):
                each = bandwidth ** 2 / 2 ** factor * self.step / self.bin
                lag = max(1, int(np.ceil(3 / each)))
                if each > 0.9 * across or 2 * lag > len(peaks):
                    continue        # too fast to follow, or too slow to see
                # a row is two spectra, a little apart, and either may have the stronger peak
                reach = 1.2 + (0.25 * min(each, 6) if lag == 1 else 0)
                enough = max(0.45, 0.06 + 6 * reach / across)
                moved = (peaks[lag:] - peaks[:-lag])[rows[lag:] - rows[:-lag] == lag]
                if len(moved) < 8:
                    continue
                for way in (each * lag, -each * lag):
                    # moving half the way round, or hardly at all, could be anything
                    if min(way % across, -way % across) < 2.4:
                        continue
                    fit = float(np.mean((moved - way + reach) % across <= 2 * reach))
                    if fit > max(enough, best[0]):
                        best = fit, (bandwidth, factor)
        return best[1]

    def _close(self, found, rise):
        still = []
        for t in self.open:
            if t.last < self.row - 1 - self._gap(t):
                self._finish(t, found, rise, None)
            else:
                still.append(t)
        self.open = still

    def _finish(self, t, found, rise, power, cut=False):
        if t.rows < 4:
            return
        self._sum(t, power)
        a, b = max(0, t.low - 2), min(BINS, t.high + 2)
        shape = t.total[a:b] / t.rows - rise
        smooth = np.convolve(shape, np.ones(3) / 3, "same")
        top = smooth.max()
        if top <= 0:
            return
        inside = np.nonzero(smooth > top / 10)[0]
        weights = np.clip(shape[inside[0]:inside[-1] + 1], 0, None)
        typical = weights.sum()
        # The middle of the band it fills. A short packet may hold more ones than zeros, or the other
        # way round, and then has more power on one side, so high peaks count for no more than the rest
        weights = np.minimum(weights, top / 4)
        middle = (np.arange(len(weights)) * weights).sum() / weights.sum() + inside[0] + a
        start = t.first + 1 - min(1.0, max(0.05, t.head / max(typical, 1e-9)))
        end = t.last + min(1.0, max(0.05, t.tail / max(typical, 1e-9)))
        found.append(Packet(float(start * self.step), float(end * self.step),
                            float(self.centre + (middle - BINS / 2) * self.bin),
                            float((inside[-1] - inside[0] + 1) * self.bin),
                            float(10 * np.log10(top)), t.clean and not cut, t.clean,
                            self._lora(t) if self.sweeps else None))
