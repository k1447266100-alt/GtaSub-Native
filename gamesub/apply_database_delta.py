"""Restore the v2026.12.7 update from a verified v2026.12.06 installation."""

import json
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory

from .prepare_resources import READY, check_parents, file_spec, plain, rebuild_candidate, verify

SUFFIX = '2026.12.7-delta'
RADIO = {'engine.json', 'postings.counts.npy', 'postings.index.json', 'postings.offsets.npy',
         'postings.packed.npy', 'subtitles.zh-Hans.sqlite', 'subtitles.zh-Hant.sqlite', 'tracks.sqlite'}
POLICE_APPEND = {'unified.' + n for n in ('dct.entries.npy', 'dct.packets.bin', 'spectral.entries.npy',
                  'spectral.packets.bin', 'track-postings.offsets.npy', 'track-postings.packed.npy')}
POLICE_PAGES = {'unified.tracks.sqlite', 'unified.subtitles.zh-Hans.sqlite'}
POLICE_RAW = {'unified.' + n for n in ('dct.templates.json', 'spectral.templates.json',
              'postings.index.json', 'track-postings.index.json', 'engine.json')}
POLICE_BUILD = {'unified.postings.' + n for n in ('counts.npy', 'offsets.npy', 'packed.npy')}
ROUTES = {'radio': {n: 'radio' for n in RADIO}, 'police':
          {**dict.fromkeys(POLICE_APPEND, 'append'), **dict.fromkeys(POLICE_PAGES, 'pages'),
           **dict.fromkeys(POLICE_RAW, 'raw'), **dict.fromkeys(POLICE_BUILD, 'rebuild')}}
RESOURCE_IDS = {'radio': 'radio', 'police': 'police_unified'}
BASE_REVISIONS = {'radio': '2026-12-04-compact-v1',
                  'police': 'abdf3f68be1a23edb69e81da50a23232a8a8ffedee2fe5e638525229b8ddb3f2'}
TARGET_REVISIONS = {'radio': '2026-12-07-snapmatic-mix-v1',
                    'police': 'ee1740748603203501742270f54bf848a3fbe18891996f82ebd0c83d55356d97'}
DATABASE = {'radio': 'tracks.sqlite', 'police': 'unified.tracks.sqlite'}
NEED_FULL = '底库与 2026.12.06 正式版不一致。请使用四库全量合包。原有资源未替换。'
PAGE_NUMBER = struct.Struct('<I')


def prepare_bytes(payload, entry, old):
    import zstandard as zstd

    verify(payload, entry['blob'])
    dict_setup = {}
    if entry['operation'] == 'radio':
        dict_setup['dict_data'] = zstd.ZstdCompressionDict(old.read_bytes(), dict_type=zstd.DICT_TYPE_RAWCONTENT)
    size = entry['payload_bytes']
    if not isinstance(size, int) or not 0 < size <= 64 << 20:
        raise ValueError('Invalid patch length')
    try:
        data = zstd.ZstdDecompressor(**dict_setup).decompress(payload.read_bytes(), max_output_size=size)
    except zstd.ZstdError as exc:
        raise ValueError(f'Invalid compressed data in {payload.name}') from exc
    if len(data) != size:
        raise ValueError('Patch length differs')
    return data


def apply_file(payload, entry, old, out):
    data = prepare_bytes(payload, entry, old)
    op = entry['operation']
    with out.open('xb') as dst:
        if op in ('radio', 'raw'):
            dst.write(data)
        elif op == 'append':
            a, b = entry['old_header'], entry['new_header']
            if not 0 <= a <= 4096 or not 0 <= b <= min(4096, len(data)):
                raise ValueError('Invalid array header')
            dst.write(data[:b])
            with old.open('rb') as f:
                f.seek(a)
                shutil.copyfileobj(f, dst, 8 << 20)
            dst.write(data[b:])
        elif op == 'pages':
            page_size = entry['page_size']
            if page_size not in [1 << n for n in range(9, 17)]:
                raise ValueError('Unsupported SQLite page length')
            block = PAGE_NUMBER.size + page_size
            total_pages = entry['target']['bytes']//page_size
            if len(data)%block or entry['target']['bytes']%page_size:
                raise ValueError('Invalid page patch length')
            view = memoryview(data)
            marks = [PAGE_NUMBER.unpack_from(view, i)[0] for i in range(0, len(view), block)]
            if marks != sorted(set(marks)) or not marks or marks[-1] >= total_pages:
                raise ValueError('Invalid page numbers')
            patches = dict(zip(marks, (view[i+PAGE_NUMBER.size:i+block] for i in range(0, len(data), block))))
            with old.open('rb') as f:
                for n in range(total_pages):
                    old_page = f.read(page_size)
                    page = patches.get(n, old_page)
                    if len(page) != page_size:
                        raise ValueError('Missing page in update')
                    dst.write(page)
        else:
            raise ValueError('Unsupported patch operation')
    verify(out, entry['target'])


