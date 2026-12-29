"""The radio types besides SiK and ExpressLRS, and signals of no supported type."""

from unittest import TestCase

import numpy as np

from owrx.linkmonitor import mlrs, sik
from owrx.linkmonitor.links import (
    ELRS_24_MODES, Elrs24Link as Elrs24, ElrsLink as HeardElrs, LinkTracker, LoraLink, MlrsLink as HeardMlrs, UnknownLink, XbeeLink as HeardXbee)
from owrx.linkmonitor.monitor import RATE_24, SLICE_24
from owrx.linkmonitor.packets import Packet
from owrx.linkmonitor.simulator import (
    DataRadio, Elrs24Link, ElrsLink, KeyFob, LoraModule, MlrsLink, SikLink, SteadySignal, WiFi, XbeeLink)
from test.linkmonitor.accuracy import trial
from test.linkmonitor.test_monitor import HIGH, LOW, kinds, listen

TEAMS = [("Osprey", "osprey"), ("Kite", "kite.1"), ("Aquila", (163, 31, 76, 136)), ("Aquila", 103)]
AQUILA = (163, 31, 76, 136)


def rows(monitor):
    return [(x.name, x.team) for x in monitor.tracker.links]


def at_24(sources, seconds, seed=1):
    return listen(SLICE_24, sources, seconds, seed=seed, rate=RATE_24, teams=TEAMS)


class MlrsHopTest(TestCase):
    def test_the_checksum_is_the_one_mavlink_uses(self):
        self.assertEqual(mlrs._crc(b"123456789"), 0x6F91)

    def test_a_round_keeps_the_firmwares_rules(self):
        for phrase in ("osprey", "kite.1", "a_b-#9", "000000"):
            for band, modes in mlrs.MODES.items():
                for hops in {m[3] for m in modes}:
                    avoid = mlrs.avoided(phrase) if band == "2.4" else 0
                    order = mlrs.channels(mlrs.seed(phrase), band, hops, 0, avoid)
                    frequencies, kept = mlrs.BANDS[band]
                    self.assertEqual((len(order), len(set(order))), (hops, hops))
                    self.assertNotIn(kept, order)
                    if band != "433":
                        self.assertTrue(all(abs(a - b) > 1 for a, b in zip(order, order[1:])))
                    if avoid:
                        low, high = mlrs.AVOIDED[avoid]
                        self.assertFalse(any(low <= frequencies[c] <= high for c in order))

    def test_three_teams_can_share_the_band_without_meeting(self):
        rounds = [set(mlrs.channels(mlrs.seed("osprey", ortho), "2.4", 18, ortho, 0)) for ortho in (1, 2, 3)]
        self.assertTrue(rounds[0].isdisjoint(rounds[1]) and rounds[1].isdisjoint(rounds[2]))


class MlrsLinkTest(TestCase):
    def test_it_is_named_at_24ghz_among_other_links(self):
        monitor = at_24([MlrsLink("osprey", "2.4", "50 Hz", 0.1, ppm=6), MlrsLink("strang", "2.4", "31 Hz", 0.2, ppm=-8), Elrs24Link(AQUILA)], 2.6)
        self.assertEqual(sorted(rows(monitor)), [("2.4-ELRS-1", "Aquila"), ("2.4-mLRS-1", "Osprey"), ("2.4-mLRS-2", None)])
        link = next(x for x in monitor.tracker.links if x.team == "Osprey")
        self.assertEqual(link.detail, "50 Hz")
        self.assertNotIn("osprey", link.label())        # the phrase opens the link

    def test_it_is_listed_but_not_named_where_too_little_can_be_told(self):
        for centre, band in ((433920000, "433"), (866500000, "868")):
            for mode in ("31 Hz", "19 Hz", "FSK 50 Hz"):
                with self.subTest(band=band, mode=mode):
                    monitor = listen(centre, [MlrsLink("osprey", band, mode, 0.2)], 5, teams=TEAMS)
                    self.assertEqual(rows(monitor), [("%s-mLRS-1" % band, None)])

    def test_a_stranger_that_fits_only_roughly_gets_no_name(self):
        link = HeardMlrs(1, 0.0, "2.4", mlrs.MODES["2.4"][2], 12, 0.0, 0.0)
        link.view = (2439.5e6, 2458.3e6)
        order = next(iter(mlrs.variants("osprey", "2.4", 12)))
        visible = [place for place in range(12) if link.in_view(order[place])]
        link.order, link.trust, link.n = {p: order[p] for p in visible}, dict.fromkeys(visible, 5), 200
        self.assertEqual(link.identify([("Osprey", "osprey")])[0] if len(visible) > 3 else "osprey", "osprey")
        # the same channels in another order are another radio
        link.order = dict(zip(visible, [order[p] for p in visible[1:] + visible[:1]]))
        self.assertIsNone(link.identify([("Osprey", "osprey")]))


