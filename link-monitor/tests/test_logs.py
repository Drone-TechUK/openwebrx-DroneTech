"""Logs on disk: nothing may be lost between them, and joined they must be the same as one long log."""

import functools
import json
import os
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import namedtuple
from unittest import TestCase, mock

import numpy as np

from linkmonitor import logs
from linkmonitor.live import SCALES, Follower, Store
from linkmonitor.logs import LogBook, LogFile, Review, Reviews, listing
from linkmonitor.server import Server
from linkmonitor.simulator import KeyFob, Scene, SikLink

LOW, CENTRE = (433050000, 434790000), 433920000
TEAMS = [("Aquila", 103), ("Kestrel", 61)]
EPOCH = 1798535000.0        # some morning in 2026


@functools.lru_cache(None)
def told_once():
    return heard(60, 1)


def heard(seconds, seed, carry=None, sources=None):
    """What a receiver's process says about some radios, as it is sent: [(change, rows)]."""
    sources = sources or [SikLink(103, LOW, 0, 14, duty=10), SikLink(103, LOW, 21, 33, duty=10), SikLink(103, LOW, 41, duty=10),
                          SikLink(205, LOW, 6, 29, duty=10), SikLink(205, LOW, 37, duty=10), SikLink(61, LOW, 30, duty=10), KeyFob(434.42e6, [2, 24, 44])]
    follower, out = Follower("433", TEAMS, carry), []
    for raw in Scene(CENTRE, sources, seconds, seed=seed).blocks():
        out.append((follower.feed(raw), follower.rows()))
    return out


class Clock(Store):
    """A store whose clock is that of the signal."""

    def __init__(self, start=EPOCH, keep=1800.0):
        super().__init__(keep)
        self.now, self.start = 0.0, start
        self.run = "%x" % int(start * 1000)

    def clock(self):
        return self.now


def play(folder, told, cuts=(), start=EPOCH, stop=True, marks=()):
    """Runs a log book over what was heard, beginning new logs at some moments."""
    store = Clock(start)
    book = LogBook(store, folder, every=0)
    book._begin(0.0)
    cuts, marks = sorted(cuts), sorted(marks)
    for change, rows in [(json.loads(json.dumps(c)), r) for c, r in told]:       # each book gets its own copy
        store.now = change["t"] + 0.3       # it takes a moment to get here
        while marks and marks[0] <= store.now:
            marks.pop(0)
            store.mark()
        while cuts and cuts[0] <= store.now:
            store.now, later = cuts.pop(0), store.now
            book.new()
            store.now = later
        store.add(change, rows)
        book.tick()
    if stop:
        book.stop()
    return store, book