PENDING = '.database-delta-2026.12.7-installing'
COMPRESSED_VERSION = '2026.12.7'
META = 'police-metadata.sqlite'
HEADROOM = 64 << 20


def present(p):
    return p.exists() or p.is_symlink()


def matches(p, spec):
    try:
        return file_spec(p) == spec
    except FileNotFoundError:
        return False


def use_existing(source, dest):
    try:
        dest.hardlink_to(source)
    except OSError:
        if shutil.disk_usage(dest.parent).free < source.stat().st_size + HEADROOM:
            raise ValueError('安装盘空间不足。请预留至少 4 GiB 后重试。')
        shutil.copyfile(source, dest)


def valid_generation(root, group, current, records):
    flat = root/group
    plain(flat, directory=True)
    flat_db = f'{group}/{DATABASE[group]}'
    candidates = {f'{group}/{s}/{DATABASE[group]}': flat/s for s in (SUFFIX, COMPRESSED_VERSION)}
    db, revision = current.get('database'), current.get('revision')
    if revision not in (BASE_REVISIONS[group], TARGET_REVISIONS[group]) or db not in (flat_db, *candidates):
        raise ValueError(NEED_FULL)
    src = candidates.get(db, flat)
    plain(src, directory=True)
    probe = 'tracks.sqlite' if group == 'radio' else 'unified.track-postings.index.json'
    if src != flat or revision == TARGET_REVISIONS[group] or matches(src/probe, records[probe]['target']):
        for n, row in records.items():
            verify(src/n, row['target'])
        return src, True
    for n, row in records.items():
        if 'base' in row:
            verify(flat/n, row['base'])
    return flat, False


def patch_group(root, package, group, records, out):
    import numpy as np

    for name, entry in records.items():
        if entry['operation'] != 'rebuild':
            rel = Path(group)/(name+'.zst')
            check_parents(package, rel)
            apply_file(package/rel, entry, root/group/name, out/name)
    if group == 'police':
        index = lambda label: np.load(out/('unified.'+label), mmap_mode='r', allow_pickle=False)
        with (out/'unified.postings.index.json').open(encoding='utf-8') as f:
            rebuild_candidate(index('track-postings.packed.npy'), index('track-postings.offsets.npy'),
                              json.load(f), out, 'unified.')
        for name in POLICE_BUILD:
            verify(out/name, records[name]['target'])


def remove_duplicate(folder, expected):
    if not present(folder):
        return
    try:
        files = list(plain(folder, directory=True).iterdir())
        if any(f.name not in expected or not matches(f, expected[f.name]) for f in files):
            return  # an unrelated or independently edited directory stays in place
    except (OSError, ValueError):
        return
    for f in files:
        f.unlink()
    folder.rmdir()