class CrowdedMlrsTest(TestCase):
    """Several radios on the channels that mLRS and ExpressLRS share at 868 MHz."""

    @staticmethod
    def heard(radio, seconds, rng):
        # what a perfect receiver makes of one radio, in the channels that are in view
        return [Packet(t, t + length, f, 0.99 * radio.width, level, True) for t, length, f, level, _ in radio.packets(seconds, rng)
                if 865.6e6 < f < 867.6e6]

    @staticmethod
    def phrases(count, rng):
        while count:
            phrase = "".join(rng.choice(list(mlrs.CHARACTERS), 6))
            order = mlrs.channels(mlrs.seed(phrase), "868", 6)
            if sum(5 <= c <= 8 for c in order) >= 2:
                count -= 1
                yield phrase, order

    def test_any_one_radio_is_one_link(self):
        rng = np.random.default_rng(1)
        for phrase, order in self.phrases(60, rng):
            packets = self.heard(MlrsLink(phrase, "868", "31 Hz"), 2.5, rng)
            link, mine = HeardMlrs.form(packets, 1, 2.5, "868")
            self.assertEqual((len(mine), link.others), (len(packets), set()), order)

    def test_two_radios_on_one_beat_come_apart(self):
        rng = np.random.default_rng(2)
        phrases, tried = self.phrases(160, rng), 0
        for (one, a), (other, b) in zip(phrases, phrases):
            strong, weak = MlrsLink(one, "868", "19 Hz", ground_db=34, air_db=30), MlrsLink(other, "868", "19 Hz", ground_db=22, air_db=18)
            sent = self.heard(strong, 3, np.random.default_rng(3)), self.heard(weak, 3, np.random.default_rng(3))
            seats = [{(i, c) for i, c in enumerate(order) if 5 <= c <= 8} for order in (a, b)]
            places, used = zip(*seats[0] | seats[1])
            beside = sum(abs(c - d) == 1 and (j - i) % 6 == 1 for i, c in seats[0] | seats[1] for j, d in seats[0] | seats[1])
            if seats[0] & seats[1] or len(set(places)) == len(set(used)) == len(places) and beside <= 1:
                continue        # they meet on one channel, or together could be one radio: nobody could tell
            tried += 1
            pool, levels = sorted(sent[0] + sent[1], key=lambda p: p.start), []
            for _ in range(2):
                _, mine = HeardMlrs.form(pool, 1, 3.0, "868")
                pool = [p for p in pool if p not in mine]
                levels.append({p.level > 26 for p in mine})
            self.assertEqual((sorted(map(tuple, levels)), pool), ([(False,), (True,)], []), (a, b))
        self.assertGreater(tried, 40)

    def test_two_teams_on_the_same_speed_beside_expresslrs(self):
        # the radios of the first two send at the same moments
        for seed in (5, 6):
            monitor = listen(866500000, [MlrsLink("falcon", "868", "31 Hz", 0.5), MlrsLink("kestr1", "868", "31 Hz", 0.7),
                                         ElrsLink((9, 8, 7, 6), 100)], 7, seed=seed)
            self.assertEqual(sorted(x.CODE for x in monitor.tracker.links), ["ELRS", "mLRS", "mLRS"], seed)

    def test_two_radios_that_jam_each_other_are_both_listed(self):
        # one channel order, a few milliseconds apart: every packet of one runs into the other's
        class Late(MlrsLink):
            def packets(self, end, rng):
                sent = MlrsLink.packets(self, end, np.random.default_rng(4))
                return [(t + self.late, length, f, level + self.louder, sender) for t, length, f, level, sender in sent]

        for late, louder in ((0.0022, 0), (0.0022, 5), (0.009, -8)):
            with self.subTest(late=late, louder=louder):
                pair = [Late("kestr1", "868", "31 Hz", 0.3) for _ in range(2)]
                pair[0].late, pair[0].louder, pair[1].late, pair[1].louder = 0, 0, late, louder
                monitor = listen(866500000, pair, 4)
                self.assertEqual([(x.CODE, x.active) for x in monitor.tracker.links], [("mLRS", True)] * 2)

    def test_a_radio_first_known_by_its_replies_stays_one_link(self):
        rng = np.random.default_rng(5)
        packets = self.heard(MlrsLink("kestr1", "868", "19 Hz"), 6, rng)
        replies = sorted(p.start for p in packets)[1::2]
        tracker = LinkTracker(*HIGH)
        for quarter in range(1, 25):
            tracker.feed([p for p in packets if quarter / 4 - 0.25 <= p.end < quarter / 4 and (p.start in replies or p.start > 3)], quarter / 4)
        self.assertEqual([(x.CODE, x.answered) for x in tracker.links], [("mLRS", True)])

    def test_a_strong_neighbours_skirt_is_no_radio(self):
        # as one stops, a much stronger one starts on the channel above
        class Pair(MlrsLink):
            def packets(self, end, rng):
                return [x for k in range(20) for x in ((0.1 * k, 0.0132, 863.275e6 + 6 * 525e3, 17, 0), (0.1 * k + 0.0131, 0.0132, 863.275e6 + 7 * 525e3, 30, 0))]

        packets = listen(866500000, [Pair("osprey", "868", "31 Hz")], 2).packets
        self.assertEqual([round(p.width / 1e3) for p in packets if p.width < 300e3 and p.length > 0.002 and p.frequency > 866e6], [])
        self.assertEqual(sum(abs(p.length - 0.0132) < 0.001 and p.width > 450e3 for p in packets), 40)

    def test_signals_on_neighbouring_channels_are_heard_apart(self):
        class Once(MlrsLink):
            def __init__(self, channel, start, level):
                super().__init__("osprey", "868", "31 Hz")
                self.packet = start, 0.3, 863.275e6 + 525e3 * channel, level, 1

            def packets(self, end, rng):
                return [self.packet]

        for level in (12, 22, 32):
            packets = listen(866500000, [Once(6, 0.2, 22), Once(7, 0.3, level)], 1.0).packets
            self.assertEqual([(round((p.frequency - 863.275e6) / 525e3), round(p.start, 2), round(p.length, 2), p.clean) for p in packets],
                             [(6, 0.2, 0.3, True), (7, 0.3, 0.3, True)], level)

    def test_expresslrs_does_not_claim_the_packets_of_others(self):
        link = HeardElrs(1, 0.0, 100, 0.00877, 0.0, 0.0)
        packet = lambda length, start=0.0: Packet(start, start + length, 863.275e6 + 6 * 525e3, 500e3, 25.0, True)
        self.assertTrue(link.near(packet(0.00877)))
        self.assertFalse(link.near(packet(0.0132)))         # mLRS
        self.assertTrue(link.near(packet(0.01877)))         # two of its own in a row, with the gap filled
        self.assertFalse(link.near(packet(0.01877, 0.003)))


    def test_two_fast_expresslrs_links_make_no_slower_one(self):
        # a packet of each, one straight after the other, is about as long as one of a link at 100 a second
        tracker = LinkTracker(*HIGH)
        both = [Packet(k * 0.03, k * 0.03 + 0.0088, 863.275e6 + (5 + k % 3) * 525e3, 500e3, 25.0, True) for k in range(40)]
        self.assertIsNotNone(tracker._look(HeardElrs, both, both, 1.2))
        tracker.links += [HeardElrs(1, 0.0, 200, 0.00438, 0.0, 0.0), HeardElrs(2, 0.0, 200, 0.00438, 0.0088 - 0.00438, 0.0)]
        self.assertIsNone(tracker._look(HeardElrs, both, both, 1.2))


