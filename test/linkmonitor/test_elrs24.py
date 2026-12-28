"""Identifying a 2.4 GHz ExpressLRS link by sweeping across its 80 channels.

The receiver hears only 20 of the 80 MHz at a time, so it sweeps and the tracker
pieces the hop pattern together. Packet timings and the hop order follow the
firmware; sweep timing and missed packets are assumptions.
"""

from unittest import TestCase

import numpy as np

from owrx.linkmonitor.elrs24 import Elrs24Link, Sweeper, Tracker


def sweep(uid, teams, rate="LoRa 250 Hz", ppm=7.0, level=24.0, seconds=8, seed=3, need=8):
    rng = np.random.default_rng(seed)
    packets = Elrs24Link(uid, rate, level_db=level, ppm=ppm).packets(seconds, rng)
    detections = Sweeper(dwell=0.04, retune=0.008, miss=0.15, seed=seed + 1).detections(packets)
    return Tracker(teams, need=need).identify(detections)


class Elrs24Test(TestCase):
    UID = (0xA3, 0x1F, 0x4C, 0x88)

    def test_a_registered_link_is_identified(self):
        teams = [(1, 2, 3, 4), (0x5A, 0x11, 0x90, 0x22), self.UID, (0xDE, 0xAD, 0xBE, 0xEF)]
        got = sweep(self.UID, teams)
        self.assertIsNotNone(got)
        self.assertEqual(got[0], self.UID)

    def test_each_rate_is_identified(self):
        teams = [self.UID, (1, 2, 3, 4)]
        for rate in ("FLRC 1000 Hz", "FLRC 500 Hz", "LoRa 500 Hz", "LoRa 250 Hz", "LoRa 150 Hz"):
            self.assertEqual(sweep(self.UID, teams, rate=rate)[0], self.UID, rate)

    def test_a_one_byte_twin_is_not_confused(self):
        twin = (0xA3, 0x1F, 0x4C, 0x89)
        teams = [twin, self.UID, (1, 2, 3, 4)]
        self.assertEqual(sweep(self.UID, teams)[0], self.UID)

    def test_an_unregistered_link_is_not_matched(self):
        teams = [(1, 2, 3, 4), (0x5A, 0x11, 0x90, 0x22), (0xDE, 0xAD, 0xBE, 0xEF)]
        self.assertIsNone(sweep(self.UID, teams))

    def test_the_hop_timing_is_measured(self):
        rng = np.random.default_rng(3)
        packets = Elrs24Link(self.UID, "LoRa 250 Hz", level_db=24).packets(8, rng)
        det = Sweeper(dwell=0.04, retune=0.008, seed=4).detections(packets)
        tr = Tracker([self.UID])
        interval = tr._packet_interval(det)
        self.assertAlmostEqual(interval, 0.004, places=4)
        self.assertAlmostEqual(tr._hop_period(tr._runs(det, interval), interval), 0.016, places=3)
