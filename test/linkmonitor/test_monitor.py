import os
import tempfile
from unittest import TestCase

from owrx.linkmonitor.history import History, write_png
from owrx.linkmonitor.links import HopLink, LinkTracker
from owrx.linkmonitor.monitor import Monitor
from owrx.linkmonitor.packets import Packet
from owrx.linkmonitor import elrs, sik
from owrx.linkmonitor.simulator import ElrsLink, Hopper, KeyFob, NoiseBurst, Scene, SikLink

LOW, HIGH = (433050000, 434790000), (865000000, 868000000)


def listen(centre, sources, seconds, seed=1, rate=2400000, **options):
    monitor = Monitor(centre, rate, **options)
    for raw in Scene(centre, sources, seconds, rate, seed=seed).blocks():
        monitor.feed(raw)
    return monitor


def follow(centre, sources, seconds, rate=6500000, seed=1, **options):
    """The same without the radio signal: the packets go straight to the tracker, which is far quicker."""
    monitor = Monitor(centre, rate, **options)
    sent = Scene(centre, sources, seconds, rate, seed=seed).packets
    heard = [Packet(t, t + length, f, getattr(sources[i], "seems", sources[i].width), level, not any(
        j != i and s < t + length and t < s + long and abs(f - g) < (sources[i].width + sources[j].width) / 2 + 30e3
        for s, long, g, _, j in sent[max(0, n - 6):n + 7]))
        for n, (t, length, f, level, i) in enumerate(sent)]
    for block in range(int(seconds * 4)):
        monitor.track([p for p in heard if block <= p.end * 4 < block + 1], 0.25)
    return monitor


def kinds(monitor):
    return [e["kind"] for e in monitor.events]


class SimulatorTest(TestCase):
    # From SiK's own code (tdm.c, main.c, freq_hopping.c), run on an emulated 8051, the processor in the radio
    WINDOWS = {(64, False, 131, False): (7140, 260), (64, True, 131, False): (6978, 404), (64, False, 33, False): (2046, 260),
               (64, False, 131, True): (7086, 260), (250, True, 131, False): (2352, 152), (16, False, 131, False): (8122, 858)}
    CHANNELS = {(7, LOW): (433162064, 150000, [8, 0, 6, 2, 3, 7, 5, 9, 4, 1]), (1, HIGH): (865314750, 250000, [8, 3, 9, 7, 0, 6, 1, 4, 5, 2])}

    def test_sik_timing_is_the_firmwares_own(self):
        for (rate, ecc, longest, aes), ticks in self.WINDOWS.items():
            window, silence, _ = sik.timing(rate, ecc, longest, aes)
            self.assertEqual((round(window / sik.TICK), round(silence / sik.TICK)), ticks)
        # a tick is a little shorter than the 16 microseconds it is called
        self.assertAlmostEqual(sik.TICK * 1e6, 15.673, 3)

    def test_sik_channels_are_the_firmwares_own(self):
        for (network, band), (lowest, step, order) in self.CHANNELS.items():
            self.assertEqual(sik.channels(network, sik.Plan(*band, 10)), [lowest + step * k for k in order])

    def test_each_network_has_its_own_channels(self):
        a, b = sik.channels(25, sik.PLANS[0]), sik.channels(42, sik.PLANS[0])
        self.assertEqual(len(set(a)), 10)
        self.assertTrue(all(LOW[0] < f < LOW[1] for f in a + b))
        self.assertNotEqual(a, b)


