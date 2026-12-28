import json
import tempfile
from unittest import TestCase

from owrx.linkmonitor.links import band_code
from owrx.linkmonitor.recording import write
from owrx.linkmonitor.simulator import ElrsLink, SikLink
from test.linkmonitor.test_monitor import HIGH, follow

UID = (0x12, 0x34, 0x56, 0x78)


class LinkNamesTest(TestCase):
    def test_each_band_has_a_code(self):
        self.assertEqual([band_code(f) for f in (433.92e6, 866.5e6, 915e6, 2440e6, 5800e6)], ["433", "868", "915", "2.4", "5.8"])

    def test_links_are_numbered_by_band_then_protocol(self):
        monitor = follow(866500000, [SikLink(12, HIGH), ElrsLink(UID, 100, 3), SikLink(77, HIGH, 6)], 9, rate=2400000)
        self.assertEqual([x.name for x in monitor.tracker.links], ["868-SiK-1", "868-ELRS-1", "868-SiK-2"])

    def test_a_link_that_comes_back_keeps_its_name(self):
        sources = [ElrsLink(UID, 100, 0, 3), ElrsLink(UID, 100, 7), ElrsLink((9, 8, 7, 6), 50, 11, ppm=5)]
        monitor = follow(866425000, sources, 15, teams=[("Aquila", UID)])
        # it was recognised before anyone was told of a second link, so no number is skipped
        self.assertEqual([x.name for x in monitor.tracker.links], ["868-ELRS-1", "868-ELRS-2"])

    def test_a_name_that_was_shown_stays_in_the_recording(self):
        sources = [ElrsLink(UID, 100, 0, 5), ElrsLink(UID, 100, 9)]
        monitor = follow(866500000, sources, 15, rate=2400000, teams=[("Aquila", UID)])
        with tempfile.TemporaryDirectory() as folder:
            write(folder, monitor, {"centre": 866500000}, [])
            with open(folder + "/recording.json") as f:
                data = json.load(f)
        self.assertEqual([(x["name"], x["code"]) for x in data["links"]], [("868-ELRS-1", "ELRS")])
        back = next(e for e in data["events"] if e["kind"] == "resumed")
        self.assertEqual((data["names"][str(back["link"])], data["names"][str(back["was"])]), ("868-ELRS-1", "868-ELRS-2"))
