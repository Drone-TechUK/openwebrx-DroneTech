"""Builds a viewer session that sweeps 2.4 GHz and identifies ExpressLRS links.

The receiver steps a 20 MHz window across the 80 MHz band. Two teams fly in
turn; each link's four-byte ID is worked out from its hop pattern and matched to
the registered team within a couple of seconds. The output is the same shape of
recording the live monitor writes, so the existing page shows it.
"""

import json
import os

import numpy as np

from owrx.linkmonitor import elrs
from owrx.linkmonitor.elrs24 import BAND, CHANNELS, Elrs24Link, Sweeper, Tracker, frequency_of
from owrx.linkmonitor.history import COUNTS_PER_DB, write_png

CENTRE = (BAND[0] + BAND[1]) // 2
SPAN = BAND[1] - BAND[0]
BINS = 256
SECONDS = 70
FINE = 0.02                       # seconds per fine waterfall pixel
LEVELS = (("fine", 1, FINE), ("middle", 9, FINE * 9), ("coarse", 90, FINE * 90))

TEAMS = [
    {"name": "Team 3 Aquila", "uid": (0xA3, 0x1F, 0x4C, 0x88)},
    {"name": "Team 7 Kestrel", "uid": (0x5C, 0xB2, 0x19, 0x40)},
    {"name": "Team 1 Falcon", "uid": (0x22, 0x9D, 0xE1, 0x05)},
    {"name": "Team 9 Harrier", "uid": (0xF0, 0x3A, 0x77, 0xCA)},
    {"name": "Team 4 Merlin", "uid": (0x11, 0x6B, 0x8E, 0x2F)},
]
FLIGHTS = [
    {"team": 0, "rate": "LoRa 250 Hz", "start": 0.0, "stop": 34.0, "ppm": 6, "level": 25},
    {"team": 1, "rate": "FLRC 500 Hz", "start": 39.0, "stop": 70.0, "ppm": -8, "level": 23},
]


def _bin(frequency):
    return int(round((frequency - (CENTRE - SPAN / 2)) / SPAN * BINS))


