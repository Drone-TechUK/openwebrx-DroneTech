import os
import tempfile
from unittest import TestCase

from owrx.monitor.history import History, write_png
from owrx.monitor.links import LinkTracker
from owrx.monitor.monitor import Monitor
from owrx.monitor.packets import Packet
from owrx.monitor.simulator import ElrsLink, KeyFob, NoiseBurst, Scene, SikLink, sik_channels, sik_timing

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
        window, silence, byte = sik_timing(64)
        self.assertAlmostEqual(window, 0.113808, 6)
        self.assertAlmostEqual(silence, 0.00416, 6)
        self.assertAlmostEqual(byte, 0.000144, 6)

    def test_each_network_has_its_own_channels(self):
        a, b = sik_channels(25, *LOW), sik_channels(42, *LOW)
        self.assertEqual(len(set(a)), 10)
        self.assertTrue(all(LOW[0] < f < LOW[1] for f in a + b))
        self.assertNotEqual(a, b)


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
        self.assertEqual(len(monitor.tracker.links), 1)

    def test_control_link_is_told_from_telemetry(self):
        monitor = listen(866500000, [SikLink(25, HIGH), ElrsLink(3, 100)], 5)
        self.assertEqual(sorted(x.kind for x in monitor.tracker.links), ["ExpressLRS 868", "SiK telemetry"])

    def test_packets_that_start_together_do_not_stop_the_monitor(self):
        tracker = LinkTracker(865.4e6, 867.6e6)
        packets = [Packet(i * 0.01, i * 0.01 + 0.00877, f, 500e3, 20.0, True)
                   for i in range(20) for f in (865.9e6, 866.95e6)]
        tracker.feed(packets, 0.25)
        self.assertGreaterEqual(len(tracker.links), 1)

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
