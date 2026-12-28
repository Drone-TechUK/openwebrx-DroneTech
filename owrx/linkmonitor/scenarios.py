"""Simulated sessions for trying the link monitor without a radio.

    python3 -m owrx.linkmonitor.scenarios OUTPUT_FOLDER [session ...]

Each session covers all three bands, as if every band had its own receiver.
"""

import json
import os
import sys
import time
from multiprocessing import Pool

from owrx.linkmonitor.history import History
from owrx.linkmonitor.monitor import RATE_24, SLICE_24, Monitor
from owrx.linkmonitor.recording import write
from owrx.linkmonitor.simulator import Elrs24Link, ElrsLink, Hopper, KeyFob, NoiseBurst, Scene, SikLink, WiFi
from owrx.linkmonitor.teams import load

LOW = (433050000, 434790000)
HIGH = (865000000, 868000000)
RATE, SECONDS = 2400000, 90
START = "2027-06-29T10:00:00Z"

AQUILA, KESTREL = (0xA3, 0x1F, 0x4C, 0x88), (0x5C, 0xB2, 0x19, 0x40)
FALCON, HARRIER = (0x22, 0x9D, 0xE1, 0x05), (0xF0, 0x3A, 0x77, 0xCA)
STRANGER = (0x99, 0x44, 0xC1, 0x7B)
# the release of ExpressLRS that each radio runs, which the monitor is not told
RELEASE = {AQUILA: 3, KESTREL: 4, FALCON: 3, HARRIER: 3, STRANGER: 4}
# what the teams registered: a network number for telemetry, four bytes for ExpressLRS
TEAMS = load(os.path.join(os.path.dirname(__file__), "example-teams.csv"))


def sik(net_id, start=0.0, stop=1e9, air=20, ground=32, band=LOW, ppm=0.0, rate=900, crystals=None):
    # every radio's crystal is a little off: up to 8 parts in a million here
    crystals = crystals or (net_id * 37 % 17 - 8, net_id * 53 % 17 - 8)
    return SikLink(net_id, band, start, stop, air_db=air, ground_db=ground, air_rate=rate,
                   duty=10 if band is LOW else 100, ppm=ppm, crystals=crystals)


def high(*args, **options):
    return sik(*args, band=HIGH, **options)


def rc(uid, start=0.0, stop=1e9, mode="LoRa 250 Hz", ground=30, air=20, ppm=6):
    return Elrs24Link(uid, mode, start, stop, ground_db=ground, air_db=air, ppm=ppm, release=RELEASE[uid])


def rc868(uid, *args, **options):
    return ElrsLink(uid, *args, release=RELEASE[uid], **options)