class LogTestCase(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.told = told_once()

    def setUp(self):
        self.folders = []
        self.folder = self.new_folder()

    def new_folder(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        return folder

    def review(self, folder, names=None):
        review = Review(folder, names or [x["id"] for x in listing(folder)])
        self.addCleanup(review.close)
        return review

    def same(self, a, b, minutes=2):
        """Two reviews show the same."""
        x, y = a.about(), b.about()
        for band in x["bands"]:
            self.assertEqual(x["bands"][band]["links"], y["bands"][band]["links"])
            self.assertEqual(x["bands"][band]["names"], y["bands"][band]["names"])
            self.assertEqual(x["bands"][band]["events"], y["bands"][band]["events"])
            for m in range(minutes):
                self.assertEqual(a.minute(band, m), b.minute(band, m))
            for level, step, size in SCALES:
                for i in range(int(a.seconds / (step * logs.STEP)) // size + 1):
                    self.assertEqual(a.tile(band, level, i), b.tile(band, level, i), (level, i))
        self.assertEqual(x["marks"], y["marks"])
        self.assertAlmostEqual(x["seconds"], y["seconds"], 2)


class JoiningTest(LogTestCase):
    def test_joined_logs_are_the_same_as_one_long_log(self):
        play(self.folder, self.told, marks=(9, 33))
        whole = self.review(self.folder)
        kinds = {e["kind"] for e in whole.about()["bands"]["433"]["events"]}
        self.assertTrue({"resumed", "suspected", "stopped", "brief"} <= kinds, kinds)       # so it is not too easy
        rng = np.random.default_rng(4)
        for trial in range(5):
            folder = self.new_folder()
            # some right in the middle of a link being recognised
            cuts = sorted(rng.uniform(1, 58, int(rng.integers(1, 7)))) if trial else (14.2, 21.4, 22.5, 41.3)
            play(folder, self.told, cuts, marks=(9, 33))
            with self.subTest(cuts=[round(c, 2) for c in cuts]):
                self.assertEqual(len(listing(folder)), len(cuts) + 1)
                self.same(whole, self.review(folder))

    def test_one_log_alone_holds_just_its_own_time(self):
        play(self.folder, self.told, (20.0, 40.0), marks=(9, 33))
        first, middle, last = [x["id"] for x in listing(self.folder)]
        review = self.review(self.folder, [middle])
        self.assertAlmostEqual(review.seconds, 20, delta=0.01)
        packets = review.minute("433", 0)["packets"]
        self.assertGreater(len(packets), 100)
        self.assertTrue(all(0 <= p[0] < 20 * 1e4 for p in packets))
        about = review.about()
        self.assertEqual([round(m["t"]) for m in about["marks"]], [13])
        links = {x["name"]: x for x in about["bands"]["433"]["links"]}
        self.assertLess(links["433-SiK-2"]["first"], 0)         # it was on the air before
        self.assertEqual(links["433-SiK-2"]["spells"][0][0], 0)
        self.assertTrue(all(0 <= e["raised"] <= 20 for e in about["bands"]["433"]["events"]))
        self.assertEqual([x["name"] for x in about["bands"]["433"]["links"]], ["433-SiK-%d" % n for n in (1, 2, 3, 4)])

    def test_a_link_that_is_off_the_air_has_a_gap_there(self):
        play(self.folder, self.told, (30.0,))
        link = self.review(self.folder).about()["bands"]["433"]["links"][0]
        self.assertEqual(link["team"], "Aquila")
        self.assertEqual([[round(a), round(b)] for a, b in link["spells"]], [[0, 14], [21, 33], [41, 60]])
        other = self.review(self.folder).about()["bands"]["433"]["links"][1]
        self.assertEqual([[round(a), round(b)] for a, b in other["spells"]], [[6, 29]])

    def test_a_day_goes_on_after_a_restart(self):
        play(self.folder, self.told, (30.0,))
        # started again 100.3 seconds later
        store = Clock()
        with mock.patch.object(logs.time, "time", lambda: EPOCH + 160):
            carry = LogBook(store, self.folder).carry()
        self.assertEqual(carry["433"][1], {"SiK": carry["433"][0]})
        again = heard(12, 2, carry["433"], [SikLink(103, LOW, duty=10), SikLink(310, LOW, duty=10)])
        play(self.folder, again, start=EPOCH + 160.3)
        review = self.review(self.folder)
        about = review.about()["bands"]["433"]
        self.assertAlmostEqual(review.seconds, 172.3, delta=0.6)
        self.assertEqual([round(e["seconds"]) for e in review.about()["marks"] if e["kind"] == "break"], [100])
        # the registered link is one row, and nothing has the name of anything else
        aquila = [x for x in about["links"] if x["team"] == "Aquila"]
        self.assertEqual([len(x["spells"]) for x in aquila], [4])
        self.assertEqual(aquila[0]["name"], "433-SiK-1")
        self.assertEqual(len({x["name"] for x in about["links"]}), len(about["links"]))
        # its packets of both runs carry its number
        for minute in (0, 2):
            self.assertIn(aquila[0]["number"], {p[-1] for p in review.minute("433", minute)["packets"]})
        # and the waterfall is dark in between and bright after
        coarse = next(step for level, step, _ in SCALES if level == "coarse") * logs.STEP
        rows = np.frombuffer(review.tile("433", "coarse", 0), np.uint8).reshape(-1, 256)
        self.assertEqual(int(rows[int(62 / coarse):int(158 / coarse)].max()), 0)
        self.assertGreater(int(rows[int(162 / coarse):int(170 / coarse)].max()), 30)

    def test_two_radios_on_one_registered_id_stay_two(self):
        clash = heard(20, 3, sources=[SikLink(103, LOW, duty=10), SikLink(103, LOW, 5, duty=10, clocks=(0.006, -0.004), crystals=(7, -7))])
        play(self.folder, clash)
        play(self.folder, clash, start=EPOCH + 100)
        links = self.review(self.folder).about()["bands"]["433"]["links"]
        self.assertEqual([x["team"] for x in links], ["Aquila", "Aquila"])


class KeepingTest(LogTestCase):
    def test_a_power_cut_costs_seconds(self):
        _, book = play(self.folder, self.told, stop=False)
        self.addCleanup(book.current.file.close)
        log, = listing(self.folder)
        self.assertFalse(log["closed"])
        self.assertGreater(log["to"] - log["from"], 60 - LogBook.FLUSH - 1)
        self.assertGreater(len(self.review(self.folder).minute("433", 0)["packets"]), 500)

    def test_a_new_log_begins_by_itself(self):
        store, book = Clock(), None
        book = LogBook(store, self.folder, every=10 / 60)
        book._begin(0.0)
        for change, rows in self.told[:120]:
            store.now = change["t"]
            store.add(json.loads(json.dumps(change)), rows)
            book.tick()
        book.stop()
        self.assertEqual([round(x["to"] - x["from"]) for x in listing(self.folder)], [10, 10, 10])

    def test_nothing_received_leaves_no_file(self):
        store = Clock()
        book = LogBook(store, self.folder, every=0)
        book._begin(0.0)
        for store.now in (5, 50, 100):
            book.new()
        book.stop()
        self.assertEqual(listing(self.folder), [])

    def test_how_often_is_remembered(self):
        self.assertEqual(LogBook(Clock(), self.folder).every, 60)
        book = LogBook(Clock(), self.folder)
        book._begin(0.0)
        book.set_every(25)
        self.assertEqual(LogBook(Clock(), self.folder).every, 25)
        self.assertEqual(LogBook(Clock(), self.folder, every=5).every, 5)
        with open(os.path.join(self.folder, "settings.json"), "w") as f:
            f.write("nonsense")
        self.assertEqual(LogBook(Clock(), self.folder).every, 60)

    def test_a_disk_that_fills_up(self):
        usage = namedtuple("usage", "free")
        with mock.patch.object(logs.shutil, "disk_usage", lambda _: usage(5e8)):
            store, _ = play(self.folder, self.told[:60])
            self.assertIn("nearly full", store.keeping["problem"])
        review = self.review(self.folder)
        self.assertTrue(any(review.tile("433", "coarse", 0)))
        self.assertFalse(any(review.tile("433", "fine", 0)))
        self.assertTrue(review.minute("433", 0)["packets"])
        empty = self.new_folder()
        with mock.patch.object(logs.shutil, "disk_usage", lambda _: usage(1e6)):
            store, _ = play(empty, self.told[:60])
            self.assertIn("The disk is full", store.keeping["problem"])
        self.assertEqual(listing(empty), [])

    def test_what_cannot_be_written_now_is_written_later(self):
        real, broken = LogFile.save, {"until": 30}

        def save(log, bands, about, marks=()):
            if 12 < about["to"] < broken["until"]:
                raise logs.sqlite3.OperationalError("disk I/O error")
            return real(log, bands, about, marks)

        with mock.patch.object(LogFile, "save", save):
            play(self.folder, self.told)
        other = self.new_folder()
        play(other, self.told)
        self.same(self.review(other), self.review(self.folder))

    def test_damaged_and_foreign_files_are_left_out(self):
        play(self.folder, self.told[:40])
        for name in ("2026-12-29 01-00-00 UTC.rflog", "notes.txt", "holiday.rflog"):
            with open(os.path.join(self.folder, name), "w") as f:
                f.write("not a log")
        self.assertEqual(len(listing(self.folder)), 1)
        for names in (["holiday.rflog"], ["../secret.rflog"], [], [""]):
            with self.assertRaises(ValueError):
                Review(self.folder, names)

    def test_only_this_log_is_listed_live(self):
        store = Clock()
        book = LogBook(store, self.folder, every=0)
        book._begin(0.0)
        for change, rows in self.told[:80]:         # 20 s: the first link has left the air
            store.now = change["t"]
            store.add(json.loads(json.dumps(change)), rows)
        book.new()
        page = json.loads(store.since(None, -1))
        self.assertEqual([x["name"] for x in page["changes"][0]["links"] if x["name"] == "433-SiK-1"], [])
        self.assertEqual([x["name"] for x in page["changes"][0]["links"]], ["433-SiK-2"])
        self.assertEqual(page["changes"][0]["events"], [])
        self.assertGreater(len(page["changes"][0]["packets"]), 100)     # the picture goes on
        book.stop()


class ServerTest(LogTestCase):
    def setUp(self):
        super().setUp()
        self.store = Clock()
        self.book, self.reviews = LogBook(self.store, self.folder, every=0), Reviews(self.folder)
        self.book._begin(0.0)
        for change, rows in self.told[:80]:
            self.store.now = change["t"]
            self.store.add(json.loads(json.dumps(change)), rows)
        self.server = Server(("127.0.0.1", 0), self.store, None, self.book, self.reviews)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        for work in (self.book.stop, self.reviews.close, self.server.server_close, self.server.shutdown):
            self.addCleanup(work)

    def ask(self, path, body=None):
        request = urllib.request.Request(self.base + path, body and json.dumps(body).encode(), {"Origin": self.base})
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b""

    def test_a_page_can_begin_a_log_and_look_back(self):
        self.assertEqual(self.ask("/mark", {"t": self.store.now - 0.8})[0], 204)
        self.store.now += 1
        self.assertEqual(self.ask("/log", {"new": True})[0], 204)
        log, = json.loads(self.ask("/logs.json")[1])["logs"]
        for query in ("day=" + log["day"], "logs=" + urllib.request.quote(log["id"])):
            review = json.loads(self.ask("/review.json?" + query)[1])
            self.assertEqual([x["name"] for x in review["bands"]["433"]["links"]], ["433-SiK-1", "433-SiK-2"])
            self.assertEqual([m["text"] for m in review["marks"]], ["Mark 1"])
            self.assertAlmostEqual(review["marks"][0]["t"], self.store.now - 1.8, 2)
            base = "/review/%s/433/" % review["key"]
            self.assertGreater(len(json.loads(self.ask(base + "minute/0")[1])["packets"]), 200)
            self.assertEqual(len(self.ask(base + "long/0")[1]), 128 * 256)

    def test_nonsense_is_refused(self):
        for path in ("/review.json", "/review.json?day=2020-01-01", "/review.json?logs=../x.rflog"):
            self.assertEqual(self.ask(path)[0], 400, path)
        self.assertEqual(self.ask("/review/none/433/minute/0")[0], 404)
        for every in (-1, 0.5, 5000, "x", None):
            self.assertEqual(self.ask("/log", {"every": every})[0], 400, every)
        self.assertEqual(self.ask("/log", {"every": 30})[0], 204)
        self.assertEqual(self.book.every, 30)

    def test_old_reviews_are_closed(self):
        self.store.now += 1
        self.book.new()
        name = listing(self.folder)[0]["id"]
        first = self.reviews.begin([name])["key"]
        for _ in range(Reviews.MOST):
            last = self.reviews.begin([name])["key"]
        self.assertIsNone(self.reviews.get(first))
        self.assertIsNotNone(self.reviews.get(last))