def _tiles(folder, detections, sweeper, seconds):
    """A waterfall of the swept band: noise dark, the window faint, hops bright."""
    rows = int(seconds / FINE)
    fine = np.zeros((rows, BINS), np.uint8)
    window_bins = int(round(sweeper.windows[0][1] - sweeper.windows[0][0]) / SPAN * BINS)
    for r in range(rows):
        window = sweeper.window_at(r * FINE + FINE / 2)
        if window:
            a = _bin(window[0])
            fine[r, max(0, a):a + window_bins] = 5 * COUNTS_PER_DB   # the window being heard
    for t, channel, link in detections:
        r = int(t / FINE)
        if 0 <= r < rows:
            b = _bin(frequency_of(channel))
            fine[r, max(0, b - 1):b + 2] = 26 * COUNTS_PER_DB       # a caught hop
    out = []
    for name, group, step in LEVELS:
        block = fine if group == 1 else fine[: rows // group * group].reshape(-1, group, BINS).max(axis=1)
        write_png(os.path.join(folder, name + "-000.png"), block)
        out.append({"name": name, "step": step, "tile": 1 << 16, "files": [name + "-000.png"]})
    return out


def build(site, name="elrs24", flights=FLIGHTS, seconds=SECONDS, **about):
    folder = os.path.join(site, name)
    os.makedirs(folder, exist_ok=True)
    sweeper = Sweeper(dwell=0.04, retune=0.008, miss=0.15, seed=11)
    detections, links, events, states = [], [], [], []
    rng = np.random.default_rng(11)
    registered = [t["uid"] for t in TEAMS]
    for i, flight in enumerate(flights, 1):
        team = TEAMS[flight["team"]]
        link = Elrs24Link(team["uid"], flight["rate"], flight["start"], flight["stop"], flight["level"], flight["ppm"])
        packets = link.packets(seconds, rng)
        dets = sweeper.detections(packets)
        for t, ch in dets:
            # a stray reading while the link is silent is noise, not the link
            detections.append((t, ch, i if flight["start"] <= t <= flight["stop"] else -1))
        got = Tracker(registered, need=8).identify(dets)
        found_at = got[2] if got else flight["start"] + 3.0
        found_at = max(found_at, flight["start"] + 0.5)     # not before the link itself is reported
        label = "%s \u00b7 %s" % (":".join("%02x" % b for b in team["uid"]), team["name"]) if got else None
        links.append({
            "number": i, "kind": "ExpressLRS 2.4 GHz", "detail": flight["rate"],
            "first": round(flight["start"], 2), "found": round(flight["start"] + 0.5, 2), "last": round(flight["stop"], 2),
            "active": True, "packets": sum(flight["start"] <= t <= flight["stop"] for t, _ in dets), "low": int(BAND[0]), "high": int(BAND[1]),
            "network": None, "identified": round(found_at, 2) if got else None, "idLabel": label,
        })
        events.append({"kind": "started", "t": round(flight["start"], 2), "raised": round(flight["start"] + 0.5, 2), "link": i})
        if got:
            events.append({"kind": "identified", "t": round(found_at, 2), "raised": round(found_at, 2), "link": i, "label": label})
        if flight["stop"] < seconds - 1:
            events.append({"kind": "stopped", "t": round(flight["stop"], 2), "raised": round(flight["stop"] + 3, 2), "link": i})
    detections.sort()
    for q in np.arange(0.25, seconds + 0.01, 0.25):
        active = [[i, round(flight["level"] + 0.0, 1), 0]
                  for i, flight in enumerate(flights, 1) if flight["start"] <= q < flight["stop"]]
        states.append([round(float(q), 2), 0.0, active])
    levels = _tiles(folder, detections, sweeper, seconds)
    about = {
        "id": name, "title": "ExpressLRS at 2.4 GHz, identified by ID",
        "about": "The receiver sweeps a 20 MHz window across the 80 MHz band, so it hears only part of it at a time. "
                 "Two teams fly in turn. Each link's four-byte ExpressLRS ID is worked out from its hop pattern and "
                 "matched to the registered team, within about two seconds. The first two bytes of the six-byte bind "
                 "phrase are never transmitted, so four bytes are the whole on-air identity.",
        "centre": CENTRE, "span": SPAN, "bins": BINS, "seconds": seconds, "open": 2.0,
        "start": "2027-06-29T11:00:00Z", "simulated": True, "sweep": True,
        "teams": [{"name": t["name"], "id": ":".join("%02x" % b for b in t["uid"])} for t in TEAMS],
        **about,
    }
    data = dict(about, countsPerDb=COUNTS_PER_DB, levels=levels, links=links, events=events, states=states)
    with open(os.path.join(folder, "recording.json"), "w") as f:
        json.dump(data, f, separators=(",", ":"))
    packets = [[round(t * 1e4), round(0.01 * 1e4), round((frequency_of(ch) - CENTRE) / 1e3), 500, 24, link]
               for t, ch, link in detections]
    with open(os.path.join(folder, "packets.json"), "w") as f:
        f.write("[\n" + ",\n".join(json.dumps(p, separators=(",", ":")) for p in packets) + "\n]\n")
    return {k: about[k] for k in ("id", "title", "about", "centre", "span", "seconds", "open", "simulated")}


def main(site):
    import sys
    entry = build(site)
    index_path = os.path.join(site, "index.json")
    index = json.load(open(index_path)) if os.path.exists(index_path) else []
    index = [e for e in index if e.get("id") != "elrs24"] + [entry]
    with open(index_path, "w") as f:
        json.dump(index, f, indent=1)
    print("wrote", entry["id"])


if __name__ == "__main__":
    import sys
    main(sys.argv[1])
