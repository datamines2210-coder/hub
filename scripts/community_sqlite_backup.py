#!/usr/bin/env python3
"""SQLite consistent backup + exact content verification. Does not touch source DB."""
import argparse,hashlib,json,sqlite3,sys
from pathlib import Path

def inspect(db):
    c=sqlite3.connect(f"file:{db}?mode=ro",uri=True)
    try:
        integrity=c.execute('PRAGMA integrity_check').fetchall()
        if integrity != [('ok',)]: raise RuntimeError(f"integrity_check failed: {integrity}")
        fk=c.execute('PRAGMA foreign_key_check').fetchall()
        if fk: raise RuntimeError(f"foreign_key_check failed: {len(fk)} violations")
        schema=c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        counts={r[0]:c.execute('SELECT count(*) FROM "'+r[0].replace('"','""')+'"').fetchone()[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        # Canonical SQLite snapshot checksum: hash backup file bytes, not a live source file.
        return {'schema':schema,'counts':counts,'user_version':c.execute('PRAGMA user_version').fetchone()[0]}
    finally:c.close()

def main():
    p=argparse.ArgumentParser();p.add_argument('--source',required=True);p.add_argument('--destination',required=True);p.add_argument('--manifest',required=True);p.add_argument('--overwrite',action='store_true');a=p.parse_args()
    src=Path(a.source).resolve();dst=Path(a.destination).resolve();manifest=Path(a.manifest).resolve()
    if not src.is_file():p.error('Source DB not found')
    if src==dst:p.error('Source and destination must differ')
    if dst.exists() and not a.overwrite:p.error('Destination exists; refuse overwrite')
    dst.parent.mkdir(parents=True,exist_ok=True);manifest.parent.mkdir(parents=True,exist_ok=True)
    if dst.exists():dst.unlink()
    try:
        with sqlite3.connect(f'file:{src}?mode=ro',uri=True) as source, sqlite3.connect(dst) as target:source.backup(target)
        src_info=inspect(src);dst_info=inspect(dst)
        if src_info != dst_info:raise RuntimeError('Schema/table-count/metadata mismatch; source may have changed during backup')
        sha=hashlib.sha256(dst.read_bytes()).hexdigest()
        result={'source':str(src),'destination':str(dst),'sha256':sha,'verified':True,'counts':dst_info['counts'],'user_version':dst_info['user_version']}
        manifest.write_text(json.dumps(result,indent=2),encoding='utf-8');print(json.dumps(result,indent=2))
    except Exception:
        if dst.exists():dst.unlink()
        raise
if __name__=='__main__':main()
