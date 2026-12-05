# Community v2 startup fix 1.0.7

Extract this ZIP at the project root, retaining `scripts/community_server_control.ps1` and replacing `setup_indian_family_community_v2.bat`.

- `setup_indian_family_community_v2.bat` or `--start`: validate dependencies, import app, start only if port 8030 is free.
- `--stop`: stop matching Community Uvicorn process trees from this project's `.venv`; verify port 8030 is free.
- `--restart`: stop, verify, then start.
- `--install`, `--test`, `--test-only`: retained.

A port held by an unrelated process is **never forcibly freed**. If port 8030 is held by an unknown process, inspect it manually with `Get-NetTCPConnection -LocalPort 8030 -State Listen` and `Get-CimInstance Win32_Process` before taking action.

This patch has not been runtime-tested on Windows. Back up the original batch file first.
