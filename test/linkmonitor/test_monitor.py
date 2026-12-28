import os
import tempfile
from unittest import TestCase

from owrx.linkmonitor.history import History, write_png
from owrx.linkmonitor.links import LinkTracker
from owrx.linkmonitor.monitor import Monitor
from owrx.linkmonitor.packets import Packet
from owrx.linkmonitor import sik
from owrx.linkmonitor.simulator import ElrsLink, KeyFob, NoiseBurst, Scene, SikLink

LOW, HIGH = (433050000, 434790000), (865000000, 868000000)


def listen(centre, sources, seconds, seed=1):
    monitor = Monitor(centre)
    for raw in Scene(centre, sources, seconds, seed=seed).blocks():
        monitor.feed(raw)
    return monitor


def kinds(monitor):
    return [e["kind"] for e in monitor.events]


class SimulatorTest(TestCase):
    def test_sik_timing_matches_firmware(self):
        window, silence, byte = sik.timing(64)
        self.assertAlmostEqual(window, 0.113808, 6)
        self.assertAlmostEqual(silence, 0.00416, 6)
        self.assertAlmostEqual(byte, 0.000144, 6)

    def test_each_network_has_its_own_channels(self):
        a, b = sik.channels(25, *LOW), sik.channels(42, *LOW)
        self.assertEqual(len(set(a)), 10)
        self.assertTrue(all(LOW[0] < f < LOW[1] for f in a + b))
        self.assertNotEqual(a, b)


class NetworkIdTest(TestCase):
    def heard(self, network, band, off=0.0, count=10):
        tones = sik.channels(network, *band)
        return {(n + 3) % 10: tones[n] * (1 + off) for n in range(count)}

    def test_hop_order_gives_the_id(self):
        for network in (25, 42, 499):
            for band in (LOW, HIGH):
                step = sik.spacing(*band)
                self.assertEqual(sik.network_id(self.heard(network, band, 8e-6), step), network)

    def test_too_little_evidence_gives_no_id(self):
        self.assertIsNone(sik.network_id(self.heard(25, LOW, count=6), sik.spacing(*LOW)))

    def test_an_order_no_id_makes_gives_no_id(self):
        tones = sorted(sik.channels(25, *LOW))
        self.assertIsNone(sik.network_id(dict(enumerate(tones)), sik.spacing(*LOW)))

    def test_two_radios_on_one_id_raise_a_warning(self):
        monitor = listen(433920000, [SikLink(25, LOW, duty=10), SikLink(25, LOW, start=5, duty=10, ppm=6)], 11, seed=2)
        warning = [e for e in monitor.events if e["kind"] == "shared-id"]
        self.assertEqual([(e["links"], e["network"]) for e in warning], [([1, 2], 25)])

    def test_different_ids_raise_no_warning(self):
        monitor = listen(433920000, [SikLink(n, LOW, duty=10, crystals=(7, -7)) for n in (25, 42, 77)], 8)
        self.assertEqual([x.network for x in sorted(monitor.tracker.links, key=lambda x: x.network)], [25, 42, 77])
        self.assertNotIn("shared-id", kinds(monitor))

    def test_ids_can_be_switched_off(self):
        monitor = Monitor(433920000, network_ids=False)
        for raw in Scene(433920000, [SikLink(25, LOW)], 5).blocks():
            monitor.feed(raw)
        self.assertEqual([x.network for x in monitor.tracker.links], [None])


