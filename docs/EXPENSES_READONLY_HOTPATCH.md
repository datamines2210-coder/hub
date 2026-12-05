# Scorer Expenses Read-only and PDF-default Hot Patch

Source: `15.13_11_nov_2026.zip` root `static/scorer.html` and `app/scorer/router.py`.

## Changes
- Scorer/read-only player accounts can view Expenses, records, reports and PDF exports.
- Expense modification endpoints remain protected by the existing expense_manager dependency.
- Admin and Power User retain existing expense management.
- Hide Add Expense, profile management, remove, and modify actions for read-only users.
- Both export format selectors default to PDF, CSV second.

## Deployment
Upload this archive into the community project root and run `bash deploy_expenses_readonly.sh` from the project root. The script checks SHA256 of BOTH production files against the exact uploaded source before replacement. If either differs, STOP; do not force. It backs up both files and restarts Passenger. Keep the backup path printed by the script for rollback.

## Manual acceptance
Login separately as admin, power-user, scorer, read-only player. Confirm Expenses visibility and filtered records, player report and both PDF/CSV downloads. Confirm only manager roles can add/change/remove expenses; direct write requests for scorer/read-only must return 403. Verify old totals unchanged and Custom/Yearly filters work. Production smoke testing is not performed by this package.

## Rollback
Copy the backed-up `scorer.html` to `static/scorer.html` and `router.py` to `app/scorer/router.py`, then `touch tmp/restart.txt`. Database remains unchanged.
