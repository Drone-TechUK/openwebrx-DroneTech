"""Simulated RTL-SDR and HackRF input for the link monitor.

Produces the same stream of 8-bit I/Q samples that `rtl_sdr` writes, so the
detector runs unchanged on simulated and real signals. Hop orders, windows and
packet times follow the open firmware of each radio:

  SiK         github.com/ArduPilot/SiK (tdm.c, freq_hopping.c, main.c)
  ExpressLRS  github.com/ExpressLRS/ExpressLRS (common.cpp, FHSS.cpp)
  mLRS        github.com/olliw42/mLRS (fhss.cpp, setup.h, sx-drivers)

Signal strengths, fading and message sizes are assumptions, not measurements.
"""

import numpy as np

from owrx.linkmonitor import elrs as sik_elrs
from owrx.linkmonitor import mlrs, sik

class SikLink:
    """A pair of SiK telemetry radios: an aircraft end and a ground end."""

    kind = "SiK telemetry"

    def __init__(self, net_id, band, start=0.0, stop=1e9, air_db=25.0, ground_db=35.0,
                 air_rate=900, ground_rate=60, duty=100, ppm=0.0, crystals=(0.0, 0.0), clocks=(0.0, 0.0),
                 speed=64, ecc=False, longest=131, spacing=None):
        self.net_id, self.plan, self.start, self.stop = net_id, sik.Plan(*(tuple(band) + (sik.CHANNELS,))[:3]), start, stop
        self.levels = (air_db, ground_db)
        self.rates = (air_rate, ground_rate)
        self.duty, self.ppm = duty, ppm
        # parts in a million by which each end is off frequency
        self.crystals = crystals
        # the share by which each end's timer runs slow. It is a cheap oscillator: 0.01 is not unusual
        self.clocks = clocks
        self.speed, self.ecc, self.longest, self.spacing = speed, ecc, longest, spacing
        self.deviation = sik.DEVIATION[speed]
        self.width = 2 * self.deviation + speed * 1000
        # as the packet finder sees it, down to a tenth of the peak
        self.seems = sum(sik.WIDTHS[speed]) / 2

    def packets(self, end, rng):
        window, silence, byte = sik.timing(self.speed, self.ecc, self.longest)
        # what the firmware allows for a byte is more than it takes
        real = 0.008 / self.speed * (2 if self.ecc else 1)
        largest = 118 if self.ecc else 250
        channels = sik.channels(self.net_id, self.plan, self.spacing)
        hops = len(channels)
        spans = [(window + silence) * (1 + c + self.ppm * 1e-6) for c in self.clocks]
        queue, average = [0.0, 0.0], [0.0, 0.0]
        out, t, n = [], self.start + rng.uniform(0, spans[0]), int(rng.integers(hops))
        while t < min(end, self.stop):
            own = n % 2
            step = spans[own]
            turn_end, now, yielded = t + step - silence, t + 0.0005 + rng.uniform(0, 0.0004), False
            sent = [0.0, 0.0]
            waiting = [self.duty < 100 and average[i] >= self.duty for i in (0, 1)]
            for i in (0, 1):
                queue[i] = min(queue[i] + self.rates[i] * step * rng.uniform(0.6, 1.4), 2000)
            sender = own
            while not waiting[sender]:
                size = min(queue[sender], largest, (turn_end - now) / byte - 17)
                if size < 12:
                    if sender != own or yielded:
                        break
                    size, yielded = 0, True
                # preamble, sync, header, length and checksum, then the data with its two-byte trailer
                length = 0.008 / self.speed * 15 + (2 + size) * real
                if now + length > turn_end:
                    break
                out.append((now, length, channels[n % hops] * (1 + self.crystals[sender] * 1e-6), self.levels[sender], sender))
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
        return gfsk(count, rate, rng, self.speed * 1000, self.deviation)


def gfsk(count, rate, rng, bits, deviation):
    """Frequency-shift keying with a Gaussian filter of bandwidth-time product 0.5, as the usual chips do it."""
    samples = rate / bits
    data = rng.integers(0, 2, int(count / samples) + 3) * 2.0 - 1
    shape = data[(np.arange(count) / samples).astype(np.int64)]
    spread = 0.265 * samples
    reach = np.arange(-int(3 * spread) - 1, int(3 * spread) + 2)
    bell = np.exp(-reach ** 2 / (2 * spread ** 2))
    return np.exp(2j * np.pi * np.cumsum(np.convolve(shape, bell / bell.sum(), "same")[:count]) * deviation / rate)


