"""A quick stand-in for the 2.4 GHz packet finder, for trying many random fields.

Rendering 20 million samples a second is slow. This takes the packets a scene
sends and reports them as the packet finder does, with the errors it was measured
to make on raw samples: 3 microseconds in time, or up to 100 for one packet in a
thousand (one in a hundred when Wi-Fi is busy), and 18 kHz in frequency. Busy Wi-Fi
also leaves about 30 stray fragments a second. A packet that meets another on a neighbouring channel, or Wi-Fi, is
cut short or lost. Two on the same channel run together into one long packet.

    python3 -m test.linkmonitor.field24 [trials]
"""

import sys
from collections import Counter
from multiprocessing import Pool

import numpy as np

from owrx.linkmonitor.monitor import RATE_24, SLICE_24, Monitor
from owrx.linkmonitor.packets import Packet
from owrx.linkmonitor.simulator import ELRS_24, Elrs24Link, WiFi


def hear(sources, seconds, seed=1, teams=(), centre=SLICE_24, loss=0.05):
    rng = np.random.default_rng(seed)
    sent, wifi = [], {}
    for i, source in enumerate(sources):
        for t, length, f, level, _ in source.packets(seconds, rng):
            if isinstance(source, WiFi):
                wifi.setdefault(f, []).append((t, t + length))
            elif abs(f - centre) < RATE_24 / 2:
                sent.append((t, length, f, level, i))
    sent.sort()
    wifi = {f: np.array(sorted(x)).T for f, x in wifi.items()}
    load = max((x.load for x in sources if isinstance(x, WiFi)), default=0)
    heard, swallowed = [], set()
    for t in rng.uniform(0, seconds, rng.poisson(90 * load * seconds)):
        f = 2400.4e6 + 1e6 * rng.integers(39, 58) + rng.normal(0, 1e5)
        heard.append(Packet(t, t + 0.0005 * rng.lognormal(0, 0.9), f, 0.9e6, 20.0, rng.random() < 0.15, True))
    for k, (t, length, f, level, i) in enumerate(sent):
        if k in swallowed:
            continue
        for j in range(k + 1, min(k + 13, len(sent))):
            if sent[j][4] != i and sent[j][0] < t + length and abs(sent[j][2] - f) < 3e5:
                swallowed.add(j)
                length = max(length, sent[j][0] + sent[j][1] - t)
        joins = [q[0] for q in sent[max(0, k - 12):k + 13] if q[4] != i and q[0] < t + length and t < q[0] + q[1]
                 and 3e5 < abs(q[2] - f) < 1.2e6]
        for channel, (begins, ends) in wifi.items():
            if abs(f - channel) < 9e6:
                to = np.searchsorted(begins, t + length)
                near = slice(max(0, to - 60), to)
                joins += begins[near][ends[near] > t].tolist()
        # its start is still good if it had the channel to itself for a while
        begins = all(q > t + 2e-4 for q in joins)
        if begins and rng.random() >= loss:
            lora = getattr(sources[i], "mode", "LoRa").startswith("LoRa")
            start = t + (rng.normal(0, 3e-6) if rng.random() > 0.001 + 0.03 * load else rng.uniform(-1e-4, 1e-4))
            heard.append(Packet(start, min([t + length] + joins) + rng.normal(0, 5e-6), f + rng.normal(0, 18e3),
                                1.0e6 if lora else 0.75e6, level, not joins, True))
    heard.sort(key=lambda p: p.start)
    monitor = Monitor(centre, RATE_24, teams=teams)
    for block in range(int(seconds * 4)):
        monitor.track([p for p in heard if block <= p.end * 4 < block + 1], 0.25)
    return monitor


def trial(job):
    """`count` links in random modes and releases, the last switched on after six seconds and not registered."""
    count, load, seed = job
    rng = np.random.default_rng(seed)

    def uid():
        return tuple(int(x) for x in rng.integers(0, 256, 4))

    teams = [("Team %d" % i, uid()) for i in range(30)]
    links = [Elrs24Link(teams[i][1] if i < count - 1 else uid(), str(rng.choice(list(ELRS_24))), 6.0 if i == count - 1 else
                        rng.uniform(0, 0.5), ppm=rng.uniform(-10, 10), ground_db=rng.uniform(18, 36),
                        release=int(rng.choice((3, 4)))) for i in range(count)]
    monitor = hear(links + [WiFi(c, load, 20) for c in (1, 6, 11)] * (load > 0), 13, seed, teams)
    active = [x for x in monitor.tracker.links if x.active]
    named = Counter(x.uid4 for x in active if getattr(x, "uid4", None))
    alerts = [e["raised"] - 6 for e in monitor.events if e["kind"] in ("present", "started") and e["raised"] > 6]
    # every row counts, on the air or not, and none here should be unknown
    return (count, load, len(monitor.tracker.links), sum(named[x.uid4] == 1 for x in links[:-1]),
            sum(n for uid4, n in named.items() if uid4 not in [x.uid4 for x in links[:-1]]),
            min(alerts, default=99), sum(e["kind"] == "shared-id" for e in monitor.events))


if __name__ == "__main__":
    trials = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    jobs = [(count, load, 1000 * count + i) for load in (0, 0.1, 0.3) for count in (2, 3, 5, 8, 12) for i in range(trials)]
    with Pool() as pool:
        rows = pool.map(trial, jobs, chunksize=2)
    for load in (0, 0.1, 0.3):
        for count in (2, 3, 5, 8, 12):
            mine = [r for r in rows if r[:2] == (count, load)]
            print("Wi-Fi busy %2d%%, %2d links: count right %3d%%, too high %d, registered ones named %3d%%, wrong names %d, "
                  "false clashes %d, alert within 2 s %3d%%" % (
                      100 * load, count, 100 * np.mean([r[2] == count for r in mine]), sum(r[2] > count for r in mine),
                      100 * sum(r[3] for r in mine) / (trials * (count - 1)), sum(r[4] for r in mine), sum(r[6] for r in mine),
                      100 * np.mean([r[5] <= 2 for r in mine])))
