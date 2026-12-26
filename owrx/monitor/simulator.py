"""Simulated RTL-SDR input for the link monitor.

Produces the same stream of 8-bit I/Q samples that `rtl_sdr` writes, so the
detector runs unchanged on simulated and real signals. Hop orders, windows and
packet times follow the open firmware of each radio:

  SiK         github.com/ArduPilot/SiK (tdm.c, freq_hopping.c, main.c)
  ExpressLRS  github.com/ExpressLRS/ExpressLRS (common.cpp, FHSS.cpp)

Signal strengths, fading and message sizes are assumptions, not measurements.
"""

import numpy as np

SIK_TICK = 16e-6


def _sik_rng(seed):
    state = seed & 0xFFFFFFFF

    def rand():
        nonlocal state
        state = (state * 1103515245 + 12345) & 0xFFFFFFFF
        return (state >> 16) & 0x7FFF

    return rand


def sik_timing(air_rate=64):
    """Transmit window and silence, in seconds, for an air rate in kbit/s."""
    byte = (8 + 8000000 // (air_rate * 1000)) // 16 + 1
    latency = (8 + 10 // 2) * byte + 13
    window = min(3 * (latency + 249 * byte), 25000, 131 * (1000 // 16))
    return window * SIK_TICK, 2 * latency * SIK_TICK, byte * SIK_TICK


def sik_channels(net_id, low, high, count=10):
    """Channel frequencies in hop order, as the firmware works them out."""
    spacing = (high - low) // (count + 2)
    rand = _sik_rng(net_id)
    skew = (rand() * 625) & 0xFFFF
    if skew & 0x8000:
        skew |= 0xFFFF0000
    base = low + spacing // 2 + (skew % spacing if count > 5 else 0)
    order = list(range(count))
    rand = _sik_rng(net_id)
    for i in range(count - 1):
        j = (rand() & 0xFF) % count
        order[i], order[j] = order[j], order[i]
    return [base + spacing * c for c in order]


class SikLink:
    """A pair of SiK telemetry radios: an aircraft end and a ground end."""

    kind = "SiK telemetry"

    def __init__(self, net_id, band, start=0.0, stop=1e9, air_db=25.0, ground_db=35.0,
                 air_rate=900, ground_rate=60, duty=100, ppm=0.0):
        self.net_id, self.band, self.start, self.stop = net_id, band, start, stop
        self.levels = (air_db, ground_db)
        self.rates = (air_rate, ground_rate)
        self.duty, self.ppm = duty, ppm

    def packets(self, end, rng):
        window, silence, byte = sik_timing()
        channels = sik_channels(self.net_id, *self.band)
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
                out.append((now, length, channels[n % 10], self.levels[sender], sender))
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


# packets a second: (spreading factor, seconds on air, packets per hop)
ELRS_900 = {200: (6, 0.00438, 4), 100: (7, 0.00877, 4), 50: (8, 0.01856, 4), 25: (9, 0.02995, 2)}
ELRS_EU868 = (863275000, 869575000, 13)


class ElrsLink:
    """An ExpressLRS 868 MHz control link."""

    kind = "ExpressLRS 868"

    def __init__(self, uid, packet_rate=100, start=0.0, stop=1e9, ground_db=35.0, air_db=18.0,
                 telemetry=32, ppm=0.0):
        self.uid, self.packet_rate, self.start, self.stop = uid, packet_rate, start, stop
        self.levels, self.telemetry, self.ppm = (air_db, ground_db), telemetry, ppm

    def packets(self, end, rng):
        low, high, count = ELRS_EU868
        _, length, hop = ELRS_900[self.packet_rate]
        order = np.random.default_rng(self.uid)
        interval, out, sequence = (1 + self.ppm * 1e-6) / self.packet_rate, [], []
        while len(sequence) < 256:
            block = list(order.permutation([c for c in range(count) if c != count // 2]))
            sequence += [count // 2] + block
        t, n = self.start + rng.uniform(0, interval), 0
        while t < min(end, self.stop):
            channel = sequence[(n // hop) % len(sequence)]
            sender = 0 if n % self.telemetry == self.telemetry - 1 else 1
            out.append((t, length, low + channel * (high - low) / (count - 1), self.levels[sender], sender))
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


class KeyFob:
    """A one-button remote: a few short on-off bursts on one frequency."""

    kind = "Key fob"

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
        width = 500000 if isinstance(self.links[i], ElrsLink) else 128000
        power = self.NOISE_DB + level + 10 * np.log10(width / self.rate)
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
