# SPDX-License-Identifier: GPL-3.0-only
"""Apply the v2.1 four-database increment without modifying player components."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from .apply_database_delta import apply_delta, PENDING
from .prepare_resources import READY, check_parents, file_spec, plain, token, verify

META='police-metadata.sqlite'
BANK='police/reset-audio.sqlite'
METADATA_FILES={f'police/{p}{META}' for p in ('', '2026.12.7/', '2026.12.7-delta/')}
RULE_SQL = """CREATE TABLE pursuit_reset_audio(
    asset_id TEXT PRIMARY KEY, event TEXT NOT NULL CHECK(event='suspect_down'),
    review_ref TEXT NOT NULL, statement TEXT NOT NULL, evidence TEXT NOT NULL
)"""


def destination(root, name):
    path = Path(name)
    check_parents(root, path)
    return root/path


def metadata_rules(path, rows, *, write):
    with closing(sqlite3.connect(path.as_uri() + ('?mode=rw' if write else '?mode=ro'), uri=True, timeout=5)) as db:
        with db:
            if write:
                db.execute('BEGIN IMMEDIATE')
            if db.execute('PRAGMA user_version').fetchone() != (3,):
                raise ValueError('警情元数据库版本不兼容；请先装好 2026.12.7 数据库。')
            for row in rows:
                if db.execute('SELECT 1 FROM audio_metadata WHERE asset_id=?', row[:1]).fetchone() is None:
                    raise ValueError(f'当前警情元数据库缺少录音 {row[0]}')
            present = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pursuit_reset_audio'").fetchone()
            if not present and not write:
                return False
            if not present:
                db.execute(RULE_SQL)
                db.executemany('INSERT INTO pursuit_reset_audio VALUES(?,?,?,?,?)', rows)
            actual = db.execute('SELECT asset_id,event,review_ref,statement,evidence '
                                'FROM pursuit_reset_audio ORDER BY asset_id').fetchall()
            if actual != rows:
                raise ValueError('当前警情库已有不同的复位规则，已保留。')
            return True


def lookup(root):
    p=plain(root/'resources.json')
    manifest=json.loads(p.read_text(encoding='utf-8-sig'))
    rows=[x for x in manifest['resources'] if x.get('id')=='police_unified']
    if len(rows)!=1 or rows[0].get('police_metadata') not in METADATA_FILES:
        raise ValueError('请先安装 2026.12.06 或 2026.12.7 的四库。')
    return p,manifest,rows[0]

def apply_v21_database(root, distribution, recipe, request):
    if recipe.get('schema')!=1:
        raise ValueError('不支持的数据库升级包。')
    data=plain(root/'.database-delta-2026.12.7',directory=True)
    raw=plain(data/'delta.json').read_bytes()
    original_token=token(raw)
    if original_token.decode().strip()!=recipe['database']:
        raise ValueError('数据库升级配方校验失败。')
    db=json.loads(raw)
    verify(distribution/'rules.json',recipe['rules'])
    verify(distribution/'reset-audio.sqlite',recipe['bank'])
    rows=[tuple(x) for x in json.loads((distribution/'rules.json').read_text(encoding='utf-8'))]
    if (len(rows)!=34 or len({row[0] for row in rows})!=34 or rows!=sorted(rows)
        or any(len(row)!=5 or row[1]!='suspect_down' for row in rows)):
        raise ValueError('警情复位规则不完整。')
    ready=root/READY
    dst=destination(root,BANK)
    previous_cfg,_,row=lookup(root)
    if row.get('police_reset_audio') not in (None, BANK):
        raise ValueError('现有警情复位音效配置与更新不兼容，已保留。')
    if dst.exists() or dst.is_symlink():
        verify(dst,recipe['bank'])
    try:
        active=destination(root,row['police_metadata'])
        if (root/PENDING/'police'/META).is_file():
            active=destination(root,PENDING+'/police/'+META)
        elif not active.is_file() and (root/PENDING).is_dir():
            active=destination(root,'police/'+META)
        if ready.exists() and plain(ready).read_bytes()==request:
            if row.get('police_reset_audio')==BANK and dst.is_file() and metadata_rules(plain(active),rows,write=False):
                return
        if active.is_file() and file_spec(active)!=db['police_metadata']:
            if metadata_rules(active,rows,write=False):
                db['police_metadata']=file_spec(active)
        # The outer marker only becomes ready after both the data files and
        # pursuit reset rules have been verified and installed.
        apply_delta(root,data,db,original_token)
        cfg,manifest,row=lookup(root)
        database=plain(destination(root,row['police_metadata']))
        have_rules=metadata_rules(database,rows,write=False)
        with TemporaryDirectory(prefix='.v21-db-update-',dir=root) as temp:
            staged=Path(temp)
            if not dst.exists():
                shutil.copyfile(distribution/'reset-audio.sqlite',staged/'bank')
                verify(staged/'bank',recipe['bank'])
            if row.get('police_reset_audio')!=BANK:
                row['police_reset_audio']=BANK
                (staged/'manifest').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            if not have_rules:
                metadata_rules(database,rows,write=True)
            if (staged/'bank').exists():
                (staged/'bank').replace(dst)
            if (staged/'manifest').exists():
                (staged/'manifest').replace(cfg)
            (staged/READY).write_bytes(request)
            (staged/READY).replace(ready)
        print('四库及警情复位数据更新完成。',flush=True)
    except sqlite3.Error as exc:
        raise ValueError(f'警情元数据库更新失败：{exc}') from exc