class FixedChannelTest(TestCase):
    def test_lora_modules_are_known_by_their_sweep(self):
        for bandwidth, factor in ((125e3, 9), (125e3, 11), (250e3, 10), (500e3, 9), (500e3, 11)):
            with self.subTest(bandwidth=bandwidth, factor=factor):
                monitor = listen(866500000, [LoraModule(866.1e6, bandwidth, factor, 40, 0.2)], 6)
                link, = monitor.tracker.links
                self.assertEqual((link.kind, link.bandwidth, link.factor), ("LoRa radio", bandwidth, factor))
                self.assertAlmostEqual(link.frequency / 1e6, 866.1, delta=0.01)

    def test_other_signals_are_not_taken_for_lora(self):
        for source in (SikLink(103, HIGH), SikLink(103, HIGH, speed=250), DataRadio([866.1e6], 15000, 25000),
                       DataRadio([866.1e6], 250000, 125000), MlrsLink("osprey", "868", "FSK 50 Hz"), KeyFob(866.1e6, [1, 2])):
            packets = listen(866500000, [source], 3).packets
            self.assertGreater(len(packets), 5)
            self.assertEqual([p.lora for p in packets if p.lora], [], source.kind)

    def test_an_xbee_is_one_row_beside_wifi(self):
        monitor = at_24([XbeeLink(20, 60), WiFi(6, 0.1)], 2)
        self.assertEqual([(x.name, x.detail) for x in monitor.tracker.links], [("2.4-XBee-1", "802.15.4, channel 20")])


    def test_two_links_at_once_are_not_taken_for_an_xbee(self):
        # side by side on 2449.4 and 2450.4 MHz they look like one signal 2 MHz wide
        mode = next(m for m in ELRS_24_MODES if m[0] == "LoRa 500 Hz")
        _, interval, length, _ = mode
        wide = [Packet(24 * i * interval, 24 * i * interval + length, 2450e6, 1.9e6, 25.0, True) for i in range(40)]
        tracker = LinkTracker(2438.9e6, 2458.9e6)
        self.assertIsNotNone(tracker._look(HeardXbee, wide, wide, 2.0))
        tracker.links.append(Elrs24(1, 0.0, mode, 0.0, 0.0))
        self.assertIsNone(tracker._look(HeardXbee, wide, wide, 2.0))


