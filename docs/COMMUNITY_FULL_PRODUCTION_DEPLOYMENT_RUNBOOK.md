# Indian Family Community — full GoDaddy deployment runbook

## 1. Review of uploaded source (20 October 2026)
- Entrypoint: `app.community_main:app`; routes `/community`, `/travel`, `/scorer`, `/healthz`, and `/sports` (301 redirect).
- Services: `app/sports`, `app/travel`, `app/scorer`, with shared `app/common` and `static` assets.
- Requirements: FastAPI, Uvicorn, a2wsgi, SQLite-backed services and other pinned packages in `requirements.txt`.
- Existing `scripts/create_*_package.py --full` is **module-scoped**, not a complete release builder.
- Uploaded archive contains Windows `.venv`, runtime databases, old patches and archives; never upload these as executable production code.
- The new builder creates a **source release**. It does not automatically deploy, migrate databases, configure SSL, or guarantee GoDaddy hosting compatibility.

## 2. Install the release builder
Extract this toolkit's `scripts/create_full_community_release.py` into the existing project's `scripts` directory. Keep this runbook under `docs/`.

## 3. Preflight on Windows development
Open PowerShell in `H:\Home\Personal\AI\chatgrp\indian-family-market-v2\indian-family-community`.

```powershell
.\setup_indian_family_community_v2.bat --test-only
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -c "from app.community_main import app; print('Community import OK')"
```

Note: import initializes the Community and Travel databases; perform the import in the development environment, not against live production data.

Verify `http://127.0.0.1:8030/healthz`, `/community`, `/travel`, `/scorer`, and the `/sports` redirect.

## 4. Build the complete ZIP

```powershell
python .\scripts\create_full_community_release.py --version 2026.10.20
```

Expected output: `artifacts\releases\indian-family-community-production-2026.10.20.zip`.

Optional test sources: `--include-tests`. Custom output: `--out artifacts\releases\community-release.zip`.

The ZIP contains the app, static assets, scripts, docs, requirements and a `release_manifest.json` with per-file SHA-256 hashes. It excludes `.venv`, databases, credentials, old patches, backups, logs and other archives. It does not contain a copy of production data.

## 5. Inspect the release before deployment

```powershell
python -m zipfile -l .\artifacts\releases\indian-family-community-production-2026.10.20.zip
```

Confirm `app/community_main.py`, `app/sports/`, `app/travel/`, `app/scorer/`, `app/common/`, `static/`, `requirements.txt`, and `release_manifest.json` exist. Confirm `.env`, `*.db`, `.venv`, private keys, and `patches/` are absent.

## 6. GoDaddy production preparation (manual, hosting-plan dependent)
1. Verify that your GoDaddy plan supports a persistent Python application, the required Python version, and WSGI via cPanel/Passenger or another supported runtime. Shared hosting restrictions vary; **do not assume Uvicorn on port 8030 is publicly reachable**.
2. Record the production application directory, Python interpreter, domain/subdomain document root, application startup entrypoint, and environment-variable mechanism.
3. Back up current production application code and all three SQLite databases before touching files. Preserve production uploads, configuration, and secrets.
4. Set production environment values, including `SCORER_DB_PATH`, `TRAVEL_DB_PATH`, and the sports database path after confirming its actual variable in `app/sports/database.py`. Use absolute writable paths outside the public document root.
5. Configure real administrator credentials and a production-safe secret management approach. Review fallback credentials in Travel identity initialization; do not deploy with placeholder defaults.
6. Upload and extract the clean ZIP into a **new versioned release directory**, not directly over the live application.
7. Create a Linux Python virtual environment **on the server**, install `requirements.txt`, and run `python -m pip check`. Confirm dependency compatibility with the hosting Python version.
8. Configure the host's application entrypoint. The FastAPI object is ASGI. If cPanel Passenger requires WSGI, use `a2wsgi.ASGIMiddleware` in a separately reviewed `passenger_wsgi.py`, e.g. `from a2wsgi import ASGIMiddleware; from app.community_main import app; application = ASGIMiddleware(app)`. Confirm your specific GoDaddy Passenger configuration before enabling. Do not blindly overwrite an existing working startup file.
9. Stage a startup and route smoke test; check server logs and file permissions. SQLite directories must be writable by the application process.
10. Switch the configured application root or deployment pointer to the new release and restart using GoDaddy's supported application manager. Preserve existing SSL/DNS configuration.

## 7. Production smoke tests and rollback
- Check HTTPS certificate and `GET /healthz` returns `status: ok`.
- Check `/community`, `/travel` branding, `/scorer`, and `/sports` 301 redirect.
- Check Market navigation goes to `https://theindianfamily.shop/`.
- Check Community creation, Travel content, and Scorer login/permissions using test accounts without corrupting production data.
- Confirm production databases and user uploads are unchanged by code extraction.
- If checks fail, switch back to the prior application release and restart. Restore databases **only if a database change occurred and a separately tested restore is required**; do not overwrite newer production records casually.

## 8. Incremental patches versus full release
Use `create_community_package.py`, `create_travel_package.py`, or `create_scorer_package.py` for scoped code patches. Use `create_full_community_release.py` for the full application. Patch manifest (`patch_manifest.json`) is for the patch installer; the full release uses `release_manifest.json`.

## 9. Known gaps requiring confirmation before production approval
- No live GoDaddy configuration or existing `passenger_wsgi.py` was provided in this source snapshot.
- No production Python version, app-manager setup, database backup verification, or production smoke-test results were provided.
- The builder does not implement automatic database migrations or credential provisioning.
- Full production approval must remain **HOLD** until these checks pass.
