"""A small least-recently-used cache limited by memory (bytes), not by a number of entries.

Contains: ByteCache.  Tiles, name texts and thumbnails differ a lot in size (a tile is 10 KB on a normal screen and 400 KB
on a large high-density one), so "at most N entries" could mean 15 MB or 600 MB; a byte budget means what it says.
Send this file for: why a cache is as big as it is.
"""
from __future__ import annotations

from collections import OrderedDict


class ByteCache:
    def __init__(self, budget_bytes: int):
        self.budget = int(budget_bytes)
        self.bytes = 0
        self._d: "OrderedDict[object, tuple]" = OrderedDict()

    def get(self, key, default=None):
        item = self._d.get(key)
        if item is None:
            return default
        self._d.move_to_end(key)
        return item[0]

    def put(self, key, value, nbytes: int) -> None:
        old = self._d.pop(key, None)
        if old is not None:
            self.bytes -= old[1]
        self._d[key] = (value, nbytes)
        self.bytes += nbytes
        while self.bytes > self.budget and len(self._d) > 1:       # the newest entry always stays
            _k, (_v, nb) = self._d.popitem(last=False)
            self.bytes -= nb

    def clear(self) -> None:
        self._d.clear()
        self.bytes = 0

    def __len__(self) -> int:
        return len(self._d)

    def __contains__(self, key) -> bool:
        return key in self._d

    def values(self):
        return [v[0] for v in self._d.values()]
