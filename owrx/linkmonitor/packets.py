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
        self.rest = np.zeros(0, np.uint8)
        self.window = np.repeat(np.hanning(BINS).astype(np.float32), 2)     # for I and Q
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
    __slots__ = ("first", "last", "low", "high", "rows", "total", "head", "tail", "clean", "recent", "peaks", "full", "across")

    def __init__(self, row, low, high, clean):
        self.first = self.last = row
        self.low, self.high = low, high
        self.rows, self.clean = 0, clean
        self.total = np.zeros(BINS)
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

    def _count(self, mask, power):
        self.there += mask.sum(axis=0)
        self.power += power.sum(axis=0)
        self.rows += len(mask)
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
        mask = np.zeros((rows, BINS + 2), np.int8)
        mask[:, 1:-1] = smooth > self.THRESHOLD * rise
        mask[:, :4] = mask[:, -4:] = 0
        self._count(mask[:, 1:-1], power)
        change = np.diff(mask, axis=1)
        row_of, low = np.nonzero(change == 1)
        high = np.nonzero(change == -1)[1]
        runs = [(r, a, b, float(smooth[r, a:b].max()))
                for r, a, b in zip(row_of.tolist(), low.tolist(), high.tolist()) if b - a >= 3]
        strongest = {}
        for r, a, b, top in runs:
            if top > strongest.get(r, (0,))[0]:
                strongest[r] = (top, a, b)
        for r, a, b, top in runs:
            peak, c, d = strongest[r]
            if top < peak * self.SPLASH and a < d + self.NEARBY and b > c - self.NEARBY:
                continue
            for a, b, k in self._parts(a, b, smooth[r], self.row + r):
                line = smooth[r, a:b]
                keep = np.nonzero(line > line.max() * self.DEPTH)[0]
                here = power[r]
                if k is not None:
                    here = np.full(BINS, rise, power.dtype)
                    inside = slice(max(0, self.edges[k]), max(0, self.edges[k + 1]))
                    here[inside] = power[r, inside]
                self._add(self.row + r, a + int(keep[0]), a + int(keep[-1]) + 1, here, rise, found, k)
        self.row += rows
        self._close(found, rise)
        return found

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

    def _parts(self, a, b, line, row):
        """Cut a run at the edges of the channels, if signals on neighbouring ones have grown together.

        Gives (low, high, channel), and one uncut run without a channel if it may be a single signal.
        """
        whole = [(a, b, None)]
        inside = [k for k in range(len(self.edges) - 1) if min(b, self.edges[k + 1]) - max(a, self.edges[k]) >= 4]
        if len(inside) < 2:
            return whole
        filled = self._filled(row)
        peak = float(line[a:b].max())
        strong = np.nonzero(line[a:b] > peak * self.DEPTH)[0]
        low, high = a + int(strong[0]), a + int(strong[-1]) + 1
        if not any(k in filled for k in inside):
            # at least one end must be about where a channel ends, or out of view. Strong signals spread a little
            on_grid = low <= 6 or high >= BINS - 6 or min(abs(low - e) for e in self.edges) <= 9 or min(abs(high - e) for e in self.edges) <= 9
            if high - low <= self.SINGLE or not on_grid:
                return whole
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
                across = row - track.across <= 2 and line[inner].sum() > 0.2 * track.total[inner].sum() / track.rows
            if across:
                parts.append((c, d, k))
        return parts if len(parts) > 1 or any(k in filled for _, _, k in parts) else whole

    def _gap(self, t):
        return self.THIN_GAP if t.high - t.low <= self.THIN else self.GAP

    def _add(self, row, a, b, line, rise, found, channel=None):
        track, clean, alone = None, True, channel is None
        if self.edges and alone and b - a <= self.SINGLE:
            channel = self._channel(a, b)
        for t in self.open:
            if t.last >= row - 1 - self._gap(t) and a < t.high + 3 and b > t.low - 3:
                if channel is not None and min(b, t.high) - max(a, t.low) < 8 and self._fills(t) not in (None, channel):
                    continue        # they touch, but are on neighbouring channels
                track = t
                break
        if track is not None:
            low, high = min(track.low, a), max(track.high, b)
            settled = row - track.first >= self.SETTLE
            joined = (settled and high - low > track.high - track.low + (10 if track.high - track.low > 30 else 5)) or high - low > self.widest
            track.recent = [x for x in track.recent if x[0] > row - 9] + [(row, a, b)]
            lost = max(6, 0.4 * (track.high - track.low))
            # a slow sweep is only ever in one part of its channel, so none of it has left
            left = track.full > 0.5 * track.rows and row - track.first > 16 and (
                min(x[1] for x in track.recent) > track.low + lost or
                max(x[2] for x in track.recent) < track.high - lost)
            lasting = (row - track.first) * self.step > self.LONGEST
            if joined or left or lasting:
                # another signal has joined or left: start again from here
                self.open.remove(track)
                self._finish(track, found, rise, cut=joined or left)
                track, clean = None, not (joined or left)
            else:
                track.low, track.high = low, high
                track.full += b - a > 0.75 * (high - low)
        if track is None:
            track = _Track(row, a, b, clean)
            self.open.append(track)
        if alone:
            track.across = row
        strength = float(line[a:b].sum())
        if track.last != row or not track.rows:
            track.rows += 1
            track.total += line
            track.tail = 0.0
        track.tail += strength
        if track.rows == 1:
            track.head = track.tail
        track.last = row
        if self.sweeps:
            track.peaks.append((row, a + int(line[a:b].argmax())))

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
                self._finish(t, found, rise)
            else:
                still.append(t)
        self.open = still

    def _finish(self, t, found, rise, cut=False):
        if t.rows < 4:
            return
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
