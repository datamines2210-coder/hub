#!/usr/bin/env python3
"""Create a clean, complete Community application release from the project root."""
import argparse, hashlib, json, re, zipfile
from pathlib import Path
from datetime import datetime, timezone
SKIP_DIRS={'.venv','.git','__pycache__','node_modules','artifacts','backups','patches','data_manifests','.pytest_cache','.mypy_cache','.ruff_cache','sports_data','travel_data','scorer_data'}
SKIP_NAMES={'.env','.env.local','.env.production','secrets.json','.DS_Store'}
SKIP_SUFFIXES={'.db','.sqlite','.sqlite3','.pem','.key','.p12','.pfx','.pyc','.log','.zip','.bak'}

def main():
 p=argparse.ArgumentParser(description='Build a complete clean production source release')
 p.add_argument('--project',type=Path,default=Path(__file__).resolve().parents[1]);p.add_argument('--version',required=True)
 p.add_argument('--out',type=Path);p.add_argument('--include-tests',action='store_true')
 args=p.parse_args(); root=args.project.resolve(strict=True)
 if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}',args.version):p.error('Invalid version')
 for req in ('app/community_main.py','requirements.txt','static/sports.html','static/travel.html','static/scorer.html'):
  if not (root/req).is_file():p.error('Missing '+req)
 out=(args.out or root/'artifacts'/'releases'/f'indian-family-community-production-{args.version}.zip').resolve()
 if out.exists():p.error('Output already exists: '+str(out))
 out.parent.mkdir(parents=True,exist_ok=True); entries=[]
 with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
  for top in ('app','static','scripts','docs'):
   base=root/top
   if not base.exists():continue
   for file in sorted(base.rglob('*')):
    if not file.is_file():continue
    rel=file.relative_to(root)
    if any(x.lower() in SKIP_DIRS for x in rel.parts):continue
    if file.name.lower() in SKIP_NAMES or file.name.lower().startswith('.env') or file.suffix.lower() in SKIP_SUFFIXES:continue
    if file.is_symlink():raise ValueError('Symlink not permitted: '+str(file))
    data=file.read_bytes(); name=rel.as_posix();z.writestr(name,data)
    entries.append({'path':name,'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)})
  for name in ('requirements.txt',):
   data=(root/name).read_bytes();z.writestr(name,data)
   entries.append({'path':name,'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)})
  if args.include_tests and (root/'tests').exists():
   for f in sorted((root/'tests').rglob('*.py')):
    if any(x.lower() in SKIP_DIRS for x in f.relative_to(root).parts):continue
    name=f.relative_to(root).as_posix();data=f.read_bytes();z.writestr(name,data)
    entries.append({'path':name,'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)})
  manifest={'format':'community-full-release-v1','version':args.version,'created_utc':datetime.now(timezone.utc).isoformat(),'entrypoint':'app.community_main:app','files':entries,'database_included':False}
  z.writestr('release_manifest.json',json.dumps(manifest,indent=2))
 print('CREATED:',out,'\nFILES:',len(entries),'\nSHA256:',hashlib.sha256(out.read_bytes()).hexdigest())
if __name__=='__main__':main()