class UnsupportedTest(TestCase):
    """Anything that keeps coming back and that no supported type explains is listed as unknown."""

    def unknown(self, monitor):
        return [x for x in monitor.tracker.links if x.kind == "Unknown"]

    def test_a_radio_as_wide_as_sik_on_channels_of_its_own(self):
        radio = DataRadio([865.6e6 + 2.1e5 * k for k in (3, 0, 7, 5, 1, 6, 2, 4)], 64000, 64000, 0.08, start=1)
        monitor = listen(866500000, [radio, SikLink(12, HIGH)], 7)
        link, = self.unknown(monitor)
        self.assertIn("hops", link.detail)
        self.assertLess(link.found_at - 1, 4)
        self.assertEqual(len(monitor.tracker.links), 2)

    def test_it_goes_and_comes_back_though_other_links_carry_on(self):
        # the SiK link beside it leaves a stray of the same width now and then
        order = [865.6e6 + 2.1e5 * k for k in (3, 0, 7, 5, 1, 6, 2, 4)]
        radios = [DataRadio(order, 64000, 64000, 0.08, start=a, stop=b) for a, b in ((0, 5), (11, 99))]
        monitor = listen(866500000, radios + [SikLink(77, HIGH, clocks=(0.004, -0.007))], 16)
        first, second = self.unknown(monitor)
        self.assertAlmostEqual(first.last, 5, delta=0.7)
        self.assertEqual((first.active, second.active, second.sure), (False, True, "possibly"))

    def test_a_data_module_on_one_frequency(self):
        monitor = listen(433920000, [DataRadio([434.2e6], 15000, 25000), SikLink(103, LOW, duty=10)], 6)
        link, = self.unknown(monitor)
        self.assertIn("stays on one frequency", link.detail)
        self.assertAlmostEqual(link.frequency / 1e6, 434.2, delta=0.02)

    def test_a_transmitter_that_never_stops(self):
        # from the start, so that it is never heard to begin, and from later on
        for start in (0, 2):
            monitor = listen(433920000, [SteadySignal(434.3e6, start=start, level=20)], 6)
            link, = self.unknown(monitor)
            self.assertIn("never stops", link.detail)
            self.assertTrue(link.active)
            self.assertAlmostEqual(link.frequency / 1e6, 434.3, delta=0.02)

    def test_it_stops_when_it_goes(self):
        monitor = listen(433920000, [SteadySignal(434.3e6, start=1, stop=5)], 10)
        self.assertEqual([k for k in kinds(monitor) if k != "brief"], ["started", "stopped"])

    def test_supported_radios_leave_nothing_unknown(self):
        for seed in range(3):
            monitor = listen(433920000, [SikLink(n, LOW, duty=10, clocks=(0.006, -0.004), crystals=(6, -5)) for n in (25, 77, 142, 310)], 8, seed=seed)
            self.assertEqual(self.unknown(monitor), [], seed)

    def test_a_frequency_from_numpy_is_as_good_as_any(self):
        packets = [Packet(i * 0.05, i * 0.05 + 0.001 * (1 + i % 5), np.float64(2440e6 + 1.7e6 * (i * 5 % 11)), 9e5, 25.0, True) for i in range(80)]
        found = UnknownLink.form(packets, 1, 4.0, lambda p: False)
        self.assertEqual(len(found[1]), 80)

    def test_the_row_goes_when_its_type_becomes_clear(self):
        tracker = LinkTracker(*HIGH)
        packets = [Packet(i * 0.02, i * 0.02 + 0.004, 865.7e6 + 2e5 * (i * 5 % 11), 170e3, 25.0, True) for i in range(200)]
        for quarter in range(1, 17):
            tracker.feed([p for p in packets if quarter / 4 - 0.25 <= p.start < quarter / 4], quarter / 4)
        unknown, = [x for x in tracker.links if isinstance(x, UnknownLink)]
        found = LoraLink(9, 4.0, 866e6, 125e3, 9, 3.0)
        found.first, found.count = 3.0, 0
        self.assertTrue(tracker._take_back(found, list(unknown.recent), 4.0))
        self.assertEqual(tracker.links, [])
        self.assertLess(found.first, 0.5)       # it was there all along
        self.assertEqual([(e["kind"], e["why"]) for e in tracker.events], [("merged", "type")])


