"""ExpressLRS hop sequence, and recovering the link ID from it.

An ExpressLRS link's hop order is fixed by a 32-bit seed, and that seed is the
last four bytes of the bind ID: seed = (UID2<<24)|(UID3<<16)|(UID4<<8)|(UID5^V),
from OtaGetUidSeed() in the ExpressLRS source (lib/OTA/OTA.cpp). The first two
bytes of the six-byte bind phrase are never transmitted: the receiver's bind
handler sets UID[0]=UID[1]=0 (lib/.../rx_main.cpp, OnELRSBindMSP). So four bytes
are the whole on-air identity, and they can be worked out from the hop order
alone, without reading a packet.

V is a small protocol-version constant. It has changed with the major release, and
so has the sync channel, so one bind ID has a different hop order in each release.
A team need not say which it uses: the monitor tries them all.
"""

from functools import lru_cache
from itertools import product
from math import factorial

import numpy as np

# major release: (V, how far the sync channel is above the middle channel). Checked in
# src/common.cpp, lib/OTA and lib/FHSS of every release from 2.0.0 to 4.1.0.
RELEASES = {4: (4, 0), 3: (3, 1), 2: (0, 0)}
LATEST = 4
# domain: freq_count. No channels are excluded in these, so usable = freq_count.
DOMAINS = {"EU868": 13, "ISM2G4": 80, "FCC915": 40, "AU915": 20}
SEQUENCE_LEN = 256
A, C, M = 214013, 2531011, 1 << 31


def sync_channel(count, release=LATEST):
    """The channel that opens every hop block, whatever the ID."""
    return count // 2 + RELEASES[release][1]


def sync_channels(count):
    """The sync channels of all releases, for a link whose release is not known."""
    return {sync_channel(count, release) for release in RELEASES}


def _initial_block(count, release=LATEST):
    """A hop block before shuffling: sync channel first, then the plain indices."""
    sync = sync_channel(count, release)
    block = list(range(count))
    block[0], block[sync] = sync, 0
    return block


def fhss_block(seed, count, release=LATEST):
    """The first hop block (length `count`) for a seed, as ExpressLRS builds it."""
    block = _initial_block(count, release)
    state = seed & 0xFFFFFFFF
    for i in range(1, count):
        state = (A * state + C) % M
        j = (state >> 16) % (count - 1) + 1
        block[i], block[j] = block[j], block[i]
    return block


def sequence_count(count):
    return (SEQUENCE_LEN // count) * count


def fhss_sequence(seed, count, release=LATEST):
    """The whole repeating hop sequence (several blocks) for a seed."""
    seqc = sequence_count(count)
    sync = sync_channel(count, release)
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


@lru_cache(maxsize=1024)
def hop_order(uid4, count, release):
    """The repeating hop sequence of a four-byte ID in one release, as an array."""
    order = np.array(fhss_sequence(uid_seed(uid4, release), count, release))
    order.setflags(write=False)     # shared by every caller
    return order


@lru_cache(maxsize=8)
def _uses(uids, count):
    """[ID in one release][channel][place]: 1 where that hop order uses that channel, for two rounds.

    The sync channel is left out. Every ID uses it at the same place in each block, so
    it says nothing about which ID this is, and a receiver that hears only a few
    channels would find that every ID seems to fit.
    """
    period = sequence_count(count)
    uses = np.zeros((len(uids) * len(RELEASES), count, 2 * period), np.uint16)
    for i, (uid, release) in enumerate(product(uids, RELEASES)):
        uses[i, np.tile(hop_order(uid, count, release), 2), np.arange(2 * period)] = 1
        uses[i, sync_channel(count, release)] = 0
    return uses


def agreements(heard, count, uids):
    """How much of what was heard fits each ID, in each release, at each phase: [ID][release][phase].

    `heard` maps (hop number, channel) to how much it counts. Hop numbers are relative,
    so a link's phase is not known.
    """
    period = sequence_count(count)
    uses = _uses(tuple(uids), count)
    total = np.zeros((len(uses), period), np.uint16)
    for (hop, channel), times in heard.items():
        start = hop % period
        total += uses[:, channel, start:start + period] * np.uint16(times)
    return total.reshape(len(uids), len(RELEASES), period)


def match_offset(observations, count, candidates, need=8, sure=1e-6):
    """The registered ID that best fits a run of (hop number, channel) pairs.

    Some pairs are wrong (a missed hop, a stray reading), so this votes rather than
    demanding a perfect fit. Returns (id, agreements, offset, release) when one ID
    clearly wins, else None.

    `need` is the fewest agreements to believe, and `sure` the greatest chance that
    any of the IDs tried would fit as well by luck.
    """
    period = sequence_count(count)
    # the order repeats: the same place heard again is no more evidence
    heard = {(hop % period, channel): 1 for hop, channel in observations}
    if len(heard) < need or not candidates:
        return None
    fits = agreements(heard, count, candidates)
    who, which, offset = (int(x) for x in np.unravel_index(fits.argmax(), fits.shape))
    agreeing, release = int(fits[who, which, offset]), list(RELEASES)[which]
    if agreeing < need:
        return None
    telling = sum(channel != sync_channel(count, release) for _, channel in heard)
    # a wrong ID is on the right channel once in count - 1 hops: allow for it being half as lucky again
    if fits.size * _tail(telling, agreeing, 1.5 / (count - 1)) > sure:
        return None
    if len(candidates) > 1 and 2 * int(np.delete(fits, who, axis=0).max()) > agreeing:
        return None
    return candidates[who], agreeing, offset, release


def comb(n, k):
    return factorial(n) // (factorial(k) * factorial(n - k))    # math.comb needs Python 3.8


def _tail(n, least, p):
    """The chance of `least` or more successes in `n` tries."""
    return sum(comb(n, k) * p ** k * (1 - p) ** (n - k) for k in range(least, n + 1))


def uid_seed(uid4, release=LATEST):
    """The hop seed for a four-byte ID (UID bytes 2 to 5)."""
    a, b, c, d = uid4
    return (a << 24) | (b << 16) | (c << 8) | (d ^ RELEASES[release][0])


def seed_uid(seed, release=LATEST):
    return (seed >> 24 & 0xFF, seed >> 16 & 0xFF, seed >> 8 & 0xFF, (seed & 0xFF) ^ RELEASES[release][0])


def alike(a, b):
    """True if two different four-byte IDs could give one hop order, or nearly.

    The generator ignores the seed's top bit, and one ID in release 3 can have the
    seed of another in release 4.
    """
    seeds = [{uid_seed(uid, release) % M for release in RELEASES} for uid in (a, b)]
    return bool(seeds[0] & seeds[1])


def match_uid(block, count, candidates):
    """Which registered four-byte IDs produce this hop block, in any release. The fast
    path: a team gives its ID, we compute the block it would use and compare."""
    target = list(block)
    return [uid for uid in candidates
            if any(fhss_block(uid_seed(uid, release), count, release) == target for release in RELEASES)]


def recover_seed(block, count, limit=1 << 32, chunk=1 << 21, want=6, release=LATEST):
    """Find every seed whose first hop block matches, by trying all 32 bits.

    For an unknown link only. One block leaves a few candidates; a second block
    settles it. Slow (minutes), so it runs offline, once, not in the live path.
    """
    target = np.asarray(block, np.int8)
    base = np.asarray(_initial_block(count, release), np.int8)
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
