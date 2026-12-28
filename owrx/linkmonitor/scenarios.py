"""Simulated sessions for trying the link monitor without a radio.

    python3 -m owrx.linkmonitor.scenarios OUTPUT_FOLDER [scenario ...]
"""

import json
import os
import sys
import time
from multiprocessing import Pool

from owrx.linkmonitor.history import History
from owrx.linkmonitor.monitor import Monitor
from owrx.linkmonitor.recording import share_numbers, write
from owrx.linkmonitor.simulator import ElrsLink, KeyFob, NoiseBurst, Scene, SikLink

LOW = (433050000, 434790000)
HIGH = (865000000, 868000000)
RATE = 2400000


def sik(net_id, start=0.0, stop=1e9, air=20, ground=32, band=LOW, ppm=0.0, rate=900):
    # every radio's crystal is a little off: up to 8 parts in a million here
    crystals = (net_id * 37 % 17 - 8, net_id * 53 % 17 - 8)
    return SikLink(net_id, band, start, stop, air_db=air, ground_db=ground, air_rate=rate,
                   duty=10 if band is LOW else 100, ppm=ppm, crystals=crystals)


TEAMS_868 = [
    ("Team 3 Aquila", (0x12, 0x34, 0x56, 0x78)),
    ("Team 7 Kestrel", (0x5C, 0xB2, 0x19, 0x40)),
    ("Team 1 Falcon", (0x22, 0x9D, 0xE1, 0x05)),
    ("Team 9 Harrier", (0xF0, 0x3A, 0x77, 0xCA)),
]
SCENARIOS = [
    {
        "id": "third", "title": "A third link starts", "centre": 433920000, "open": 39,
        "about": "Two teams have telemetry running. A third radio is switched on at 45 seconds.",
        "sources": lambda: [sik(25, air=21, ground=34, ppm=4), sik(77, air=14, ground=27, ppm=-6),
                            sik(42, 45, air=17, ground=25, ppm=9)],
    },
    {
        "id": "shared", "title": "Two teams share a network ID", "centre": 433920000, "open": 39,
        "about": "Two teams are on the air. At 45 seconds a third switches on with network ID 25, the factory setting, which the first team is already using.",
        "sources": lambda: [sik(25, air=21, ground=33, ppm=4), sik(142, air=15, ground=28, ppm=-6),
                            sik(25, 45, air=18, ground=27, ppm=-9)],
    },
    {
        "id": "drop", "title": "A link drops out and returns", "centre": 433920000, "open": 33,
        "about": "One of two telemetry radios stops at 40 seconds and comes back at 58 seconds.",
        "sources": lambda: [sik(103, air=18, ground=31, ppm=-3), sik(61, 0, 40, air=20, ground=29, ppm=7),
                            sik(61, 58, air=20, ground=29, ppm=7)],
    },
    {
        "id": "eight", "title": "Eight radios of the same type", "centre": 433920000, "open": 60,
        "about": "Identical telemetry radios are switched on one at a time, about 8 seconds apart, until eight are running.",
        "sources": lambda: [sik(n, s, air=a, ground=g, ppm=p) for n, s, a, g, p in (
            (25, 0, 22, 33, 5), (310, 0, 16, 28, -8), (142, 9, 19, 30, 2), (77, 18, 13, 24, -4),
            (418, 26, 21, 31, 11), (5, 35, 15, 27, -11), (233, 44, 24, 34, 7), (61, 53, 17, 26, -2))],
    },
    {
        "id": "rc", "title": "A control link on the telemetry band", "centre": 866500000, "open": 36,
        "about": "Two teams have telemetry at 865 to 868 MHz. An ExpressLRS control link, which the event rules do not allow here, runs from 42 to 70 seconds.",
        "sources": lambda: [sik(25, air=20, ground=33, band=HIGH), sik(12, air=14, ground=29, band=HIGH, ppm=5),
                            ElrsLink((0x12, 0x34, 0x56, 0x78), 100, 42, 70, ground_db=31, air_db=17)],
    },
    {
        "id": "noise", "title": "The band turns noisy", "centre": 433920000, "open": 33,
        "about": "Two telemetry links are running when something raises the noise by 18 dB, from 40 to 60 seconds.",
        "sources": lambda: [sik(103, air=16, ground=35, ppm=-3), sik(42, air=13, ground=26, ppm=6), NoiseBurst(40, 60, 18)],
    },
    {
        "id": "elrs868", "title": "ExpressLRS on 868 MHz, identified live", "centre": 866425000, "open": 2,
        "rate": 6500000, "seconds": 45, "teams": TEAMS_868,
        "about": "The HackRF watches the whole 865 to 870 MHz band, so it sees every ExpressLRS channel. The live "
                 "monitor works out each link\u2019s four-byte ID from its hop order and matches it to the registered "
                 "team, within a second or two. Two teams fly in turn. An unregistered link also appears, and is not "
                 "matched to any team.",
        "sources": lambda: [ElrsLink(TEAMS_868[0][1], 100, 3, 21, ground_db=30, air_db=20, ppm=5),
                            ElrsLink(TEAMS_868[1][1], 50, 24, 45, ground_db=28, air_db=18, ppm=-7),
                            ElrsLink((0x99, 0x44, 0xC1, 0x7B), 100, 30, 45, ground_db=27, air_db=17, ppm=3)],
    },
    {
        "id": "quiet", "title": "A quiet field", "centre": 433920000, "open": 20,
        "about": "No links at all. Someone presses a car key at 27 and 63 seconds.",
        "sources": lambda: [KeyFob(433970000, [27, 63])],
    },
]
SECONDS = 90

