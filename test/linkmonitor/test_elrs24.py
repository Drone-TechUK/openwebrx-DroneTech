"""ExpressLRS at 2.4 GHz, heard through a 20 MHz slice of the 80 MHz it hops over."""

from unittest import TestCase

import numpy as np

from owrx.linkmonitor import elrs
from owrx.linkmonitor.links import ELRS_24_MODES, Elrs24Link as Heard
from owrx.linkmonitor.monitor import RATE_24, SLICE_24, Monitor
from owrx.linkmonitor.packets import Packet, PacketFinder, Spectrum
from owrx.linkmonitor.simulator import ELRS_24, Elrs24Link, Hopper, Scene, WiFi
from test.linkmonitor.field24 import hear

AQUILA, KESTREL, FALCON = (0xA3, 0x1F, 0x4C, 0x88), (0x5C, 0xB2, 0x19, 0x40), (0x22, 0x9D, 0xE1, 0x05)
STRANGER = (0x99, 0x44, 0xC1, 0x7B)
TEAMS = [("Aquila", AQUILA), ("Kestrel", KESTREL), ("Falcon", FALCON)]


class InStep(Elrs24Link):
    """A transmitter whose first packet starts at exactly `start`."""

    def packets(self, end, rng):
        sent = super().packets(end, rng)
        early = sent[0][0] - self.start
        return [(p[0] - early,) + p[1:] for p in sent]


def kinds(monitor):
    return [e["kind"] for e in monitor.events]


def listen(sources, seconds, seed=1):
    """The whole way, from raw samples."""
    monitor = Monitor(SLICE_24, RATE_24, teams=TEAMS)
    for raw in Scene(SLICE_24, sources, seconds, RATE_24, seed=seed).blocks():
        monitor.feed(raw)
    return monitor


class FromRawSamplesTest(TestCase):
    def test_three_links_of_one_type_flying_together(self):
        monitor = listen([Elrs24Link(AQUILA, ppm=6, release=3), Elrs24Link(KESTREL, start=0.4, ppm=-8, ground_db=26, release=4),
                          Elrs24Link(FALCON, start=0.8, ppm=2, ground_db=33, release=3), WiFi(6, 0.05, 18)], 2.6)
        links = monitor.tracker.links
        self.assertEqual([(x.name, x.team) for x in links],
                         [("2.4-ELRS-1", "Aquila"), ("2.4-ELRS-2", "Kestrel"), ("2.4-ELRS-3", "Falcon")])
        self.assertTrue(all(x.detail == "LoRa 250 Hz" for x in links))
        for start, link in zip((0, 0.4, 0.8), links):
            self.assertLess(next(e["raised"] for e in monitor.events if e["link"] == link.number) - start, 2)

    def test_wifi_is_not_a_link(self):
        monitor = listen([WiFi(6, 0.3, 24), WiFi(11, 0.2, 20)], 2)
        self.assertEqual((monitor.tracker.links, monitor.events), ([], []))

    def test_packets_are_timed_to_a_few_microseconds(self):
        # separating links by their beat, and the stand-in used below, both rest on this
        scene = Scene(SLICE_24, [Elrs24Link(AQUILA, "FLRC 500 Hz", ppm=5)], 0.4, RATE_24)
        spectrum, finder, found = Spectrum(RATE_24), PacketFinder(RATE_24, SLICE_24), []
        for raw in scene.blocks():
            found += finder.feed(*spectrum.feed(raw))
        sent = [p for p in scene.packets if abs(p[2] - SLICE_24) < 9e6]
        errors = [min(abs(q.start - p[0]) for q in found) for p in sent[:-1]]
        self.assertGreater(len(sent), 20)
        self.assertLess(sorted(errors)[int(len(errors) * 0.9)], 10e-6)


