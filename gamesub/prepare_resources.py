"""Expand a portable download once, before the player starts."""
import argparse
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import shutil
import stat
import struct
from tempfile import TemporaryDirectory
import zlib

DISTRIBUTION = '.distribution'
REQUEST = 'prepare-needed.txt'
READY = 'prepare-ready.txt'
RECIPE = 'recipe.json'
RESOURCE_MANIFEST = 'resources.json'
BLOCK_TRACKS = 256
HASH_BITS = 20
HASHES = 1 << HASH_BITS
RECORD = struct.Struct('<I')
PREFIXES = ('police/unified.', 'police/dispatch.', 'police/officers.', 'police/supplement.', 'npc/')
SQLITE_FILES = ('police/unified.tracks.sqlite', 'police/unified.subtitles.zh-Hans.sqlite',
                'police/dispatch.tracks.sqlite', 'police/dispatch.subtitles.zh-Hans.sqlite',
                'police/police-metadata.sqlite')
TRACK = ('track-postings.index.json', 'track-postings.offsets.npy', 'track-postings.packed.npy')
CANDIDATE = ('postings.index.json', 'postings.counts.npy', 'postings.offsets.npy', 'postings.packed.npy')
POSTING_FILES = TRACK + CANDIDATE
COPIED = (TRACK[0], TRACK[1], CANDIDATE[0])
DELTA = 'track-postings.delta.zlib'
VERSIONED_POLICE = 'police/2026.12.7/'
V2_SQLITE = {VERSIONED_POLICE + Path(name).name for name in SQLITE_FILES
             if name.startswith('police/unified.') or name == 'police/police-metadata.sqlite'}
V2_ZSTD = {VERSIONED_POLICE + 'unified.dct.packets.bin'}
V2_DIRECT = {VERSIONED_POLICE + 'unified.' + name for name in (
    'engine.json', 'dct.entries.npy', 'dct.templates.json', 'spectral.entries.npy',
    'spectral.templates.json', 'spectral.packets.bin')}


def plain(path, *, directory=False):
    """Never read or publish through a junction or symlink."""
    mode = path.lstat()
    if (getattr(mode, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(mode.st_mode) if directory else stat.S_ISREG(mode.st_mode))):
        raise ValueError(f'Unexpected resource path: {path}')
    return path


def file_spec(path):
    plain(path)
    with path.open('rb') as stream:
        return dict(bytes=path.stat().st_size, sha256=hashlib.file_digest(stream, 'sha256').hexdigest())


def check_parents(root, path):
    for part in path.parts[:-1]:
        root = plain(root / part, directory=True)


def verify(path, expected):
    if file_spec(path) != expected:
        raise ValueError(f'GameSub resource checksum differs: {path.name}')


def token(data):
    return hashlib.sha256(data).hexdigest().encode('ascii') + b'\n'


def block_ranges(offsets):
    for first in range(0, len(offsets)-1, BLOCK_TRACKS):
        end = min(first+BLOCK_TRACKS, len(offsets)-1)
        yield first, end, int(offsets[first]), int(offsets[end])


def decode_track(source, packed, offsets):
    import numpy as np
    with source.open('rb') as stream:
        for first, end, lo, hi in block_ranges(offsets):
            expected = 4*(hi-lo)
            size, = RECORD.unpack(stream.read(RECORD.size))
            if not 1 <= size <= expected + expected//100 + 1024:
                raise ValueError('Invalid compressed GameSub index block size')
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(stream.read(size), expected+1)
            if len(decoded) != expected or not decoder.eof or decoder.unused_data:
                raise ValueError('Invalid compressed GameSub index block')
            if lo == hi:
                continue
            d = np.frombuffer(decoded, dtype='u1').reshape(4, -1).T.copy().view('<u4').ravel()
            starts = offsets[first:end].astype(np.int64) - lo
            starts = np.unique(starts[starts < len(d)])
            total = np.cumsum(d, dtype='<u4')
            correction = np.r_[np.uint32(0), total[starts[1:]-1]]
            packed[lo:hi] = total - np.repeat(correction, np.diff(np.r_[starts, len(d)]))
        if stream.read(1):
            raise ValueError('Trailing data in compressed GameSub index')