class NetworkIdTest(TestCase):
    def heard(self, network, plan, step, off=0.0, count=10):
        tones = sik.channels(network, plan, step)
        return {(n + 3) % 10: tones[n] * (1 + off) for n in range(count)}

    def test_hop_order_gives_the_id(self):
        for network in (25, 42, 499):
            for plan in sik.PLANS[:2]:
                for step in sik.spacings(plan):
                    self.assertEqual(sik.network_id(self.heard(network, plan, step, 8e-6), plan, step), network)

    def test_too_little_evidence_gives_no_id(self):
        self.assertIsNone(sik.network_id(self.heard(25, sik.PLANS[0], 150000, count=6), sik.PLANS[0], 150000))

    def test_an_order_no_id_makes_gives_no_id(self):
        tones = sorted(sik.channels(25, sik.PLANS[0]))
        self.assertIsNone(sik.network_id(dict(enumerate(tones)), sik.PLANS[0], 150000))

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
        monitor = listen(433920000, [SikLink(61, LOW, 0, 5, duty=10), SikLink(61, LOW, 10, duty=10)], 14, teams=[("Osprey", 61)])
        self.assertEqual(kinds(monitor), ["present", "identified", "stopped", "resumed"])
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


class ReturningLinkTest(TestCase):
    """A link that comes back keeps its row only if its ID proves it is the same one."""

    AQUILA, KESTREL = (0x12, 0x34, 0x56, 0x78), (0x5C, 0xB2, 0x19, 0x40)
    TEAMS = [("Aquila", AQUILA), ("Kestrel", KESTREL), ("Osprey", 61)]

    def elrs(self, sources, seconds, hear=follow):
        return hear(866425000, sources, seconds, rate=6500000, teams=self.TEAMS)

    def test_a_registered_elrs_link_keeps_its_number(self):
        monitor = self.elrs([ElrsLink(self.AQUILA, 100, 0, 2), ElrsLink(self.AQUILA, 100, 5.5)], 7, listen)
        self.assertEqual(kinds(monitor), ["present", "identified", "stopped", "resumed"])
        link, = monitor.tracker.links
        self.assertEqual((link.number, link.team, link.active), (1, "Aquila", True))
        # nothing is left under the number it had before it was recognised
        self.assertEqual({p.link for p in monitor.packets if p.link}, {1})
        self.assertEqual({n for _, _, links in monitor.states for n, _, _ in links}, {1})
        self.assertEqual(link.count, sum(p.link == 1 for p in monitor.packets))

    def test_a_sik_link_is_recognised_by_its_id_if_not_at_first_sight(self):
        # sometimes too little of the hop order is heard at first to compare it, so the ID settles it later
        late = 0
        for seed in (5, 7, 24, 35):
            monitor = follow(433920000, [SikLink(103, LOW, duty=10, ppm=-3), SikLink(61, LOW, 0, 9, duty=10, ppm=7),
                                         SikLink(61, LOW, 15, duty=10, ppm=7)], 24, rate=2400000, seed=seed, teams=self.TEAMS)
            self.assertEqual(sorted(x.network for x in monitor.tracker.links), [61, 103], seed)
            self.assertIn("resumed", kinds(monitor), seed)
            late += "started" in kinds(monitor)
        self.assertGreater(late, 0)     # or this no longer tests what it says

    def test_a_link_switched_off_stops_though_others_carry_on(self):
        for seed in range(8):
            monitor = follow(433920000, [SikLink(n, LOW, duty=10, ppm=n % 9) for n in (77, 142, 310)] +
                             [SikLink(61, LOW, 0, 8, duty=10)], 20, rate=2400000, seed=seed)
            link, = [x for x in monitor.tracker.links if not x.active]
            self.assertAlmostEqual(link.last, 8, delta=0.5, msg=str(seed))
            self.assertLess(max(p.end for p in monitor.packets if p.link == link.number), 8.5, seed)

    def test_a_guess_is_dropped_once_the_id_settles_it(self):
        # a new link can be marked as possibly an earlier one before its ID proves that it is
        tracker = LinkTracker(*LOW, teams=self.TEAMS)
        old, new = (HopLink(n, first, sik.PLANS[0], 150000, sik.SETTINGS[0], first, 0.116, 433.2e6, first, 0.0) for n, first in ((1, 0.0), (2, 9.0)))
        old.network, old.active, tracker.links = 61, False, [old, new]
        new.like, new.sure, new.suspected = [1], "possibly", 15.0
        tracker._came_back(old, new, 17.0)
        link, = tracker.links
        self.assertEqual((link.number, link.network, link.like, link.sure, link.suspected), (1, 61, None, None, None))

    def test_a_link_recognised_late_moves_back_to_its_row(self):
        # with 3 of 13 channels in view the ID takes seconds, so the alert goes out first
        monitor = follow(866500000, [ElrsLink(self.AQUILA, 100, 0, 5), ElrsLink(self.AQUILA, 100, 9)], 15,
                         rate=2400000, teams=self.TEAMS)
        self.assertEqual(kinds(monitor), ["present", "identified", "stopped", "started", "resumed"])
        started, resumed = monitor.events[-2:]
        self.assertLess(started["raised"] - 9, 2)
        self.assertEqual((started["link"], resumed["link"], resumed["was"]), (2, 1, 2))
        self.assertEqual([x.number for x in monitor.tracker.links], [1])
        self.assertEqual({p.link for p in monitor.packets if p.link}, {1})

    def test_a_short_break_is_not_a_clash(self):
        monitor = self.elrs([ElrsLink(self.AQUILA, 100, 0, 3), ElrsLink(self.AQUILA, 100, 4.5033)], 7)
        self.assertEqual(kinds(monitor), ["present", "identified", "stopped", "resumed"])
        self.assertEqual([x.number for x in monitor.tracker.links], [1])

    def test_another_link_starting_later_still_raises_an_alert(self):
        stranger = (0xAA, 0xBB, 0xCC, 0xDD)
        monitor = self.elrs([ElrsLink(self.AQUILA, 100, 0, 2), ElrsLink(stranger, 100, 6)], 9)
        self.assertEqual(kinds(monitor), ["present", "identified", "stopped", "started"])
        self.assertLess(monitor.events[-1]["raised"] - 6, 2)
        self.assertEqual([x.number for x in monitor.tracker.links], [1, 2])

    def test_two_links_on_one_elrs_id_raise_a_warning(self):
        monitor = self.elrs([ElrsLink(self.AQUILA, 100, 0, ppm=-3), ElrsLink(self.AQUILA, 50, 2, ppm=4)], 8)
        warning = [e["links"] for e in monitor.events if e["kind"] == "shared-id"]
        self.assertEqual(warning, [[1, 2]])
        self.assertNotIn("resumed", kinds(monitor))

    def test_the_factory_id_does_not_prove_it_is_the_same_radio(self):
        first = SikLink(sik.FACTORY_ID, LOW, 0, 5, duty=10, crystals=(5, -3))
        other = SikLink(sik.FACTORY_ID, LOW, 10, duty=10, crystals=(-8, 9), ppm=12)
        monitor = follow(433920000, [first, other], 14)
        self.assertEqual(kinds(monitor), ["present", "stopped", "started", "suspected"])
        self.assertEqual([x.number for x in monitor.tracker.links], [1, 2])
        self.assertEqual((monitor.tracker.links[1].like, monitor.tracker.links[1].sure), ([1], "possibly"))

    def test_registering_the_factory_id_changes_nothing(self):
        monitor = follow(433920000, [SikLink(sik.FACTORY_ID, LOW, 0, 5, duty=10), SikLink(sik.FACTORY_ID, LOW, 10, duty=10)], 14,
                         teams=[("Osprey", sik.FACTORY_ID)])
        self.assertNotIn("resumed", kinds(monitor))
        # any radio may be on it, so it does not name the team either
        self.assertEqual([x.team for x in monitor.tracker.links], [None, None])

    def test_an_id_two_teams_registered_proves_nothing(self):
        monitor = follow(433920000, [SikLink(61, LOW, 0, 5, duty=10), SikLink(61, LOW, 10, duty=10)], 14,
                         teams=[("Osprey", 61), ("Kite", 61)])
        self.assertNotIn("resumed", kinds(monitor))
        self.assertEqual(monitor.tracker.links[1].sure, "possibly")
        self.assertEqual({x.team for x in monitor.tracker.links}, {"Osprey or Kite"})

    def test_a_spare_radio_on_its_teams_own_id_still_proves_a_return(self):
        monitor = follow(433920000, [SikLink(61, LOW, 0, 5, duty=10), SikLink(61, LOW, 10, duty=10)], 14,
                         teams=[("Osprey", 61), ("Osprey", 61)])
        self.assertIn("resumed", kinds(monitor))

    def test_an_868_control_link_is_named_whatever_release_it_runs(self):
        for release in elrs.RELEASES:
            for rate in (2400000, 6500000):
                with self.subTest(release=release, rate=rate):
                    link, = follow(866500000, [ElrsLink(self.AQUILA, 100, release=release)], 9, rate=rate, teams=self.TEAMS).tracker.links
                    self.assertEqual((link.team, link.release), ("Aquila", release))

    def test_an_unregistered_868_control_link_that_returns_is_likely_in_every_release(self):
        # whichever packet of a hop is heard first: the hops are counted from there
        for release in elrs.RELEASES:
            for seed in range(5):
                with self.subTest(release=release, seed=seed):
                    monitor = follow(866425000, [ElrsLink((9, 8, 7, 6), 100, 0, 9, release=release),
                                                 ElrsLink((9, 8, 7, 6), 100, 14, release=release)], 27, rate=6500000, seed=seed)
                    self.assertEqual([x.sure for x in monitor.tracker.links], [None, "likely"])

    def test_an_unregistered_sik_link_that_returns_is_only_likely(self):
        monitor = follow(433920000, [SikLink(61, LOW, 0, 5, duty=10), SikLink(61, LOW, 10, duty=10)], 16)
        self.assertEqual(kinds(monitor), ["present", "stopped", "started", "suspected"])
        first, second = monitor.tracker.links
        self.assertEqual((first.active, first.like), (False, None))
        self.assertEqual((second.active, second.like, second.sure), (True, [1], "likely"))

    def test_an_unregistered_elrs_link_that_returns_is_only_likely(self):
        stranger = (0xAA, 0xBB, 0xCC, 0xDD)
        for centre, rate in ((866425000, 6500000), (866500000, 2400000)):
            monitor = follow(centre, [ElrsLink(stranger, 100, 0, 14, ppm=4), ElrsLink(stranger, 100, 19, ppm=4)], 32,
                             rate=rate, teams=self.TEAMS)
            self.assertEqual(kinds(monitor), ["present", "stopped", "started", "suspected"], rate)
            self.assertEqual((monitor.tracker.links[1].like, monitor.tracker.links[1].sure), ([1], "likely"))

    def test_a_different_elrs_link_is_not_taken_for_an_earlier_one(self):
        monitor = follow(866425000, [ElrsLink((0xAA, 0xBB, 0xCC, 0xDD), 100, 0, 14), ElrsLink((0xAA, 0xBB, 0xCC, 0xDE), 100, 19)],
                         38, teams=self.TEAMS)
        self.assertEqual(kinds(monitor), ["present", "stopped", "started"])

    def test_a_fixed_signal_that_returns_is_only_possible(self):
        monitor = follow(433920000, [Hopper([433.5e6], 100e3, 0.01, 0.1, 0, 5), Hopper([433.5e6], 100e3, 0.01, 0.1, 12)], 18,
                         rate=2400000)
        self.assertEqual([(x.number, x.like, x.sure) for x in monitor.tracker.links], [(1, None, None), (2, [1], "possibly")])

    def test_an_id_two_links_have_used_proves_nothing_later(self):
        monitor = follow(433920000, [SikLink(61, LOW, duty=10), SikLink(61, LOW, 3, 8, duty=10, ppm=6),
                                     SikLink(61, LOW, 14, duty=10, ppm=6)], 18, seed=2, teams=self.TEAMS)
        self.assertIn("shared-id", kinds(monitor))
        self.assertNotIn("resumed", kinds(monitor))

    def test_a_link_that_returns_is_listed_while_it_is_away(self):
        monitor = follow(433920000, [SikLink(61, LOW, 0, 4, duty=10), SikLink(61, LOW, 9, duty=10)], 13, teams=self.TEAMS)
        self.assertEqual([x.number for x in monitor.tracker.links], [1])
        self.assertLess(monitor.tracker.links[0].found_at, 4)


