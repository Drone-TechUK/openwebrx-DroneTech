"""Writes a monitored session as files that the monitor page can open."""

import csv
import json
import os

from linkmonitor.history import COUNTS_PER_DB


def describe(link):
    low, high = getattr(link, "spread", lambda: (min(link.frequencies, default=0), max(link.frequencies, default=0)))()
    return {
        "number": link.number, "name": link.name, "code": link.CODE, "kind": link.kind, "detail": link.detail,
        "first": round(float(link.first), 4), "found": round(float(link.found_at), 3), "last": round(float(link.last), 4),
        "active": link.active, "packets": link.count, "low": int(round(low)), "high": int(round(high)),
        "network": getattr(link, "network", None), "identified": getattr(link, "identified", None),
        "team": link.team, "like": link.like, "sure": link.sure, "suspected": link.suspected,
        "idLabel": link.label() if hasattr(link, "label") and getattr(link, "label", None) and link.label() else None,
    }


def event(e):
    return {k: (round(float(v), 3) if k in ("t", "raised") else v) for k, v in e.items()}


def state(entry):
    """Time, noise rise (dB), and [link, strength (dB), packets a second] for each link on the air."""
    t, rise, active = entry
    return [round(t, 2), round(float(_db(rise)), 1), [[n, None if s is None else round(float(s), 1), r] for n, s, r in active]]


def packet(p, centre):
    """Start (0.1 ms), length (0.1 ms), offset from centre (kHz), width (kHz), strength (dB), link."""
    return [round(p.start * 1e4), round(p.length * 1e4), round((p.frequency - centre) / 1e3),
            round(p.width / 1e3), round(float(p.level)), -1 if p.link is None else p.link]


def write(folder, monitor, about, levels):
    links = [describe(x) for x in monitor.tracker.links]
    events = [event(e) for e in monitor.events]
    data = dict(about)
    data.update({
        "countsPerDb": COUNTS_PER_DB, "levels": levels, "links": links, "events": events,
        # numbers stand for links in this file, and these are the names people see
        "names": monitor.tracker.names,
        # one row each quarter second
        "states": [state(x) for x in monitor.states],
    })
    with open(os.path.join(folder, "recording.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, separators=(",", ":"))
    packets = [packet(p, about["centre"]) for p in sorted(monitor.packets, key=lambda p: p.start)]
    with open(os.path.join(folder, "packets.json"), "w", encoding="utf-8", newline="\n") as f:
        f.write("[\n" + ",\n".join(json.dumps(p, separators=(",", ":")) for p in packets) + "\n]\n")
    return data


def _db(ratio):
    import math
    return 10 * math.log10(ratio)


def write_csv(path, links, start):
    with open(path, "w", encoding="utf-8", newline="") as f:
        out = csv.writer(f)
        out.writerow(["link", "type", "first heard (s)", "last heard (s)", "packets", "low (MHz)", "high (MHz)", "network ID", "recording started"])
        for x in links:
            out.writerow([x["name"], x["kind"], x["first"], x["last"], x["packets"], x["low"] / 1e6, x["high"] / 1e6, x["network"], start])
