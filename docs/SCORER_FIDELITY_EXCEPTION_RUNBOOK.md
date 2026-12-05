# Scorer migration fidelity exception hot patch

## Scope
This patch **does not repair** the 44 foreign-key violations inherited from Market. It permits a **migration-fidelity** manifest only if the source and destination are transactionally snapshotted and are identical in integrity, schema, SQLite metadata, table counts, row-content multisets and foreign-key violation tuples. The manifest explicitly records that foreign-key integrity failed and `production_cutover_approved=false`.

## Install (development only)
1. Stop Community and Market write activity for a stable cutover rehearsal; no production action.
2. Back up `indian-family-community/scripts/verify_scorer_manifest.py`.
3. Copy `scripts/verify_scorer_manifest.py` from this ZIP into the Community `scripts` folder.
4. Run from Community PowerShell:

```powershell
$Parent = 'H:\Home\Personal\AI\chatgrp\indian-family-market-v2'
$Market = Join-Path $Parent 'indian-family-market'
$Community = Join-Path $Parent 'indian-family-community'
$Py = Join-Path $Community '.venv\Scripts\python.exe'
Set-Location $Community
& $Py '.\scripts\verify_scorer_manifest.py' `
  --market "$Market\scorer_data\scorer.db" `
  --community "$Community\scorer_data\scorer.db" `
  --manifest "$Community\data_manifests\scorer.json" `
  --diagnostics "$Community\data_manifests\scorer-fk-diagnostics-fidelity.json" `
  --allow-identical-existing-fk-violations
if ($LASTEXITCODE -ne 0) { throw "Scorer migration fidelity verification failed" }
Get-Content "$Community\data_manifests\scorer.json" | ConvertFrom-Json | Select-Object verified,verification_type,foreign_key_integrity,source_foreign_key_violations,destination_foreign_key_violations,foreign_key_violations_match,production_cutover_approved
```

Expected: `RESULT: PASS_WITH_INHERITED_FK_EXCEPTION`; `verified=true`, `foreign_key_integrity=pre_existing_violations`, counts 44/44, match true, and `production_cutover_approved=false`.

## Safeguards
- No database writes or repair attempts.
- Existing manifest cannot be overwritten; if one exists, inspect/archive it before running.
- `--allow-identical-existing-fk-violations` is an explicit opt-in. Default strict behavior still fails on any FK violation.
- Exception only covers violations *identical* in both snapshots. Any difference blocks manifest creation.
- Fix root cause of `team_players` orphan references separately, after backing up data and investigating application logic; do not delete records to force a PASS.
- Repeat a fresh comparison after a write freeze before cutover. Community startup and read-only tests may proceed; production remains HOLD.

## Rollback
Restore the backed-up `scripts/verify_scorer_manifest.py` (or use `rollback/scripts/verify_scorer_manifest.py` from ZIP). Archive generated `data_manifests/scorer.json` rather than silently overwriting it. Neither SQLite database is modified by this patch.
