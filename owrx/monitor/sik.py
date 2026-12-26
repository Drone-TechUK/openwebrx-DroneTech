"""How SiK telemetry radios choose their timing and channels.

Taken from the open firmware (github.com/ArduPilot/SiK: tdm.c, freq_hopping.c,
main.c). A radio's network ID seeds both its channel offset and its hop order,
so watching which channel follows which is enough to work the ID out. No packet
is read.
"""

import numpy as np

CHANNELS = 10
TICK = 16e-6
# set in the firmware for every new radio
FACTORY_ID = 25
# the range that Mission Planner and similar tools offer
USUAL_IDS = 500

# default frequency ranges, and the one the UAS Challenge allows
RANGES = ((433050000, 434790000), (865000000, 868000000), (868000000, 870000000), (915000000, 928000000))


def spacing(low, high):
    return (high - low) // (CHANNELS + 2)


def timing(air_rate=64):
    """Transmit window, silence and time per byte, in seconds, for a rate in kbit/s."""
    byte = (8 + 8000000 // (air_rate * 1000)) // 16 + 1
    latency = (8 + 10 // 2) * byte + 13
    window = min(3 * (latency + 249 * byte), 25000, 131 * (1000 // 16))
    return window * TICK, 2 * latency * TICK, byte * TICK


def hop_table(ids, low, high):
    """(lowest channel in Hz, hop order) for many network IDs at once."""
    ids = np.asarray(ids, np.uint64)
    step = spacing(low, high)

    def rand(state):
        state = (state * np.uint64(1103515245) + np.uint64(12345)) & np.uint64(0xFFFFFFFF)
        return state, (state >> np.uint64(16)) & np.uint64(0x7FFF)

    _, first = rand(ids)
    # the firmware multiplies in 16 bits, and the sign carries into 32
    skew = (first * np.uint64(625)) & np.uint64(0xFFFF)
    skew = np.where(skew & np.uint64(0x8000), skew | np.uint64(0xFFFF0000), skew) % np.uint64(step)
    order = np.tile(np.arange(CHANNELS), (len(ids), 1))
    rows, state = np.arange(len(ids)), ids
    for i in range(CHANNELS - 1):
        state, r = rand(state)
        j = ((r & np.uint64(0xFF)) % np.uint64(CHANNELS)).astype(np.int64)
        held = order[rows, i].copy()
        order[rows, i] = order[rows, j]
        order[rows, j] = held
    return low + step // 2 + skew.astype(np.int64), order


def channels(network, low, high):
    """Channel frequencies in hop order, for one network ID."""
    base, order = hop_table([network], low, high)
    return [int(base[0] + spacing(low, high) * c) for c in order[0]]


_tables = {}


def _table(low, high, count):
    key = low, high, count
    if key not in _tables:
        _tables[key] = hop_table(np.arange(count), low, high)
    return _tables[key]


def network_id(heard, step, on_air=()):
    """The one network ID that explains a hop order, or None.

    `heard` maps window number (0 to 9) to the frequency used in it. Frequencies
    may be off by about 10 parts in a million, as real crystals are. Only the
    usual IDs, 0 to 499, are tried: among all 65,536 a wrong one could fit.

    Seven windows are needed to pick one ID out of 500. Five are enough to
    recognise one that is already on the air, given in `on_air`.
    """
    if len(heard) < 5:
        return None
    middle = sorted(heard.values())[len(heard) // 2]
    band = next((r for r in RANGES if spacing(*r) == step and r[0] - 1e6 < middle < r[1] + 1e6), None)
    if band is None:
        return None
    slots = np.array(sorted(heard))
    tones = np.array([heard[n] for n in slots])
    reach = 3000 + 10e-6 * middle
    base, order = _table(band[0], band[1], USUAL_IDS)
    # how far the channels sit from this ID's grid, and which channels they would be
    exact = (tones[None, :] - base[:, None]) / step
    number = np.round(exact)
    near = np.nonzero(np.abs(np.median(exact - number, axis=1)) * step < reach)[0]
    if not len(near):
        return None
    best = np.zeros(len(near), np.int64)
    for turn in range(CHANNELS):
        best = np.maximum(best, (order[near][:, (slots + turn) % CHANNELS] == number[near]).sum(axis=1))
    top = np.argsort(-best, kind="stable")
    second = best[top[1]] if len(top) > 1 else 0
    if len(heard) < 7:
        match = [int(near[i]) for i in top if best[i] == len(slots)]
        return match[0] if len(match) == 1 and match[0] in on_air else None
    if best[top[0]] >= max(7, len(slots) - 1) and best[top[0]] - second >= 2:
        return int(near[top[0]])
    return None