# One session on three bands at once, each with its own receiver
FIELD = {
    "id": "field", "title": "Three bands at once", "open": 20, "seconds": SECONDS,
    "about": "Each band has its own receiver. At 433 MHz one of two telemetry links stops at 36 seconds and comes back at "
             "62. At 866 MHz an ExpressLRS control link, which the event rules do not allow there, runs from 45 to 66 "
             "seconds. At 2.4 GHz two registered teams fly in turn.",
}
FIELD_PARTS = [
    {
        "id": "field-433", "title": FIELD["title"], "about": FIELD["about"], "centre": 433920000, "open": FIELD["open"],
        "sources": lambda: [sik(103, air=18, ground=31, ppm=-3), sik(61, 0, 36, air=20, ground=29, ppm=7),
                            sik(61, 62, air=20, ground=29, ppm=7)],
    },
    {
        "id": "field-868", "title": FIELD["title"], "about": FIELD["about"], "centre": 866500000, "open": FIELD["open"],
        "sources": lambda: [sik(12, air=17, ground=31, band=HIGH, ppm=5), sik(77, 27, air=14, ground=28, band=HIGH, ppm=-4),
                            ElrsLink((0x99, 0x44, 0xC1, 0x7B), 100, 45, 66, ground_db=31, air_db=17)],
    },
]
FIELD_FLIGHTS = [
    {"team": 0, "rate": "LoRa 250 Hz", "start": 8.0, "stop": 48.0, "ppm": 6, "level": 25},
    {"team": 1, "rate": "FLRC 500 Hz", "start": 54.0, "stop": 90.0, "ppm": -8, "level": 23},
]


def run(job):
    folder, index = job
    s = (SCENARIOS + FIELD_PARTS)[index]
    rate, seconds, teams = s.get("rate", RATE), s.get("seconds", SECONDS), s.get("teams", ())
    began = time.time()
    scene = Scene(s["centre"], s["sources"](), seconds, rate, seed=100 + index)
    path = os.path.join(folder, s["id"])
    history = History(path, 512 / rate, tile=16384)
    monitor = Monitor(s["centre"], rate, history, teams=teams)
    for raw in scene.blocks():
        monitor.feed(raw)
    about = {k: s[k] for k in ("id", "title", "about", "centre", "open")}
    about.update({"span": rate, "bins": 256, "seconds": seconds, "start": "2027-06-29T10:00:00Z", "simulated": True})
    if teams:
        about["teams"] = [{"name": name, "id": ":".join("%02x" % b for b in uid)} for name, uid in teams]
    data = write(path, monitor, about, history.close())
    result = score(scene, monitor)
    print("%-6s %5.0f s  links %d of %d, extra %d, alert delays %s, IDs right %d of %d, wrong %d" % (
        s["id"], time.time() - began, result["found"], result["real"], result["extra"], result["delays"],
        result["idsRight"], result["ids"], result["idsWrong"]), flush=True)
    return dict(about, **result)


