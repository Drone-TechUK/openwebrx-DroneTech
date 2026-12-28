"""How mLRS radios choose their channels, from their bind phrase.

Taken from the open firmware (github.com/olliw42/mLRS: Common/fhss.cpp, fhss.h, setup.h,
common_types.cpp). mLRS carries MAVLink telemetry and remote control on one link. Its
transmitter and receiver both talk in every frame, on one channel, and move to the next
channel for the next frame. A short list of channels repeats.

The list comes from a 16-bit number worked out from the six characters of the bind phrase.
At 433 MHz there are only two channels, so nothing there tells one link from another.
"""

from functools import lru_cache

CHARACTERS = "abcdefghijklmnopqrstuvwxyz0123456789_#-."
# band: channel frequencies in Hz, the one kept for binding, and the hops in a round for each mode
BANDS = {
    "433": ((433360000, 433920000, 433480000), 0),
    "868": (tuple(863275000 + 525000 * i for i in range(10)), 0),
    "2.4": (tuple(2401000000 + 1000000 * i for i in range(80)), 46),
}
# the reply starts this long after the first packet of a frame ends, in seconds
REPLY = 0.001
# band: (name, seconds from one frame to the next, seconds on air, hops in a round, width in Hz)
MODES = {
    "433": (("31 Hz", 0.032, 0.0132, 2, 500e3), ("19 Hz", 0.053, 0.02256, 2, 500e3), ("FSK 50 Hz", 0.020, 0.0076, 2, 200e3)),
    "868": (("31 Hz", 0.032, 0.0132, 6, 500e3), ("19 Hz", 0.053, 0.02256, 6, 500e3), ("FSK 50 Hz", 0.020, 0.0076, 6, 200e3)),
    "2.4": (("50 Hz", 0.020, 0.007892, 24, 812.5e3), ("31 Hz", 0.032, 0.013418, 18, 812.5e3),
            ("19 Hz", 0.053, 0.023527, 12, 812.5e3), ("FLRC 111 Hz", 0.009, 0.002383, 24, 812.5e3)),
}
# channels taken out for Wi-Fi 1, 6, 11 or 13, as (lowest, highest) in Hz. The last character of the phrase chooses
AVOIDED = (None, (2401000000, 2423000000), (2426000000, 2448000000), (2451000000, 2473000000), (2461000000, 2483000000))


def is_phrase(text):
    return len(text) == 6 and all(c in CHARACTERS for c in text)


def _crc(data):
    crc = 0xFFFF
    for byte in data:
        x = byte ^ (crc & 0xFF)
        x ^= (x << 4) & 0xFF
        crc = (crc >> 8) ^ (x << 8) ^ (x << 3) ^ (x >> 4)
    return crc & 0xFFFF


def seed(phrase, ortho=0, privacy=0, extra=0):
    """The number that sets the channels. The options that change it are added on."""
    number = sum(CHARACTERS.index(c) * 40 ** i for i, c in enumerate(phrase)) & 0xFFFFFFFF
    return (_crc(number.to_bytes(4, "little")) + 0x1111 * ortho + 0x1212 * privacy + extra) & 0xFFFF


def avoided(phrase):
    return (int(phrase[5]) if phrase[5].isdigit() else CHARACTERS.index(phrase[5])) % 5


@lru_cache(maxsize=8192)
def channels(number, band, hops, ortho=0, avoid=0):
    """The channel numbers of one round, in order."""
    frequencies, kept = BANDS[band]
    free, first, every = len(frequencies), 0, 1
    if band == "2.4" and ortho:
        # three teams can share the band by using every third channel
        hops, first, every, free = min(hops, 12 if avoid else 18), ortho - 1, 3, len(frequencies) // 3
        avoid = avoid if hops <= 12 and avoid else 0
    hops = min(hops, len(frequencies) - 1)
    state, used, chosen = number, set(), []
    while len(chosen) < hops:
        state = (214013 * state + 2531011) % (1 << 31)
        # count along the ones not used yet
        left = [c for c in range(free) if c not in used]
        pick = left[((state >> 16) & 0xFFFF) % (free - len(chosen)) & 0xFF]
        channel = pick * every + first
        if channel == kept:
            continue
        if band == "2.4" and avoid and AVOIDED[avoid][0] <= frequencies[channel] <= AVOIDED[avoid][1]:
            continue
        # not next to the one before, where there is room to choose
        if chosen and band != "433" and abs(pick - chosen[-1]) <= 1:
            continue
        chosen.append(pick)
        used.add(pick)
    return tuple(c * every + first for c in chosen)


def variants(phrase, band, hops):
    """Every hop order that a phrase can give, as {channels: options}. The options are the radio's own settings."""
    found = {}
    for privacy in range(4):
        for extra in ((0, 0xA55A, 0x5AA5) if band != "433" else (0,)):
            for ortho in (range(4) if band == "2.4" else (0,)):
                order = channels(seed(phrase, ortho, privacy, extra), band, hops, ortho, avoided(phrase) if band == "2.4" else 0)
                found.setdefault(order, (ortho, privacy, extra))
    return found


def alike(a, b):
    """True if two different bind phrases give one hop order, in any mode, with the usual options."""
    for band, hops in (("868", 6), ("2.4", 24), ("2.4", 18), ("2.4", 12)):
        x, y = (channels(seed(p), band, hops, 0, avoided(p) if band == "2.4" else 0) for p in (a, b))
        if any(x[i:] + x[:i] == y for i in range(len(x))):
            return True
    return False
