"""ExpressLRS hop sequence, and recovering the link ID from it.

An ExpressLRS link's hop order is fixed by a 32-bit seed, and that seed is the
last four bytes of the bind ID: seed = (UID2<<24)|(UID3<<16)|(UID4<<8)|(UID5^V),
from OtaGetUidSeed() in the ExpressLRS source (lib/OTA/OTA.cpp). The first two
bytes of the six-byte bind phrase are never transmitted: the receiver's bind
handler sets UID[0]=UID[1]=0 (lib/.../rx_main.cpp, OnELRSBindMSP). So four bytes
are the whole on-air identity, and they can be worked out from the hop order
alone, without reading a packet.

V is a small protocol-version constant; it only flips the low byte, so the seed
is recovered either way and the user sets V to match the firmware.
"""

import numpy as np

# domain: freq_count. No channels are excluded in these, so usable = freq_count
# and the sync channel is freq_count // 2 (lib/FHSS/FHSS.cpp).
DOMAINS = {"EU868": 13, "ISM2G4": 80, "FCC915": 40, "AU915": 20}
SEQUENCE_LEN = 256
A, C, M = 214013, 2531011, 1 << 31


def _initial_block(count):
    """A hop block before shuffling: sync channel first, then the plain indices."""
    sync = count // 2
    block = list(range(count))
    block[0], block[sync] = sync, 0
    return block


def fhss_block(seed, count):
    """The first hop block (length `count`) for a seed, as ExpressLRS builds it."""
    block = _initial_block(count)
    state = seed & 0xFFFFFFFF
    for i in range(1, count):
        state = (A * state + C) % M
        j = (state >> 16) % (count - 1) + 1
        block[i], block[j] = block[j], block[i]
    return block


def sequence_count(count):
    return (SEQUENCE_LEN // count) * count


def fhss_sequence(seed, count):
    """The whole repeating hop sequence (several blocks) for a seed."""
    seqc = sequence_count(count)
    sync = count // 2
    seq = [0] * seqc
    for i in range(seqc):
        idx = i % count
        seq[i] = sync if idx == 0 else (0 if idx == sync else idx)
    state = seed & 0xFFFFFFFF
    for i in range(seqc):
        if i % count:
            state = (A * state + C) % M
            offset = (i // count) * count
            j = offset + (state >> 16) % (count - 1) + 1
            seq[i], seq[j] = seq[j], seq[i]
    return seq


def match_offset(observations, count, candidates, version=0, need=8, margin=3):
    """The registered ID that best fits a run of (hop number, channel) pairs.

    Hop numbers are relative, so each ID's sequence is tried at every phase
    offset and the agreements are counted. Some pairs are wrong (a missed hop,
    a stray reading), so this votes rather than demanding a perfect fit. Returns
    (id, agreements, offset) when one ID clearly wins, else None.

    `need` is the fewest agreements to believe; `margin` is how many times the
    next best it must beat, which keeps a wrong ID or a coincidence from winning.

    The sync channel is left out. Every ID uses it at the same place in each
    block, so it says nothing about which ID this is, and a receiver that hears
    only a few channels would find that every ID seems to fit.
    """
    observations = [(hop, ch) for hop, ch in observations if ch != count // 2]
    if len(observations) < need or not candidates:
        return None
    seqc = sequence_count(count)
    hops, heard = np.array(observations).T
    turns = (np.arange(seqc)[:, None] + hops) % seqc
    scored = []
    for uid in candidates:
        seq = np.array(fhss_sequence(uid_seed(uid, version), count))
        agree = (seq[turns] == heard).sum(axis=1)
        off = int(agree.argmax())
        scored.append((int(agree[off]), uid, off))
    scored.sort(reverse=True)
    top = scored[0]
    rival = scored[1][0] if len(scored) > 1 else 0
    chance = len(observations) / count
    if top[0] >= need and top[0] >= margin * max(rival, chance * 3):
        return top[1], top[0], top[2]
    return None


def uid_seed(uid4, version=0):
    """The hop seed for a four-byte ID (UID bytes 2 to 5)."""
    a, b, c, d = uid4
    return (a << 24) | (b << 16) | (c << 8) | (d ^ version)


def seed_uid(seed, version=0):
    return (seed >> 24 & 0xFF, seed >> 16 & 0xFF, seed >> 8 & 0xFF, (seed & 0xFF) ^ version)


def match_uid(block, count, candidates, version=0):
    """Which registered four-byte IDs produce this hop block. The fast path:
    a team gives its ID, we compute the block it would use and compare."""
    target = list(block)
    return [uid for uid in candidates if fhss_block(uid_seed(uid, version), count) == target]


def recover_seed(block, count, limit=1 << 32, chunk=1 << 21, want=6):
    """Find every seed whose first hop block matches, by trying all 32 bits.

    For an unknown link only. One block leaves a few candidates; a second block
    settles it. Slow (minutes), so it runs offline, once, not in the live path.
    """
    target = np.asarray(block, np.int8)
    base = np.asarray(_initial_block(count), np.int8)
    found, cols = [], np.arange(count)
    for start in range(0, limit, chunk):
        n = min(chunk, limit - start)
        state = np.arange(start, start + n, dtype=np.uint64)
        flat = np.broadcast_to(base, (n, count)).copy().ravel()
        home = np.arange(n, dtype=np.int64) * count
        for i in range(1, count):
            state = (A * state + C) % M
            j = ((state >> np.uint64(16)) % np.uint64(count - 1) + np.uint64(1)).astype(np.int64)
            ai, aj = home + i, home + j
            keep = flat[ai].copy()
            flat[ai] = flat[aj]
            flat[aj] = keep
        ok = np.nonzero((flat.reshape(n, count) == target).all(axis=1))[0]
        found += (start + ok).tolist()
        if len(found) >= want:
            break
    return found
