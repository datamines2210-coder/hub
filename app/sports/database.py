import os
import sqlite3
import uuid
import time
from pathlib import Path
from app.common.service_identity import init_identity

# Own database file + own env var, isolated from the storefront and every
# other service — mirrors app/scorer/database.py and app/travel/database.py.
BASE = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("SPORTS_DB_PATH", BASE / "sports_data" / "sports.db"))


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init_db():
    with connect() as c:
        init_identity(c, "sports", os.getenv("SPORTS_ADMIN_EMAIL", "sports-admin@example.invalid"), os.getenv("SPORTS_ADMIN_PASSWORD", "ChangeMe-Sports-Admin-123!"))
        c.executescript("""
        CREATE TABLE IF NOT EXISTS sports_communities (
            id TEXT PRIMARY KEY, key TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
            icon TEXT DEFAULT '', tag TEXT DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sports_communities_sort ON sports_communities(sort_order, created_at);
        CREATE TABLE IF NOT EXISTS sports_posts (
            id TEXT PRIMARY KEY, post_type TEXT NOT NULL DEFAULT 'event',
            title TEXT NOT NULL, body TEXT DEFAULT '', icon TEXT DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sports_posts_sort ON sports_posts(sort_order, created_at);
        CREATE TABLE IF NOT EXISTS sports_inquiries (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT DEFAULT '', phone TEXT DEFAULT '',
            sport TEXT DEFAULT '', message TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'new',
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sports_inquiries_created ON sports_inquiries(created_at DESC);
        """)
        # Idempotent addition for existing installations; no database reset.
        if not c.execute("SELECT id FROM sports_communities WHERE key='travel'").fetchone():
            now = _now()
            c.execute("INSERT INTO sports_communities(id,key,name,icon,tag,sort_order,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", (_id('com'), 'travel', 'Travel', '✈️', 'Trips & group adventures', 65, now, now))
        if not c.execute("SELECT id FROM sports_communities LIMIT 1").fetchone():
            _seed_defaults(c)


def _seed_defaults(c):
    # Mirrors the SPORTS array and event/blog cards previously hardcoded in
    # static/sports.html so the public site keeps showing the same content.
    now = _now()
    communities = [
        ("cricket", "Cricket", "🏏", "Nets, coaching clinics, bat & kit fittings", 10),
        ("football", "Football", "⚽", "Academies, boot fittings, five-a-side leagues", 20),
        ("tennis", "Tennis", "🎾", "Racquet stringing, technique clinics", 30),
        ("pickleball", "Pickleball", "🥒", "Beginner meetups, paddle guides", 40),
        ("swimming", "Swimming", "🏊", "Stroke correction, gear and recovery routines", 50),
        ("badminton", "Badminton", "🏸", "Live scoring, rankings, coaching drills", 60),
    ]
    for key, name, icon, tag, sort_order in communities:
        c.execute(
            "INSERT INTO sports_communities(id,key,name,icon,tag,sort_order,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (_id("com"), key, name, icon, tag, sort_order, now, now),
        )
    posts = [
        ("event", "City Badminton Open — Registrations live", "Singles & doubles draws for all skill levels, this weekend.", "🏆", 10),
        ("blog", "5 drills to sharpen your doubles rotation", "Court-tested routines from certified coaches.", "📝", 20),
        ("community", "New pickleball meetup starting near you", "Join beginners and intermediates every Saturday morning.", "🎽", 30),
    ]
    for post_type, title, body, icon, sort_order in posts:
        c.execute(
            "INSERT INTO sports_posts(id,post_type,title,body,icon,sort_order,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (_id("post"), post_type, title, body, icon, sort_order, now, now),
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


def list_communities():
    return rows("SELECT * FROM sports_communities ORDER BY sort_order ASC, created_at ASC")


def get_community(community_id):
    return row("SELECT * FROM sports_communities WHERE id=?", (community_id,))


def create_community(data):
    now = _now()
    cid = _id("com")
    with connect() as c:
        c.execute(
            "INSERT INTO sports_communities(id,key,name,icon,tag,sort_order,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (cid, data["key"].strip().lower(), data["name"].strip(), data.get("icon", "").strip(),
             data.get("tag", "").strip(), int(data.get("sort_order", 0)), now, now),
        )
    return cid


def update_community(community_id, data):
    with connect() as c:
        if not c.execute("SELECT id FROM sports_communities WHERE id=?", (community_id,)).fetchone():
            return False
        c.execute(
            "UPDATE sports_communities SET key=?,name=?,icon=?,tag=?,sort_order=?,updated_at=? WHERE id=?",
            (data["key"].strip().lower(), data["name"].strip(), data.get("icon", "").strip(),
             data.get("tag", "").strip(), int(data.get("sort_order", 0)), _now(), community_id),
        )
    return True


def delete_community(community_id):
    with connect() as c:
        if not c.execute("SELECT id FROM sports_communities WHERE id=?", (community_id,)).fetchone():
            return False
        c.execute("DELETE FROM sports_communities WHERE id=?", (community_id,))
    return True


def list_posts(post_type=None):
    if post_type:
        return rows("SELECT * FROM sports_posts WHERE post_type=? ORDER BY sort_order ASC, created_at ASC", (post_type,))
    return rows("SELECT * FROM sports_posts ORDER BY sort_order ASC, created_at ASC")


def get_post(post_id):
    return row("SELECT * FROM sports_posts WHERE id=?", (post_id,))


def create_post(data):
    now = _now()
    pid = _id("post")
    with connect() as c:
        c.execute(
            "INSERT INTO sports_posts(id,post_type,title,body,icon,sort_order,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (pid, data.get("post_type", "event").strip() or "event", data["title"].strip(),
             data.get("body", "").strip(), data.get("icon", "").strip(), int(data.get("sort_order", 0)), now, now),
        )
    return pid


def update_post(post_id, data):
    with connect() as c:
        if not c.execute("SELECT id FROM sports_posts WHERE id=?", (post_id,)).fetchone():
            return False
        c.execute(
            "UPDATE sports_posts SET post_type=?,title=?,body=?,icon=?,sort_order=?,updated_at=? WHERE id=?",
            (data.get("post_type", "event").strip() or "event", data["title"].strip(),
             data.get("body", "").strip(), data.get("icon", "").strip(), int(data.get("sort_order", 0)), _now(), post_id),
        )
    return True


def delete_post(post_id):
    with connect() as c:
        if not c.execute("SELECT id FROM sports_posts WHERE id=?", (post_id,)).fetchone():
            return False
        c.execute("DELETE FROM sports_posts WHERE id=?", (post_id,))
    return True


def create_inquiry(data):
    now = _now()
    iid = _id("inq")
    with connect() as c:
        c.execute(
            "INSERT INTO sports_inquiries(id,name,email,phone,sport,message,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (iid, data["name"].strip(), data.get("email", "").strip(), data.get("phone", "").strip(),
             data.get("sport", "").strip(), data.get("message", "").strip(), "new", now),
        )
    return iid


def list_inquiries(limit=200):
    limit = max(1, min(int(limit), 2000))
    return rows("SELECT * FROM sports_inquiries ORDER BY created_at DESC LIMIT ?", (limit,))
