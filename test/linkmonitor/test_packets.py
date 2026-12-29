"""The fast arithmetic that finds packets, against the plain way of doing it."""

from unittest import TestCase

import numpy as np

from owrx.linkmonitor.monitor import RATE_24, SLICE_24
from owrx.linkmonitor.packets import AVERAGE, BINS, PacketFinder, Spectrum
from owrx.linkmonitor.simulator import Elrs24Link, MlrsLink, Scene, WiFi


def plain_power(raw):
    x = raw.astype(float) - 127.5
    x = (x[0::2] + 1j * x[1::2]).reshape(-1, BINS) * np.hanning(BINS)
    power = np.fft.fftshift(np.abs(np.fft.fft(x, axis=1)) ** 2, axes=1)
    return power.reshape(-1, AVERAGE, BINS).mean(axis=1)


def packets(centre, rate, sources, seconds, size=600000):
    spectrum, finder = Spectrum(rate), PacketFinder(rate, centre)
    return [p for raw in Scene(centre, sources, seconds, rate).blocks(size) for p in finder.feed(*spectrum.feed(raw))]


class SpectrumTest(TestCase):
    def test_power_is_that_of_the_plain_formula(self):
        rng = np.random.default_rng(1)
        for rows in (1, 31, 32, 33, 100):
            raw = rng.integers(0, 256, rows * AVERAGE * BINS * 2, dtype=np.uint8)
            fast = np.concatenate([Spectrum(1)._power(raw.reshape(rows, -1)[i:i + 32]) for i in range(0, rows, 32)])
            np.testing.assert_allclose(fast, plain_power(raw), rtol=1e-3, atol=1)

    def test_quarter_is_the_25th_percentile(self):
        rng = np.random.default_rng(2)
        for rows in (1, 2, 4, 5, 6, 7, 8, 9, 100, 1171, 4687):
            power = rng.exponential(1, (rows, BINS)).astype(np.float32)
            np.testing.assert_allclose(Spectrum._quarter(power), np.percentile(power, 25, axis=0), rtol=1e-6)

    def test_samples_left_over_go_into_the_next_block(self):
        raw = np.concatenate(list(Scene(866500000, [], 0.3).blocks()))
        whole, parts = Spectrum(2400000), Spectrum(2400000)
        rows = len(whole.feed(raw)[0])
        self.assertEqual(sum(len(parts.feed(raw[i:i + 3001])[0]) for i in range(0, len(raw), 3001)), rows)


class PacketFinderTest(TestCase):
    def test_wifi_leaves_next_to_nothing(self):
        # it is wider than any link, so it is cut on every row, whether or not it is still growing
        self.assertLess(len(packets(SLICE_24, RATE_24, [WiFi(6, 0.3)], 0.5)), 20)

    def test_the_level_of_a_packet_is_its_own_and_not_its_neighbours(self):
        class Beside(MlrsLink):
            def packets(self, end, rng):
                return [(0.05, 0.03, 863.275e6 + 6 * 525e3, 20, 0), (0.06, 0.0132, 863.275e6 + 7 * 525e3, 32, 0)]

        quiet, loud = sorted(packets(866500000, 2400000, [Beside("osprey", "868", "31 Hz")], 0.15), key=lambda p: p.start)
        self.assertAlmostEqual(loud.level - quiet.level, 12, delta=2.5)
        self.assertAlmostEqual(quiet.width / 1e3, 500, delta=50)

    def test_a_packet_across_two_blocks_is_one(self):
        source = Elrs24Link((163, 31, 76, 136), "LoRa 50 Hz")
        long, short = (packets(SLICE_24, RATE_24, [source], 0.5, size) for size in (600000, 40000))
        self.assertGreater(len(long), 3)
        self.assertEqual([(round(p.start, 4), round(p.end, 4)) for p in short], [(round(p.start, 4), round(p.end, 4)) for p in long])
