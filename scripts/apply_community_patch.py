"""Safe dry-run or application of a Community hot patch with backups."""
import argparse
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile
from package_core import safe_path

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--zip', required=True, type=Path)
    p.add_argument('--project', required=True, type=Path)
    p.add_argument('--apply', action='store_true', help='Otherwise validate and preview only')
    args = p.parse_args()
    root = args.project.resolve(strict=True)
    with ZipFile(args.zip) as z:
        manifest = json.loads(z.read('patch_manifest.json'))
        if manifest.get('format') != 1 or manifest.get('deletions') != []:
            raise ValueError('Unsupported patch format or deletions')
        files = manifest['files']
        planned = []
        for item in files:
            rel = safe_path(item['path']).as_posix()
            target = (root / rel).resolve()
            if not target.is_relative_to(root):
                raise ValueError(f'Path escapes project: {rel}')
            data = z.read('payload/' + rel)
            if hashlib.sha256(data).hexdigest() != item['sha256'] or len(data) != item['bytes']:
                raise ValueError(f'Checksum failure: {rel}')
            planned.append((rel, target, data))
        for rel, target, data in planned:
            print(f'{"UPDATE" if target.exists() else "CREATE"}: {rel} ({len(data)} bytes)')
        if not args.apply:
            print('DRY RUN ONLY. Use --apply after testing and backups.')
            return
        backup = root / 'artifacts' / 'patch_backups' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + manifest['version'])
        if backup.exists():
            raise FileExistsError(backup)
        backup.mkdir(parents=True)
        rollback = []
        for rel, target, data in planned:
            if target.exists():
                dest = backup / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, dest)
            rollback.append({'path': rel, 'existed': target.exists()})
        (backup / 'rollback.json').write_text(json.dumps(rollback, indent=2), encoding='utf-8')
        for rel, target, data in planned:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + '.patch-tmp')
            if temp.exists():
                raise FileExistsError(temp)
            temp.write_bytes(data)
            temp.replace(target)
        print('APPLIED. Backup and rollback inventory:', backup)
        print('Restart and test application manually; no services were restarted.')

if __name__ == '__main__':
    main()
