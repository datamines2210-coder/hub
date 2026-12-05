import os
import sqlite3
import uuid
import time
from pathlib import Path
from app.common.service_identity import init_identity

# Own database file + own env var, isolated from the storefront (app/db.py)
# and every other service — mirrors the Scorer service pattern in
# app/scorer/database.py so this service can be independently backed up,
# migrated to MySQL, or spun off without touching any other service's data.
BASE = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("TRAVEL_DB_PATH", BASE / "travel_data" / "travel.db"))


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init_db():
    with connect() as c:
        init_identity(c, "travel", os.getenv("TRAVEL_ADMIN_EMAIL", "travel-admin@example.invalid"), os.getenv("TRAVEL_ADMIN_PASSWORD", "ChangeMe-Travel-Admin-123!"))
        c.executescript("""
        CREATE TABLE IF NOT EXISTS travel_packages (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'Package',
            description TEXT DEFAULT '', price_note TEXT DEFAULT '', duration TEXT DEFAULT '',
            icon TEXT DEFAULT '', featured INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_travel_packages_sort ON travel_packages(sort_order, created_at);
        CREATE TABLE IF NOT EXISTS travel_inquiries (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT DEFAULT '', phone TEXT DEFAULT '',
            package_id TEXT DEFAULT '', message TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'new',
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_travel_inquiries_created ON travel_inquiries(created_at DESC);
        """)
        if not c.execute("SELECT id FROM travel_packages LIMIT 1").fetchone():
            _seed_defaults(c)


def _seed_defaults(c):
    # Mirrors the packages previously hardcoded in static/travel.html so the
    # public site keeps showing the same content once it reads from this DB.
    now = _now()
    defaults = [
        ("Weekend Getaways", "Package", "Short, easy escapes near home for when a change of scene is all you need.", "", "2-3 days", "🧳", 1, 10),
        ("Holiday Packages", "Package", "Thoughtfully planned escapes with the important details already handled.", "", "5-7 days", "🌍", 1, 20),
        ("Custom Itineraries", "Package", "Stay somewhere that fits your pace, preferences, and destination.", "", "Flexible", "🗺️", 0, 30),
    ]
    for title, category, description, price_note, duration, icon, featured, sort_order in defaults:
        c.execute(
            "INSERT INTO travel_packages(id,title,category,description,price_note,duration,icon,featured,sort_order,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (_id("pkg"), title, category, description, price_note, duration, icon, featured, sort_order, now, now),
        )


def _id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _now():
    return int(time.time())


def rows(sql, params=()):
    with connect() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def row(sql, params=()):
    with connect() as c:
        r = c.execute(sql, params).fetchone()
        return dict(r) if r else None


def list_packages():
    return rows("SELECT * FROM travel_packages ORDER BY sort_order ASC, created_at ASC")


def get_package(package_id):
    return row("SELECT * FROM travel_packages WHERE id=?", (package_id,))


def create_package(data):
    now = _now()
    pid = _id("pkg")
    with connect() as c:
        c.execute(
            "INSERT INTO travel_packages(id,title,category,description,price_note,duration,icon,featured,sort_order,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pid, data["title"].strip(), data.get("category", "Package").strip() or "Package",
             data.get("description", "").strip(), data.get("price_note", "").strip(),
             data.get("duration", "").strip(), data.get("icon", "").strip(),
             int(bool(data.get("featured", False))), int(data.get("sort_order", 0)), now, now),
        )
    return pid


def update_package(package_id, data):
    with connect() as c:
        if not c.execute("SELECT id FROM travel_packages WHERE id=?", (package_id,)).fetchone():
            return False
        c.execute(
            "UPDATE travel_packages SET title=?,category=?,description=?,price_note=?,duration=?,icon=?,featured=?,sort_order=?,updated_at=? WHERE id=?",
            (data["title"].strip(), data.get("category", "Package").strip() or "Package",
             data.get("description", "").strip(), data.get("price_note", "").strip(),
             data.get("duration", "").strip(), data.get("icon", "").strip(),
             int(bool(data.get("featured", False))), int(data.get("sort_order", 0)), _now(), package_id),
        )
    return True


def delete_package(package_id):
    with connect() as c:
        if not c.execute("SELECT id FROM travel_packages WHERE id=?", (package_id,)).fetchone():
            return False
        c.execute("DELETE FROM travel_packages WHERE id=?", (package_id,))
    return True


def create_inquiry(data):
    now = _now()
    iid = _id("inq")
    with connect() as c:
        c.execute(
            "INSERT INTO travel_inquiries(id,name,email,phone,package_id,message,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (iid, data["name"].strip(), data.get("email", "").strip(), data.get("phone", "").strip(),
             data.get("package_id", "").strip(), data.get("message", "").strip(), "new", now),
        )
    return iid


def list_inquiries(limit=200):
    limit = max(1, min(int(limit), 2000))
    return rows("SELECT * FROM travel_inquiries ORDER BY created_at DESC LIMIT ?", (limit,))
