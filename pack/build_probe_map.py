"""Build catalog-address -> local audio_id mapping for native probe.

Catalog (ViceSub native) is used only to identify the current radio program or
speech line.  Text/timing displayed at runtime still comes from our own
GameSub subtitle SQLite databases, so our subtitle updates take effect directly.

Usage:
    python build_probe_map.py [--catalog PATH] [--gamesub PATH] [--out PATH] [--refresh]
"""
import argparse
import collections
import glob
import json
import os
import sqlite3
import struct
import sys
import time
from pathlib import Path

GAMESUB_DEFAULT = r'E:\xl\Veyra-2.2.4\GameSub'
CATALOG_DEFAULT = r'E:\xl\Veyra-2.2.4\GameSub\catalog.vsc'


def norm_text(s):
    return ' '.join((s or '').split()).strip()


def open_catalog(path):
    app_dir = os.path.join(GAMESUB_DEFAULT, 'app')
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    from gamesub.probe_catalog import Catalog
    return Catalog(path)


def resolve_subtitles(root, kind):
    root = Path(root)
    ids = {'police': ('police_unified', 'police'), 'npc': ('npc',), 'radio': ('radio',)}[kind]
    manifests = []
    for pat in ('resources.gtasub.*.json', 'resources.json'):
        manifests.extend(Path(p) for p in glob.glob(str(root / pat)))
    manifests.sort(key=lambda p: p.stat().st_mtime if p.is_file() else 0, reverse=True)
    for mp in manifests:
        try:
            data = json.loads(mp.read_text('utf-8'))
            for res in data.get('resources', []):
                if res.get('id') not in ids:
                    continue
                subs = res.get('subtitles') or {}
                rel = subs.get('zh-Hans') or subs.get('default')
                if rel:
                    p = root / rel
                    if p.is_file():
                        return p
        except (OSError, ValueError, TypeError):
            continue
    fallback = {
        'police': root / 'police' / 'unified.subtitles.zh-Hans.sqlite',
        'npc': root / 'npc' / 'subtitles.zh-Hans.sqlite',
        'radio': root / 'radio' / 'subtitles.zh-Hans.sqlite',
    }[kind]
    return fallback


def enumerate_speech_addresses(cat):
    addrs = set()
    for i in range(cat.voices_n):
        vh, bidx = cat.entry(cat.voices_off, i)
        if bidx >= cat.banks_n:
            continue
        b = struct.unpack_from('<8I', cat.view, cat.banks_off + 40 * bidx)
        count, base = b[0], b[7]
        for j in range(count):
            _sk, addr = cat.entry(cat.slots_off + 8 * base, j)
            if addr != 0xffffffff:
                addrs.add(addr)
    return addrs


def build_radio(cat, gamesub):
    progs = [struct.unpack_from('<6I', cat.view, cat.programs_off + 24 * i)
             for i in range(cat.programs_n)]
    addrs = sorted({p[5] for p in progs})
    cat_sig = {}
    for a in addrs:
        rec = cat.read(a)
        if not rec:
            continue
        kind, cues = rec
        if kind != 6:
            continue
        sig = tuple((norm_text(src), int(round(a0)), int(round(b0)))
                    for a0, b0, zh, src in cues if (src or zh))
        if sig:
            cat_sig[a] = sig

    db = sqlite3.connect(resolve_subtitles(gamesub, 'radio'))
    local = collections.defaultdict(list)
    for aid, a, b, src in db.execute(
            'SELECT audio_id, a, b, src FROM subtitle_cue ORDER BY audio_id, a'):
        local[aid].append((norm_text(src), int(round(a * 1000)), int(round(b * 1000))))
    db.close()

    by_sig = collections.defaultdict(list)
    for aid, seq in local.items():
        by_sig[tuple(seq)].append(aid)
    out = {}
    unique = amb = none = 0
    for a, sig in cat_sig.items():
        cands = sorted(set(by_sig.get(sig, [])))
        if len(cands) == 1:
            out[a] = cands[0]
            unique += 1
        elif len(cands) > 1:
            out[a] = cands[0]
            amb += 1
        else:
            none += 1
    stats = dict(total=len(cat_sig), unique=unique, ambiguous=amb, unmatched=none)
    return out, stats


