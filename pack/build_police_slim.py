"""从完整警情元数据库生成原生精简版用的紧凑状态更新包。

不复制 2.3GB 的 metadata_json，只保留 PoliceState/_project 投影后真正会驱动
「警用卡片」的 updates；按 asset_id 排序分块压缩，运行时按 audio_id 直接二进制查找。
"""
import json
import struct
import sys
import time
import zlib
from pathlib import Path

DEFAULT_APP = Path(r'E:\xl\VODKA\mods\GtaSub\GameSub\app')
sys.path.insert(0, str(DEFAULT_APP))

from gamesub.police_metadata import (  # noqa: E402
    VERIFIED, ROLES, PoliceCatalog, _has_reviewed_effect, project,
)

MAGIC = b'GPSLIM01'
BLOCK_SIZE = 4096


def prune(d):
    c = d.get('confirmed') or {}
    ui = d.get('ui_annotation') or {}
    return {
        'category': d.get('category'),
        'metadata_status': d.get('metadata_status'),
        'event_system': d.get('event_system'),
        'audio_group': d.get('audio_group'),
        'confirmed': {
            'utterance_en': c.get('utterance_en', ''),
            'native_rule_hashes': c.get('native_rule_hashes', []),
            'speech_context_name': c.get('speech_context_name', ''),
            'parameters': [p for p in (c.get('parameters') or [])
                           if p.get('value_basis') == 'verified_original_grammar_expansion'],
            'events': [{'native_rule_name': e.get('native_rule_name'), 'event_id': e.get('event_id')}
                       for e in (c.get('events') or []) if e.get('native_rule_name')],
            'grammar_expansions': [{'native_rule_name': e.get('native_rule_name')}
                                   for e in (c.get('grammar_expansions') or []) if e.get('native_rule_name')],
        },
        'semantic_annotation': {k: v for k, v in (d.get('semantic_annotation') or {}).items()
                                if k in ('meaning_zh', 'action_phase', 'message_intent')},
        'source_interpretation': {'meaning_zh': (d.get('source_interpretation') or {}).get('meaning_zh', '')},
        'ui_annotation': {
            'review_status': ui.get('review_status'),
            'effects': [{'target': e.get('target'), 'operation': e.get('operation'),
                         'values': e.get('values') or {}}
                        for e in (ui.get('effects') or [])
                        if e.get('target') and e.get('operation')],
        },
    }


def main(src, dst):
    import sqlite3
    src, dst = Path(src), Path(dst)
    db = sqlite3.connect(src.resolve().as_uri() + '?mode=ro', uri=True)
    reset_ids = set()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pursuit_reset_audio'").fetchone():
        reset_ids = {r[0] for r in db.execute('SELECT asset_id FROM pursuit_reset_audio')}
    cat = PoliceCatalog.__new__(PoliceCatalog)
    cat.translations = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='official_parameter_translations'").fetchone():
        for slot, en, zh, originals, evidence, method in db.execute(
                'SELECT slot_name,value_en,value_zh,original_zh_variants_json,evidence_json,method '
                'FROM official_parameter_translations'):
            cat.translations[slot, en] = dict(value_zh=zh, originals=json.loads(originals),
                                              evidence=json.loads(evidence), method=method)

    records = []
    started = time.time()
    scanned = kept = reset_hits = 0
    for aid, js in db.execute('SELECT asset_id, metadata_json FROM audio_metadata'):
        scanned += 1
        try:
            d = json.loads(js)
        except ValueError:
            continue
        if d.get('category') not in ROLES:
            continue
        doc = cat._translate(d)
        p = prune(doc)
        verified = p.get('metadata_status') in VERIFIED or _has_reviewed_effect(p, 'deployment')
        updates = project(p) if verified else {}
        if aid in reset_ids:
            updates['clear'] = True
            verified = True
            reset_hits += 1
        if updates:
            kept += 1
            records.append((aid, json.dumps(updates, ensure_ascii=False, separators=(',', ':'))))
        if scanned % 100000 == 0:
            print(f'scanned={scanned} kept={kept} elapsed={time.time()-started:.1f}s', flush=True)
    records.sort(key=lambda r: r[0])
    blocks = []
    for i in range(0, len(records), BLOCK_SIZE):
        chunk = records[i:i + BLOCK_SIZE]
        raw = ''.join('%s\t%s\n' % (aid, upd) for aid, upd in chunk).encode('utf-8')
        blocks.append((chunk[0][0], zlib.compress(raw, 6), len(raw)))
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open('wb') as f:
        f.write(MAGIC)
        f.write(struct.pack('<I', len(blocks)))
        # 先算 header 长度：8 + 4 + n*(2+keylen+8+4+4)
        header_len = 12 + sum(2 + len(k.encode('utf-8')) + 16 for k, _, _ in blocks)
        off = header_len
        for key, comp, raw_len in blocks:
            kb = key.encode('utf-8')
            f.write(struct.pack('<H', len(kb)))
            f.write(kb)
            f.write(struct.pack('<QII', off, raw_len, len(comp)))
            off += len(comp)
        for _, comp, _ in blocks:
            f.write(comp)
    print(f'done scanned={scanned} kept={kept} reset={reset_hits} blocks={len(blocks)} '
          f'bytes={dst.stat().st_size} elapsed={time.time()-started:.1f}s', flush=True)


if __name__ == '__main__':
    src = sys.argv[1] if len(sys.argv) > 1 else r'E:\xl\Veyra-2.2.4\GameSub\police\police-metadata.sqlite'
    dst = sys.argv[2] if len(sys.argv) > 2 else r'E:\xl\GtaSub\tools\native_assets\police-slim.pack'
    main(src, dst)