"""Measures how well crowds of radios at 868 MHz are told apart, from raw samples.

    python3 -m test.linkmonitor.crowd868 [first seed] [fields of each mix]

ExpressLRS and mLRS share their channels there, so they run into each other a lot.
"""

import sys
from collections import Counter
from multiprocessing import Pool

import numpy as np

from owrx.linkmonitor import mlrs, sik
from owrx.linkmonitor.monitor import Monitor
from owrx.linkmonitor.simulator import ElrsLink, MlrsLink, Scene, SikLink

HIGH, VIEW, SECONDS = (865000000, 868000000), (865.3e6, 867.7e6), 8
# how many of each: ExpressLRS, mLRS, SiK
CODES = "ELRS", "mLRS", "SiK"
MIXES = (1, 1, 0), (1, 2, 0), (0, 2, 0), (0, 3, 0), (1, 1, 1), (1, 2, 1), (2, 1, 0), (2, 0, 1)


def in_view(link):
    return any(VIEW[0] <= mlrs.BANDS["868"][0][c] - link.width / 2 and mlrs.BANDS["868"][0][c] + link.width / 2 <= VIEW[1]
               for c in link.channels)


def radios(mix, rng):
    common = lambda: dict(start=rng.uniform(0, 0.5), ground_db=rng.uniform(20, 36), air_db=rng.uniform(12, 28))
    out = [ElrsLink(tuple(int(x) for x in rng.integers(0, 256, 4)), int(rng.choice((50, 100, 200))), ppm=rng.uniform(-10, 10), **common())
           for _ in range(mix[0])]
    while len(out) < mix[0] + mix[1]:
        link = MlrsLink("".join(rng.choice(list(mlrs.CHARACTERS), 6)), "868", str(rng.choice([m[0] for m in mlrs.MODES["868"]])),
                        ppm=rng.uniform(-10, 10), **common())
        if in_view(link):       # one with no channel in view cannot be heard
            out.append(link)
    return out + [SikLink(int(rng.integers(500)), HIGH, air_rate=rng.uniform(300, 1200), crystals=tuple(rng.uniform(-10, 10, 2)),
                          clocks=tuple(rng.uniform(-0.01, 0.01, 2)), spacing=int(rng.choice(sik.spacings(sik.PLANS[1]))), **common())
                  for _ in range(mix[2])]


def trial(job):
    mix, seed = job
    monitor = Monitor(866500000)
    for raw in Scene(866500000, radios(mix, np.random.default_rng((seed, *mix))), SECONDS, seed=seed).blocks():
        monitor.feed(raw)
    return mix, Counter(x.CODE for x in monitor.tracker.links if x.active)


if __name__ == "__main__":
    first, count = (int(x) for x in (sys.argv[1:] + ["0", "9"][len(sys.argv) - 1:])[:2])
    with Pool() as pool:
        rows = pool.map(trial, [(mix, seed) for mix in MIXES for seed in range(first, first + count)], chunksize=1)
    exact = 0
    for mix in MIXES:
        got = [g for m, g in rows if m == mix]
        right = sum(all(g[c] == n for c, n in zip(CODES, mix)) and sum(g.values()) == sum(mix) for g in got)
        exact += right
        print("%s: right %d of %d, listed %s, rows too many %d" % (
            ", ".join("%d %s" % (n, c) for c, n in zip(CODES, mix) if n), right, len(got),
            ", ".join("%s %d of %d" % (c, sum(min(g[c], n) for g in got), n * len(got)) for c, n in zip(CODES, mix) if n),
            sum(sum(max(0, n - dict(zip(CODES, mix)).get(c, 0)) for c, n in g.items()) for g in got)))
    print("right in all %d of %d" % (exact, len(rows)))
