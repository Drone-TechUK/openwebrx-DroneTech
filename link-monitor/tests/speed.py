"""Measures how much of one processor core the monitor needs on this computer.

    python3 -m tests.speed

Below 1, a core keeps up with the receiver. Each band has a core of its own.
"""

import platform
import sys
import time

import numpy as np

from linkmonitor.history import Waterfall
from linkmonitor.monitor import RATE_24, SLICE_24, Monitor
from linkmonitor.simulator import Elrs24Link, ElrsLink, MlrsLink, Scene, SikLink, WiFi, XbeeLink

LOW, HIGH = (433050000, 434790000), (865000000, 868000000)
UIDS = [(163, 31, 76, 136), (92, 178, 25, 64), (34, 157, 225, 5), (1, 2, 3, 4), (9, 8, 7, 6)]
FIELDS = (
    ("433 MHz, 4 SiK radios", 433920000, 2400000, 8, lambda: [SikLink(n, LOW, duty=10) for n in (25, 77, 142, 310)]),
    ("868 MHz, SiK, ExpressLRS and 2 mLRS", 866500000, 2400000, 8, lambda: [
        ElrsLink(UIDS[0], 100), MlrsLink("falcon", "868", "31 Hz", 0.1), MlrsLink("kestr1", "868", "31 Hz", 0.2), SikLink(12, HIGH)]),
    ("2.4 GHz, 7 radios and Wi-Fi", SLICE_24, RATE_24, 3, lambda: [
        *(Elrs24Link(u, m) for u, m in zip(UIDS, ("FLRC 1000 Hz", "LoRa 500 Hz", "FLRC 500 Hz", "LoRa 333 Hz", "LoRa 250 Hz"))),
        MlrsLink("kestr1", "2.4", "50 Hz", 0.1), XbeeLink(20), WiFi(6, 0.3)]),
)


class Nowhere(Waterfall):
    def keep(self, name, rows):
        pass


def measure(centre, rate, seconds, sources, turns=3):
    """Seconds of work for each second of signal. The best of a few turns, block by block, as other programs run too."""
    blocks = list(Scene(centre, sources(), seconds, rate, seed=3).blocks())
    best = np.full(len(blocks), np.inf)
    for _ in range(turns):
        monitor = Monitor(centre, rate, Nowhere(512 / rate, round(rate / 2400000)), keep=60)
        for i, raw in enumerate(blocks):
            began = time.perf_counter()
            monitor.feed(raw)
            best[i] = min(best[i], time.perf_counter() - began)
    return best.sum() / seconds


if __name__ == "__main__":
    print("%s on %s, Python %s, numpy %s\n" % (platform.system(), platform.machine(), sys.version.split()[0], np.__version__))
    print("| On the air | Seconds of work for each second of signal |\n| --- | --- |")
    for name, *field in FIELDS:
        print("| %s | %.2f |" % (name, measure(*field)), flush=True)
