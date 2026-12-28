"""Measures how well the link monitor counts simulated radios, from raw samples.

    python3 -m test.linkmonitor.accuracy RESULT.json [trials] [band ...]
"""

import json
import sys
import time
from multiprocessing import Pool

import numpy as np

from owrx.linkmonitor import sik
from owrx.linkmonitor.monitor import RATE_24, SLICE_24, Monitor
from owrx.linkmonitor.simulator import ELRS_24, Elrs24Link, ElrsLink, Scene, SikLink

LOW, HIGH = (433050000, 434790000), (865000000, 868000000)
BANDS = {"433 MHz telemetry": (433920000, LOW, 10), "865-868 MHz telemetry": (866500000, HIGH, 100)}
ELRS = {"ExpressLRS 868": 4, "ExpressLRS 2.4 GHz": 8}      # and the most links to try
COUNTS = (1, 2, 3, 4, 6, 8, 10)
SECONDS, STARTS = 9, 4


def trial(job):
    """`count` radios, the last of which is switched on after four seconds."""
    band, count, seed = job
    rng = np.random.default_rng(seed)
    rate = 2400000
    if band == "ExpressLRS 2.4 GHz":
        # the hardest case is links of one mode
        centre, rate, mode = SLICE_24, RATE_24, str(rng.choice([m for m in ELRS_24 if m != "LoRa 50 Hz"]))
        links = [Elrs24Link(tuple(int(x) for x in rng.integers(0, 256, 4)), mode, STARTS if i == count - 1 else 0,
                            ground_db=rng.uniform(18, 36), air_db=rng.uniform(12, 28), ppm=rng.uniform(-10, 10))
                 for i in range(count)]
    elif band == "ExpressLRS 868":
        centre = 866500000
        links = [ElrsLink(tuple(int(x) for x in rng.integers(0, 256, 4)), int(rng.choice((50, 100, 200))), STARTS if i == count - 1 else 0,
                          ground_db=rng.uniform(20, 36), air_db=rng.uniform(12, 28), ppm=rng.uniform(-10, 10))
                 for i in range(count)]
    else:
        centre, limits, duty = BANDS[band]
        links = [SikLink(int(n), limits, STARTS if i == count - 1 else 0, air_db=rng.uniform(12, 30),
                         ground_db=rng.uniform(18, 36), air_rate=rng.uniform(300, 1200), duty=duty,
                         crystals=tuple(rng.uniform(-10, 10, 2)), clocks=tuple(rng.uniform(-0.01, 0.01, 2)),
                         spacing=int(rng.choice(sik.spacings(sik.Plan(*limits, 10)))))
                 for i, n in enumerate(rng.choice(500, count, replace=False))]
    scene, monitor = Scene(centre, links, SECONDS, rate, seed=seed), Monitor(centre, rate)
    for raw in scene.blocks():
        monitor.feed(raw)
    begun = min(p[0] for p in scene.packets if p[4] == count - 1)
    raised = [e["raised"] - begun for e in monitor.events if e["kind"] in ("present", "started") and e["raised"] > begun]
    real = {getattr(x, "net_id", None) for x in links}
    ids = [getattr(x, "network", None) for x in monitor.tracker.links if x.active and x.kind == "SiK telemetry"]
    return (band, count, sum(x.active for x in monitor.tracker.links), min(raised) if raised else None,
            sum(i in real for i in ids if i is not None), sum(i not in real for i in ids if i is not None), len(ids),
            sum(e["kind"] == "shared-id" for e in monitor.events))


def main(path, trials, wanted):
    began = time.time()
    bands = wanted or list(BANDS) + list(ELRS)
    jobs = [(b, c, 50000 + 1000 * c + i) for b in bands for c in COUNTS for i in range(trials) if c <= ELRS.get(b, 10)]
    with Pool() as pool:
        rows = []
        for row in pool.imap_unordered(trial, jobs):
            rows.append(row)
            print(len(rows), *row, flush=True)
    out = []
    for b in bands:
        for c in COUNTS:
            mine = [r for r in rows if r[0] == b and r[1] == c]
            if not mine:
                continue
            got = np.array([r[2] for r in mine])
            wait = np.array([99 if r[3] is None else r[3] for r in mine])
            out.append({"band": b, "links": c, "trials": len(mine), "exact": float(np.mean(got == c)),
                        "withinOne": float(np.mean(abs(got - c) <= 1)), "over": float(np.mean(got > c)),
                        "medianAlert": round(float(np.median(wait)), 2), "within2s": float(np.mean(wait <= 2)),
                        "idsRight": sum(r[4] for r in mine), "idsWrong": sum(r[5] for r in mine), "links_": sum(r[6] for r in mine),
                        "falseShared": sum(r[7] for r in mine)})
            print(out[-1], flush=True)
    with open(path, "w") as f:
        json.dump(out, f, indent=1)
    print("%.0f s" % (time.time() - began))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5, sys.argv[3:])
