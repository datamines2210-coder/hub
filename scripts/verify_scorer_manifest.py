#!/usr/bin/env python3
"""Read-only Scorer source/target comparison; write evidence only on PASS."""
import argparse
import base64
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile


def digest_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def qident(name):
    return '"' + name.replace('"', '""') + '"'


def canon_value(v):
    if isinstance(v, bytes):
        return ['blob', base64.b64encode(v).decode('ascii')]
    if v is None:
        return ['null', None]
    if isinstance(v, int):
        return ['integer', v]
    if isinstance(v, float):
        return ['real', v.hex()]
    return ['text', v]


def row_hash(row):
    payload = json.dumps([canon_value(v) for v in row], ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()


def snapshot(src, out):
    # Open strictly read-only, so nonexistent source cannot create an empty database.
    with closing(sqlite3.connect(src.as_uri() + '?mode=ro', uri=True, timeout=30)) as source:
        with closing(sqlite3.connect(str(out), timeout=30)) as dest:
            source.backup(dest, pages=256, sleep=0.1)


def inspect(path):
    con = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        integrity = con.execute('PRAGMA integrity_check').fetchall()
        fk = con.execute('PRAGMA foreign_key_check').fetchall()
        schema = con.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name,tbl_name').fetchall()
        pragmas = {key: con.execute('PRAGMA ' + key).fetchone()[0] for key in ('user_version', 'application_id', 'page_size', 'encoding')}
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        counts = {}
        signatures = {}
        for name in names:
            counts[name] = 0
            hashes = Counter()
            for row in con.execute('SELECT * FROM ' + qident(name)):
                counts[name] += 1
                hashes[row_hash(row)] += 1
            signatures[name] = hashes
        return {'integrity': integrity, 'foreign_keys': fk, 'schema': schema, 'pragmas': pragmas, 'counts': counts, 'signatures': signatures}
    finally:
        con.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--market', type=Path, required=True, help='Original Market scorer.db')
    p.add_argument('--community', type=Path, required=True, help='Community scorer.db')
    p.add_argument('--manifest', type=Path, required=True, help='Community data_manifests/scorer.json')
    p.add_argument('--diagnostics', type=Path, help='Optional JSON diagnostic output, even when checks fail')
    p.add_argument('--allow-identical-existing-fk-violations', action='store_true', help='Approve migration fidelity only when source and destination FK violations are identical; does NOT repair FK integrity')
    args = p.parse_args()
    source, target, manifest = (x.expanduser().resolve() for x in (args.market, args.community, args.manifest))
    for path in (source, target):
        if not path.is_file():
            p.error('Database missing: ' + str(path))
    if source == target:
        p.error('Source and destination must differ')
    if manifest.exists():
        p.error('Manifest already exists; preserve it and rerun with a new output path')
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='scorer-verify-') as tmp:
        a, b = Path(tmp) / 'source.db', Path(tmp) / 'target.db'
        snapshot(source, a)
        snapshot(target, b)
        left, right = inspect(a), inspect(b)
        checks = {
            'source_integrity': left['integrity'] == [('ok',)],
            'destination_integrity': right['integrity'] == [('ok',)],
            'source_foreign_keys': not left['foreign_keys'],
            'destination_foreign_keys': not right['foreign_keys'],
            'schema_match': left['schema'] == right['schema'],
            'pragmas_match': left['pragmas'] == right['pragmas'],
            'table_counts_match': left['counts'] == right['counts'],
            'table_contents_match': left['signatures'] == right['signatures'],
        }
        fk_equal = sorted(left['foreign_keys'], key=repr) == sorted(right['foreign_keys'], key=repr)
        fk_exception = (args.allow_identical_existing_fk_violations and fk_equal and bool(left['foreign_keys']))
        fidelity_checks = {k: v for k, v in checks.items() if k not in ('source_foreign_keys', 'destination_foreign_keys')}
        accepted = all(fidelity_checks.values()) and (
            (checks['source_foreign_keys'] and checks['destination_foreign_keys']) or fk_exception
        )
        print('Verification checks:')
        for name, passed in checks.items():
            print('  {}: {}'.format(name, 'PASS' if passed else 'FAIL'))
        for name in sorted(set(left['counts']) | set(right['counts'])):
            equal = left['signatures'].get(name) == right['signatures'].get(name)
            print('  {}: Market={} Community={} {}'.format(name, left['counts'].get(name, 'MISSING'), right['counts'].get(name, 'MISSING'), 'MATCH' if equal else 'DIFFERENT'))
        print('Foreign-key violations: Market={} Community={}'.format(len(left['foreign_keys']), len(right['foreign_keys'])))
        for label, report in (('Market', left), ('Community', right)):
            for table, rowid, parent, fk_index in report['foreign_keys'][:100]:
                print('  {}: table={!r} rowid={!r} parent={!r} fk_index={!r}'.format(label, table, rowid, parent, fk_index))
        if args.diagnostics:
            diagnostics = args.diagnostics.expanduser().resolve()
            if diagnostics == manifest or diagnostics in (source, target):
                p.error('Diagnostics path must differ from databases and manifest')
            diagnostics.parent.mkdir(parents=True, exist_ok=True)
            diagnostic_data = {
                'verification_timestamp_utc': datetime.now(timezone.utc).isoformat(),
                'source': str(source), 'destination': str(target),
                'checks': checks,
                'source_foreign_key_violations': [list(x) for x in left['foreign_keys']],
                'destination_foreign_key_violations': [list(x) for x in right['foreign_keys']],
                'foreign_key_violations_match': fk_equal,
                'migration_fidelity_accepted': accepted,
                'foreign_key_exception_applied': fk_exception,
                'counts': {'source': left['counts'], 'destination': right['counts']},
                'snapshot_sha256': {'source': digest_file(a), 'destination': digest_file(b)},
                'result': 'PASS_WITH_INHERITED_FK_EXCEPTION' if accepted and fk_exception else ('PASS' if accepted else 'FAIL'),
            }
            with open(diagnostics, 'x', encoding='utf-8') as f:
                json.dump(diagnostic_data, f, indent=2, ensure_ascii=False)
                f.write('\n')
            print('Diagnostics written:', diagnostics)
        if not accepted:
            print('RESULT: FAIL — no verified manifest written', file=sys.stderr)
            return 2
        evidence = {
            'service': 'scorer', 'verified': True,
            'verification_type': 'migration_fidelity',
            'foreign_key_integrity': 'pre_existing_violations' if fk_exception else 'passed',
            'source_foreign_key_violations': len(left['foreign_keys']),
            'destination_foreign_key_violations': len(right['foreign_keys']),
            'foreign_key_violations_match': fk_equal,
            'foreign_key_exception_applied': fk_exception,
            'production_cutover_approved': False,
            'verification_timestamp_utc': datetime.now(timezone.utc).isoformat(),
            'source': str(source), 'destination': str(target),
            'sha256': digest_file(b),  # compatibility with sports/travel manifests: destination snapshot
            'source_sha256': digest_file(a), 'destination_sha256': digest_file(b),
            'hash_scope': 'transactionally consistent SQLite backup snapshots, not live file bytes',
            'counts': {k: v for k, v in right['counts'].items() if not k.startswith('sqlite_')},
            'user_version': right['pragmas']['user_version'],
            'checks': checks,
            'migration_fidelity_accepted': accepted,
            'note': 'Point-in-time equivalence; repeat after freezing writes before cutover.',
        }
        # Atomic create without overwriting existing evidence.
        fd, temp_name = tempfile.mkstemp(prefix='.scorer-manifest-', suffix='.tmp', dir=str(manifest.parent))
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(evidence, f, indent=2, ensure_ascii=False)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            if manifest.exists():
                raise FileExistsError(str(manifest))
            os.replace(temp_name, manifest)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        print('RESULT: PASS_WITH_INHERITED_FK_EXCEPTION' if fk_exception else 'RESULT: PASS')
        print('Manifest created:', manifest)
        return 0


if __name__ == '__main__':
    sys.exit(main())