class SikSettingsTest(TestCase):
    def test_other_speeds_and_short_windows(self):
        for settings, detail in ((dict(speed=128), "128 kbit/s"), (dict(speed=32), "32 kbit/s"), (dict(longest=33), "64 kbit/s, short windows"),
                                 (dict(ecc=True), "64 kbit/s")):
            with self.subTest(**settings):
                monitor = listen(433920000, [SikLink(103, LOW, duty=10, clocks=(0.008, -0.005), **settings)], 7, teams=TEAMS)
                self.assertEqual([(x.detail, x.team) for x in monitor.tracker.links], [(detail, "Aquila")])

    def test_both_chips_channel_spacings(self):
        for spacing in sik.spacings(sik.PLANS[0]):
            link, = listen(433920000, [SikLink(103, LOW, duty=10, spacing=spacing)], 6, teams=TEAMS).tracker.links
            self.assertEqual((link.team, link.spacing), ("Aquila", spacing))

    def test_a_pair_first_heard_by_its_second_speaker_is_one_pair(self):
        # it took 2.07 seconds for the real openings to stand out, and the pair was listed twice, with a warning
        *_, shared = got = trial(("433 MHz telemetry", 2, 52006))
        self.assertEqual((got[2], shared), (2, 0))

    def test_channels_from_the_team_list(self):
        plan = sik.Plan(865000000, 868000000, 16)
        teams = [("Osprey", 231, plan)]
        link, = listen(866500000, [SikLink(231, plan)], 9, teams=teams).tracker.links
        self.assertEqual((link.kind, link.team), ("SiK telemetry", "Osprey"))

    def test_an_868_control_link_is_still_told_apart(self):
        monitor = listen(866500000, [ElrsLink(AQUILA, 100), MlrsLink("osprey", "868", "19 Hz", 0.3)], 6)
        self.assertEqual(sorted(x.CODE for x in monitor.tracker.links), ["ELRS", "mLRS"])