@lru_cache(maxsize=1)
def candidate_kernels():
    from numba import njit

    @njit
    def count_hashes(data, counts):
        for value in data:
            counts[value & (HASHES-1)] += 1

    @njit
    def invert(data, tracks, hot, positions, result, bits, frame_limit):
        for track in range(len(tracks)-1):
            for i in range(tracks[track], tracks[track+1]):
                value = data[i]
                h = value & (HASHES-1)
                if not hot[h]:
                    frame = value >> HASH_BITS
                    if frame >= frame_limit or positions[h] >= len(result):
                        raise ValueError('Invalid candidate frame or offset')
                    result[positions[h]] = (track << bits) | frame
                    positions[h] += 1

    return count_hashes, invert


def rebuild_candidate(packed, by_track, meta, output, prefix):
    import numpy as np

    count_hashes, invert = candidate_kernels()
    counts = np.zeros(HASHES, dtype='<u4')
    count_hashes(packed, counts)
    full = bool(meta.get('full_postings'))
    hot = (counts > meta['cap']) if not full else np.zeros(HASHES, dtype=bool)
    offsets = np.empty(HASHES+1, dtype='<u8')
    offsets[0] = 0
    np.cumsum(np.where(hot, 0, counts), dtype=np.uint64, out=offsets[1:])
    bits = meta['frame_bits']
    if int(offsets[-1]) != meta['stored_rows'] or (len(by_track)-2).bit_length()+bits > 32:
        raise ValueError('Candidate parameters differ from the complete track index')
    np.save(output/(prefix+CANDIDATE[1]), counts.astype('<u2' if full and counts.max() <= 65535 else '<u4'))
    np.save(output/(prefix+CANDIDATE[2]),
            offsets.astype('<u4' if full and offsets[-1] <= np.iinfo(np.uint32).max else '<u8'))
    data = np.lib.format.open_memmap(output/(prefix+CANDIDATE[3]), mode='w+', dtype='<u4',
                                    shape=(int(offsets[-1]),))
    positions = offsets[:-1].copy()
    invert(packed, by_track, hot, positions, data, bits, 1 << bits)
    if not np.array_equal(positions, offsets[1:]):
        raise ValueError('Incomplete candidate index')
    data.flush()


def restore_postings(payload, scratch, prefix, spec):
    import numpy as np
    parent = Path(prefix).parent if prefix != 'npc/' else Path('npc')
    blob_path = Path(prefix+DELTA)
    check_parents(payload, blob_path)
    (scratch/parent).mkdir(parents=True, exist_ok=True)
    blob = payload/blob_path
    verify(blob, spec['blob'])
    for name in COPIED:
        source = payload/(prefix+name)
        verify(source, spec['files'][name])
        shutil.copyfile(source, scratch/(prefix+name))
    offsets = np.load(scratch/(prefix+TRACK[1]), mmap_mode='r', allow_pickle=False)
    meta = json.loads((scratch/(prefix+CANDIDATE[0])).read_text('utf-8'))
    if (offsets.dtype != np.dtype('<u4') or offsets.ndim != 1 or len(offsets) < 2
            or offsets[0] != 0 or offsets[-1] != meta['source_rows'] or np.any(offsets[1:] < offsets[:-1])
            or not 1 <= meta['frame_bits'] <= 12):
        raise ValueError('Invalid complete track index offsets')
    packed = np.lib.format.open_memmap(scratch/(prefix+TRACK[2]), mode='w+', dtype='<u4',
                                      shape=(int(offsets[-1]),))
    decode_track(blob, packed, offsets)
    packed.flush()
    rebuild_candidate(packed, offsets, meta, scratch, prefix)


def restore_zstd(payload, scratch, name, spec):
    import zstandard
    check_parents(payload, Path(name))
    (scratch/Path(name).parent).mkdir(parents=True, exist_ok=True)
    source = payload/(name+'.zst')
    verify(source, spec['blob'])
    remaining = spec['file']['bytes']
    try:
        with zstandard.open(source, 'rb') as inp, (scratch/name).open('xb') as out:
            while chunk := inp.read(1024*1024):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError(f'GameSub resource larger than expected: {name}')
                out.write(chunk)
    except zstandard.ZstdError as exc:
        raise ValueError(f'Invalid compressed GameSub resource: {name}') from exc
    if remaining:
        raise ValueError(f'GameSub resource shorter than expected: {name}')


