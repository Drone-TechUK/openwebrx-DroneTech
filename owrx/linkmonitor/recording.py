"""Writes a monitored session as files that the monitor page can open."""

import csv
import json
import os

from owrx.linkmonitor.history import COUNTS_PER_DB


def describe(link):
    low, high = getattr(link, "spread", lambda: (min(link.frequencies, default=0), max(link.frequencies, default=0)))()
    return {
        "number": link.number, "kind": link.kind, "detail": link.detail,
        "first": round(float(link.first), 4), "found": round(float(link.found_at), 3), "last": round(float(link.last), 4),
        "active": link.active, "packets": link.count, "low": int(round(low)), "high": int(round(high)),
        "network": getattr(link, "network", None), "identified": getattr(link, "identified", None),
        "team": link.team, "like": link.like, "sure": link.sure, "suspected": link.suspected,
        "idLabel": link.label() if hasattr(link, "label") and getattr(link, "label", None) and link.label() else None,
    }


def write(folder, monitor, about, levels):
    links = [describe(x) for x in monitor.tracker.links]
    events = [{k: (round(float(v), 3) if k in ("t", "raised") else v) for k, v in e.items()} for e in monitor.events]
    data = dict(about)
    data.update({
        "countsPerDb": COUNTS_PER_DB, "levels": levels, "links": links, "events": events,
        # one row each quarter second: time, noise rise (dB), [link, strength (dB), packets a second]
        "states": [[round(t, 2), round(float(_db(rise)), 1),
                    [[n, None if s is None else round(float(s), 1), r] for n, s, r in active]]
                   for t, rise, active in monitor.states],
    })
    with open(os.path.join(folder, "recording.json"), "w") as f:
        json.dump(data, f, separators=(",", ":"))
    centre = about["centre"]
    # start (0.1 ms), length (0.1 ms), offset from centre (kHz), width (kHz), strength (dB), link
    packets = [[round(p.start * 1e4), round(p.length * 1e4), round((p.frequency - centre) / 1e3),
                round(p.width / 1e3), round(float(p.level)), -1 if p.link is None else p.link]
               for p in sorted(monitor.packets, key=lambda p: p.start)]
    with open(os.path.join(folder, "packets.json"), "w") as f:
        f.write("[\n" + ",\n".join(json.dumps(p, separators=(",", ":")) for p in packets) + "\n]\n")
    return data


def share_numbers(folder, parts):
    """Number the links of several bands as one list, in the order they were found.

    Each band has its own monitor, which counts from 1. `parts` are the recordings
    of one session, and their files are rewritten.
    """
    sessions = []
    for part in parts:
        with open(os.path.join(folder, part, "recording.json")) as f:
            data = json.load(f)
        with open(os.path.join(folder, part, "packets.json")) as f:
            sessions.append((part, data, json.load(f)))
    found = {}
    for part, data, _ in sessions:
        for e in data["events"]:
            if e["kind"] in ("present", "started"):
                found[part, e["link"]] = e["raised"]
        for x in data["links"]:
            found[part, x["number"]] = min(x["found"], found.get((part, x["number"]), x["found"]))
    number = {key: i for i, key in enumerate(sorted(found, key=lambda k: (found[k], parts.index(k[0]), k[1])), 1)}
    for part, data, packets in sessions:
        for x in data["links"]:
            x["number"] = number[part, x["number"]]
            if x.get("like"):
                x["like"] = [number[part, n] for n in x["like"]]
        for e in data["events"]:
            for k in ("link", "into", "was"):
                if k in e:
                    e[k] = number.get((part, e[k]))
            for k in ("links", "like"):
                if k in e:
                    e[k] = [number[part, n] for n in e[k]]
        data["states"] = [[t, rise, [[number[part, n], s, r] for n, s, r in active]] for t, rise, active in data["states"]]
        packets = [p[:5] + [number.get((part, p[5]), -1) if p[5] > 0 else p[5]] for p in packets]
        with open(os.path.join(folder, part, "recording.json"), "w") as f:
            json.dump(data, f, separators=(",", ":"))
        with open(os.path.join(folder, part, "packets.json"), "w") as f:
            f.write("[\n" + ",\n".join(json.dumps(p, separators=(",", ":")) for p in packets) + "\n]\n")


def _db(ratio):
    import math
    return 10 * math.log10(ratio)


def write_csv(path, links, start):
    with open(path, "w", newline="") as f:
        out = csv.writer(f)
        out.writerow(["link", "type", "first heard (s)", "last heard (s)", "packets", "low (MHz)", "high (MHz)", "network ID", "recording started"])
        for x in links:
            out.writerow([x["number"], x["kind"], x["first"], x["last"], x["packets"], x["low"] / 1e6, x["high"] / 1e6, x["network"], start])
