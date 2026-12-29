"""The monitor as it runs: receivers, gaps, what is kept, and what a page is told."""

import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from unittest import TestCase, skipIf

import numpy as np

from linkmonitor import simulated
from linkmonitor.history import LEVELS
from linkmonitor.live import TILE, Follower, LiveWaterfall, Store, Tiles
from linkmonitor.monitor import Monitor
from linkmonitor.receiver import Program, ReceiverError, RtlTcp, find_program
from linkmonitor.recording import describe, event, packet, state
from linkmonitor.server import Server, ours
from linkmonitor.simulator import KeyFob, Scene, SikLink

LOW, CENTRE = (433050000, 434790000), 433920000
TEAMS = [("Aquila", 103), ("Kestrel", 61)]


def signal(sources, seconds, seed=1):
    return list(Scene(CENTRE, sources, seconds, seed=seed).blocks())


class GapTest(TestCase):
    def test_the_waterfall_stays_in_time_across_gaps(self):
        rng = np.random.default_rng(1)
        for _ in range(60):
            fall, heard = LiveWaterfall(), []
            for _ in range(int(rng.integers(1, 12))):
                rows = int(rng.integers(1, 3000))
                if rng.random() < 0.4:
                    fall.skip(rows)
                    heard.append(np.zeros((rows, 256), np.float32))
                else:
                    heard.append(rng.uniform(3, 300, (rows, 256)).astype(np.float32))
                    fall.add(heard[-1])
            whole = np.concatenate(heard)
            whole = whole[:len(whole) // 450 * 450]
            plain = LiveWaterfall()
            plain.add(whole)
            for name, step, _ in LEVELS:
                pictures = []
                for source in (fall, plain):
                    picture = np.zeros((len(whole) // step, 256), np.uint8)
                    for level, first, data in source.out:
                        if level == name:
                            data = np.frombuffer(data, np.uint8).reshape(-1, 256)[:max(0, len(picture) - first)]
                            picture[first:first + len(data)] = data
                    pictures.append(picture)
                np.testing.assert_array_equal(*pictures)

    def test_links_that_were_there_all_along_raise_no_alert_after_a_gap(self):
        monitor = Monitor(CENTRE, teams=TEAMS)
        blocks = signal([SikLink(103, LOW, duty=10), SikLink(205, LOW, duty=10)], 14)
        for raw in blocks[:20]:
            monitor.feed(raw)
        self.assertEqual(sum(x.active for x in monitor.tracker.links), 2)
        monitor.skip(3.7)
        self.assertEqual(monitor.states[-1][2], [])
        self.assertAlmostEqual(monitor.now, 5 + 3.7, delta=0.01)
        for raw in blocks[24:]:
            monitor.feed(raw)
        kinds = [e["kind"] for e in monitor.events]
        self.assertIn("gap", kinds)
        self.assertNotIn("started", kinds)
        # the one that a team registered is the same row as before
        self.assertEqual([(x.name, x.active) for x in monitor.tracker.links if x.network == 103], [("433-SiK-1", True)])

    def test_the_time_before_the_first_sample_is_no_gap(self):
        monitor = Monitor(CENTRE)
        monitor.skip(2.5)
        self.assertEqual(monitor.events, [])
        for raw in signal([SikLink(103, LOW, duty=10)], 3):
            monitor.feed(raw)
        self.assertEqual([e["kind"] for e in monitor.events], ["present"])
        self.assertGreater(monitor.tracker.links[0].first, 2.5)


class KeepingTest(TestCase):
    def test_a_store_ends_up_with_what_a_recording_has(self):
        # a registered link that comes back under its old number, so that packets change hands
        sources = lambda: [SikLink(103, LOW, 0, 6, duty=10), SikLink(103, LOW, 11, duty=10), SikLink(205, LOW, 3, duty=10), KeyFob(434.42e6, [2, 4])]
        blocks = signal(sources(), 18)
        plain, follower, store = Monitor(CENTRE, teams=TEAMS), Follower("433", TEAMS), Store()
        for raw in blocks:
            plain.feed(raw)
            store.add(follower.feed(raw), follower.rows())
        band = store.bands["433"]
        self.assertIn("resumed", [e["kind"] for e in plain.events])
        self.assertEqual(sorted(x[1:] for x in band.packets), sorted(packet(p, CENTRE) for p in plain.packets))
        self.assertEqual(list(band.states), [state(x) for x in plain.states])
        self.assertEqual(band.events, [event(e) for e in plain.events])
        self.assertEqual(sorted(band.links.items()), sorted((x.number, describe(x)) for x in plain.tracker.links))
        # a page that has followed all along knows the same as one that is opened now
        first = json.loads(store.since(None, -1))
        self.assertTrue(first["all"])
        self.assertEqual(first["changes"][0]["links"], list(band.links.values()))

    def test_only_the_last_while_is_kept(self):
        monitor = Monitor(CENTRE, keep=4)
        for raw in signal([SikLink(103, LOW, duty=10)], 16):
            monitor.feed(raw)
        self.assertGreater(min(p.end for p in monitor.packets), 9)
        self.assertGreater(monitor.states[0][0], 9)

    def test_a_store_forgets_too(self):
        store = Store(keep=8)
        for k in range(100):
            store.start = time.time() - k       # as if it had run for so long
            store.add({"band": "433", "t": k, "packets": [[k, k * 10000, 10, 0, 100, 20, -1]], "states": [[k, 0, []]]},
                      [("coarse", k * 10, bytes([k]) * 256 * 10)])
        band = store.bands["433"]
        self.assertGreaterEqual(band.packets[0][1], 85 * 10000)
        self.assertGreaterEqual(band.states[0][0], 85)
        store.add({"band": "433", "moved": [[3, 7], [99, 5]]})
        self.assertEqual([p[-1] for p in band.packets if p[0] == 99], [5])

    def test_a_tile_can_be_read_while_it_grows(self):
        tiles = Tiles()
        rows = np.arange(5000, dtype=np.uint32).repeat(256).astype(np.uint8).tobytes()
        for a in range(0, 5000, 300):
            tiles.add(a, rows[a * 256:(a + 300) * 256])
        self.assertEqual(b"".join(tiles.read(i) for i in range(3)), rows)
        self.assertEqual(tiles.read(2, 100), rows[(2 * TILE + 100) * 256:])
        self.assertEqual(tiles.read(9), b"")
        tiles.prune(TILE)
        self.assertEqual(tiles.read(0), b"")


class ChangesTest(TestCase):
    def setUp(self):
        self.store = Store()
        for k in range(3):
            self.store.add({"band": "433", "t": k})

    def ask(self, *args, **more):
        return json.loads(self.store.since(*args, **more))

    def test_a_page_gets_only_what_it_lacks(self):
        self.assertEqual([c["t"] for c in self.ask(self.store.run, 1)["changes"]], [1, 2])

    def test_a_page_of_an_earlier_run_starts_afresh(self):
        self.assertTrue(self.ask("other", 3)["all"])
        self.assertTrue(self.ask(self.store.run, 99)["all"])

    def test_it_waits_for_news(self):
        threading.Timer(0.2, self.store.add, ({"band": "433", "t": 9},)).start()
        began = time.monotonic()
        self.assertEqual([c["t"] for c in self.ask(self.store.run, 3)["changes"]], [9])
        self.assertGreater(time.monotonic() - began, 0.15)
        self.assertEqual(self.ask(self.store.run, 4, patience=0.05)["changes"], [])

    def test_a_band_introduces_itself_to_pages_that_are_open(self):
        self.store.add({"band": "868", "t": 3})
        self.assertEqual(self.ask(self.store.run, 3)["changes"][0]["about"]["centre"], 866500000)


class ReceiverTest(TestCase):
    def setUp(self):
        self.listener = simulated.listen()
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=simulated.serve, args=(self.listener, "busy", 50.0), daemon=True).start()
        self.addCleanup(self.listener.close)

    def test_the_stand_in_is_heard_as_a_receiver(self):
        receiver = RtlTcp("127.0.0.1", self.port)
        self.addCleanup(receiver.close)
        receiver.tune(CENTRE, 2400000, 28)
        monitor = Monitor(CENTRE)
        for _ in range(14):
            monitor.feed(receiver.read(1200000))
        self.assertEqual(sorted(x.network for x in monitor.tracker.links if x.network), [25, 310])

    def test_it_says_when_there_is_none(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        with self.assertRaisesRegex(ReceiverError, "Cannot reach rtl_tcp"):
            RtlTcp("127.0.0.1", free)

    def test_it_says_when_something_else_answers(self):
        def answer():
            client, _ = other.accept()
            client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            client.close()

        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen(1)
            threading.Thread(target=answer, daemon=True).start()
            with self.assertRaisesRegex(ReceiverError, "is not rtl_tcp"):
                RtlTcp("127.0.0.1", other.getsockname()[1])

    def test_troubles_are_put_in_plain_words(self):
        program = Program("rtl_tcp")
        for said, meaning in (("No supported devices found.", "Plug it in"), ("usb_claim_interface error -6", "Another program"),
                              ("usb_open error -3\nPlease fix the device permissions, e.g. by installing the udev rules file rtl-sdr.rules", "does not let you"),
                              ("usb_open error -12", "Zadig"), ("Something new", "Something new")):
            program.said = said.split("\n")
            self.assertIn(meaning, program.trouble())

    @skipIf(sys.platform == "win32", "needs a shell script")
    def test_a_program_that_stops_at_once_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "rtl_tcp")
            with open(path, "w") as f:
                f.write("#!/bin/sh\necho 'No supported devices found.' >&2\nexit 1\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
            self.assertEqual(find_program(folder), path)
            with self.assertRaisesRegex(ReceiverError, "Plug it in"):
                Program(path).connect()


class ServerTest(TestCase):
    def setUp(self):
        self.moved = []
        store = Store()
        store.add({"band": "433", "t": 1}, [("middle", 0, bytes(range(256)) * 3)])
        self.server = Server(("127.0.0.1", 0), store, lambda n, band: self.moved.append((n, band)) or True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "127.0.0.1:%d" % self.server.server_address[1]

    def ask(self, path, body=None, **headers):
        request = urllib.request.Request("http://" + self.base + path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b""

    def test_it_serves_the_page_and_the_data(self):
        self.assertIn(b"RF link monitor", self.ask("/")[1])
        for path in ("/monitor.js", "/monitor.css"):
            self.assertEqual(self.ask(path)[0], 200)
        self.assertTrue(json.loads(self.ask("/live.json")[1])["all"])
        self.assertEqual(self.ask("/live/433/middle/0?from=1")[1], bytes(range(256)) * 2)

    def test_it_serves_nothing_else(self):
        for path in ("/../server.py", "/example-teams.csv", "/live/433/other/0", "/live/5/middle/0", "/live/433/middle/0/0"):
            self.assertEqual(self.ask(path)[0], 404, path)
        self.assertEqual(self.ask("/live/433/middle/x")[0], 400)

    def test_another_website_cannot_read_it_or_change_it(self):
        self.assertEqual(self.ask("/live.json", Host="monitor.example")[0], 403)
        order = json.dumps({"receiver": 0, "band": "868"}).encode()
        for headers in ({}, {"Origin": "http://monitor.example"}, {"Origin": "null"}):
            self.assertEqual(self.ask("/receiver", order, **headers)[0], 403, headers)
        self.assertEqual(self.moved, [])
        self.assertEqual(self.ask("/receiver", order, Origin="http://" + self.base)[0], 204)
        self.assertEqual(self.moved, [(0, "868")])
        self.assertEqual(self.ask("/receiver", b"nonsense", Origin="http://" + self.base)[0], 400)

    def test_names_of_this_computer(self):
        for host in ("localhost:8433", "127.0.0.1", "192.168.1.20:8433", "[::1]:8433", socket.gethostname()):
            self.assertTrue(ours(host), host)
        for host in ("", None, "example.org", "localhost.example.org", "127.0.0.1.example.org"):
            self.assertFalse(ours(host), host)
