"""Identifying a 2.4 GHz ExpressLRS link by sweeping across its 80 channels.

At 2.4 GHz an ExpressLRS link hops over 80 channels spread across 80 MHz, more
than a HackRF hears at once (about 20 MHz). So the receiver sweeps: it dwells on
one 20 MHz window, then retunes to the next, and over time catches hops all
across the band. The tracker works out the hop timing, numbers each hop it sees
(counting through the windows it was not listening to), and matches the pattern
of (hop number, channel) pairs against the hop order each registered team's ID
would use. A handful of agreeing channels identifies the link.

Packet timings and the hop order follow the ExpressLRS firmware. Signal
strengths, sweep timing and missed packets are assumptions, not measurements.
"""

import numpy as np

from owrx.linkmonitor import elrs

BAND = (2400400000, 2479400000)
CHANNELS = 80
SPREAD = (BAND[1] - BAND[0]) / (CHANNELS - 1)          # 1 MHz between channels
SYNC = CHANNELS // 2

# a few of the ExpressLRS 2.4 GHz rates: name -> (packet interval s, hop every N packets)
RATES = {"FLRC 1000 Hz": (0.001, 2), "FLRC 500 Hz": (0.002, 2),
         "LoRa 500 Hz": (0.002, 4), "LoRa 250 Hz": (0.004, 4), "LoRa 150 Hz": (0.006666, 4)}


def channel_of(frequency):
    return int(round((frequency - BAND[0]) / SPREAD))


def frequency_of(channel):
    return BAND[0] + channel * SPREAD


class Elrs24Link:
    """A 2.4 GHz ExpressLRS control link transmitting on its real hop sequence."""

    def __init__(self, uid4, rate="LoRa 250 Hz", start=0.0, stop=1e9, level_db=22.0, ppm=0.0, version=0):
        self.uid4, self.rate, self.start, self.stop = uid4, rate, start, stop
        self.level_db, self.ppm, self.version = level_db, ppm, version
        self.sequence = elrs.fhss_sequence(elrs.uid_seed(uid4, version), CHANNELS)

    def packets(self, end, rng):
        interval, hop = RATES[self.rate]
        interval *= 1 + self.ppm * 1e-6
        offset = frequency_of(0) * self.ppm * 1e-6      # crystal shifts every channel the same way
        out, t, n = [], self.start + rng.uniform(0, interval), rng.integers(len(self.sequence))
        while t < min(end, self.stop):
            channel = self.sequence[(n // hop) % len(self.sequence)]
            out.append((t, channel, frequency_of(channel) + offset, self.level_db + rng.normal(0, 1.5)))
            t += interval
            n += 1
        return out


class Sweeper:
    """A HackRF stepping a 20 MHz window across the band, one dwell at a time."""

    def __init__(self, window=20e6, dwell=0.04, retune=0.002, floor_db=8.0, miss=0.1, seed=0):
        centres = np.arange(BAND[0] + window / 2, BAND[1] + window / 2, window)
        self.windows = [(c - window / 2, c + window / 2) for c in centres]
        self.dwell, self.retune, self.floor_db, self.miss = dwell, retune, floor_db, miss
        self.rng = np.random.default_rng(seed)

    def window_at(self, t):
        """The window being listened to at time t, or None during a retune."""
        step = self.dwell + self.retune
        k = int(t / step)
        if t - k * step < self.dwell:
            return self.windows[k % len(self.windows)]
        return None

    def detections(self, packets):
        """(time, channel) for packets that landed in the window being heard."""
        out = []
        for t, channel, frequency, level in packets:
            window = self.window_at(t)
            if window is None or not (window[0] <= frequency < window[1]):
                continue
            if level < self.floor_db or self.rng.random() < self.miss:
                continue
            measured = channel_of(frequency + self.rng.normal(0, SPREAD * 0.05))
            out.append((t, int(np.clip(measured, 0, CHANNELS - 1))))
        # a few false detections, as noise crossing the bar
        for _ in range(self.rng.poisson(0.2 * (packets[-1][0] if packets else 0))):
            t = self.rng.uniform(0, packets[-1][0]) if packets else 0
            if self.window_at(t):
                out.append((t, int(self.rng.integers(CHANNELS))))
        out.sort()
        return out


class Tracker:
    """Numbers the hops across sweep gaps and identifies the link."""

    HOPS = (2, 4)           # packets per hop in the ExpressLRS 2.4 GHz rates

    def __init__(self, candidates=(), version=0, need=7):
        self.candidates, self.version, self.need = list(candidates), version, need

    def _packet_interval(self, dets):
        """Spacing of packets sent on the same channel back to back."""
        gaps = [b[0] - a[0] for a, b in zip(dets, dets[1:]) if a[1] == b[1] and b[0] - a[0] < 0.05]
        return float(np.median(gaps)) if len(gaps) >= 5 else None

    def _runs(self, dets, interval):
        """Group packets sent back to back on one channel. Each run is one hop."""
        runs = []
        for t, channel in dets:
            if runs and channel == runs[-1][1] and t - runs[-1][2] < interval * 1.8:
                runs[-1][2] = t
            else:
                runs.append([t, channel, t])
        return runs

    def _hop_period(self, runs, interval):
        """A channel lasts one hop, so the longest runs show how many packets a
        hop holds (2 or 4). Missed packets only shorten a run, never lengthen it."""
        lengths = [round((last - start) / interval) + 1 for start, _, last in runs if last > start]
        if len(lengths) < 5:
            return None
        longest = np.percentile(lengths, 92)
        hop = min(self.HOPS, key=lambda h: abs(longest - h))
        return interval * hop

    def identify(self, dets):
        """Return (uid, pairs_used, when) once enough evidence agrees, else None."""
        interval = self._packet_interval(dets)
        if interval is None:
            return None
        runs = self._runs(dets, interval)
        period = self._hop_period(runs, interval)
        if period is None:
            return None
        t0 = runs[0][0]
        times = np.array([t for t, _ in dets])
        # a hop's packets fill the first three quarters of its slot, leaving a
        # quarter empty. Put that empty gap on the hop boundary, then every
        # packet of a hop floors to the same number.
        frac = ((times - t0) / period) % 1
        counts, _ = np.histogram(frac, bins=24, range=(0, 1))
        phase = (np.argmin(counts) + 0.5) / 24
        votes, seen = {}, {}
        for t, channel in dets:
            hop = int(np.floor((t - t0) / period - phase))
            votes.setdefault(hop, {})
            votes[hop][channel] = votes[hop].get(channel, 0) + 1
            seen[hop] = max(seen.get(hop, 0.0), t)
        obs = [(hop, max(v, key=v.get)) for hop, v in sorted(votes.items())]
        when = {hop: seen[hop] for hop in votes}
        got = elrs.match_offset(obs, CHANNELS, self.candidates, self.version, self.need)
        if got is None:
            return None
        uid, agree, off = got
        seq = elrs.fhss_sequence(elrs.uid_seed(uid, self.version), CHANNELS)
        # the time by which the needed number of agreeing hops had been heard
        agreeing = sorted(when[hop] for hop, ch in obs if seq[(off + hop) % len(seq)] == ch)
        settled = agreeing[self.need - 1] if len(agreeing) >= self.need else max(when.values())
        return uid, agree, settled
