# Community packaging fix 1.0.2

Extract this ZIP into the **indian-family-community project root** (not its parent), preserving the `scripts/` folder. Back up your existing scripts first.

## Commands (PowerShell)

```powershell
python .\scripts\create_community_package.py --full --version 1.0.2
python .\scripts\create_community_package.py --from-zip .\community-4.48.10-19-2026.zip --version 1.0.3
python .\scripts\create_community_package.py --files app/community_main.py app/sports/router.py --version 1.0.4
python .\scripts\create_travel_package.py --full --version 1.0.2
python .\scripts\create_scorer_package.py --full --version 1.0.2
```

`--from-zip` selects only files within the requested module scope. It does not apply the ZIP or merge the whole project. A full Community package intentionally excludes Scorer and Travel. Use the separate generators for those modules.

Output: `artifacts/patches/<scope>-<version>.zip` with `payload/` and `patch_manifest.json`.

**Deployment:** Verify manifest hashes, create an offsite backup, dry-run the patch installer, test in development, then deploy the same artifact to GoDaddy. Do not extract directly over production without backup/validation. These generators do not themselves perform deployment.

**Note:** Branding and `/sports` -> `/community` route changes are separate application changes and are not implemented by this packaging fix.