# ExpressLRS EU868: first channel frequency, spacing, channel count (lib/FHSS/FHSS.cpp)
ELRS_EU868 = (863275000, 525000, 13)
# packets a second -> (spreading factor, seconds on air, packets per hop)
ELRS_900 = {200: (6, 0.00438, 4), 100: (7, 0.00877, 4), 50: (8, 0.01856, 4), 25: (9, 0.02995, 2)}


class ElrsLink:
    """An ExpressLRS 868 MHz control link, hopping on its real ID-seeded order."""

    kind = "ExpressLRS 868"
    width = 500000

    def __init__(self, uid4, packet_rate=100, start=0.0, stop=1e9, ground_db=35.0, air_db=18.0,
                 telemetry=32, ppm=0.0, release=sik_elrs.LATEST):
        self.uid4, self.packet_rate, self.start, self.stop = uid4, packet_rate, start, stop
        self.levels, self.telemetry, self.ppm, self.release = (air_db, ground_db), telemetry, ppm, release
        self.sequence = sik_elrs.hop_order(tuple(uid4), ELRS_EU868[2], release).tolist()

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
        return chirps(count, rate, rng, ELRS_900[self.packet_rate][0], self.width)


def chirps(count, rate, rng, factor, width):
    """A LoRa packet: a few plain chirps, then chirps that start anywhere."""
    symbol = 2 ** factor / width
    t = np.arange(count) / rate
    index = (t / symbol).astype(np.int64)
    offsets = rng.integers(0, 2 ** factor, index[-1] + 1) / 2 ** factor
    offsets[:8] = 0
    position = (t / symbol - index + offsets[index]) % 1.0
    return np.exp(2j * np.pi * np.cumsum((position - 0.5) * width) / rate)


# ExpressLRS at 2.4 GHz: first channel, spacing, channel count (lib/FHSS/FHSS.cpp)
ELRS_ISM24 = (2400400000, 1000000, 80)
# mode -> (LoRa spreading factor or None for FLRC, seconds between packets, seconds on air,
# packets per hop, one packet in this many is the aircraft's), from src/common.cpp
ELRS_24 = {
    "FLRC 1000 Hz": (None, 0.001, 0.000389, 2, 128), "FLRC 500 Hz": (None, 0.002, 0.000389, 2, 128),
    "LoRa 500 Hz": (5, 0.002, 0.001507, 4, 128), "LoRa 333 Hz": (5, 0.003003, 0.002374, 4, 128),
    "LoRa 250 Hz": (6, 0.004, 0.0033, 4, 64), "LoRa 150 Hz": (7, 0.006666, 0.005871, 4, 32),
    "LoRa 100 Hz": (7, 0.01, 0.007605, 4, 32), "LoRa 50 Hz": (8, 0.02, 0.010798, 2, 16),
}