def build_speech(cat, gamesub):
    addrs = sorted(enumerate_speech_addresses(cat))
    cat_by_kind = collections.defaultdict(lambda: collections.defaultdict(list))
    for a in addrs:
        rec = cat.read(a)
        if not rec:
            continue
        kind, cues = rec
        if kind not in (0, 1, 5):
            continue
        sig = tuple((norm_text(src), int(a0), int(b0))
                    for a0, b0, zh, src in cues if (src or zh))
        if sig:
            cat_by_kind[kind][sig].append(a)

    out = {}  # addr -> (kind, audio_id, unique_flag, candidates)

    # NPC: multi-cue groups, match the whole sequence.
    db = sqlite3.connect(resolve_subtitles(gamesub, 'npc'))
    groups = collections.defaultdict(list)
    for aid, a, b, src in db.execute(
            'SELECT audio_id, a, b, src FROM subtitle_cue ORDER BY audio_id, a'):
        groups[aid].append((norm_text(src), int(round(a * 1000)), int(round(b * 1000))))
    db.close()
    by_sig = collections.defaultdict(list)
    for aid, seq in groups.items():
        by_sig[tuple(seq)].append(aid)
    npc_u = npc_a = npc_n = 0
    for sig, alist in cat_by_kind[0].items():
        cands = sorted(set(by_sig.get(sig, [])))
        uniq = 1 if len(cands) == 1 else 0
        for a in alist:
            if cands:
                out[a] = (0, cands[0], uniq, len(cands))
                if uniq:
                    npc_u += 1
                else:
                    npc_a += 1
            else:
                npc_n += 1

    # Police: one cue per audio_id; stream local DB once with a compact lookup.
    single_lookup = collections.defaultdict(list)
    for kind in (1, 5):
        for sig, alist in cat_by_kind[kind].items():
            if len(sig) == 1:
                single_lookup[sig[0]].extend((kind, a) for a in alist)
    matches = collections.defaultdict(set)
    db = sqlite3.connect(resolve_subtitles(gamesub, 'police'))
    for aid, a, b, src in db.execute('SELECT audio_id, a, b, src FROM subtitle_cue'):
        key = (norm_text(src), int(round(a * 1000)), int(round(b * 1000)))
        targets = single_lookup.get(key)
        if targets:
            for ka in targets:
                matches[ka].add(aid)
    db.close()
    pol_u = pol_a = pol_n = 0
    for kind in (1, 5):
        for sig, alist in cat_by_kind[kind].items():
            for a in alist:
                cands = sorted(matches.get((kind, a), set())) if len(sig) == 1 else []
                uniq = 1 if len(cands) == 1 else 0
                if cands:
                    out[a] = (kind, cands[0], uniq, len(cands))
                    if uniq:
                        pol_u += 1
                    else:
                        pol_a += 1
                else:
                    pol_n += 1
    stats = dict(
        npc_total=sum(len(v) for v in cat_by_kind[0].values()), npc_unique=npc_u,
        npc_ambiguous=npc_a, npc_unmatched=npc_n,
        police_total=sum(len(v) for v in cat_by_kind[1].values()) + sum(len(v) for v in cat_by_kind[5].values()),
        police_unique=pol_u, police_ambiguous=pol_a, police_unmatched=pol_n,
    )
    return out, stats


def write_map(path, radio, speech, stats, catalog_path):
    tmp = path + '.tmp'
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)')
    db.execute('CREATE TABLE radio(addr INTEGER PRIMARY KEY, audio_id TEXT NOT NULL)')
    db.execute('CREATE TABLE speech(addr INTEGER PRIMARY KEY, kind INTEGER NOT NULL, '
               'source_kind TEXT NOT NULL, audio_id TEXT NOT NULL, unique_flag INTEGER NOT NULL, '
               'candidates INTEGER NOT NULL)')
    db.executemany('INSERT INTO radio(addr, audio_id) VALUES (?, ?)', radio.items())
    rows = []
    for addr, (kind, aid, uniq, cands) in speech.items():
        rows.append((addr, kind, 'npc' if kind == 0 else 'police', aid, uniq, cands))
    db.executemany('INSERT INTO speech(addr, kind, source_kind, audio_id, unique_flag, candidates) '
                   'VALUES (?, ?, ?, ?, ?, ?)', rows)
    meta = {
        'built_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'catalog': catalog_path,
        'radio': str(stats['radio']),
        'speech': str(stats['speech']),
    }
    db.executemany('INSERT INTO meta(key, value) VALUES (?, ?)', meta.items())
    db.commit()
    db.close()
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--catalog', default=CATALOG_DEFAULT)
    ap.add_argument('--gamesub', default=GAMESUB_DEFAULT)
    ap.add_argument('--out', default='')
    args = ap.parse_args()
    out_path = args.out or os.path.join(args.gamesub, 'probe_map.sqlite')
    t0 = time.time()
    cat = open_catalog(args.catalog)
    radio, rstats = build_radio(cat, args.gamesub)
    speech, sstats = build_speech(cat, args.gamesub)
    write_map(out_path, radio, speech, {'radio': rstats, 'speech': sstats}, args.catalog)
    print('radio:', rstats)
    print('speech:', sstats)
    print('wrote', out_path, os.path.getsize(out_path), 'bytes in', round(time.time() - t0, 2), 's')


if __name__ == '__main__':
    main()