# What is on the air in each band. A band left out is empty.
SCENARIOS = [
    {
        "id": "bands", "title": "Three bands at once", "open": 26,
        "about": "At 433 MHz Team 7\u2019s telemetry stops at 36 seconds. It comes back at 62, and its registered ID turns the "
                 "same row green again. At 866 MHz an ExpressLRS control link, which the event rules do not allow there, runs "
                 "from 45 to 66 seconds, and its ID names Team 9. At 2.4 GHz two teams fly at the same time, and a third joins "
                 "at 40 seconds. All three use the same mode, and each is named.",
        "433": lambda: [sik(103, air=18, ground=31, ppm=-3), sik(61, 0, 36, air=20, ground=29, ppm=7),
                        sik(61, 62, air=20, ground=29, ppm=7)],
        "868": lambda: [high(12, air=17, ground=31, ppm=5), high(77, 27, air=14, ground=28, ppm=-4),
                        rc868(HARRIER, 100, 45, 66, ground_db=31, air_db=17)],
        "24": lambda: [rc(AQUILA, 4), rc(KESTREL, 14, 74, ground=26, ppm=-8), rc(FALCON, 40, ground=33, ppm=2)],
    },
    {
        "id": "returns", "title": "Is it the same link?", "open": 16,
        "about": "Links go quiet and something comes back. Team 7 at 433 MHz and Team 3 at 2.4 GHz registered their IDs, "
                 "so their rows go green again. An unregistered link on each of the lower bands returns as a new row marked "
                 "likely. At 60 seconds another team\u2019s radio starts on network ID 25, the factory setting that an earlier "
                 "radio also used. It is marked only as possible, and it is in fact a different radio.",
        "433": lambda: [sik(61, 0, 20, air=20, ground=30, ppm=7), sik(61, 34, air=20, ground=30, ppm=7),
                        sik(205, 0, 26, air=17, ground=28, ppm=-5), sik(205, 45, air=17, ground=28, ppm=-5),
                        sik(25, 0, 38, air=21, ground=33, ppm=4), sik(25, 60, air=16, ground=27, ppm=-9, crystals=(-7, 6))],
        "868": lambda: [high(12, air=16, ground=30, ppm=5),
                        rc868(STRANGER, 100, 5, 24, ground_db=30, air_db=17, ppm=4),
                        rc868(STRANGER, 100, 52, ground_db=30, air_db=17, ppm=4)],
        "24": lambda: [rc(KESTREL, ground=27, ppm=-8), rc(AQUILA, 4, 30), rc(AQUILA, 48)],
    },
    {
        "id": "shared", "title": "Two radios on one ID", "open": 32,
        "about": "At 433 MHz a radio switches on at 40 seconds with network ID 25, the factory setting, which another team is "
                 "already using. At 866 MHz a second transmitter starts at 50 seconds with Team 9\u2019s ExpressLRS ID while the "
                 "first is still on, and the same happens at 2.4 GHz at 60 seconds with Team 7\u2019s. Each raises a warning, "
                 "because radios that share an ID can pick each other up.",
        "433": lambda: [sik(25, air=21, ground=33, ppm=4), sik(142, air=15, ground=28, ppm=-6),
                        sik(25, 40, air=18, ground=27, ppm=-9, crystals=(-7, 6))],
        "868": lambda: [rc868(HARRIER, 100, 6, ground_db=31, air_db=18, ppm=-3),
                        rc868(HARRIER, 50, 50, ground_db=27, air_db=16, ppm=5)],
        "24": lambda: [rc(AQUILA, 0, ppm=4), rc(KESTREL, 8, ground=28, ppm=-6), rc(KESTREL, 60, ground=25, ppm=9)],
    },
    {
        "id": "unknown", "title": "Signals it cannot name", "open": 22,
        "about": "Two made-up hopping signals of unfamiliar width start at 30 and 40 seconds, on 433 and 866 MHz. They are "
                 "listed as unknown. The second stops at 58 and returns at 70, marked only as possible, because its width and "
                 "packet length are all there is to go on. At 2.4 GHz an ExpressLRS link that nobody registered starts at 34 "
                 "and is listed without a name, and a made-up hopping signal starts at 50.",
        "433": lambda: [sik(103, air=18, ground=31, ppm=-3), Hopper([433.2e6 + i * 1e5 for i in range(14)], 5e4, 0.02, 0.05, 30, level_db=26)],
        "868": lambda: [high(77, air=15, ground=29, ppm=-4)] + [
            Hopper([865.7e6 + i * 2.5e5 for i in range(7)], 3e5, 0.0055, 0.018, a, b, level_db=25) for a, b in ((40, 58), (70, 1e9))],
        "24": lambda: [rc(AQUILA, 0, ground=28), rc(STRANGER, 34, 80, "LoRa 500 Hz", ppm=-3),
                       Hopper([2440e6 + i * 1e6 for i in range(18)], 1e6, 0.0009, 0.0075, 50, level_db=24)],
    },
    {
        "id": "noise", "title": "Interference and Wi-Fi", "open": 30,
        "about": "Something raises the noise by 18 dB at 433 MHz from 40 to 60 seconds, while two telemetry links are running. "
                 "At 2.4 GHz two teams fly with Wi-Fi on channels 6 and 11, which gets much busier at 45 seconds. Wi-Fi is "
                 "not listed as a link, and both teams stay on the list.",
        "433": lambda: [sik(103, air=16, ground=35, ppm=-3), sik(142, air=13, ground=26, ppm=6), NoiseBurst(40, 60, 18)],
        "868": lambda: [high(12, air=17, ground=31, ppm=5)],
        "24": lambda: [rc(FALCON, 6, mode="LoRa 150 Hz"), rc(HARRIER, 12, ground=27, ppm=-5)] + [
            WiFi(channel, load, 20, a, b) for channel in (6, 11) for load, a, b in ((0.05, 0, 45), (0.3, 45, 1e9))],
    },
    {
        "id": "busy", "title": "A busy field", "open": 10,
        "about": "Links come and go on all three bands, so rows turn grey and come back. Teams 9 and 1 at 433 MHz, Team 9\u2019s "
                 "control link at 866 MHz and Team 1 at 2.4 GHz all drop out and return, and their registered IDs turn the "
                 "same rows green again. One unregistered radio at 866 MHz returns as a new row marked likely. Up to three "
                 "links share 2.4 GHz at once, in different modes.",
        "433": lambda: [sik(n, s, e, air=a, ground=g, ppm=p) for n, s, e, a, g, p in (
            (25, 0, 1e9, 22, 33, 5), (310, 0, 22, 18, 30, -8), (310, 38, 1e9, 18, 30, -8),
            (142, 14, 46, 19, 30, 2), (142, 66, 1e9, 19, 30, 2), (418, 28, 60, 21, 31, 11))],
        "868": lambda: [high(n, s, e, air=a, ground=g, ppm=p) for n, s, e, a, g, p in (
            (77, 0, 1e9, 18, 31, -4), (12, 12, 34, 16, 29, 6), (12, 56, 1e9, 16, 29, 6))] + [
            rc868(HARRIER, 100, a, b, ground_db=31, air_db=17, ppm=3) for a, b in ((18, 42), (62, 1e9))],
        "24": lambda: [rc(FALCON, 6, 30, ppm=2), rc(FALCON, 56, ppm=2), rc(AQUILA, 12, 48, "LoRa 500 Hz", ground=27, ppm=-7),
                       rc(KESTREL, 24, mode="FLRC 500 Hz", ground=33, ppm=9), rc(STRANGER, 36, 64, ground=25, ppm=-2)],
    },
    {
        "id": "quiet", "title": "An empty field", "open": 20,
        "about": "No links at all, on any band. Someone presses a car key at 27 and 63 seconds, which is noted in the Timeline "
                 "but is not a link and raises no alert.",
        "433": lambda: [KeyFob(433970000, [27, 63])],
    },
]
CENTRES = {"433": (433920000, RATE), "868": (866500000, RATE), "24": (SLICE_24, RATE_24)}
BANDS = ("433", "868", "24")