def score(scene, monitor):
    """Compare what was found with what was really on the air."""
    real = {}
    for i, link in enumerate(scene.links):
        if isinstance(link, KeyFob):
            continue
        # the same radio switched on again counts once; two at the same time are two
        again = next((k for k, parts in real.items() if k[:2] == (link.kind, getattr(link, "net_id", getattr(link, "uid4", i)))
                      and all(scene.links[j].stop <= link.start for j in parts)), None)
        real.setdefault(again or (link.kind, getattr(link, "net_id", i), i), []).append(i)
    truth = [p for p in scene.packets if abs(p[2] - scene.centre) < scene.rate * 0.47]
    owner = {}
    at = 0
    for p in sorted(monitor.packets, key=lambda p: p.start):
        while at < len(truth) and truth[at][0] < p.start - 0.001:
            at += 1
        if p.link:
            for q in truth[at:at + 6]:
                if abs(q[0] - p.start) < 0.0008 and abs(q[2] - p.frequency) < 40000:
                    counts = owner.setdefault(p.link, {})
                    counts[q[4]] = counts.get(q[4], 0) + 1
                    break
    best = {n: max(c, key=c.get) for n, c in owner.items()}
    delays, found, used = [], 0, set()
    for parts in real.values():
        mine = sorted(n for n, i in best.items() if i in parts)
        if mine:
            found += 1
            used.add(mine[0])
        for i in parts:
            begun = next((q[0] for q in truth if q[4] == i), None)
            heard = [e["raised"] for e in monitor.events
                     if e["kind"] in ("present", "started", "resumed") and e["link"] in mine and e["raised"] >= begun]
            if heard and begun > 5:
                delays.append(round(min(heard) - begun, 2))
    named = [(x.network, getattr(scene.links[best[x.number]], "net_id", None)) for x in monitor.tracker.links
             if x.number in used and getattr(scene.links[best[x.number]], "net_id", None) is not None]
    extra = [x.number for x in monitor.tracker.links if x.number not in used]
    return {"real": len(real), "found": found, "extra": len(extra), "delays": delays,
            "ids": len(named), "idsRight": sum(a == b for a, b in named), "idsWrong": sum(a not in (None, b) for a, b in named)}


def field(folder, results):
    """Join the parts of the three-band session into one entry."""
    from owrx.linkmonitor import sweep_session
    sweep_session.build(folder, "field-24", FIELD_FLIGHTS, SECONDS, title=FIELD["title"], about=FIELD["about"],
                        open=FIELD["open"], start="2027-06-29T10:00:00Z")
    parts = [s["id"] for s in FIELD_PARTS] + ["field-24"]
    share_numbers(folder, parts)
    with open(os.path.join(folder, "field-24", "recording.json")) as f:
        swept = json.load(f)["links"]
    # the sweep model finds and names its own links, so they are counted as they are
    total = {k: sum(r[k] for r in results) for k in ("extra", "ids", "idsRight", "idsWrong")}
    return dict(FIELD, parts=parts, simulated=True, delays=[d for r in results for d in r["delays"]],
                real=sum(r["real"] for r in results) + len(FIELD_FLIGHTS),
                found=sum(r["found"] for r in results) + len(swept), **total)


def main(folder, wanted):
    from owrx.linkmonitor import sweep_session
    sessions = SCENARIOS + FIELD_PARTS
    jobs = [(folder, i) for i, s in enumerate(sessions) if not wanted or s["id"] in wanted or
            (s in FIELD_PARTS and "field" in wanted)]
    with Pool(min(4, os.cpu_count() or 1)) as pool:
        results = pool.map(run, jobs, chunksize=1)
    parts = [r for r in results if r["id"].startswith("field-")]
    results = [r for r in results if r not in parts]
    if parts:
        results.insert(0, field(folder, parts))
    results.append(sweep_session.build(folder))     # the 2.4 GHz ExpressLRS identification session
    with open(os.path.join(folder, "index.json"), "w") as f:
        json.dump(results, f, indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
