# Community spinout: installation, packaging, and Market decommission

## Scope and limitations
These are **new deployment utilities**, not a patch against inspected live application source. The actual Market and Community source trees were not supplied with this request; therefore this archive deliberately does not overwrite `app/main.py`, modify navigation HTML, or remove existing routers. Inspect those source files and test before changing production.

## Install in Community
Copy `setup_indian_family_community_v2.bat` to the Community project root. Copy the supplied `scripts/*.py` files to Community `scripts/`. Keep all Markdown documentation in `docs/`.

## Start
Run `setup_indian_family_community_v2.bat` from the Community root. Options: `--install` (install requirements), `--test` (test then start), `--test-only` (test and exit). Uses `app.community_main:app`, localhost port 8030, and the Community `.venv`. Does not touch Market or overwrite SQLite databases. For GoDaddy, use Passenger/hosting app configuration instead of this Windows BAT file.

## Create a patch (example)
`python scripts/create_scorer_package.py --version scorer-20261019-01 --files app/scorer/router.py`
`python scripts/create_travel_package.py --version travel-20261019-01 --files app/travel/router.py`
`python scripts/create_community_package.py --version community-20261019-01 --files app/community_main.py`

Paths must exist. Package builders reject `.env`, SQLite databases, credentials, logs, backup folders and out-of-scope files. They do not include deletions. The package contains `payload/` files and `patch_manifest.json` with SHA256 checksums.

## Dry-run, deploy, rollback
`python scripts/apply_community_patch.py --project . --zip artifacts/patches/scorer-20261019-01.zip`
After reviewing output and backing up application + SQLite databases:
`python scripts/apply_community_patch.py --project . --zip artifacts/patches/scorer-20261019-01.zip --apply`

Patch applies in place with a backup of each overwritten file under `artifacts/patch_backups/<timestamp>-<version>/`. To roll back: stop the app, copy backed-up files to their original relative paths using `rollback.json`; remove newly created files only after confirming they are not in use. Restart and test. This is not a transactional multi-file deploy: if an apply operation fails, restore from the backup inventory before proceeding.

GoDaddy production: upload the same ZIP to the **Community app's** release directory, use an installed Python interpreter to run the dry-run/apply script against the correct app root, restart Passenger via hosting controls, and test HTTPS endpoints. Ensure `scripts/package_core.py` is installed alongside `apply_community_patch.py`. Never copy development `.env` or DBs into production. Prefer staging/release directory + switch for atomic rollout if hosting supports it.

## Market decommission — controlled sequence
1. Confirm Community production domain and route mappings, independent authentication, DB paths, scheduled jobs, asset paths and HTTPS certificate. Record backups and rollback procedures for both apps.
2. Inventory all Market references: `app/main.py`, router registrations, middleware, mounts, startup/shutdown jobs, templates/static navigation, JS fetches, sitemaps, robots, SEO canonical URLs, health checks, tests, environment variables, requirements, and deployment scripts. Search for `sports`, `travel`, `scorer`, `/api/sports`, `/api/travel`, `/api/scorer`.
3. Disable Market-owned background tasks and writes for migrated services. Do not delete SQLite DBs or historical backups.
4. Remove Market API router registrations and static service mounts only after Community APIs are independently reachable. Preserve Market shopping routes, payment processing and SEO.
5. Replace legacy page routes with HTTP 307 or 308 redirects (307 during testing, 308 only after destination confirmed). Use 307 for development. For production, validate redirect destinations before enabling permanent redirects.
6. Navigation: replace the **Sports** menu label with **Community**; retain **Travel** label. Point both links to the appropriate Community service URLs. Do not rename a route by changing only its menu label.
7. Review browser cookies/session paths, CORS, CSRF, auth and redirect handling. A redirect to a different origin may require logging in again. Never forward tokens in query parameters.
8. Regression-test Market `/`, catalog, basket, checkout, payments, login, admin, SEO; confirm legacy pages redirect; ensure old Market `/api/{sports,travel,scorer}` APIs no longer serve mutable data; verify Community pages and APIs and their independent DBs.
9. Deploy Market route changes only after Community production checks pass. Keep rollback release, logs and old DBs read-only/archived.

## Redirect requirements as supplied
Development: Market `http://localhost:8020/travel` -> `http://localhost:8030/travel`; Market `/sports` -> `http://localhost:8030/sports`.
Production: user wrote Market `https://theindianfamily.shop/travel` -> **same URL** (self-redirect loop if implemented literally); and Market `/sports` -> `https://theindianfamily.shop/travel/community` (not confirmed as a Community app route). Do not enable these as redirects until clarified. Suggested separate Community host is `https://community.theindianfamily.shop/travel` and `https://community.theindianfamily.shop/sports` if DNS/hosting actually support it.

## Scorer legacy URL
No Scorer redirect was specified in this request. Recommend retaining a tested `/scorer` redirect to the new Community Scorer URL while removing Market's Scorer API and worker dependencies only after tests.

## Verification commands (PowerShell)
`Invoke-WebRequest -Uri http://localhost:8020/travel -MaximumRedirection 0 -SkipHttpErrorCheck`
`Invoke-WebRequest -Uri http://localhost:8020/sports -MaximumRedirection 0 -SkipHttpErrorCheck`
`Invoke-WebRequest -Uri http://localhost:8030/travel`
`Invoke-WebRequest -Uri http://localhost:8030/sports`

Use actual HTTP response headers to verify Location and status, and verify login/API calls separately.
