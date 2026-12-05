# Scorer Migration Manifest — Verification Hot Patch

## Purpose and scope

Generates `data_manifests/scorer.json` **only after a fresh, read-only comparison** of the Market and Community Scorer databases. No application files, databases, or schema are modified. This is **development-only**; production remains HOLD.

## 1. Install in Community

Extract the ZIP, then copy `scripts/verify_scorer_manifest.py` into:

`H:\Home\Personal\AI\chatgrp\indian-family-market-v2\indian-family-community\scripts\verify_scorer_manifest.py`

Run PowerShell:

```powershell
$Parent = 'H:\Home\Personal\AI\chatgrp\indian-family-market-v2'
$Market = Join-Path $Parent 'indian-family-market'
$Community = Join-Path $Parent 'indian-family-community'
$Py = Join-Path $Community '.venv\Scripts\python.exe'
if (-not (Test-Path $Py)) { throw 'Community Python virtual environment not found' }
Set-Location $Community
```

## 2. Preflight (no writes)

```powershell
Test-Path "$Market\scorer_data\scorer.db"
Test-Path "$Community\scorer_data\scorer.db"
Test-Path "$Community\scripts\verify_scorer_manifest.py"
Test-Path "$Community\data_manifests\scorer.json"
```

The first three must be `True`; the last should be `False`. If it is already `True`, preserve it and inspect before deciding whether a new manifest is needed. Never overwrite historical verification evidence.

## 3. Verify and generate

```powershell
& $Py '.\scripts\verify_scorer_manifest.py' `
  --market "$Market\scorer_data\scorer.db" `
  --community "$Community\scorer_data\scorer.db" `
  --manifest "$Community\data_manifests\scorer.json"
if ($LASTEXITCODE -ne 0) { throw 'Scorer verification failed; do not proceed' }
```

A successful run prints `RESULT: PASS` and writes the manifest containing UTC timestamp, SHA256 hashes of **consistent SQLite snapshots**, per-table counts, user_version, and verification checks. Source/destination snapshot hashes may differ despite equivalent records. The verifier compares all table rows as multisets (including internal SQLite tables), schema entries, selected SQLite metadata, integrity, and foreign keys.

## 4. Inspect the result

```powershell
$m = Get-Content "$Community\data_manifests\scorer.json" -Raw | ConvertFrom-Json
$m.verified
$m.verification_timestamp_utc
$m.source_sha256
$m.destination_sha256
$m.counts | Format-List
$m.checks | Format-List
```

`verified` and every `checks` value must be `True`. Do not copy old hashes from chat into the manifest: hashes in the manifest refer to the newly captured snapshots.

## Rollback

This patch changes no database or application code. To undo its effect, **archive the newly generated manifest** rather than deleting it:

```powershell
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
Move-Item "$Community\data_manifests\scorer.json" "$Community\data_manifests\scorer.json.retracted-$Stamp"
```

The verification script itself may be removed after preserving a copy. No database restoration is necessary.

## Limitations / final cutover gate

The comparison is point-in-time. It does **not** establish that the source and destination remain synchronized if either app continues writing. Repeat verification under a controlled write freeze immediately before cutover. This patch does not migrate new records, stop writers, synchronize media, or authorize production deployment.
