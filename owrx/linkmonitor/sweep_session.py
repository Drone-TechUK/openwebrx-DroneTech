"""Builds the 2.4 GHz band of a simulated session, where ExpressLRS links are named.

The receiver steps a 20 MHz window across the 80 MHz band. Each link's four-byte
ID is worked out from its hop pattern and matched to the registered teams. The
output is the same shape of recording the live monitor writes, so the page shows
it, but no signal is rendered and the packet detector is not used. One link flies
at a time, because two at once are not told apart yet.
"""

import json
import os

import numpy as np

from owrx.linkmonitor.elrs24 import BAND, Elrs24Link, Sweeper, Tracker, frequency_of
from owrx.linkmonitor.history import COUNTS_PER_DB, write_png

CENTRE = (BAND[0] + BAND[1]) // 2
SPAN = BAND[1] - BAND[0]
BINS = 256
FINE = 0.02                       # seconds per fine waterfall pixel
LEVELS = (("fine", 1, FINE), ("middle", 9, FINE * 9), ("coarse", 90, FINE * 90))
ALERT, SILENT = 0.5, 3.0          # seconds to report a new link, and to call one stopped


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
    for t, channel, _ in detections:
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


def build(site, name, flights, seconds, teams, **about):
    """Write the band's recording, and return its score.

    A flight is a dict: uid (four bytes), rate, start, stop, ppm and level. `teams`
    are the registered (name, ID) pairs.
    """
    folder = os.path.join(site, name)
    os.makedirs(folder, exist_ok=True)
    sweeper = Sweeper(dwell=0.04, retune=0.008, miss=0.15, seed=11)
    detections, links, events, on_air = [], [], [], []
    rng = np.random.default_rng(11)
    names = {uid: team for team, uid in teams if not isinstance(uid, int)}
    for flight in flights:
        start, stop = flight["start"], flight["stop"]
        packets = Elrs24Link(flight["uid"], flight["rate"], start, stop, flight["level"], flight["ppm"]).packets(seconds, rng)
        heard = [(t, ch) for t, ch in sweeper.detections(packets)]
        got = Tracker(list(names), need=8).identify(heard)
        label = "%s · %s" % (":".join("%02x" % b for b in got[0]), names[got[0]]) if got else None
        named = max(got[2], start + ALERT) if got else None
        link = next((x for x in links if label and x["idLabel"] == label), None)
        if link:
            # its registered ID proves that it is the earlier link, back again
            events.append({"kind": "resumed", "t": start, "raised": round(named, 2), "link": link["number"]})
            link["last"] = stop
        else:
            link = {
                "number": len(links) + 1, "name": "2.4-ELRS-%d" % (len(links) + 1), "code": "ELRS", "kind": "ExpressLRS 2.4 GHz", "detail": flight["rate"],
                "first": start, "found": start + ALERT, "last": stop, "active": True, "packets": 0,
                "low": int(BAND[0]), "high": int(BAND[1]), "network": None, "team": names[got[0]] if got else None,
                "identified": round(named, 2) if got else None, "idLabel": label, "like": None, "sure": None, "suspected": None,
            }
            links.append(link)
            events.append({"kind": "started", "t": start, "raised": start + ALERT, "link": link["number"]})
            if got:
                events.append({"kind": "identified", "t": round(named, 2), "raised": round(named, 2), "link": link["number"], "label": label})
        for t, ch in heard:
            # a stray reading while the link is silent is noise, not the link
            here = start <= t <= stop
            detections.append((t, ch, link["number"] if here else -1))
            link["packets"] += here
        on_air.append((start, stop, link["number"], flight["level"]))
        if stop < seconds - 1:
            link["active"] = False
            events.append({"kind": "stopped", "t": stop, "raised": stop + SILENT, "link": link["number"]})
        else:
            link["active"] = True
    detections.sort()
    states = [[round(float(q), 2), 0.0, [[n, float(level), 0] for start, stop, n, level in on_air if start + ALERT <= q < stop + SILENT]]
              for q in np.arange(0.25, seconds + 0.01, 0.25)]
    data = dict({"id": name, "centre": CENTRE, "span": SPAN, "bins": BINS, "seconds": seconds, "simulated": True, "sweep": True},
                **about, countsPerDb=COUNTS_PER_DB, levels=_tiles(folder, detections, sweeper, seconds), links=links,
                names={x["number"]: x["name"] for x in links}, events=events, states=states)
    with open(os.path.join(folder, "recording.json"), "w") as f:
        json.dump(data, f, separators=(",", ":"))
    packets = [[round(t * 1e4), 100, round((frequency_of(ch) - CENTRE) / 1e3), 500, 24, link] for t, ch, link in detections]
    with open(os.path.join(folder, "packets.json"), "w") as f:
        f.write("[\n" + ",\n".join(json.dumps(p, separators=(",", ":")) for p in packets) + "\n]\n")
    real = len({flight["uid"] for flight in flights})
    return {"real": real, "found": min(real, len(links)), "extra": max(0, len(links) - real), "delays": [],
            "ids": 0, "idsRight": 0, "idsWrong": 0,
            "returned": sum(e["kind"] == "resumed" for e in events), "suspected": 0}
