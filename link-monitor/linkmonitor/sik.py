"""How SiK telemetry radios choose their timing and channels.

Taken from the open firmware (github.com/ArduPilot/SiK: tdm.c, freq_hopping.c,
main.c). A radio's network ID seeds both its channel offset and its hop order,
so watching which channel follows which is enough to work the ID out. No packet
is read.
"""

from collections import namedtuple

import numpy as np

CHANNELS = 10
# The firmware counts time in ticks of "16 microseconds", but makes them from its own
# oscillator: 32 counts of 24.5 MHz / 12 (timer.c). That oscillator is only good to about 2%.
TICK = 32 * 12 / 24.5e6
CLOCK = 0.02
# set in the firmware for every new radio
FACTORY_ID = 25
# the range that Mission Planner and similar tools offer
USUAL_IDS = 500

# air speed in kbit/s: frequency deviation in Hz (radio_443x.c register 0x72, and the same in radio_446x_conf.h)
DEVIATION = {16: 16250, 19: 18750, 24: 23750, 32: 31875, 48: 48125, 64: 63750, 96: 96250, 128: 128125, 192: 158750, 250: 158750}
# how wide the packet finder finds them, in Hz
WIDTHS = {16: (55e3, 110e3), 19: (60e3, 115e3), 24: (70e3, 125e3), 32: (80e3, 145e3), 48: (112e3, 178e3), 64: (145e3, 200e3),
          96: (215e3, 275e3), 128: (275e3, 345e3), 192: (375e3, 440e3), 250: (385e3, 450e3)}

# the channels a pair of radios hops over
Plan = namedtuple("Plan", "low high channels")
# default frequency ranges, and the one the UAS Challenge allows
PLANS = (Plan(433050000, 434790000, CHANNELS), Plan(865000000, 868000000, CHANNELS), Plan(868000000, 870000000, CHANNELS),
         Plan(915000000, 928000000, CHANNELS))


def spacing(low, high, channels=CHANNELS):
    return (high - low) // (channels + 2)


def spacings(plan):
    """The spacings a radio may really use, in Hz.

    The common chip (radio_443x.c) only takes multiples of 10 kHz. The newer one (radio_446x.c)
    takes what it is given.
    """
    exact = spacing(*plan)
    return tuple(dict.fromkeys(((exact + 5000) // 10000 * 10000, exact)))


def timing(air_rate=64, ecc=False, longest=131, aes=False):
    """Transmit window, silence and the time allowed per byte, in seconds, from tdm_init().

    `longest` is the setting MAX_WINDOW, in milliseconds.
    """
    byte = (8 + 8000000 // (air_rate * 1000)) // 16 + 1
    latency = (8 + 10 // 2) * byte + 13
    trailer = 4 if aes else 2
    most = 252 - trailer
    if ecc:
        most = 252 // 2 - (6 + trailer)
        byte *= 2
        latency += 4 * byte
    window = min(3 * (latency + most * byte), 25000, longest * (1000 // 16))
    return window * TICK, 2 * latency * TICK, byte * TICK


# What a pair of radios is set to: air speed, how long one end may talk, and the time from one hop to
# the next. Error correction and encryption change that by less than the oscillator's own error.
Setting = namedtuple("Setting", "rate longest usual_step shortest_step longest_step width")


def _settings():
    """Every setting that people are likely to use, the usual one first."""
    found = []
    for longest in (131, 33):
        for rate in (64, 128, 96, 250, 192, 48, 32, 24, 19, 16):
            steps = [sum(timing(rate, ecc, longest, aes)[:2]) for ecc in (False, True) for aes in (False, True)]
            found.append(Setting(rate, longest, steps[0], min(steps) * (1 - CLOCK), max(steps) * (1 + CLOCK), WIDTHS[rate]))
    return tuple(sorted(found, key=lambda x: x.rate != 64))


SETTINGS = _settings()


def hop_table(ids, low, high, channels=CHANNELS):
    """(lowest channel in Hz, hop order) for many network IDs at once."""
    ids = np.asarray(ids, np.uint64)
    step = spacing(low, high, channels)

    def rand(state):
        state = (state * np.uint64(1103515245) + np.uint64(12345)) & np.uint64(0xFFFFFFFF)
        return state, (state >> np.uint64(16)) & np.uint64(0x7FFF)

    _, first = rand(ids)
    # the firmware multiplies in 16 bits, and the sign carries into 32
    skew = (first * np.uint64(625)) & np.uint64(0xFFFF)
    skew = np.where(skew & np.uint64(0x8000), skew | np.uint64(0xFFFF0000), skew) % np.uint64(step)
    if channels <= 5:
        skew = np.zeros_like(skew)
    order = np.tile(np.arange(channels), (len(ids), 1))
    rows, state = np.arange(len(ids)), ids
    for i in range(channels - 1):
        state, r = rand(state)
        j = ((r & np.uint64(0xFF)) % np.uint64(channels)).astype(np.int64)
        held = order[rows, i].copy()
        order[rows, i] = order[rows, j]
        order[rows, j] = held
    return low + step // 2 + skew.astype(np.int64), order


def channels(network, plan, step=None):
    """Channel frequencies in hop order, for one network ID."""
    base, order = hop_table([network], *plan)
    return [int(base[0] + (step or spacings(plan)[0]) * c) for c in order[0]]


_tables = {}


def _table(plan, count):
    if (plan, count) not in _tables:
        _tables[plan, count] = hop_table(np.arange(count), *plan)
    return _tables[plan, count]


def network_id(heard, plan, step, on_air=()):
    """The one network ID that explains a hop order, or None.

    `heard` maps window number (0 to 9, for 10 channels) to the frequency used in it. Frequencies
    may be off by about 10 parts in a million, as real crystals are. Only the
    usual IDs, 0 to 499, are tried: among all 65,536 a wrong one could fit.
    `step` is the spacing that the radio really uses.

    Seven windows are needed to pick one ID out of 500. Five are enough to
    recognise one that is already on the air, given in `on_air`.
    """
    if len(heard) < 5:
        return None
    middle = sorted(heard.values())[len(heard) // 2]
    slots = np.array(sorted(heard))
    tones = np.array([heard[n] for n in slots])
    reach = 3000 + 10e-6 * middle
    base, order = _table(plan, USUAL_IDS)
    # how far the channels sit from this ID's grid, and which channels they would be
    exact = (tones[None, :] - base[:, None]) / step
    number = np.round(exact)
    near = np.nonzero(np.abs(np.median(exact - number, axis=1)) * step < reach)[0]
    if not len(near):
        return None
    best = np.zeros(len(near), np.int64)
    for turn in range(plan.channels):
        best = np.maximum(best, (order[near][:, (slots + turn) % plan.channels] == number[near]).sum(axis=1))
    top = np.argsort(-best, kind="stable")
    second = best[top[1]] if len(top) > 1 else 0
    if len(heard) < 7:
        match = [int(near[i]) for i in top if best[i] == len(slots)]
        return match[0] if len(match) == 1 and match[0] in on_air else None
    if best[top[0]] >= max(7, len(slots) - 1) and best[top[0]] - second >= 2:
        return int(near[top[0]])
    return None
