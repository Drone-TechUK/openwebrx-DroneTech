"""Measures how often two radio pairs on one network ID raise the warning.

    python3 -m test.linkmonitor.shared_ids [trials]
"""

import sys
from multiprocessing import Pool

import numpy as np

from owrx.linkmonitor.monitor import Monitor
from owrx.linkmonitor.simulator import Scene, SikLink

LOW, STARTS = (433050000, 434790000), 3


def trial(seed):
    rng = np.random.default_rng(seed)
    network, other = (int(n) for n in rng.choice(500, 2, replace=False))
    links = [SikLink(n, LOW, s, air_db=rng.uniform(12, 30), ground_db=rng.uniform(18, 36), duty=10,
                     crystals=tuple(rng.uniform(-10, 10, 2)), clocks=tuple(rng.uniform(-0.01, 0.01, 2)))
             for n, s in ((network, 0), (other, 0), (network, STARTS))]
    monitor = Monitor(433920000)
    for raw in Scene(433920000, links, 10, seed=seed).blocks():
        monitor.feed(raw)
    warned = [e for e in monitor.events if e["kind"] == "shared-id"]
    return (warned[0]["network"] == network, warned[0]["raised"] - STARTS) if warned else (None, None)


if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    with Pool() as pool:
        rows = pool.map(trial, range(70000, 70000 + count), chunksize=1)
    waits = [w for right, w in rows if right]
    print("warned %d of %d, wrong ID %d, typical wait %.1f s, longest %.1f s" % (
        len(waits), count, sum(r is False for r, _ in rows), np.median(waits), max(waits)))
