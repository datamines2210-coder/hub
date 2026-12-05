# Consolidated Expenses Hot Patch — 2026-11-10

## Scope
Two replacement files only: `static/scorer.html` and `app/scorer/router.py`. No database migration. Never deploy the original uploaded ZIP (contains database and old release artifacts).

## Before production
1. Deploy to an isolated development instance with a **copy** of the production database.
2. Confirm the active ASGI entry point imports `app.scorer.router` and that ReportLab is installed.
3. Back up both destination files and the production SQLite database before changing anything. Freeze writes briefly during the backup.
4. Check that `GET /api/scorer/expenses/report/export/pdf` and `POST /api/scorer/expenses/records/export/pdf` are registered after restart.
5. Test October 1–31, 2026, including all-page exports, selected rows, checkbox selections, refresh, custom month/year and yearly selector. Test admin authorization and unauthenticated denial.
6. Compare totals and playing days against pre-patch reports. Check on mobile.

## Deploy
Extract the ZIP in a temporary directory, NOT the live application root. Copy only the two files from `payload/` to their matching production paths after backing up originals. Restart the GoDaddy Passenger Python application via cPanel. Force-reload the browser to bypass cached HTML.

## Rollback
Restore the backed-up two files, restart Passenger and recheck Expenses. No schema rollback is necessary. Keep the database backup untouched.

## Notes
The patch adds a PDF endpoint to the active router using the existing PDF implementation in the alternate router, and a new player PDF endpoint that reuses the report calculation. The production site has not been modified by this package.