def part(session, band):
    """The recording that holds one band of a session. Empty bands share one."""
    return "%s-%s" % (session["id"] if session.get(band) else "empty", band)


def about(session, name):
    return {"id": name, "title": session["title"], "about": session["about"], "open": session["open"], "start": START}


def run(job):
    folder, index, band = job
    session = SCENARIOS[index] if index is not None else {"id": "empty", "title": "Empty band", "about": "", "open": 0}
    name = "%s-%s" % (session["id"], band)
    began = time.time()
    centre, rate = CENTRES[band]
    scene = Scene(centre, session[band]() if index is not None else [], SECONDS, rate,
                  seed=100 + 10 * (index if index is not None else 9) + BANDS.index(band))
    history = History(os.path.join(folder, name), 512 / rate, tile=16384, group=round(rate / RATE))
    monitor = Monitor(centre, rate, history, teams=TEAMS)
    for raw in scene.blocks():
        monitor.feed(raw)
    data = dict(about(session, name), centre=centre, span=rate, bins=256, seconds=SECONDS, simulated=True)
    write(os.path.join(folder, name), monitor, data, history.close())
    result = score(scene, monitor)
    print("%-12s %3.0f s  links %d of %d, extra %d, back by ID %d, possible %d, alert delays %s, IDs right %d of %d, wrong %d" % (
        name, time.time() - began, result["found"], result["real"], result["extra"], result["returned"], result["suspected"],
        result["delays"], result["idsRight"], result["ids"], result["idsWrong"]), flush=True)
    return name, result


