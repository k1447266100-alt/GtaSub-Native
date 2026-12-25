"""把本地字幕库编译成对外精简原生版用的只读紧凑包。"""
import json
import sqlite3
import struct
import sys
import zlib
from pathlib import Path

# 必须用原生完整版暂存目录的最新 catalog.vsc；外挂版 GameSub 的 catalog 地址可能落后，
# 用它生成 radio_programs/program_stem 会导致原生版电台节目地址全部对不上。
GAMESUB = Path(r'E:\xl\GtaSub\dist\editions\stage_native\GtaSub\GameSub')
sys.path.insert(0, str(GAMESUB / 'app'))
from gamesub.probe_catalog import Catalog, STREAM_MASK
TOOLS = Path(__file__).resolve().parent
ASSETS = TOOLS / 'native_assets'
OUT = ASSETS / 'gtasub_subs.pack.sqlite'


def compress(rows):
    return zlib.compress(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode('utf-8'), 9)


def add_groups(dst, cat, src_path, columns, transform):
    src = sqlite3.connect(src_path.as_uri() + '?mode=ro', uri=True)
    q = 'SELECT audio_id, %s FROM subtitle_cue ORDER BY audio_id, a, b' % ','.join(columns)
    cur = src.execute(q)
    aid = None
    rows = []
    n_groups = n_cues = 0
    def flush():
        nonlocal n_groups, n_cues
        if aid is not None and rows:
            dst.execute('INSERT INTO cues(cat, audio_id, data) VALUES (?,?,?)',
                        (cat, aid, compress([transform(r) for r in rows])))
            n_groups += 1
            n_cues += len(rows)
    for art in cur:
        if art[0] != aid:
            flush()
            aid = art[0]
            rows = []
        rows.append(art[1:])
    flush()
    src.close()
    print(cat, 'groups', n_groups, 'cues', n_cues)


def main():
    if OUT.exists():
        OUT.unlink()
    dst = sqlite3.connect(OUT)
    dst.execute('PRAGMA journal_mode=OFF')
    dst.execute('PRAGMA synchronous=OFF')
    dst.execute('CREATE TABLE cues(cat TEXT, audio_id TEXT, data BLOB, PRIMARY KEY(cat, audio_id)) WITHOUT ROWID')
    dst.execute('CREATE TABLE radio_programs(station INTEGER, duration_ms INTEGER, addr INTEGER)')
    dst.execute('CREATE TABLE program_stem(stream INTEGER, sig INTEGER, addr INTEGER)')
    dst.execute('CREATE TABLE speech_addr(voice INTEGER, stream INTEGER, addr INTEGER, PRIMARY KEY(voice, stream)) WITHOUT ROWID')
    # 警察 + 路人：只编译 probe_map 实际引用的子集库
    for cat, name in (('speech', 'npc.subtitles.native.sqlite'), ('speech', 'police.subtitles.native.sqlite')):
        add_groups(dst, cat, ASSETS / name, ('a', 'b', 'src', 'zh', 'speaker'),
                   lambda r: [r[0], r[1], r[3] or '', r[2] or ''])
    add_groups(dst, 'radio', GAMESUB / 'radio' / 'subtitles.zh-Hans.sqlite', ('a', 'b', 'src', 'zh', 'speaker'),
               lambda r: [r[0], r[1], r[2] or '', r[3] or '', r[4] or ''])
    add_groups(dst, 'music', GAMESUB / 'music' / 'subtitles.zh-Hans.sqlite', ('a', 'b', 'src', 'zh'),
               lambda r: [r[0], r[1], r[2] or '', r[3] or ''])

    # 把 catalog 里运行时真正用到的索引抽出来，对外精简包就可以不带 60MB catalog.vsc
    cat = Catalog(GAMESUB / 'catalog.vsc')
    prog_rows = []
    for i in range(cat.programs_n):
        _stream, _sig, dur, station, _mode, addr = struct.unpack_from(
            '<6I', cat.view, cat.programs_off + 24 * i)
        if station and dur:
            prog_rows.append((station, dur, addr))
    dst.executemany('INSERT INTO radio_programs VALUES (?,?,?)', prog_rows)
    dst.execute('CREATE INDEX radio_programs_lookup ON radio_programs(station, duration_ms)')
    stem_rows = set()
    for i in range(cat.programs_n):
        stream, sig, dur, station, mode, addr = struct.unpack_from(
            '<6I', cat.view, cat.programs_off + 24 * i)
        # mode2 的 catalog sig 全是 0，但 stream 仍可用于和当前 station+duration 候选求交集
        stem_rows.add((stream, sig, addr))
    dst.executemany('INSERT INTO program_stem VALUES (?,?,?)', sorted(stem_rows))
    dst.execute('CREATE INDEX program_stem_lookup ON program_stem(stream, sig)')
    speech_rows = []
    for i in range(cat.voices_n):
        voice, bank_idx = cat.entry(cat.voices_off, i)
        if bank_idx >= cat.banks_n:
            continue
        b = struct.unpack_from('<8I', cat.view, cat.banks_off + 40 * bank_idx)
        count, base = b[0], b[7]
        for j in range(count):
            key, addr = cat.entry(cat.slots_off, base + j)
            if addr == 0xffffffff:
                continue
            stream = key & STREAM_MASK
            dup = False
            for k in (j - 1, j + 1):
                if 0 <= k < count and (cat.entry(cat.slots_off, base + k)[0] & STREAM_MASK) == stream:
                    dup = True
                    break
            if not dup:
                speech_rows.append((voice, stream, addr))
    dst.executemany('INSERT OR IGNORE INTO speech_addr VALUES (?,?,?)', speech_rows)
    cat.mm.close(); cat.f.close()
    print('catalog index: programs', len(prog_rows), 'speech keys', len(speech_rows))
    dst.execute('CREATE TABLE track_data(cat TEXT PRIMARY KEY, data BLOB)')

    def load_tracks(path, sql):
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        rows = [list(r) for r in db.execute(sql).fetchall()]
        db.close()
        return compress(rows)

    dst.execute('INSERT INTO track_data VALUES (?,?)',
                ('radio', load_tracks(GAMESUB / 'radio' / 'tracks.sqlite',
                                      'SELECT id, title, duration FROM tracks ORDER BY duration')))
    dst.execute('INSERT INTO track_data VALUES (?,?)',
                ('music', load_tracks(GAMESUB / 'music' / 'tracks.sqlite',
                                      'SELECT id, title, duration, info FROM tracks ORDER BY id')))
    dst.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
    dst.execute("INSERT INTO meta VALUES('format', 'gtasub-subs-pack-v1')")
    dst.commit()
    dst.execute('VACUUM')
    dst.close()
    print('pack:', OUT, '%.1f MB' % (OUT.stat().st_size / 1048576))


if __name__ == '__main__':
    main()