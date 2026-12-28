import json
import os
import tempfile
from unittest import TestCase

from owrx.linkmonitor.recording import share_numbers


class ShareNumbersTest(TestCase):
    def band(self, folder, name, links, events, packets, states):
        os.makedirs(os.path.join(folder, name))
        with open(os.path.join(folder, name, "recording.json"), "w") as f:
            json.dump({"links": [{"number": n, "found": t} for n, t in links], "events": events, "states": states}, f)
        with open(os.path.join(folder, name, "packets.json"), "w") as f:
            json.dump(packets, f)

    def read(self, folder, name):
        out = []
        for file in ("recording.json", "packets.json"):
            with open(os.path.join(folder, name, file)) as f:
                out.append(json.load(f))
        return out

    def test_bands_share_one_list_of_numbers(self):
        with tempfile.TemporaryDirectory() as folder:
            self.band(folder, "low", [(1, 0.5), (2, 9.0)],
                      [{"kind": "present", "link": 1, "raised": 0.5}, {"kind": "started", "link": 2, "raised": 9.0},
                       {"kind": "shared-id", "link": 2, "links": [1, 2], "raised": 9.5}],
                      [[0, 1, 0, 1, 9, 1], [1, 1, 0, 1, 9, 2], [2, 1, 0, 1, 9, 0], [3, 1, 0, 1, 9, -1]], [[0.25, 0, [[1, 20, 5], [2, 9, 1]]]])
            # its link 2 turned out to be link 1, so it has an event but no row
            self.band(folder, "high", [(1, 4.0)],
                      [{"kind": "started", "link": 1, "raised": 4.0}, {"kind": "started", "link": 2, "raised": 20.0},
                       {"kind": "resumed", "link": 1, "was": 2, "raised": 22.0}],
                      [[0, 1, 0, 1, 9, 1]], [[0.25, 0, [[1, 20, 5]]]])
            share_numbers(folder, ["low", "high"])
            low, low_packets = self.read(folder, "low")
            high, high_packets = self.read(folder, "high")
        self.assertEqual([x["number"] for x in low["links"] + high["links"]], [1, 3, 2])
        self.assertEqual([e["link"] for e in low["events"] + high["events"]], [1, 3, 3, 2, 4, 2])
        self.assertEqual((low["events"][2]["links"], high["events"][2]["was"]), ([1, 3], 4))
        self.assertEqual([p[5] for p in low_packets + high_packets], [1, 3, 0, -1, 2])
        self.assertEqual([s[0] for s in low["states"][0][2] + high["states"][0][2]], [1, 3, 2])
