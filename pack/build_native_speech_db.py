"""为原生精简包生成只含 probe_map 实际引用 audio_id 的 NPC / 警察字幕库。"""
import sqlite3
from pathlib import Path

GAMESUB = Path(r'E:\xl\Veyra-2.2.4\GameSub')
OUT = Path(__file__).resolve().parent / 'native_assets'
OUT.mkdir(exist_ok=True)
MAP_DB = GAMESUB / 'probe_map.sqlite'

TARGETS = {
    'npc': GAMESUB / 'npc' / 'subtitles.zh-Hans.sqlite',
    'police': GAMESUB / 'police' / '2026.12.9-mile-zero' / 'unified.subtitles.zh-Hans.sqlite',
}


def build(kind, src_path):
    out_path = OUT / ('%s.subtitles.native.sqlite' % kind)
    if out_path.exists():
        out_path.unlink()
    m = sqlite3.connect(MAP_DB.as_uri() + '?mode=ro', uri=True)
    ids = [r[0] for r in m.execute('SELECT DISTINCT audio_id FROM speech WHERE source_kind=? AND audio_id IS NOT NULL', (kind,))]
    m.close()
    wanted = set(ids)
    db = sqlite3.connect(out_path)
    db.execute('PRAGMA journal_mode=OFF')
    db.execute('PRAGMA synchronous=OFF')
    db.execute('CREATE TABLE subtitle_cue(audio_id TEXT, a REAL, b REAL, src TEXT, zh TEXT, speaker TEXT)')
    db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)')
    src_conn = sqlite3.connect(src_path.as_uri() + '?mode=ro', uri=True)
    kept = 0
    batch = []
    cur = src_conn.execute('SELECT audio_id, a, b, src, zh, speaker FROM subtitle_cue')
    for row in cur:
        if row[0] in wanted:
            batch.append(row)
            kept += 1
            if len(batch) >= 5000:
                db.executemany('INSERT INTO subtitle_cue VALUES (?,?,?,?,?,?)', batch)
                batch.clear()
    if batch:
        db.executemany('INSERT INTO subtitle_cue VALUES (?,?,?,?,?,?)', batch)
    src_conn.close()
    db.execute('CREATE INDEX cue_audio ON subtitle_cue(audio_id, a)')
    db.execute("INSERT OR REPLACE INTO meta VALUES('native_subset', ?)", (kind,))
    db.commit()
    db.execute('VACUUM')
    db.close()
    print(kind, 'ids', len(ids), 'kept', kept, 'output', out_path, '%.1f MB' % (out_path.stat().st_size / 1048576))


for k, p in TARGETS.items():
    build(k, p)