class Elrs24Link:
    """An ExpressLRS 2.4 GHz control link, hopping over all 80 channels on its real ID-seeded order."""

    kind = "ExpressLRS 2.4 GHz"
    width = 812500

    def __init__(self, uid4, mode="LoRa 250 Hz", start=0.0, stop=1e9, ground_db=30.0, air_db=20.0, ppm=0.0,
                 release=sik_elrs.LATEST):
        self.uid4, self.mode, self.start, self.stop, self.ppm = uid4, mode, start, stop, ppm
        self.levels, self.release = (air_db, ground_db), release
        self.sequence = sik_elrs.hop_order(tuple(uid4), ELRS_ISM24[2], release).tolist()

    def packets(self, end, rng):
        first, spread, _ = ELRS_ISM24
        _, interval, length, hop, telemetry = ELRS_24[self.mode]
        interval *= 1 + self.ppm * 1e-6
        n = np.arange(int((min(end, self.stop) - self.start) / interval))
        nonce = n + int(rng.integers(len(self.sequence) * hop))
        times = self.start + rng.uniform(0, interval) + n * interval
        channels = np.array(self.sequence)[nonce // hop % len(self.sequence)]
        frequencies = (first + channels * spread) * (1 + self.ppm * 1e-6)
        air = nonce % telemetry == telemetry - 1
        return [(t, length, f, self.levels[0 if a else 1], 0 if a else 1)
                for t, f, a in zip(times.tolist(), frequencies.tolist(), air.tolist())]

    def waveform(self, count, rate, rng):
        factor = ELRS_24[self.mode][0]
        if factor:
            return chirps(count, rate, rng, factor, self.width)
        # FLRC: smoothed frequency-shift keying at 650 kbit/s
        bits = rng.integers(0, 2, int(count * 650000 / rate) + 3) * 2.0 - 1
        shape = bits[(np.arange(count) * (650000 / rate)).astype(np.int64)]
        blur = max(1, int(rate / 650000 / 2))
        return np.exp(2j * np.pi * np.cumsum(np.convolve(shape, np.ones(blur) / blur, "same")) * 162500 / rate)


class MlrsLink:
    """An mLRS link: a packet each way in every frame, on the channels its bind phrase gives."""

    kind = "mLRS"
    # LoRa spreading factors, from sx-drivers. The rest are frequency-shift keyed
    FACTORS = {("868", "31 Hz"): 5, ("868", "19 Hz"): 6, ("433", "31 Hz"): 5, ("433", "19 Hz"): 6,
               ("2.4", "50 Hz"): 5, ("2.4", "31 Hz"): 6, ("2.4", "19 Hz"): 7}

    def __init__(self, phrase, band="2.4", mode="31 Hz", start=0.0, stop=1e9, ground_db=30.0, air_db=22.0, ppm=0.0,
                 ortho=0, privacy=0):
        self.uid4, self.band, self.start, self.stop, self.ppm = phrase, band, start, stop, ppm
        self.mode = next(m for m in mlrs.MODES[band] if m[0] == mode)
        self.levels = (air_db, ground_db)
        self.width = self.mode[4]
        self.channels = mlrs.channels(mlrs.seed(phrase, ortho, privacy), band, self.mode[3], ortho, mlrs.avoided(phrase) if band == "2.4" else 0)

    def packets(self, end, rng):
        name, frame, length, _, _ = self.mode
        out, t, n = [], self.start + rng.uniform(0, frame), int(rng.integers(len(self.channels)))
        frame *= 1 + self.ppm * 1e-6
        while t < min(end, self.stop):
            f = mlrs.BANDS[self.band][0][self.channels[n % len(self.channels)]] * (1 + self.ppm * 1e-6)
            # the main loop starts the packet when it comes round to it
            began = t + rng.uniform(0, 0.00015)
            out.append((began, length, f, self.levels[1], 1))
            out.append((began + length + mlrs.REPLY + rng.uniform(0, 0.0002), length, f, self.levels[0], 0))
            t += frame
            n += 1
        return out

    def waveform(self, count, rate, rng):
        factor = self.FACTORS.get((self.band, self.mode[0]))
        if factor:
            return chirps(count, rate, rng, factor, self.width)
        return gfsk(count, rate, rng, 650000, 162500) if self.mode[0].startswith("FLRC") else gfsk(count, rate, rng, 100000, 50000)


class LoraModule:
    """A pair of LoRa serial modules, or a tracker: one channel, and packets when there is something to say."""

    kind = "LoRa radio"

    def __init__(self, frequency, bandwidth=125e3, factor=9, size=50, gap=0.3, start=0.0, stop=1e9, levels=(24.0, 32.0), ppm=0.0):
        self.frequency, self.width, self.factor, self.size, self.gap = frequency, bandwidth, factor, size, gap
        self.start, self.stop, self.levels, self.ppm = start, stop, levels, ppm

    def packets(self, end, rng):
        symbol = 2 ** self.factor / self.width
        out, t = [], self.start + rng.exponential(self.gap)
        while t < min(end, self.stop):
            data = rng.uniform(0.5, 1) * self.size
            length = symbol * (12.25 + 8 + 5 * np.ceil(max(0.0, 8 * data - 4 * self.factor + 44) / (4 * self.factor)))
            sender = int(rng.integers(2))
            out.append((t, float(length), self.frequency * (1 + self.ppm * 1e-6), self.levels[sender], sender))
            t += length + 0.02 + rng.exponential(self.gap)
        return out

    def waveform(self, count, rate, rng):
        return chirps(count, rate, rng, self.factor, self.width)


class XbeeLink:
    """XBee modules at 2.4 GHz: short packets on one channel of the IEEE 802.15.4 standard, each answered."""

    kind = "XBee or similar"
    width = 2000000

    def __init__(self, channel=15, rate=40, start=0.0, stop=1e9, levels=(22.0, 28.0)):
        self.frequency, self.rate = 2405e6 + 5e6 * (channel - 11), rate
        self.start, self.stop, self.levels = start, stop, levels

    def packets(self, end, rng):
        out, t = [], self.start + rng.exponential(1 / self.rate)
        while t < min(end, self.stop):
            # 32 microseconds a byte, up to 133 of them, then an acknowledgement
            length = 32e-6 * int(rng.integers(30, 134))
            sender = int(rng.integers(2))
            out.append((t, length, self.frequency, self.levels[sender], sender))
            out.append((t + length + 0.000192, 0.000352, self.frequency, self.levels[1 - sender], 1 - sender))
            t += length + 0.0016 + rng.exponential(1 / self.rate)
        return out

    def waveform(self, count, rate, rng):
        # its shaped offset QPSK is the same as minimum-shift keying at two million chips a second
        chips = rng.integers(0, 2, int(count * 2e6 / rate) + 3) * 2.0 - 1
        return np.exp(2j * np.pi * np.cumsum(chips[(np.arange(count) * (2e6 / rate)).astype(np.int64)]) * 500000 / rate)


class DataRadio:
    """A made-up data radio of a type the monitor does not support: packets of any length, on channels that repeat."""

    kind = "Unknown"

    def __init__(self, channels, bits, deviation, stay=0.05, lengths=(0.003, 0.02), gap=0.012, start=0.0, stop=1e9, levels=(24.0, 30.0)):
        self.channels, self.bits, self.deviation, self.stay = channels, bits, deviation, stay
        self.lengths, self.gap, self.start, self.stop, self.levels = lengths, gap, start, stop, levels
        self.width = 2 * deviation + bits

    def packets(self, end, rng):
        out, t = [], self.start + rng.uniform(0, self.stay)
        while t < min(end, self.stop):
            hop, into = divmod(t - self.start, self.stay)
            length, sender = float(rng.uniform(*self.lengths)), int(rng.integers(2))
            if len(self.channels) > 1 and into + length > self.stay:
                t = self.start + (hop + 1) * self.stay + 0.001
                continue
            out.append((t, length, self.channels[int(hop) % len(self.channels)], self.levels[sender], sender))
            t += length + 0.001 + rng.exponential(self.gap)
        return out

    def waveform(self, count, rate, rng):
        return gfsk(count, rate, rng, self.bits, self.deviation)


class SteadySignal(DataRadio):
    """A transmitter that never stops, as analogue video or a stuck radio would."""

    def __init__(self, frequency, bits=50000, deviation=40000, start=0.0, stop=1e9, level=24.0):
        super().__init__([frequency], bits, deviation, start=start, stop=stop, levels=(level, level))

    def packets(self, end, rng):
        return [(float(t), 0.25, self.channels[0], self.levels[0], 1) for t in np.arange(self.start, min(end, self.stop) - 0.25, 0.25)]


class WiFi:
    """A Wi-Fi network: beacons ten times a second, and data in frames of all lengths."""

    kind = "Wi-Fi"
    width = 16600000

    def __init__(self, channel, load=0.1, level_db=18.0, start=0.0, stop=1e9):
        self.centre = 2407e6 + 5e6 * channel
        self.load, self.levels, self.start, self.stop = load, (level_db, level_db), start, stop

    def packets(self, end, rng):
        out, t, beacon = [], self.start, self.start + rng.uniform(0, 0.1024)
        end = min(end, self.stop)
        while t < end:
            length = rng.uniform(0.0001, 0.0015)
            if self.load and t + length < beacon:
                out.append((t, length, self.centre, self.levels[0], 0))
                t += length + rng.exponential(0.0008 / self.load * (1 - self.load))
            else:
                t = max(t, beacon)
                out.append((t, 0.0011, self.centre, self.levels[0], 0))
                t, beacon = t + 0.0013, beacon + 0.1024
        return [p for p in out if p[0] < end]

    def spectrum(self, count, rate, offset, rng):
        """Noise-like, filling its channel, less whatever falls outside the view."""
        f = np.fft.fftfreq(count, 1 / rate)
        inside = np.abs(f - offset) < self.width / 2
        shape = np.where(inside, rng.standard_normal(count) + 1j * rng.standard_normal(count), 0)
        return np.fft.ifft(shape) * np.sqrt(count / 2 * rate / self.width)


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
            if self.rate > 10e6:
                # the same noise in single precision: there are eight times as many samples to make
                x = rng.standard_normal(2 * count, np.float32).view(np.complex64) * gain.astype(np.float32)
            else:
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
        if hasattr(self.links[i], "spectrum"):
            if abs(offset) > (self.rate + self.links[i].width) / 2:
                return start, np.zeros(0)
            return start, self.links[i].spectrum(count, self.rate, offset, rng) * 10 ** (power / 20)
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