class MonitorTest(TestCase):
    def test_noise_alone_raises_nothing(self):
        monitor = listen(433920000, [], 6)
        self.assertEqual(monitor.packets, [])
        self.assertEqual(monitor.events, [])

    def test_key_fob_is_not_a_link(self):
        monitor = listen(433920000, [KeyFob(433970000, [1])], 8)
        self.assertEqual(monitor.tracker.links, [])
        self.assertEqual(kinds(monitor), ["brief"])

    def test_new_link_raises_one_alert_within_two_seconds(self):
        monitor = listen(433920000, [SikLink(25, LOW, duty=10), SikLink(42, LOW, start=6, duty=10)], 10)
        self.assertEqual(kinds(monitor), ["present", "started"])
        self.assertLess(monitor.events[1]["raised"] - 6, 2)

    def test_four_identical_radios_are_counted(self):
        ids = (25, 42, 77, 103)
        monitor = listen(433920000, [SikLink(n, LOW, duty=10, ppm=n % 9) for n in ids], 6)
        self.assertEqual(len(monitor.tracker.links), 4)

    def test_link_that_returns_keeps_its_number(self):
        monitor = listen(433920000, [SikLink(61, LOW, 0, 5, duty=10), SikLink(61, LOW, 10, duty=10)], 14)
        self.assertEqual(kinds(monitor), ["present", "stopped", "resumed"])
        self.assertEqual([x.network for x in monitor.tracker.links], [61])

    def test_control_link_is_told_from_telemetry(self):
        monitor = listen(866500000, [SikLink(25, HIGH), ElrsLink((0x12,0x34,0x56,0x78), 100)], 5)
        self.assertEqual(sorted(x.kind for x in monitor.tracker.links), ["ExpressLRS 868", "SiK telemetry"])

    def test_packets_that_start_together_do_not_stop_the_monitor(self):
        tracker = LinkTracker(865.4e6, 867.6e6)
        packets = [Packet(i * 0.01, i * 0.01 + 0.00877, f, 500e3, 20.0, True)
                   for i in range(20) for f in (865.9e6, 866.95e6)]
        tracker.feed(packets, 0.25)
        self.assertGreaterEqual(len(tracker.links), 1)

    def test_an_elrs_link_is_identified_against_registered_teams(self):
        teams = [("Aquila", (0x12, 0x34, 0x56, 0x78)), ("Kestrel", (0x5C, 0xB2, 0x19, 0x40))]
        monitor = Monitor(866425000, rate=6500000, teams=teams)
        for raw in Scene(866425000, [ElrsLink((0x12, 0x34, 0x56, 0x78), 100, 0, stop=8)], 8, rate=6500000).blocks():
            monitor.feed(raw)
        link = monitor.tracker.links[0]
        self.assertEqual(link.uid4, (0x12, 0x34, 0x56, 0x78))
        self.assertEqual(link.team, "Aquila")
        self.assertIn("identified", kinds(monitor))

    def test_an_unregistered_elrs_link_is_not_identified(self):
        teams = [("Aquila", (0x12, 0x34, 0x56, 0x78))]
        monitor = Monitor(866425000, rate=6500000, teams=teams)
        for raw in Scene(866425000, [ElrsLink((0xAA, 0xBB, 0xCC, 0xDD), 100, 0, stop=8)], 8, rate=6500000).blocks():
            monitor.feed(raw)
        self.assertIsNone(monitor.tracker.links[0].uid4)

    def test_raised_noise_is_reported(self):
        monitor = listen(433920000, [NoiseBurst(3, 7, 15)], 10)
        self.assertEqual(kinds(monitor), ["noise-up", "noise-down"])
        self.assertAlmostEqual(monitor.events[0]["db"], 15, delta=1)


class HistoryTest(TestCase):
    def test_levels_cover_the_same_time(self):
        with tempfile.TemporaryDirectory() as folder:
            history = History(folder, 512 / 2400000)
            monitor = Monitor(433920000, history=history)
            for raw in Scene(433920000, [SikLink(25, LOW)], 5).blocks():
                monitor.feed(raw)
            levels = history.close()
            self.assertEqual([x["name"] for x in levels], ["fine", "middle", "coarse"])
            for level in levels:
                for name in level["files"]:
                    self.assertGreater(os.path.getsize(os.path.join(folder, name)), 60)
