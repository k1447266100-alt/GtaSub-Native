"""原生精简版警用卡片：读取预投影的 police-slim.pack（按 audio_id 分块查找）。

完整版用 2.3GB police-metadata.sqlite 在运行时做规则投影；原生包只保留投影结果
（updates），格式与 PoliceCatalog.resolve() 的返回值保持兼容。
"""
from bisect import bisect_right
from collections import OrderedDict
import json
import mmap
import struct
import zlib

MAGIC = b'GPSLIM01'


class PoliceSlimCatalog:
    def __init__(self, path):
        self._f = open(path, 'rb')
        self._mm = mmap.mmap(self._f.fileno(), 0, access=mmap.ACCESS_READ)
        if self._mm[:8] != MAGIC:
            raise ValueError('bad police slim pack magic')
        n, = struct.unpack_from('<I', self._mm, 8)
        self._keys = []
        self._index = []
        pos = 12
        for _ in range(n):
            klen, = struct.unpack_from('<H', self._mm, pos)
            pos += 2
            key = self._mm[pos:pos + klen].decode('utf-8')
            pos += klen
            off, raw_len, comp_len = struct.unpack_from('<QII', self._mm, pos)
            pos += 16
            self._keys.append(key)
            self._index.append((off, raw_len, comp_len))
        self._cache = OrderedDict()

    def close(self):
        try:
            self._mm.close()
            self._f.close()
        except Exception:
            pass

    def _block(self, i):
        hit = self._cache.get(i)
        if hit is not None:
            self._cache.move_to_end(i)
            return hit
        off, raw_len, comp_len = self._index[i]
        raw = zlib.decompress(self._mm[off:off + comp_len])
        if len(raw) != raw_len:
            raise ValueError('police slim block size mismatch')
        data = {}
        for line in raw.decode('utf-8').splitlines():
            if not line:
                continue
            aid, _, upd = line.partition('\t')
            try:
                data[aid] = json.loads(upd)
            except ValueError:
                continue
        self._cache[i] = data
        if len(self._cache) > 8:
            self._cache.popitem(last=False)
        return data

    def lookup(self, asset_id):
        if not asset_id or not self._keys:
            return None
        i = bisect_right(self._keys, asset_id) - 1
        if i < 0:
            return None
        return self._block(i).get(asset_id)

    def resolve(self, asset_ids):
        for aid in asset_ids:
            updates = self.lookup(aid)
            if updates is not None:
                return dict(asset_id=aid, confirmed=True, updates=updates,
                            metadata_status=['native_slim'])
        return None