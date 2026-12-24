"""Bounded, SQLite-backed catalog views for million-track libraries.

A police library carries ~1.1M tracks and ~2.2M public/internal IDs. Materialising
them as Python dicts costs several hundred MB in the worker while only a handful
of rows are read per second. These views answer the same questions from the same
read-only connection, with a small LRU in front.
"""
from collections import OrderedDict


class LazyTracks:
    """n -> (id, title, duration), read on demand."""

    def __init__(self, db, count=None, cache=8192):
        self.db = db
        self.count = (db.execute('SELECT count(*) FROM tracks').fetchone()[0]
                      if count is None else int(count))
        self.cache = OrderedDict()
        self.cache_size = cache
        self.maximum = db.execute('SELECT coalesce(max(n),0) FROM tracks').fetchone()[0]

    def __len__(self):
        return self.count

    def __iter__(self):
        for n, in self.db.execute('SELECT n FROM tracks ORDER BY n'):
            yield int(n)

    def keys(self):
        return range(self.maximum + 1)

    def __getitem__(self, n):
        cache = self.cache
        if n in cache:
            cache.move_to_end(n)
            return cache[n]
        row = self.db.execute('SELECT id,title,duration FROM tracks WHERE n=?', (n,)).fetchone()
        if row is None:
            raise KeyError(n)
        value = (row[0], row[1] or row[0], row[2])
        cache[n] = value
        if len(cache) > self.cache_size:
            cache.popitem(last=False)
        return value

    def __contains__(self, n):
        if n in self.cache:
            return True
        return self.db.execute('SELECT 1 FROM tracks WHERE n=?', (n,)).fetchone() is not None

    def get(self, n, default=None):
        try:
            return self[n]
        except (KeyError, TypeError):
            return default

    def items(self):
        for n in self:
            yield n, self[n]

    def values(self):
        for n in self:
            yield self[n]


class LazyIds:
    """audio_id -> n, resolving public unified IDs through reference_sources."""

    def __init__(self, db, cache=16384):
        self.db = db
        self.cache = OrderedDict()
        self.cache_size = cache

    def _lookup(self, audio_id):
        row = self.db.execute('SELECT n FROM tracks WHERE id=?', (audio_id,)).fetchone()
        if row is not None:
            return int(row[0])
        row = self.db.execute('SELECT min(n) FROM reference_sources WHERE canonical_source_id=?',
                              (audio_id,)).fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def __getitem__(self, audio_id):
        cache = self.cache
        if audio_id in cache:
            cache.move_to_end(audio_id)
            return cache[audio_id]
        n = self._lookup(audio_id)
        if n is None:
            raise KeyError(audio_id)
        cache[audio_id] = n
        if len(cache) > self.cache_size:
            cache.popitem(last=False)
        return n

    def __contains__(self, audio_id):
        try:
            self[audio_id]
        except (KeyError, TypeError):
            return False
        return True

    def get(self, audio_id, default=None):
        try:
            return self[audio_id]
        except (KeyError, TypeError):
            return default


class LazyIdentities:
    """n -> (public source id, variant), read on demand."""

    def __init__(self, db, cache=8192):
        self.db = db
        self.cache = OrderedDict()
        self.cache_size = cache

    def __getitem__(self, n):
        cache = self.cache
        if n in cache:
            cache.move_to_end(n)
            return cache[n]
        row = self.db.execute('SELECT canonical_source_id,variant FROM reference_sources WHERE n=?',
                              (n,)).fetchone()
        if row is None:
            raise KeyError(n)
        value = (row[0], row[1])
        cache[n] = value
        if len(cache) > self.cache_size:
            cache.popitem(last=False)
        return value

    def __contains__(self, n):
        if n in self.cache:
            return True
        return self.db.execute('SELECT 1 FROM reference_sources WHERE n=?', (n,)).fetchone() is not None

    def get(self, n, default=None):
        try:
            return self[n]
        except (KeyError, TypeError):
            return default