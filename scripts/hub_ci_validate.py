import json
import re
import subprocess
import sys
from pathlib import Path

if sys.version_info[:2] != (3, 11):
    raise SystemExit("Python 3.11 required")

root = Path.cwd()

files = [
    item for item in subprocess.check_output(
        ["git", "ls-files", "-z"]
    ).decode().split("\0")
    if item
]

required = {
    "app/community_main.py",
    "app/scorer/router.py",
    "app/scorer/database.py",
    "app/sports/router.py",
    "app/travel/router.py",
    "passenger_wsgi.py",
    "requirements.txt",
    "static/scorer.html",
    "static/sports.html",
    "static/travel.html",
    ".gitignore",
    ".github/workflows/hub-ci.yml",
    "scripts/hub_ci_validate.py",
    "docs/hub-release-governance.md",
}

blocked_dirs = {
    "scorer_data", "sports_data", "travel_data",
    "backups", "uploads", "__pycache__",
    "artifacts", "payload", "patches", "tmp",
}

blocked_suffixes = (
    ".db", ".sqlite", ".sqlite3", ".pem",
    ".key", ".p12", ".pfx", ".zip", ".tar",
    ".tar.gz", ".tgz", ".pyc", ".log",
)

patterns = {
    "private_key": (
        r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    ),
    "github_token": (
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}"
        r"|github_pat_[A-Za-z0-9_]{20,})\b"
    ),
    "aws_access_key": r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "razorpay_live_key": r"\brzp_live_[A-Za-z0-9]+\b",
}

findings = []
compiled = 0

for name in sorted(required - set(files)):
    findings.append(("missing_file", name))

for name in files:
    path = root / name
    lower = path.name.lower()

    if path.is_symlink() or not path.is_file():
        findings.append(("invalid_file_type", name))
        continue

    if (
        any(p.lower() in blocked_dirs
            for p in path.relative_to(root).parts)
        or lower.endswith(blocked_suffixes)
        or ".sqlite-" in lower
        or ".sqlite3-" in lower
        or ".db-" in lower
        or (lower.startswith(".env")
            and lower != ".env.example")
        or name == "deploy_expenses_readonly.sh"
    ):
        findings.append(("restricted_file", name))
        continue

    data = path.read_bytes()

    if data.startswith(b"SQLite format 3\x00"):
        findings.append(("sqlite_database", name))
        continue

    if path.suffix == ".py":
        compile(data, name, "exec")
        compiled += 1

    if path.suffix == ".json":
        json.loads(data)

    if name == "scripts/hub_ci_validate.py":
        continue

    content = data.decode("utf-8", errors="replace")

    for rule, pattern in patterns.items():
        if re.search(pattern, content):
            findings.append((rule, name))

if findings:
    for rule, name in findings:
        print("FAIL:", rule, name)
    raise SystemExit("Repository validation failed")

print("PASS: Tracked files:", len(files))
print("PASS: Python compilation:", compiled)
print("PASS: JSON validation")
print("PASS: Repository hygiene")
print("PASS: Credential-pattern validation")
