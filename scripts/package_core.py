"""Safe Community/Travel/Scorer patch builder."""
import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED

BLOCK_DIRS = {'.venv','.git','__pycache__','node_modules','artifacts','backups','data_manifests','patches','.pytest_cache'}
BLOCK_NAMES = {'.env','.env.local','.env.production','secrets.json'}
BLOCK_EXT = {'.db','.sqlite','.sqlite3','.pem','.key','.p12','.pfx','.pyc','.log','.zip'}
SCOPES = {
 'scorer': ('app/scorer/', 'static/scorer', 'tests/test_scorer', 'scripts/scorer'),
 'travel': ('app/travel/', 'static/travel', 'tests/test_travel', 'scripts/travel'),
 'community': ('app/sports/', 'app/common/', 'app/community_main.py', 'static/sports', 'static/community', 'tests/test_sports', 'tests/test_community', 'scripts/community'),
}

def valid(name, scope):
    if not name or '\\' in name or ':' in name or '\x00' in name:
        raise ValueError('Invalid path: '+name)
    p=PurePosixPath(name)
    if p.is_absolute() or any(x in ('','.', '..') for x in p.parts):
        raise ValueError('Unsafe path: '+name)
    if any(x.lower() in BLOCK_DIRS or x.lower().startswith('.env') for x in p.parts) or p.name.lower() in BLOCK_NAMES or p.suffix.lower() in BLOCK_EXT:
        raise ValueError('Protected path: '+name)
    if not any(name==prefix or name.startswith(prefix) for prefix in SCOPES[scope]):
        raise ValueError(f'File outside {scope} scope: {name}')
    return name

def main(scope):
    parser=argparse.ArgumentParser(description=f'Create {scope} package')
    parser.add_argument('--project',type=Path,default=Path(__file__).resolve().parents[1])
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--files',nargs='+',help='Project-relative files (or module directories)')
    mode.add_argument('--full',action='store_true',help='All allowed files in module scope')
    mode.add_argument('--from-zip',type=Path,help='Read module files from existing archive')
    parser.add_argument('--version',required=True)
    parser.add_argument('--out',type=Path)
    args=parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}',args.version):
        parser.error('Invalid version identifier')
    root=args.project.resolve(strict=True)
    items={}
    if args.from_zip:
        with ZipFile(args.from_zip) as src:
            names=[i for i in src.infolist() if not i.is_dir()]
            if len(names)>20000: raise ValueError('Archive contains too many files')
            for info in names:
                name=info.filename.replace('\\','/')
                if name.startswith('payload/'):
                    name=name[8:]
                elif name.startswith('indian-family-community/'):
                    name=name[len('indian-family-community/'):]
                # Ignore unrelated files, but reject unsafe archive paths before filtering.
                p=PurePosixPath(name)
                if p.is_absolute() or '..' in p.parts or ':' in name or '\x00' in name: raise ValueError('Unsafe ZIP entry: '+name)
                try: valid(name,scope)
                except ValueError: continue
                if name in items: raise ValueError('Duplicate archive entry: '+name)
                if info.file_size>25_000_000: raise ValueError('Oversized file: '+name)
                data=src.read(info)
                if len(data)!=info.file_size: raise ValueError('Archive size mismatch')
                items[name]=data
    else:
        candidates=[]
        if args.full:
            candidates=(p for p in root.rglob('*') if p.is_file() and not any(x.lower() in BLOCK_DIRS for x in p.relative_to(root).parts))
        else:
            for name in args.files:
                name=name.replace('\\','/')
                valid(name,scope)
                p=root/name
                if not p.exists(): raise FileNotFoundError(p)
                candidates.extend(p.rglob('*') if p.is_dir() else [p])
        for p in candidates:
            if not p.is_file(): continue
            if not p.resolve().is_relative_to(root): raise ValueError('Symlink escapes project: '+str(p))
            name=p.relative_to(root).as_posix()
            try: valid(name,scope)
            except ValueError:
                if args.full or p.is_dir(): continue
                raise
            if name in items: raise ValueError('Duplicate file: '+name)
            items[name]=p.read_bytes()
    if not items: raise ValueError('No allowed module files found')
    out=(args.out or root/'artifacts'/'patches'/f'{scope}-{args.version}.zip').resolve()
    if out.exists(): raise FileExistsError(out)
    out.parent.mkdir(parents=True,exist_ok=True)
    entries=[]
    with ZipFile(out,'w',ZIP_DEFLATED) as z:
        for name,data in sorted(items.items()):
            z.writestr('payload/'+name,data)
            entries.append({'path':name,'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)})
        z.writestr('patch_manifest.json',json.dumps({'format':1,'scope':scope,'version':args.version,'created_utc':datetime.now(timezone.utc).isoformat(),'files':entries,'deletions':[]},indent=2))
    print(f'CREATED: {out}\nFILES: {len(entries)}')
    print('No database, secrets, or deletion operations included.')

if __name__=='__main__':
    raise SystemExit('Run a create_*_package.py entrypoint instead')
