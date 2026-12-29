"""Keeps the waterfall at three zoom levels, as small PNG tiles.

Each tile is 256 pixels wide, one per frequency bin, and one row per time step.
A pixel holds the power over the usual noise floor, in half-decibel counts.
Browsers can read these directly, live or afterwards.
"""

import os
import struct
import zlib

import numpy as np

from linkmonitor.packets import BINS

# name, spectrum rows in one step, faintest level worth keeping (dB)
LEVELS = (("fine", 5, 4.0), ("middle", 45, 1.0), ("coarse", 450, 1.0))
COUNTS_PER_DB = 2


def write_png(path, pixels):
    """Write a two-dimensional uint8 array as a greyscale PNG."""
    height, width = pixels.shape
    raw = np.zeros((height, width + 1), np.uint8)
    raw[:, 1:] = pixels

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw.tobytes(), 9)))
        f.write(chunk(b"IEND", b""))


class Waterfall:
    """Boils spectra down to the rows of each zoom level."""

    def __init__(self, step, group=1):
        """`group` rows count as one, for a receiver that is that many times faster."""
        self.step, self.group = step * group, group
        self.rest = np.zeros((0, BINS), np.float32)

    def add(self, power):
        power = np.concatenate((self.rest, power)) if len(self.rest) else power
        most = LEVELS[-1][1] * self.group
        whole = len(power) // most * most
        self.rest = power[whole:].copy()
        if not whole:
            return
        # average within a fine step, then keep the strongest, so that short
        # packets still show when zoomed right out
        fine = power[:whole].reshape(-1, LEVELS[0][1] * self.group, BINS).mean(axis=1)
        middle = fine.reshape(-1, LEVELS[1][1] // LEVELS[0][1], BINS).max(axis=1)
        coarse = middle.reshape(-1, LEVELS[2][1] // LEVELS[1][1], BINS).max(axis=1)
        for (name, _, least), block in zip(LEVELS, (fine, middle, coarse)):
            db = 10 * np.log10(np.maximum(block, 1e-3))
            self.keep(name, np.where(db < least, 0, np.clip(np.round(db * COUNTS_PER_DB), 0, 255)).astype(np.uint8))

    def keep(self, name, rows):
        raise NotImplementedError


class History(Waterfall):
    """Writes the waterfall as files."""

    def __init__(self, folder, step, tile=4096, group=1):
        """`tile` is the number of rows in each file: small to follow live, large to keep."""
        super().__init__(step, group)
        self.folder, self.tile = folder, tile
        self.rows = {name: [] for name, _, _ in LEVELS}
        self.files = {name: [] for name, _, _ in LEVELS}
        os.makedirs(folder, exist_ok=True)

    def keep(self, name, rows):
        self.rows[name].append(rows)
        if sum(len(x) for x in self.rows[name]) >= self.tile:
            self._write(name)

    def skip(self, rows):
        for first in range(0, rows, 4096):
            self.add(np.zeros((min(4096, rows - first), BINS), np.float32))

    def _write(self, name, everything=False):
        rows = np.concatenate(self.rows[name]) if self.rows[name] else np.zeros((0, BINS), np.uint8)
        while len(rows) >= self.tile or (everything and len(rows)):
            path = "%s-%03d.png" % (name, len(self.files[name]))
            write_png(os.path.join(self.folder, path), rows[:self.tile])
            self.files[name].append(path)
            rows = rows[self.tile:]
        self.rows[name] = [rows] if len(rows) else []

    def close(self):
        for name, _, _ in LEVELS:
            self._write(name, everything=True)
        return [{"name": name, "step": rows * self.step, "tile": self.tile, "files": self.files[name]}
                for name, rows, _ in LEVELS]
