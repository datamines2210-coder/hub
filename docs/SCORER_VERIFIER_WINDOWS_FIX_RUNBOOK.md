# Scorer verifier Windows cleanup and FK diagnostics hot patch

Development only. Does not modify Market or Community SQLite databases. No schema or record repairs are included.

## Install
1. Back up Community `scripts/verify_scorer_manifest.py`.
2. Replace it with `apply/scripts/verify_scorer_manifest.py` from this ZIP (the `scripts/` directory in the package is the apply payload).
3. Run the following in PowerShell:

```powershell
$Parent = 'H:\Home\Personal\AI\chatgrp\indian-family-market-v2'
$Market = Join-Path $Parent 'indian-family-market'
$Community = Join-Path $Parent 'indian-family-community'
$Py = Join-Path $Community '.venv\Scripts\python.exe'
Set-Location $Community
& $Py -m py_compile '.\scripts\verify_scorer_manifest.py'
& $Py '.\scripts\verify_scorer_manifest.py' `
  --market "$Market\scorer_data\scorer.db" `
  --community "$Community\scorer_data\scorer.db" `
  --manifest "$Community\data_manifests\scorer.json" `
  --diagnostics "$Community\data_manifests\scorer-fk-diagnostics.json"
```

The verifier takes transactionally consistent read-only snapshots, explicitly closes SQLite connections before Windows temporary-directory cleanup, and reports all FK violations in the diagnostics JSON. It prints up to 100 per side on screen. Diagnostics are created with exclusive mode; archive/rename an existing diagnostics file before rerunning. The manifest is created only if integrity, foreign keys, schema, PRAGMAs, counts, and row-content checks all pass. Never change `verified` manually.

## Interpreting the expected outcome
A FAIL with matching FK violations on both sides means migration content parity may be intact, but source data has unresolved referential integrity violations. Do not erase records or disable FK checks to force a pass. Review `source_foreign_key_violations` and `destination_foreign_key_violations` (table, rowid, referenced parent table, foreign-key ID). Identify each referencing row and its expected parent; investigate in a backup and design a data-preserving correction. Re-run after remediation and a write freeze.

## Rollback
Restore the original script from `rollback/scripts/verify_scorer_manifest.py` (or your local backup). Leave all DB files untouched. The diagnostic JSON can be archived; no verified manifest should exist on failure. Do not perform Phase 3 cutover or production deployment until the gate is approved.