class ModesTest(TestCase):
    def test_the_detector_and_the_simulator_agree_on_the_firmware_modes(self):
        self.assertEqual({m[0]: m[1:] for m in ELRS_24_MODES},
                         {name: (interval, length, hop) for name, (_, interval, length, hop, _) in ELRS_24.items()})

    def test_every_mode_is_recognised_and_named(self):
        for mode in ELRS_24:
            link, = hear([Elrs24Link(KESTREL, mode, ppm=-7)], 6, teams=TEAMS).tracker.links
            self.assertEqual((link.detail, link.team), (mode, "Kestrel"))


class SeparationTest(TestCase):
    def test_links_in_different_modes(self):
        monitor = hear([Elrs24Link(AQUILA, "LoRa 500 Hz", ppm=6), Elrs24Link(KESTREL, "FLRC 500 Hz", ppm=-8),
                        Elrs24Link(FALCON, "LoRa 150 Hz", ppm=2), Elrs24Link(STRANGER, "FLRC 1000 Hz")], 8, teams=TEAMS)
        self.assertEqual({x.detail: x.team for x in monitor.tracker.links},
                         {"LoRa 500 Hz": "Aquila", "FLRC 500 Hz": "Kestrel", "LoRa 150 Hz": "Falcon", "FLRC 1000 Hz": None})

    def test_two_registered_links_in_step_are_told_apart_by_their_hop_order(self):
        for apart in (0, 5e-6, 20e-6):
            monitor = hear([InStep(AQUILA, start=0.1, ppm=3), InStep(KESTREL, start=0.1 + apart, ppm=3)], 8, teams=TEAMS)
            self.assertEqual(sorted(x.team for x in monitor.tracker.links), ["Aquila", "Kestrel"], apart)
            self.assertNotIn("shared-id", kinds(monitor))

    def test_a_stray_before_a_link_starts_is_not_its_first_packet(self):
        sent = [p for p in Elrs24Link(AQUILA, "LoRa 100 Hz").packets(3, np.random.default_rng(1)) if abs(p[2] - SLICE_24) < 9e6]
        heard = [Packet(t, t + length, f, 1e6, 30, True) for t, length, f, _, _ in sent if t > 2]
        stray = Packet(heard[0].start - 1.9, heard[0].start - 1.899, heard[0].frequency, 1e6, 20, False, True)
        link, mine = Heard.form([stray] + heard, 1, 3.0)
        self.assertEqual((link.detail, link.first), ("LoRa 100 Hz", heard[0].start))
        self.assertNotIn(stray, mine)

    def test_a_registered_radio_is_named_whatever_release_it_runs(self):
        for release in elrs.RELEASES:
            for mode in ("LoRa 250 Hz", "FLRC 500 Hz", "LoRa 50 Hz"):
                with self.subTest(release=release, mode=mode):
                    link, = hear([Elrs24Link(KESTREL, mode, ppm=5, release=release)], 6, teams=TEAMS).tracker.links
                    self.assertEqual((link.team, link.release), ("Kestrel", release))

    def test_a_chance_match_that_repeats_is_not_evidence(self):
        # a link heard at only a few places in its hop order, round after round
        link = Heard(1, 0.0, ELRS_24_MODES[4], 0.0, 0.0)
        link.known_turn = 0
        right = elrs.hop_order(AQUILA, 80, elrs.LATEST)
        spots = [s for s in range(240) if 39 <= right[s] <= 58 and right[s] != 40][:5]
        for round_ in range(6):
            for spot in spots:
                n = (round_ * 240 + spot) * 4
                link.recent += [(n + i, right[spot], (n + i) * 0.004) for i in range(4)]
        self.assertIsNone(link.identify(TEAMS))

    def test_the_ends_of_packets_that_wifi_cut_in_two_are_not_another_link(self):
        monitor = hear([Elrs24Link(FALCON, "LoRa 150 Hz", ppm=6)], 5, teams=TEAMS)
        link, = monitor.tracker.links
        order, begun, ends = link.order, link.origin, []
        for k in range(1, 1200):
            channel = order[link.spot(link.n + k, link.turn())]
            if 39 <= channel <= 58 and k % 9 == 0:
                end = begun + k * link.interval + link.length
                ends.append(Packet(end - 0.0008, end, 2400.4e6 + channel * 1e6, 1e6, 25, True, True))
        self.assertGreater(len(ends), 20)
        self.assertTrue(all(link.owns(p) for p in ends))
        # but not the same thing on another channel, or outside the link's own packets
        self.assertFalse(any(link.owns(Packet(p.start, p.end, p.frequency + (1e6 if p.frequency < 2450e6 else -1e6), 1e6, 25, True, True)) for p in ends))
        self.assertFalse(any(link.owns(Packet(p.start + 0.0006, p.end + 0.0004, p.frequency, 1e6, 25, True, True)) for p in ends))

    def test_an_unregistered_link_is_listed_without_a_name(self):
        link, = hear([Elrs24Link(STRANGER)], 12, teams=TEAMS).tracker.links
        self.assertEqual((link.name, link.uid4, link.team), ("2.4-ELRS-1", None, None))

    def test_another_kind_of_hopping_link_is_listed_as_unknown(self):
        hopper = Hopper([2440e6 + i * 1e6 for i in range(18)], 1e6, 0.0009, 0.0075)
        monitor = hear([Elrs24Link(AQUILA), hopper], 5, teams=TEAMS)
        self.assertEqual(sorted(x.name for x in monitor.tracker.links), ["2.4-ELRS-1", "2.4-UNK-1"])