def commit_update(root, pending, doc, request):
    plain(pending, directory=True)
    if plain(pending/READY).read_bytes() != request:
        raise ValueError('另一项数据库更新尚未完成。请重新复制对应的增量包。')
    config = plain(pending/'activate.json').read_bytes()
    for group, spec in doc['groups'].items():
        targets = {n: row['target'] for n, row in spec['files'].items()}
        if group == 'police':
            targets[META] = doc['police_metadata']
        for name, checksum in targets.items():
            staged, install = pending/group/name, root/group/name
            if staged.exists():
                if present(install):
                    plain(install)
                plain(staged).replace(install)
            verify(install, checksum)
    # Publish only after every target is present. Interrupted file moves resume
    # from the checked staging directory on the next launch.
    (pending/'resources.json').write_bytes(config)
    (pending/'resources.json').replace(root/'resources.json')
    for group, spec in doc['groups'].items():
        targets = {n: row['target'] for n, row in spec['files'].items()}
        if group == 'police':
            targets[META] = doc['police_metadata']
        for suffix in (SUFFIX, COMPRESSED_VERSION):
            remove_duplicate(root/group/suffix, targets)
    shutil.rmtree(pending)
    with TemporaryDirectory(prefix='.database-ready-', dir=root) as temp:
        final = Path(temp)/READY
        final.write_bytes(request)
        final.replace(root/READY)


def apply_delta(root, package, document, request):
    if document.get('version') != 2 or set(document['groups']) != set(ROUTES):
        raise ValueError('Unsupported GameSub database update')
    groups = document['groups']
    for group, allowed in ROUTES.items():
        records = groups[group]['files']
        if set(records) != set(allowed) or any(records[n]['operation'] != op for n, op in allowed.items()):
            raise ValueError('Unsupported database update contents')
        plain(root/group, directory=True)
    pending = root/PENDING
    if present(pending):
        commit_update(root, pending, document, request)
        return
    root_config = root/'resources.json'
    if not root_config.is_file():
        raise ValueError(NEED_FULL)
    manifest = json.loads(plain(root_config).read_text(encoding='utf-8-sig'))
    originals = {group: next((r for r in manifest['resources'] if r['id'] == name), {})
                 for group, name in RESOURCE_IDS.items()}
    ready = root/READY
    if present(ready):
        plain(ready)
    try:
        sources = {g: valid_generation(root, g, originals[g], groups[g]['files']) for g in ROUTES}
        meta_flat = root/'police'/META
        src_meta = meta_flat
        if not matches(meta_flat, document['police_metadata']):
            allowed_meta = {f'police/{suffix}/{META}' for suffix in (SUFFIX, COMPRESSED_VERSION)}
            current = originals['police'].get('police_metadata')
            if current not in allowed_meta:
                raise ValueError('旧警情元数据不匹配')
            path = Path(current)
            check_parents(root, path)
            src_meta = root/path
            verify(src_meta, document['police_metadata'])
    except (FileNotFoundError, ValueError) as exc:
        raise ValueError(f'{NEED_FULL} ({exc})') from exc
    need = sum(row['target']['bytes'] for g, (_, upgraded) in sources.items() if not upgraded
               for row in groups[g]['files'].values())
    if shutil.disk_usage(root).free < need + HEADROOM:
        raise ValueError('安装盘空间不足。请预留至少 4 GiB 后重试。')
    print('正在校验并还原新版数据库。', flush=True)
    with TemporaryDirectory(prefix='.database-delta-', dir=root) as temp:
        staged = Path(temp)/'checked'
        staged.mkdir()
        for group, spec in groups.items():
            out = staged/group
            out.mkdir()
            src, upgraded = sources[group]
            if not upgraded:
                patch_group(root, package, group, spec['files'], out)
            elif src != root/group:
                for name in spec['files']:
                    use_existing(src/name, out/name)
            current = originals[group]
            for key, name in spec['paths'].items():
                if key not in ('database','index','track_index','templates','spectral_templates','config') or name not in ROUTES[group]:
                    raise ValueError('Invalid database resource path')
                current[key] = f'{group}/{name}'
            if set(spec['subtitles'].values())-set(ROUTES[group]):
                raise ValueError('Invalid subtitle path')
            current['subtitles'] = {k: f'{group}/{n}' for k,n in spec['subtitles'].items()}
            current['revision'] = TARGET_REVISIONS[group]
        if src_meta != meta_flat:
            use_existing(src_meta, staged/'police'/META)
        originals['police']['police_metadata'] = f'police/{META}'
        (staged/'activate.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        (staged/READY).write_bytes(request)
        staged.rename(pending)
    commit_update(root, pending, document, request)
    print('增量更新已完成，重复的旧数据库已清理。', flush=True)
