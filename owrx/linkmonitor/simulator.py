"""Simulated RTL-SDR input for the link monitor.

Produces the same stream of 8-bit I/Q samples that `rtl_sdr` writes, so the
detector runs unchanged on simulated and real signals. Hop orders, windows and
packet times follow the open firmware of each radio:

  SiK         github.com/ArduPilot/SiK (tdm.c, freq_hopping.c, main.c)
  ExpressLRS  github.com/ExpressLRS/ExpressLRS (common.cpp, FHSS.cpp)

Signal strengths, fading and message sizes are assumptions, not measurements.
"""

import numpy as np

from owrx.linkmonitor import elrs as sik_elrs
from owrx.linkmonitor import sik

class SikLink:
    """A pair of SiK telemetry radios: an aircraft end and a ground end."""

    kind = "SiK telemetry"
    width = 128000

    def __init__(self, net_id, band, start=0.0, stop=1e9, air_db=25.0, ground_db=35.0,
                 air_rate=900, ground_rate=60, duty=100, ppm=0.0, crystals=(0.0, 0.0)):
        self.net_id, self.band, self.start, self.stop = net_id, band, start, stop
        self.levels = (air_db, ground_db)
        self.rates = (air_rate, ground_rate)
        self.duty, self.ppm = duty, ppm
        # parts in a million by which each end is off frequency
        self.crystals = crystals

    def packets(self, end, rng):
        window, silence, byte = sik.timing()
        channels = sik.channels(self.net_id, *self.band)
        clock = 1 + self.ppm * 1e-6
        step = (window + silence) * clock
        queue, average = [0.0, 0.0], [0.0, 0.0]
        out, t, n = [], self.start + rng.uniform(0, step), rng.integers(10)
        while t < min(end, self.stop):
            own = n % 2
            turn_end, now, yielded = t + window * clock, t + 0.0008, False
            sent = [0.0, 0.0]
            waiting = [self.duty < 100 and average[i] >= self.duty for i in (0, 1)]
            for i in (0, 1):
                queue[i] = min(queue[i] + self.rates[i] * step * rng.uniform(0.6, 1.4), 2000)
            sender = own
            while not waiting[sender]:
                size = min(queue[sender], 249, (turn_end - now) / byte - 17)
                if size < 12:
                    if sender != own or yielded:
                        break
                    size, yielded = 0, True
                length = (17 + size) * byte
                if now + length > turn_end:
                    break
                out.append((now, length, channels[n % 10] * (1 + self.crystals[sender] * 1e-6), self.levels[sender], sender))
                queue[sender] -= size
                sent[sender] += length
                now += length + rng.uniform(0.0015, 0.004)
                if yielded and sender == own:
                    sender = 1 - own
            average[own] = 0.95 * average[own] + 0.05 * 100 * sent[own] / (2 * (window + silence))
            t += step
            n += 1
        return out

    def waveform(self, count, rate, rng):
        bits = rng.integers(0, 2, count * 64000 // rate + 3) * 2.0 - 1
        shape = bits[(np.arange(count) * (64000 / rate)).astype(np.int64)]
        smooth = np.convolve(shape, np.ones(19) / 19, "same")
        return np.exp(2j * np.pi * np.cumsum(smooth) * 32000 / rate)


# ExpressLRS EU868: first channel frequency, spacing, channel count (lib/FHSS/FHSS.cpp)
ELRS_EU868 = (863275000, 525000, 13)
# packets a second -> (spreading factor, seconds on air, packets per hop)
ELRS_900 = {200: (6, 0.00438, 4), 100: (7, 0.00877, 4), 50: (8, 0.01856, 4), 25: (9, 0.02995, 2)}


class ElrsLink:
    """An ExpressLRS 868 MHz control link, hopping on its real ID-seeded order."""

    kind = "ExpressLRS 868"
    width = 500000

    def __init__(self, uid4, packet_rate=100, start=0.0, stop=1e9, ground_db=35.0, air_db=18.0,
                 telemetry=32, ppm=0.0, version=0):
        self.uid4, self.packet_rate, self.start, self.stop = uid4, packet_rate, start, stop
        self.levels, self.telemetry, self.ppm, self.version = (air_db, ground_db), telemetry, ppm, version
        self.sequence = sik_elrs.fhss_sequence(sik_elrs.uid_seed(uid4, version), ELRS_EU868[2])

    def packets(self, end, rng):
        start_f, spread, count = ELRS_EU868
        _, length, hop = ELRS_900[self.packet_rate]
        interval = (1 + self.ppm * 1e-6) / self.packet_rate
        out, t, n = [], self.start + rng.uniform(0, interval), int(rng.integers(len(self.sequence)) * hop)
        while t < min(end, self.stop):
            channel = self.sequence[(n // hop) % len(self.sequence)]
            sender = 0 if n % self.telemetry == self.telemetry - 1 else 1
            frequency = (start_f + channel * spread) * (1 + self.ppm * 1e-6)
            out.append((t, length, frequency, self.levels[sender], sender))
            t += interval
            n += 1
        return out

    def waveform(self, count, rate, rng):
        factor = ELRS_900[self.packet_rate][0]
        symbol = 2 ** factor / 500000
        t = np.arange(count) / rate
        index = (t / symbol).astype(np.int64)
        offsets = rng.integers(0, 2 ** factor, index[-1] + 1) / 2 ** factor
        offsets[:8] = 0
        position = (t / symbol - index + offsets[index]) % 1.0
        return np.exp(2j * np.pi * np.cumsum((position - 0.5) * 500000) / rate)


class Hopper:
    """A made-up hopping link, for signals the monitor has no name for."""

    kind = "Unknown"

    def __init__(self, channels, width, length, interval, start=0.0, stop=1e9, level_db=28.0):
        self.channels, self.width, self.length, self.interval = channels, width, length, interval
        self.start, self.stop, self.levels = start, stop, (level_db, level_db)

    def packets(self, end, rng):
        times = np.arange(self.start + rng.uniform(0, self.interval), min(end, self.stop), self.interval)
        return [(float(t), self.length, float(rng.choice(self.channels)), self.levels[0], 0) for t in times]

    def waveform(self, count, rate, rng):
        # frequency-shift keying at half a bit per hertz, which fills about `width`
        bits = rng.integers(0, 2, int(count * self.width / 2 / rate) + 3) * 2.0 - 1
        shape = bits[(np.arange(count) * (self.width / 2 / rate)).astype(np.int64)]
        return np.exp(2j * np.pi * np.cumsum(shape) * self.width / 4 / rate)


class KeyFob:
    """A one-button remote: a few short on-off bursts on one frequency."""

    kind = "Key fob"
    width = 128000

    def __init__(self, frequency, presses, level=30.0):
        self.frequency, self.presses, self.levels = frequency, presses, (level, level)

    def packets(self, end, rng):
        return [(p + i * 0.062, 0.045, self.frequency, self.levels[0], 0)
                for p in self.presses if p < end for i in range(6)]

    def waveform(self, count, rate, rng):
        bits = rng.integers(0, 2, count * 4000 // rate + 2)
        return bits[(np.arange(count) * (4000 / rate)).astype(np.int64)].astype(np.complex128)


class NoiseBurst:
    """Something that raises the noise across the whole view."""

    kind = "Broadband noise"

    def __init__(self, start, stop, rise_db):
        self.start, self.stop, self.rise_db = start, stop, rise_db


class Scene:
    """Everything on the air, rendered as the receiver would hear it."""

    # noise power across the view, relative to full scale
    NOISE_DB = -40.0

    def __init__(self, centre, sources, seconds, rate=2400000, seed=1):
        self.centre, self.rate, self.seconds, self.seed = centre, rate, seconds, seed
        self.noises = [s for s in sources if isinstance(s, NoiseBurst)]
        self.links = [s for s in sources if not isinstance(s, NoiseBurst)]
        rng = np.random.default_rng(seed)
        self.packets = []
        for i, link in enumerate(self.links):
            fade = rng.normal(0, 1.8, int(seconds) * 2 + 4)
            for t, length, f, level, sender in link.packets(seconds, rng):
                k = t * 2
                a = fade[int(k)] * (1 - k % 1) + fade[int(k) + 1] * (k % 1)
                self.packets.append((t, length, f, level + (a if sender == 0 else a / 3), i))
        self.packets.sort()

    def blocks(self, size=600000):
        """Yield uint8 I/Q, `size` samples at a time, as rtl_sdr writes it."""
        rng = np.random.default_rng(self.seed + 1000)
        noise = 10 ** (self.NOISE_DB / 20) / np.sqrt(2)
        # what a real dongle adds: a tilt across the band and a spike at the centre
        pending, queue, position = [], iter(self.packets), 0
        following = next(queue, None)
        total = int(self.seconds * self.rate)
        while position < total:
            count = min(size, total - position)
            t = (position + np.arange(count)) / self.rate
            gain = np.full(count, noise)
            for n in self.noises:
                gain[(t >= n.start) & (t < n.stop)] *= 10 ** (n.rise_db / 20)
            x = (rng.standard_normal(count) + 1j * rng.standard_normal(count)) * gain
            while following and following[0] * self.rate < position + count:
                pending.append(self._render(following, rng))
                following = next(queue, None)
            keep = []
            for start, wave in pending:
                a, b = max(start, position), min(start + len(wave), position + count)
                if a < b:
                    x[a - position:b - position] += wave[a - start:b - start]
                if start + len(wave) > position + count:
                    keep.append((start, wave))
            pending = keep
            x += 0.012 + 0.008j
            raw = np.empty(count * 2)
            raw[0::2], raw[1::2] = x.real, x.imag
            yield np.clip(np.round(raw * 127.5 + 127.5), 0, 255).astype(np.uint8)
            position += count

    def _render(self, packet, rng):
        t, length, frequency, level, i = packet
        count, start = int(length * self.rate), int(t * self.rate)
        offset = frequency - self.centre
        # levels are quoted above the noise in the signal's own bandwidth
        power = self.NOISE_DB + level + 10 * np.log10(self.links[i].width / self.rate)
        if abs(offset) > self.rate * 0.56:
            return start, np.zeros(0)
        # the dongle's filter weakens the outer edges of its view
        edge = abs(offset) / (self.rate / 2)
        power -= 30 * max(0.0, edge - 0.9) / 0.1
        wave = self.links[i].waveform(count, self.rate, rng)
        turn = np.exp(2j * np.pi * offset / self.rate * np.arange(count) + 2j * np.pi * rng.random())
        return start, wave * turn * 10 ** (power / 20)

    def truth(self):
        out = []
        for i, link in enumerate(self.links):
            mine = [p for p in self.packets if p[4] == i and abs(p[2] - self.centre) < self.rate * 0.47]
            out.append({
                "kind": link.kind,
                "start": round(mine[0][0], 3) if mine else None,
                "stop": round(mine[-1][0] + mine[-1][1], 3) if mine else None,
                "packets": len(mine),
            })
        return out