class ReturnTest(TestCase):
    def test_a_registered_link_takes_back_its_row(self):
        monitor = hear([Elrs24Link(AQUILA, stop=4, ppm=6), Elrs24Link(AQUILA, start=9, ppm=6), Elrs24Link(KESTREL)], 12, teams=TEAMS)
        self.assertEqual(sorted((x.team, x.active) for x in monitor.tracker.links), [("Aquila", True), ("Kestrel", True)])
        self.assertIn("resumed", kinds(monitor))
        self.assertNotIn("shared-id", kinds(monitor))

    def test_an_unregistered_link_that_returns_is_only_likely(self):
        monitor = hear([Elrs24Link(STRANGER, stop=9, ppm=2), Elrs24Link(STRANGER, start=14, ppm=2)], 24, teams=TEAMS)
        self.assertEqual([(x.active, x.sure) for x in monitor.tracker.links], [(False, None), (True, "likely")])

    def test_two_transmitters_on_one_id_raise_a_warning(self):
        monitor = hear([Elrs24Link(AQUILA, ppm=4), Elrs24Link(AQUILA, start=4, ppm=-6)], 9, teams=TEAMS)
        self.assertEqual([e["links"] for e in monitor.events if e["kind"] == "shared-id"], [[1, 2]])

    def test_one_transmitter_listed_twice_is_not_a_clash(self):
        monitor = hear([Elrs24Link(AQUILA)], 3, teams=TEAMS)
        link, = monitor.tracker.links
        double = Heard(2, 2.0, ELRS_24_MODES[4], link.origin - 40 * link.interval, link.origin - 0.5)
        double.recent, double.known_turn, double.name = link.recent.copy(), None, "2.4-ELRS-2"
        double.origin, double.n = link.origin, link.n
        monitor.tracker.links.append(double)
        monitor.tracker.names[2] = double.name
        monitor.tracker._identify_elrs(3.0)
        self.assertEqual([x.name for x in monitor.tracker.links], ["2.4-ELRS-1"])
        self.assertEqual([e["kind"] for e in monitor.tracker.events], ["merged"])


class RandomFieldsTest(TestCase):
    def test_counts_and_names_hold_with_wifi_about(self):
        from test.linkmonitor.field24 import trial
        for seed in range(12):
            count, _, listed, named, wrong, _, clashes = trial((4, 0.1, 500 + seed))
            self.assertEqual((listed, named, wrong, clashes), (4, 3, 0, 0), seed)