def score(scene, monitor):
    """Compare what was found with what was really on the air."""
    real = {}
    for i, link in enumerate(scene.links):
        if isinstance(link, (KeyFob, WiFi)):
            continue
        # the same radio switched on again counts once: it has the same ID, or shape, and the same crystals
        radio = (link.kind, getattr(link, "net_id", getattr(link, "uid4", (link.width, getattr(link, "length", 0)))),
                 getattr(link, "crystals", None), getattr(link, "ppm", None))
        again = next((k for k, parts in real.items() if k[0] == radio and all(scene.links[j].stop <= link.start for j in parts)), None)
        real.setdefault(again or (radio, i), []).append(i)
    truth = [p for p in scene.packets if abs(p[2] - scene.centre) < scene.rate * 0.47]
    owner = {}
    at = 0
    for p in sorted(monitor.packets, key=lambda p: p.start):
        while at < len(truth) and truth[at][0] < p.start - 0.001:
            at += 1
        if p.link:
            for q in truth[at:at + 12]:
                if abs(q[0] - p.start) < 0.0008 and abs(q[2] - p.frequency) < 40000:
                    counts = owner.setdefault(p.link, {})
                    counts[q[4]] = counts.get(q[4], 0) + 1
                    break
    best = {n: max(c, key=c.get) for n, c in owner.items()}
    # a link can be announced as new before its ID shows that it is an earlier one
    joined = {(e["was"], round(e["t"], 3)): e["link"] for e in monitor.events if e["kind"] == "resumed" and "was" in e}
    delays, found, used = [], 0, set()
    for parts in real.values():
        mine = sorted(n for n, i in best.items() if i in parts)
        if mine:
            found += 1
            # a return without proof has a row of its own, marked as possibly the first
            used.update(mine[:1] + [x.number for x in monitor.tracker.links if x.number in mine and x.like])
        for i in parts:
            begun = next((q[0] for q in truth if q[4] == i), None)
            heard = [e["raised"] for e in monitor.events
                     if e["kind"] in ("present", "started", "resumed") and e["raised"] >= begun
                     and joined.get((e["link"], round(e["t"], 3)), e["link"]) in mine]
            if heard and begun > 5:
                delays.append(round(min(heard) - begun, 2))
    named = [(x.network, getattr(scene.links[best[x.number]], "net_id", None)) for x in monitor.tracker.links
             if x.number in used and getattr(scene.links[best[x.number]], "net_id", None) is not None]
    extra = [x.number for x in monitor.tracker.links if x.number not in used]
    kinds = [e["kind"] for e in monitor.events]
    return {"real": len(real), "found": found, "extra": len(extra), "delays": delays,
            "ids": len(named), "idsRight": sum(a == b for a, b in named), "idsWrong": sum(a not in (None, b) for a, b in named),
            "returned": kinds.count("resumed"), "suspected": kinds.count("suspected")}


def main(folder, wanted):
    chosen = [i for i, s in enumerate(SCENARIOS) if not wanted or s["id"] in wanted]
    jobs = [(folder, i, band) for i in chosen for band in BANDS if SCENARIOS[i].get(band)]
    jobs += [(folder, None, band) for band in BANDS if any(not SCENARIOS[i].get(band) for i in chosen)]
    with Pool(min(4, os.cpu_count() or 1)) as pool:
        results = dict(pool.map(run, jobs, chunksize=1))
    index = []
    teams = [{"name": name, "network": next(uid for n, uid in TEAMS if n == name and isinstance(uid, int)),
              "elrs": ":".join("%02x" % b for b in uid)} for name, uid in TEAMS if not isinstance(uid, int)]
    for session in (SCENARIOS[i] for i in chosen):
        parts = [part(session, band) for band in BANDS]
        scores = [results[p] for p in parts]
        total = {k: sum((s[k] for s in scores), [] if k == "delays" else 0) for k in scores[0]}
        index.append({"id": session["id"], "title": session["title"], "about": session["about"], "open": session["open"],
                      "seconds": SECONDS, "simulated": True, "parts": parts, "teams": teams, **total})
    with open(os.path.join(folder, "index.json"), "w") as f:
        json.dump(index, f, indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