class NarrowViewTest(TestCase):
    def test_an_elrs_link_is_identified_from_three_of_its_channels(self):
        # an RTL-SDR on the event's 865-868 MHz band hears 3 of the 13, one of them the sync channel
        uid = (0x12, 0x34, 0x56, 0x78)
        monitor = listen(866500000, [ElrsLink(uid, 100)], 7, teams=[("Aquila", uid), ("Kestrel", (0x5C, 0xB2, 0x19, 0x40))])
        self.assertEqual([x.team for x in monitor.tracker.links], ["Aquila"])


class UnknownSignalTest(TestCase):
    def test_a_hopping_signal_of_unfamiliar_width_is_listed(self):
        channels = [865.8e6 + i * 2e5 for i in range(8)]
        monitor = listen(866500000, [Hopper(channels, 300e3, 0.0055, 0.009, start=1)], 5)
        link, = monitor.tracker.links
        self.assertEqual(link.kind, "Unknown")
        self.assertIn("hops", link.detail)
        # a fast SiK radio is about as wide, so it waits a little to be sure that this is not one
        self.assertLess(monitor.events[0]["raised"] - 1, 3.5)

    def test_two_kinds_of_unknown_signal_are_two_entries(self):
        tracker = LinkTracker(2430e6, 2450e6)
        packets = [Packet(t, t + length, 2432e6 + 1e6 * (i * 7 % 16), width, 20.0, True)
                   for width, length, step in ((812e3, 0.0045, 0.02), (1e6, 0.0009, 0.011))
                   for i in range(200) for t in [i * step] if t < 2]
        for quarter in range(1, 9):
            tracker.feed([p for p in packets if quarter / 4 - 0.25 <= p.start < quarter / 4], quarter / 4)
        self.assertEqual(sorted(x.detail for x in tracker.links), ["hops, about 1.0 MHz wide", "hops, about 810 kHz wide"])

    def test_two_known_links_heard_as_one_packet_are_not_a_third(self):
        # sending together on neighbouring channels, they look like one packet twice as wide
        monitor = follow(866425000, [ElrsLink((0x12, 0x34, 0x56, 0x78), 100, ppm=0)], 1)
        link, = monitor.tracker.links
        start = [p.start for p in monitor.packets][-1]
        merged = [Packet(start + n * 0.09, start + n * 0.09 + 0.0088, 866.2e6 + 525e3 * (n % 3), 1.1e6, 25.0, True) for n in range(1, 30)]
        for block in range(4, 14):
            monitor.track([p for p in merged if block <= p.end * 4 < block + 1], 0.25)
        self.assertEqual([x.number for x in monitor.tracker.links], [link.number])

    def test_mixed_short_signals_are_not_a_link(self):
        tracker = LinkTracker(2430e6, 2450e6)
        packets = [Packet(i * 0.05, i * 0.05 + 0.0005 * 1.5 ** (i % 7), 2432e6 + 1e6 * (i * 7 % 16), 650e3 * 1.45 ** (i % 5), 20.0, True)
                   for i in range(40)]
        for quarter in range(1, 9):
            tracker.feed([p for p in packets if quarter / 4 - 0.25 <= p.start < quarter / 4], quarter / 4)
        self.assertEqual(tracker.links, [])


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