def prepare(root):
    root = plain(root.absolute(), directory=True)
    request = plain(root/REQUEST).read_bytes()
    if not re.fullmatch(rb'[0-9a-f]{64}\n', request):
        raise ValueError('Invalid GameSub resource preparation marker')
    distribution = root/'.v21-database-2026.12.7'
    if (distribution/'recipe.json').is_file():
        plain(distribution, directory=True)
        raw = plain(distribution/'recipe.json').read_bytes()
        if token(raw) == request:
            from .apply_v21_database import apply_v21_database
            return apply_v21_database(root, distribution, json.loads(raw), request)
    delta = root/'.database-delta-2026.12.7'
    if (delta/'delta.json').is_file():
        plain(delta, directory=True)
        delta_data = plain(delta/'delta.json').read_bytes()
        if token(delta_data) == request:
            from .apply_database_delta import apply_delta
            return apply_delta(root, delta, json.loads(delta_data), request)
    payload = plain(root/DISTRIBUTION, directory=True)
    raw = plain(payload/RECIPE).read_bytes()
    if token(raw) != request:
        raise ValueError('GameSub preparation recipe checksum differs')
    recipe = json.loads(raw)
    versioned = recipe['version'] == 2
    if recipe['block_tracks'] != BLOCK_TRACKS or recipe['version'] not in (1, 2):
        raise ValueError('Unsupported GameSub resource preparation recipe')
    if versioned:
        if (set(recipe['postings']) != {VERSIONED_POLICE+'unified.'}
                or set(recipe['sqlite']) != V2_SQLITE or set(recipe['zstd']) != V2_ZSTD
                or set(recipe['direct']) != V2_DIRECT):
            raise ValueError('Unsupported versioned GameSub resource paths')
        for name,spec in recipe['direct'].items():
            check_parents(root, Path(name))
            verify(root/name, spec)
    elif (not recipe['postings'] or set(recipe['postings']) - set(PREFIXES)
          or set(recipe['sqlite']) - set(SQLITE_FILES)):
        raise ValueError('Unsupported GameSub resource preparation recipe')
    outputs = {}
    for prefix, entry in recipe['postings'].items():
        if set(entry['files']) != set(POSTING_FILES):
            raise ValueError('Incomplete GameSub index recipe')
        outputs.update({prefix+name: spec for name,spec in entry['files'].items()})
    compressed = dict(recipe['sqlite'], **recipe['zstd']) if versioned else recipe['sqlite']
    outputs.update({name: entry['file'] for name,entry in compressed.items()})
    outputs[RESOURCE_MANIFEST] = recipe['manifest']  # publish last
    # Verify existing output before the expensive work. A valid partial install
    # may be resumed; a different existing pack must not be overwritten.
    existing = set()
    for name,spec in outputs.items():
        dst = root/name
        check_parents(root, Path(name))
        try:
            if versioned and name == RESOURCE_MANIFEST:
                if file_spec(dst) != spec:
                    continue  # keep the old live manifest until the new resources are verified
            else:
                verify(dst, spec)
        except FileNotFoundError:
            continue
        existing.add(name)
    ready = root/READY
    if ready.exists() or ready.is_symlink():
        plain(ready)
    with TemporaryDirectory(prefix='.prepare-', dir=root) as directory:
        scratch = Path(directory)
        all_verified = len(existing) == len(outputs)
        if not all_verified:
            print('首次准备游戏字幕资源，请稍候。Preparing offline GameSub resources...', flush=True)
            for prefix,spec in recipe['postings'].items():
                if not all(prefix+name in existing for name in POSTING_FILES):
                    restore_postings(payload, scratch, prefix, spec)
                    print(f'GameSub: {prefix.rstrip("./")} indexes ready.', flush=True)
            for name,spec in compressed.items():
                if name not in existing:
                    restore_zstd(payload, scratch, name, spec)
            if RESOURCE_MANIFEST not in existing:
                shutil.copyfile(plain(payload/RESOURCE_MANIFEST), scratch/RESOURCE_MANIFEST)
            for name,spec in outputs.items():
                if name not in existing:
                    verify(scratch/name, spec)
            for name in outputs:
                if name not in existing:
                    if versioned and name == RESOURCE_MANIFEST:
                        (scratch/name).replace(root/name)
                    else:
                        (scratch/name).rename(root/name)
        (scratch/READY).write_bytes(request)
        (scratch/READY).replace(ready)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root', type=Path)
    args = p.parse_args()
    try:
        prepare(args.root)
    except (ImportError, OSError, ValueError, KeyError, TypeError, OverflowError, struct.error, zlib.error) as exc:
        p.exit(1, f'GameSub: {exc}\n')


if __name__ == '__main__':
    main()
