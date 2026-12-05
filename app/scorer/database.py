import os
import sqlite3
import time
import threading
import uuid
from pathlib import Path
from app.common.security import hash_password

BASE = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("SCORER_DB_PATH", BASE / "scorer_data" / "scorer.db"))


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init_db():
    with connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS players (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT DEFAULT '', username TEXT DEFAULT '', password_hash TEXT DEFAULT '', must_change_password INTEGER NOT NULL DEFAULT 1, blocked INTEGER NOT NULL DEFAULT 0, role TEXT NOT NULL DEFAULT 'scorer',
            phone TEXT DEFAULT '', club TEXT DEFAULT '', skill_level TEXT NOT NULL DEFAULT 'Intermediate', notes TEXT DEFAULT '', album_id TEXT DEFAULT '', profile_image TEXT DEFAULT '',
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS expense_config (
            key TEXT PRIMARY KEY, value REAL NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS expense_sessions (
            id TEXT PRIMARY KEY, expense_date TEXT NOT NULL, court_count REAL NOT NULL DEFAULT 0,
            court_hours REAL NOT NULL DEFAULT 0, shuttle_count REAL NOT NULL DEFAULT 0,
            court_rate REAL NOT NULL, shuttle_rate REAL NOT NULL, notes TEXT DEFAULT '',
            created_by TEXT NOT NULL, created_at INTEGER NOT NULL, updated_by TEXT NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS expense_participants (
            session_id TEXT NOT NULL, player_id TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'match',
            court_share REAL NOT NULL DEFAULT 0, shuttle_share REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(session_id,player_id),
            FOREIGN KEY(session_id) REFERENCES expense_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY(player_id) REFERENCES players(id) ON DELETE RESTRICT
        );
        CREATE TABLE IF NOT EXISTS expense_ledger (
            id TEXT PRIMARY KEY, player_id TEXT NOT NULL, entry_date TEXT NOT NULL,
            entry_type TEXT NOT NULL, amount REAL NOT NULL, notes TEXT DEFAULT '',
            created_by TEXT NOT NULL, created_at INTEGER NOT NULL, updated_by TEXT NOT NULL, updated_at INTEGER NOT NULL,
            FOREIGN KEY(player_id) REFERENCES players(id) ON DELETE RESTRICT
        );
        CREATE TABLE IF NOT EXISTS expense_audit (
            id TEXT PRIMARY KEY, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            action TEXT NOT NULL, actor_id TEXT NOT NULL, before_json TEXT DEFAULT '',
            after_json TEXT DEFAULT '', created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS expense_items (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, unit TEXT NOT NULL DEFAULT 'each',
            rate REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
            system_key TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS expense_session_items (
            session_id TEXT NOT NULL, item_id TEXT NOT NULL, item_name TEXT NOT NULL,
            unit TEXT NOT NULL, quantity REAL NOT NULL DEFAULT 0, rate REAL NOT NULL DEFAULT 0,
            total REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(session_id,item_id),
            FOREIGN KEY(session_id) REFERENCES expense_sessions(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS expense_jobs (
            id TEXT PRIMARY KEY, job_type TEXT NOT NULL, period TEXT NOT NULL,
            start_date TEXT NOT NULL, end_date TEXT NOT NULL, trigger_type TEXT NOT NULL,
            status TEXT NOT NULL, records INTEGER NOT NULL DEFAULT 0,
            warnings INTEGER NOT NULL DEFAULT 0, details TEXT DEFAULT '',
            started_at INTEGER NOT NULL, completed_at INTEGER DEFAULT NULL, progress INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_expense_jobs_started ON expense_jobs(started_at DESC);
        CREATE INDEX IF NOT EXISTS idx_expense_sessions_date ON expense_sessions(expense_date);
        CREATE INDEX IF NOT EXISTS idx_expense_ledger_player_date ON expense_ledger(player_id,entry_date);
        CREATE TABLE IF NOT EXISTS teams (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, captain_player_id TEXT DEFAULT '',
            notes TEXT DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS team_players (
            team_id TEXT NOT NULL, player_id TEXT NOT NULL,
            PRIMARY KEY(team_id, player_id),
            FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE CASCADE,
            FOREIGN KEY(player_id) REFERENCES players(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS matches (
            id TEXT PRIMARY KEY, match_type TEXT NOT NULL, best_of INTEGER NOT NULL DEFAULT 3,
            status TEXT NOT NULL DEFAULT 'live', team_a_id TEXT DEFAULT '',
            team_b_id TEXT DEFAULT '', player_a1_id TEXT DEFAULT '', player_a2_id TEXT DEFAULT '',
            player_b1_id TEXT DEFAULT '', player_b2_id TEXT DEFAULT '',
            winner_side TEXT DEFAULT '', started_at INTEGER NOT NULL, ended_at INTEGER DEFAULT NULL,
            current_game INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL,
            match_note TEXT DEFAULT '', scheduled_start_at INTEGER DEFAULT NULL, scheduled_end_at INTEGER DEFAULT NULL, schedule_batch_id TEXT DEFAULT '', schedule_sequence INTEGER NOT NULL DEFAULT 0, scoring_lock_player_id TEXT DEFAULT '', scoring_lock_token TEXT DEFAULT '', scoring_lock_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS games (
            id TEXT PRIMARY KEY, match_id TEXT NOT NULL, game_no INTEGER NOT NULL,
            score_a INTEGER NOT NULL DEFAULT 0, score_b INTEGER NOT NULL DEFAULT 0,
            winner_side TEXT DEFAULT '', started_at INTEGER NOT NULL, ended_at INTEGER DEFAULT NULL,
            UNIQUE(match_id, game_no),
            FOREIGN KEY(match_id) REFERENCES matches(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS point_events (
            id TEXT PRIMARY KEY, match_id TEXT NOT NULL, game_id TEXT NOT NULL,
            sequence_no INTEGER NOT NULL, scoring_side TEXT NOT NULL,
            event_type TEXT NOT NULL DEFAULT 'point', error_type TEXT DEFAULT '',
            player_id TEXT DEFAULT '', opponent_player_id TEXT DEFAULT '', error_count INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL,
            FOREIGN KEY(match_id) REFERENCES matches(id) ON DELETE CASCADE,
            FOREIGN KEY(game_id) REFERENCES games(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS scorer_client_events (
            client_event_id TEXT PRIMARY KEY,
            match_id TEXT NOT NULL,
            operation TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            result_json TEXT DEFAULT '',
            created_at INTEGER NOT NULL,
            completed_at INTEGER DEFAULT NULL,
            FOREIGN KEY(match_id) REFERENCES matches(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_scorer_client_events_match ON scorer_client_events(match_id, created_at);
        CREATE TABLE IF NOT EXISTS match_player_stats (
            match_id TEXT NOT NULL, player_id TEXT NOT NULL,
            points INTEGER NOT NULL DEFAULT 0, unforced_errors INTEGER NOT NULL DEFAULT 0,
            service_faults INTEGER NOT NULL DEFAULT 0, service_returns INTEGER NOT NULL DEFAULT 0, forced_errors INTEGER NOT NULL DEFAULT 0,
            manual_override INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(match_id, player_id),
            FOREIGN KEY(match_id) REFERENCES matches(id) ON DELETE CASCADE,
            FOREIGN KEY(player_id) REFERENCES players(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS album (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'Winners',
            caption TEXT DEFAULT '', image TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_scorer_album_created ON album(created_at DESC);
        CREATE TABLE IF NOT EXISTS scorer_sessions (
            token TEXT PRIMARY KEY, player_id TEXT NOT NULL, role TEXT NOT NULL,
            expires_at INTEGER NOT NULL, created_at INTEGER NOT NULL,
            last_activity_at INTEGER NOT NULL DEFAULT 0, logged_out_at INTEGER DEFAULT NULL,
            ip_address TEXT DEFAULT '', user_agent TEXT DEFAULT '',
            FOREIGN KEY(player_id) REFERENCES players(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS scorer_auth_logs (
            id TEXT PRIMARY KEY, occurred_at INTEGER NOT NULL, event_type TEXT NOT NULL,
            success INTEGER NOT NULL DEFAULT 1, player_id TEXT DEFAULT '', identity TEXT DEFAULT '',
            session_token TEXT DEFAULT '', ip_address TEXT DEFAULT '', user_agent TEXT DEFAULT '',
            details TEXT DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_scorer_sessions_player ON scorer_sessions(player_id);
        CREATE INDEX IF NOT EXISTS idx_scorer_auth_logs_occurred ON scorer_auth_logs(occurred_at);
        CREATE INDEX IF NOT EXISTS idx_scorer_auth_logs_type ON scorer_auth_logs(event_type);
        DELETE FROM scorer_auth_logs WHERE event_type NOT IN ('login_success','login_failed','logout','session_idle_timeout');
        CREATE INDEX IF NOT EXISTS idx_scorer_matches_status ON matches(status);
        CREATE INDEX IF NOT EXISTS idx_scorer_matches_started ON matches(started_at);
        CREATE INDEX IF NOT EXISTS idx_scorer_events_match ON point_events(match_id, game_id, sequence_no);
        CREATE INDEX IF NOT EXISTS idx_scorer_events_player ON point_events(player_id, created_at);
        """)
        now=_now()
        c.execute("INSERT OR IGNORE INTO expense_config(key,value,updated_at) VALUES('court_rate_hour',300.0,?)",(now,))
        c.execute("INSERT OR IGNORE INTO expense_config(key,value,updated_at) VALUES('shuttle_rate',200.0,?)",(now,))
        c.execute("INSERT OR IGNORE INTO expense_items(id,name,unit,rate,active,system_key,created_at,updated_at) VALUES('court','Court','hour',300,1,'court',?,?)",(now,now))
        c.execute("INSERT OR IGNORE INTO expense_items(id,name,unit,rate,active,system_key,created_at,updated_at) VALUES('shuttle','Shuttle','each',200,1,'shuttle',?,?)",(now,now))
        c.execute("INSERT OR IGNORE INTO expense_items(id,name,unit,rate,active,system_key,created_at,updated_at) VALUES('drinks','Drinks','each',0,1,'',?,?)",(now,now))
        c.execute("INSERT OR IGNORE INTO expense_items(id,name,unit,rate,active,system_key,created_at,updated_at) VALUES('fruits','Fruits','fixed',0,1,'',?,?)",(now,now))
        event_columns={x[1] for x in c.execute("PRAGMA table_info(point_events)").fetchall()}
        if "error_count" not in event_columns:
            c.execute("ALTER TABLE point_events ADD COLUMN error_count INTEGER NOT NULL DEFAULT 1")
        if "progress" not in {x[1] for x in c.execute("PRAGMA table_info(expense_jobs)").fetchall()}:
            c.execute("ALTER TABLE expense_jobs ADD COLUMN progress INTEGER NOT NULL DEFAULT 0")
        match_columns={x[1] for x in c.execute("PRAGMA table_info(matches)").fetchall()}
        for col, ddl in [("match_note", "ALTER TABLE matches ADD COLUMN match_note TEXT DEFAULT ''"),
                         ("scheduled_start_at", "ALTER TABLE matches ADD COLUMN scheduled_start_at INTEGER DEFAULT NULL"),
                         ("scheduled_end_at", "ALTER TABLE matches ADD COLUMN scheduled_end_at INTEGER DEFAULT NULL"),
                         ("schedule_batch_id", "ALTER TABLE matches ADD COLUMN schedule_batch_id TEXT DEFAULT ''"),
                         ("schedule_sequence", "ALTER TABLE matches ADD COLUMN schedule_sequence INTEGER NOT NULL DEFAULT 0"),
                         ("scoring_lock_player_id", "ALTER TABLE matches ADD COLUMN scoring_lock_player_id TEXT DEFAULT ''"),
                         ("scoring_lock_token", "ALTER TABLE matches ADD COLUMN scoring_lock_token TEXT DEFAULT ''"),
                         ("scoring_lock_at", "ALTER TABLE matches ADD COLUMN scoring_lock_at INTEGER NOT NULL DEFAULT 0")]:
            if col not in match_columns:
                c.execute(ddl)
        session_columns={x[1] for x in c.execute("PRAGMA table_info(scorer_sessions)").fetchall()}
        for col, ddl in [("last_activity_at", "ALTER TABLE scorer_sessions ADD COLUMN last_activity_at INTEGER NOT NULL DEFAULT 0"),
                         ("logged_out_at", "ALTER TABLE scorer_sessions ADD COLUMN logged_out_at INTEGER DEFAULT NULL"),
                         ("ip_address", "ALTER TABLE scorer_sessions ADD COLUMN ip_address TEXT DEFAULT ''"),
                         ("user_agent", "ALTER TABLE scorer_sessions ADD COLUMN user_agent TEXT DEFAULT ''")]:
            if col not in session_columns:
                c.execute(ddl)
        c.execute("UPDATE scorer_sessions SET last_activity_at=created_at WHERE last_activity_at=0")
        c.execute("CREATE INDEX IF NOT EXISTS idx_scorer_sessions_activity ON scorer_sessions(last_activity_at)")
        c.execute("""CREATE TABLE IF NOT EXISTS performance_benchmarks (
          rank_no INTEGER PRIMARY KEY, level TEXT NOT NULL UNIQUE, expected_score REAL NOT NULL DEFAULT 100,
          sf_min REAL NOT NULL, sf_max REAL NOT NULL, sre_min REAL NOT NULL, sre_max REAL NOT NULL,
          err_min REAL NOT NULL, err_max REAL NOT NULL, wp_min REAL NOT NULL, wp_max REAL NOT NULL, updated_at INTEGER NOT NULL)""")
        if c.execute("SELECT COUNT(*) FROM performance_benchmarks").fetchone()[0] == 0:
            now=int(time.time())
            c.executemany("""INSERT INTO performance_benchmarks
            (rank_no,level,expected_score,sf_min,sf_max,sre_min,sre_max,err_min,err_max,wp_min,wp_max,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",[
              (1,"Advanced",100,0,1,0,1,0,2,6,8,now),(2,"Intermediate++",100,2,3,2,3,3,4,4,6,now),
              (3,"Intermediate",100,3,4,3,4,5,8,3,4,now),(4,"Beginner",100,5,6,5,6,7,10,1,3,now)])


        stat_columns={x[1] for x in c.execute("PRAGMA table_info(match_player_stats)").fetchall()}
        if "service_returns" not in stat_columns:
            c.execute("ALTER TABLE match_player_stats ADD COLUMN service_returns INTEGER NOT NULL DEFAULT 0")
        if "manual_override" not in stat_columns:
            c.execute("ALTER TABLE match_player_stats ADD COLUMN manual_override INTEGER NOT NULL DEFAULT 0")
        expense_session_columns={x[1] for x in c.execute("PRAGMA table_info(expense_sessions)").fetchall()}
        for col, ddl in [
            ("voided", "ALTER TABLE expense_sessions ADD COLUMN voided INTEGER NOT NULL DEFAULT 0"),
            ("voided_by", "ALTER TABLE expense_sessions ADD COLUMN voided_by TEXT DEFAULT ''"),
            ("voided_at", "ALTER TABLE expense_sessions ADD COLUMN voided_at INTEGER DEFAULT NULL"),
            ("void_reason", "ALTER TABLE expense_sessions ADD COLUMN void_reason TEXT DEFAULT ''"),
            ("idempotency_key", "ALTER TABLE expense_sessions ADD COLUMN idempotency_key TEXT DEFAULT ''"),
            ("source_match_ids", "ALTER TABLE expense_sessions ADD COLUMN source_match_ids TEXT DEFAULT '[]'"),
            ("generation_mode", "ALTER TABLE expense_sessions ADD COLUMN generation_mode TEXT DEFAULT 'manual'"),
            ("job_id", "ALTER TABLE expense_sessions ADD COLUMN job_id TEXT DEFAULT ''"),
            ("window_start", "ALTER TABLE expense_sessions ADD COLUMN window_start INTEGER DEFAULT NULL"),
            ("window_end", "ALTER TABLE expense_sessions ADD COLUMN window_end INTEGER DEFAULT NULL"),
            ("status", "ALTER TABLE expense_sessions ADD COLUMN status TEXT DEFAULT 'success'"),
            ("warning_text", "ALTER TABLE expense_sessions ADD COLUMN warning_text TEXT DEFAULT ''"),
            ("override_total", "ALTER TABLE expense_sessions ADD COLUMN override_total REAL DEFAULT NULL"),
            ("override_reason", "ALTER TABLE expense_sessions ADD COLUMN override_reason TEXT DEFAULT ''")
        ]:
            if col not in expense_session_columns: c.execute(ddl)
        expense_participant_columns={x[1] for x in c.execute("PRAGMA table_info(expense_participants)").fetchall()}
        if "adjustment_share" not in expense_participant_columns:
            c.execute("ALTER TABLE expense_participants ADD COLUMN adjustment_share REAL NOT NULL DEFAULT 0")
        expense_ledger_columns={x[1] for x in c.execute("PRAGMA table_info(expense_ledger)").fetchall()}
        for col, ddl in [
            ("settlement_start", "ALTER TABLE expense_ledger ADD COLUMN settlement_start TEXT NOT NULL DEFAULT ''"),
            ("settlement_end", "ALTER TABLE expense_ledger ADD COLUMN settlement_end TEXT NOT NULL DEFAULT ''"),
            ("voided", "ALTER TABLE expense_ledger ADD COLUMN voided INTEGER NOT NULL DEFAULT 0"),
            ("voided_by", "ALTER TABLE expense_ledger ADD COLUMN voided_by TEXT DEFAULT ''"),
            ("voided_at", "ALTER TABLE expense_ledger ADD COLUMN voided_at INTEGER DEFAULT NULL"),
            ("void_reason", "ALTER TABLE expense_ledger ADD COLUMN void_reason TEXT DEFAULT ''")
        ]:
            if col not in expense_ledger_columns: c.execute(ddl)
        c.execute("CREATE INDEX IF NOT EXISTS idx_expense_sessions_active_date ON expense_sessions(voided,expense_date)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_expense_ledger_active_player_date ON expense_ledger(voided,player_id,entry_date)")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_expense_session_idempotency ON expense_sessions(idempotency_key) WHERE idempotency_key<>''")
        player_columns={x[1] for x in c.execute("PRAGMA table_info(players)").fetchall()}
        migrations = [
            ("username", "ALTER TABLE players ADD COLUMN username TEXT DEFAULT ''"),
            ("password_hash", "ALTER TABLE players ADD COLUMN password_hash TEXT DEFAULT ''"),
            ("must_change_password", "ALTER TABLE players ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 1"),
            ("blocked", "ALTER TABLE players ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0"),
            ("role", "ALTER TABLE players ADD COLUMN role TEXT NOT NULL DEFAULT 'scorer'"),
            ("skill_level", "ALTER TABLE players ADD COLUMN skill_level TEXT NOT NULL DEFAULT 'Intermediate'"),
            ("album_id", "ALTER TABLE players ADD COLUMN album_id TEXT DEFAULT ''"),
            ("profile_image", "ALTER TABLE players ADD COLUMN profile_image TEXT DEFAULT ''"),
        ]
        for col, ddl in migrations:
            if col not in player_columns:
                c.execute(ddl)
        c.execute("UPDATE players SET username=lower(trim(substr(name,1,instr(name || ' ',' ')-1))) WHERE coalesce(username,'')=''")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_scorer_players_username ON players(username)")
        now = _now()
        admin_email=os.getenv('SCORER_ADMIN_EMAIL','scorer-admin@example.invalid').strip().lower()
        admin_password=os.getenv('SCORER_ADMIN_PASSWORD','ChangeMe-Scorer-Admin-123!')
        c.execute("""INSERT OR IGNORE INTO players(id,name,email,username,password_hash,must_change_password,blocked,role,phone,club,skill_level,notes,album_id,profile_image,created_at,updated_at) VALUES('__scorer_admin__','Scorer Administrator',?,'__scorer_admin__',?,0,0,'admin','','','Intermediate','','','',?,?)""", (admin_email,hash_password(admin_password),now,now))
        admin=c.execute("SELECT password_hash,email FROM players WHERE id='__scorer_admin__'").fetchone()
        if admin and not (admin['password_hash'] or ''):
            c.execute("UPDATE players SET email=?,password_hash=?,updated_at=? WHERE id='__scorer_admin__'",(admin_email,hash_password(admin_password),now))


def create_album_item(data):
    now=_now(); aid=_id("alb")
    with connect() as c:
        c.execute("INSERT INTO album(id,title,category,caption,image,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                  (aid,data["title"].strip(),data.get("category","Winners").strip() or "Winners",
                   data.get("caption","").strip(),data["image"],now,now))
    return aid

def update_album_item(aid,data):
    with connect() as c:
        if not c.execute("SELECT id FROM album WHERE id=?", (aid,)).fetchone():
            return False
        c.execute("UPDATE album SET title=?,category=?,caption=?,image=?,updated_at=? WHERE id=?",
                  (data["title"].strip(),data.get("category","Winners").strip() or "Winners",
                   data.get("caption","").strip(),data["image"],_now(),aid))
    return True

def delete_album_item(aid):
    with connect() as c:
        if not c.execute("SELECT id FROM album WHERE id=?", (aid,)).fetchone():
            return False
        c.execute("UPDATE players SET album_id='' WHERE album_id=?", (aid,))
        c.execute("DELETE FROM album WHERE id=?", (aid,))
    return True

LOG_RETENTION_DAYS = 60
SESSION_IDLE_SECONDS = 4 * 60 * 60
_RETENTION_LAST_RUN = 0
_RETENTION_JOB_STARTED = False

def _log_id():
    return f"log_{uuid.uuid4().hex[:16]}"

def log_auth_event(event_type, success=True, player_id="", identity="", session_token="", ip_address="", user_agent="", details="", occurred_at=None):
    with connect() as c:
        c.execute("INSERT INTO scorer_auth_logs(id,occurred_at,event_type,success,player_id,identity,session_token,ip_address,user_agent,details) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (_log_id(), int(occurred_at or time.time()), event_type, int(bool(success)), player_id or "", identity or "", session_token or "", ip_address or "", user_agent or "", details or ""))

def cleanup_old_logs(now=None):
    cutoff=int(now or time.time()) - LOG_RETENTION_DAYS * 86400
    with connect() as c:
        deleted=c.execute("DELETE FROM scorer_auth_logs WHERE occurred_at<?", (cutoff,)).rowcount
    return deleted

def run_daily_log_cleanup():
    global _RETENTION_LAST_RUN
    now=int(time.time())
    if now - _RETENTION_LAST_RUN >= 86400:
        cleanup_old_logs(now)
        _RETENTION_LAST_RUN=now

def start_daily_retention_job():
    global _RETENTION_JOB_STARTED
    if _RETENTION_JOB_STARTED:
        return
    _RETENTION_JOB_STARTED=True
    def worker():
        while True:
            try:
                run_daily_log_cleanup()
            except Exception:
                pass
            time.sleep(86400)
    threading.Thread(target=worker, name="scorer-log-retention", daemon=True).start()

def log_rows(start_at, end_at, limit=1000):
    limit=max(1,min(int(limit),5000))
    return rows("SELECT * FROM scorer_auth_logs WHERE occurred_at>=? AND occurred_at<? ORDER BY occurred_at DESC LIMIT ?", (start_at,end_at,limit))

def session_rows(start_at, end_at):
    return rows("""SELECT s.*, COALESCE(p.name, CASE WHEN s.player_id='__scorer_admin__' THEN 'Administrator' ELSE s.player_id END) AS display_name,
                 CASE WHEN s.logged_out_at IS NOT NULL THEN 'logged_out' WHEN s.expires_at<=? THEN 'expired' WHEN s.last_activity_at<=? THEN 'idle_timeout' ELSE 'active' END AS status
                 FROM scorer_sessions s LEFT JOIN players p ON p.id=s.player_id
                 WHERE s.created_at<? AND (coalesce(s.logged_out_at,s.last_activity_at,s.created_at)>=? OR s.expires_at>=?) ORDER BY s.created_at DESC""",
                (int(time.time()), int(time.time())-SESSION_IDLE_SECONDS, end_at, start_at, start_at))


def _id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _now():
    return int(time.time())


def rows(sql, params=()):
    with connect() as c:
        return c.execute(sql, params).fetchall()


def row(sql, params=()):
    with connect() as c:
        return c.execute(sql, params).fetchone()


def execute(sql, params=()):
    with connect() as c:
        return c.execute(sql, params).lastrowid


def _username(name):
    return name.strip().split()[0].lower()


def list_performance_benchmarks():
    init_db()
    return [dict(x) for x in rows("SELECT * FROM performance_benchmarks ORDER BY rank_no,level")]

def save_performance_benchmarks(items):
    if not isinstance(items,list) or not items: raise ValueError("At least one benchmark level is required")
    normalized=[]; names=set(); ranks=set()
    for pos,item in enumerate(items,1):
        level=str(item.get("level") or "").strip(); rank_no=int(item.get("rank_no",pos))
        if not level or level in names or rank_no in ranks: raise ValueError("Benchmark ranks and level names must be unique")
        names.add(level); ranks.add(rank_no); expected=round(float(item.get("expected_score",100)),2)
        vals=[round(float(item.get(k,0)),2) for k in ("sf_min","sf_max","sre_min","sre_max","err_min","err_max","wp_min","wp_max")]
        if expected <= 0: raise ValueError(f"Expected score must be greater than zero for {level}")
        if any(v < 0 for v in vals): raise ValueError(f"Benchmark values cannot be negative for {level}")
        if any(vals[i]>vals[i+1] for i in (0,2,4,6)): raise ValueError(f"Invalid range for {level}")
        normalized.append((rank_no,level,expected,*vals,_now()))
    with connect() as c:
        c.execute("DELETE FROM performance_benchmarks")
        c.executemany("""INSERT INTO performance_benchmarks
        (rank_no,level,expected_score,sf_min,sf_max,sre_min,sre_max,err_min,err_max,wp_min,wp_max,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",normalized)
    return list_performance_benchmarks()

def reset_performance_benchmarks():
    # Recommended two-decimal defaults. Custom administrator values are never
    # overwritten automatically; these apply only when Reset Defaults is used.
    return save_performance_benchmarks([
      {"rank_no":1,"level":"Coach","expected_score":100.00,"sf_min":0.00,"sf_max":0.50,"sre_min":0.00,"sre_max":0.50,"err_min":0.00,"err_max":1.00,"wp_min":7.00,"wp_max":10.00},
      {"rank_no":2,"level":"Advanced","expected_score":100.00,"sf_min":0.00,"sf_max":1.00,"sre_min":0.00,"sre_max":1.00,"err_min":0.00,"err_max":2.00,"wp_min":6.00,"wp_max":7.99},
      {"rank_no":3,"level":"Intermediate++","expected_score":100.00,"sf_min":1.01,"sf_max":2.00,"sre_min":1.01,"sre_max":2.00,"err_min":2.01,"err_max":4.00,"wp_min":4.50,"wp_max":5.99},
      {"rank_no":4,"level":"Intermediate","expected_score":100.00,"sf_min":2.01,"sf_max":3.50,"sre_min":2.01,"sre_max":3.50,"err_min":4.01,"err_max":6.50,"wp_min":3.00,"wp_max":4.49},
      {"rank_no":5,"level":"Beginner","expected_score":100.00,"sf_min":3.51,"sf_max":6.00,"sre_min":3.51,"sre_max":6.00,"err_min":6.51,"err_max":10.00,"wp_min":1.00,"wp_max":2.99}])

def create_player(data):
    now=_now(); pid=_id("ply")
    username=(data.get("username") or _username(data["name"])) .strip().lower()
    with connect() as c:
        base=username or _username(data["name"])
        username=base
        n=2
        while c.execute("SELECT id FROM players WHERE lower(username)=?", (username,)).fetchone():
            username=f"{base}{n}"
            n += 1
        c.execute("""INSERT INTO players
            (id,name,email,username,password_hash,must_change_password,blocked,role,phone,club,skill_level,notes,album_id,profile_image,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (pid,data["name"].strip(),data.get("email","").strip(),username,
                   data.get("password_hash", ""),1,0,data.get("role","scorer"),data.get("phone","").strip(),
                   data.get("club","").strip(),data.get("skill_level","Intermediate"),data.get("notes","").strip(),data.get("album_id","").strip(),data.get("profile_image","").strip(),now,now))
    return pid


def update_player(pid,data):
    with connect() as c:
        p=c.execute("SELECT * FROM players WHERE id=?", (pid,)).fetchone()
        if not p: return
        username=(data.get("username") or _username(data["name"])).strip().lower()
        dupe=c.execute("SELECT id FROM players WHERE lower(username)=? AND id<>?", (username,pid)).fetchone()
        if dupe: raise ValueError("Username already exists")
        c.execute("""UPDATE players SET name=?,email=?,username=?,phone=?,club=?,skill_level=?,notes=?,album_id=?,profile_image=?,updated_at=?
                     WHERE id=?""",
                  (data["name"].strip(),data.get("email","").strip(),username,data.get("phone","").strip(),
                   data.get("club","").strip(),data.get("skill_level","Intermediate"),data.get("notes","").strip(),data.get("album_id","").strip(),data.get("profile_image","").strip(),_now(),pid))


def set_player_picture(pid, album_id="", profile_image=""):
    with connect() as c:
        c.execute("UPDATE players SET album_id=?, profile_image=?, updated_at=? WHERE id=?",
                  ((album_id or "").strip(), (profile_image or "").strip(), _now(), pid))


def set_player_access(pid, password_hash=None, must_change=None, blocked=None, role=None):
    fields=[]; params=[]
    if password_hash is not None: fields.append("password_hash=?"); params.append(password_hash)
    if must_change is not None: fields.append("must_change_password=?"); params.append(int(must_change))
    if blocked is not None: fields.append("blocked=?"); params.append(int(blocked))
    if role is not None: fields.append("role=?"); params.append(role)
    if not fields: return
    fields.append("updated_at=?"); params.append(_now()); params.append(pid)
    with connect() as c: c.execute(f"UPDATE players SET {','.join(fields)} WHERE id=?", params)


def get_player_by_login(login):
    value=login.strip().lower()
    return row("SELECT * FROM players WHERE lower(username)=? OR lower(email)=?", (value,value))


def invalidate_player_sessions(pid):
    with connect() as c: c.execute("DELETE FROM scorer_sessions WHERE player_id=?", (pid,))

def create_team(data):
    now=_now(); tid=_id("team")
    with connect() as c:
        c.execute("INSERT INTO teams VALUES(?,?,?,?,?,?)",
                  (tid,data["name"].strip(),data.get("captain_player_id",""),data.get("notes",""),now,now))
        for pid in data.get("player_ids",[]):
            c.execute("INSERT OR IGNORE INTO team_players VALUES(?,?)",(tid,pid))
    return tid


def update_team_players(tid, player_ids):
    with connect() as c:
        c.execute("DELETE FROM team_players WHERE team_id=?",(tid,))
        for pid in player_ids:
            c.execute("INSERT OR IGNORE INTO team_players VALUES(?,?)",(tid,pid))
        c.execute("UPDATE teams SET updated_at=? WHERE id=?",( _now(),tid))


def create_match(data):
    now=_now(); mid=_id("mat")
    with connect() as c:
        c.execute("""INSERT INTO matches
            (id,match_type,best_of,status,team_a_id,team_b_id,player_a1_id,player_a2_id,
             player_b1_id,player_b2_id,started_at,current_game,created_at,match_note,scheduled_start_at,scheduled_end_at,schedule_batch_id,schedule_sequence)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (mid,data["match_type"],data["best_of"],"live",data.get("team_a_id",""),data.get("team_b_id",""),
             data.get("player_a1_id",""),data.get("player_a2_id",""),data.get("player_b1_id",""),
             data.get("player_b2_id",""),now,1,now,(data.get("match_note") or "").strip()[:160],data.get("scheduled_start_at"),data.get("scheduled_end_at"),data.get("schedule_batch_id", ""),int(data.get("schedule_sequence",0) or 0)))
        gid=_id("gam")
        c.execute("INSERT INTO games(id,match_id,game_no,started_at) VALUES(?,?,?,?)",(gid,mid,1,now))
    return mid



def create_match_batch(matches):
    """Create a generated schedule atomically; all matches or none are persisted."""
    now=_now(); ids=[]
    with connect() as c:
        for data in matches:
            mid=_id("mat"); ids.append(mid)
            c.execute("""INSERT INTO matches
                (id,match_type,best_of,status,team_a_id,team_b_id,player_a1_id,player_a2_id,player_b1_id,player_b2_id,started_at,current_game,created_at,match_note,scheduled_start_at,scheduled_end_at,schedule_batch_id,schedule_sequence)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (mid,data["match_type"],data.get("best_of",1),"live","","",data.get("player_a1_id",""),data.get("player_a2_id",""),data.get("player_b1_id",""),data.get("player_b2_id",""),now,1,now,data.get("match_note","")[:160],data.get("scheduled_start_at"),data.get("scheduled_end_at"),data.get("schedule_batch_id",""),int(data.get("schedule_sequence",0))))
            c.execute("INSERT INTO games(id,match_id,game_no,started_at) VALUES(?,?,?,?)",(_id("gam"),mid,1,now))
    return ids

def update_match(match_id, data):
    with connect() as c:
        c.execute("""UPDATE matches SET best_of=?, team_a_id=?, team_b_id=?
                     ,player_a1_id=?,player_a2_id=?,player_b1_id=?,player_b2_id=?
                     WHERE id=?""",
                  (data["best_of"], data.get("team_a_id", ""), data.get("team_b_id", ""),
                   data.get("player_a1_id", ""), data.get("player_a2_id", ""),
                   data.get("player_b1_id", ""), data.get("player_b2_id", ""), match_id))


def update_match_details(match_id, data):
    with connect() as c:
        fields=[]; params=[]
        for field in ("best_of", "status", "winner_side", "current_game", "team_a_id", "team_b_id",
                      "player_a1_id", "player_a2_id", "player_b1_id", "player_b2_id", "match_note"):
            if field in data and data[field] is not None:
                fields.append(f"{field}=?"); params.append(data[field])
        if fields:
            params.append(match_id)
            c.execute(f"UPDATE matches SET {','.join(fields)} WHERE id=?", params)
        for game in data.get("games", []):
            c.execute("""UPDATE games SET score_a=?,score_b=?,winner_side=? WHERE id=? AND match_id=?""",
                      (game["score_a"], game["score_b"], game.get("winner_side", ""), game["id"], match_id))
        for stat in data.get("player_stats", []):
                        c.execute("""INSERT INTO match_player_stats(match_id,player_id,points,unforced_errors,service_faults,service_returns,forced_errors,manual_override)
                         VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(match_id,player_id) DO UPDATE SET
                         points=excluded.points,unforced_errors=excluded.unforced_errors,
                                                 service_faults=excluded.service_faults,service_returns=excluded.service_returns,forced_errors=excluded.forced_errors,manual_override=1""",
                      (match_id, stat["player_id"], stat["points"], stat["unforced_errors"],
                                             stat["service_faults"], stat["service_returns"], stat["forced_errors"], 1))


def delete_match(match_id):
    with connect() as c:
        c.execute("DELETE FROM matches WHERE id=?", (match_id,))


def _side_player_ids(c, match, side):
    if match["match_type"] == "team":
        team_id = match["team_a_id"] if side == "A" else match["team_b_id"]
        return [x[0] for x in c.execute(
            "SELECT player_id FROM team_players WHERE team_id=?", (team_id,)).fetchall()]
    fields = ("player_a1_id", "player_a2_id") if side == "A" else ("player_b1_id", "player_b2_id")
    return [match[field] for field in fields if match[field]]


def _apply_game_completion(c, match, game, score_a, score_b, now):
    """Finish a game consistently; explicit Save/Complete finalizes the match."""
    hi,lo=max(int(score_a),int(score_b)),min(int(score_a),int(score_b))
    if not ((hi==30) or (hi>=21 and hi-lo>=2)):
        return {"game_winner":None,"match_ready":False,"current_game":int(match["current_game"])}
    winner="A" if int(score_a)>int(score_b) else "B"
    c.execute("UPDATE games SET winner_side=?,ended_at=COALESCE(ended_at,?) WHERE id=?",(winner,now,game["id"]))
    wa=c.execute("SELECT COUNT(*) FROM games WHERE match_id=? AND winner_side='A'",(match["id"],)).fetchone()[0]
    wb=c.execute("SELECT COUNT(*) FROM games WHERE match_id=? AND winner_side='B'",(match["id"],)).fetchone()[0]
    needed=(int(match["best_of"])//2)+1
    ready=wa>=needed or wb>=needed
    current=int(match["current_game"])
    if not ready:
        nxt=current+1
        if not c.execute("SELECT id FROM games WHERE match_id=? AND game_no=?",(match["id"],nxt)).fetchone():
            c.execute("INSERT INTO games(id,match_id,game_no,started_at) VALUES(?,?,?,?)",(_id("gam"),match["id"],nxt,now))
        c.execute("UPDATE matches SET current_game=? WHERE id=?",(nxt,match["id"])); current=nxt
    return {"game_winner":winner,"match_ready":ready,"current_game":current}


def add_point(match_id, side, event_type="point", error_type="", player_id="", opponent_player_id="", point_count=1, error_count=1):
    with connect() as c:
        m=c.execute("SELECT * FROM matches WHERE id=?",(match_id,)).fetchone()
        if not m or m["status"] != "live":
            raise ValueError("Match is not live")
        g=c.execute("SELECT * FROM games WHERE match_id=? AND game_no=?",(match_id,m["current_game"])).fetchone()
        if not g: raise ValueError("Current game not found")
        seq=c.execute("SELECT COALESCE(MAX(sequence_no),0)+1 FROM point_events WHERE game_id=?",(g["id"],)).fetchone()[0]
        if side not in ("A","B"): raise ValueError("Invalid scoring side")
        if error_type and event_type != "error":
            raise ValueError("Error events must use event_type=error")
        event_player_side = side
        if player_id and player_id not in _side_player_ids(c, m, event_player_side):
            raise ValueError("Player is not on the event side")
        recipient_side = ("B" if side == "A" else "A") if error_type else side
        if opponent_player_id and opponent_player_id not in _side_player_ids(c, m, recipient_side):
            raise ValueError("Point recipient is not on the scoring side")
        if error_type and (not player_id or not opponent_player_id):
            raise ValueError("Error events require the faulting player and point recipient")
        if point_count < 1 or error_count < 1:
            raise ValueError("Point count must be at least 1")
        # Error/fault counters are independent from winning points and the game score.
        # Only an explicit point/winner event changes the scoreboard.
        scoring_side = side
        score_increment = 0 if error_type else point_count
        score_a=g["score_a"]+(score_increment if scoring_side=="A" else 0)
        score_b=g["score_b"]+(score_increment if scoring_side=="B" else 0)
        now=_now(); eid=_id("evt")
        c.execute("""INSERT INTO point_events VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (eid,match_id,g["id"],seq,scoring_side,event_type,error_type,player_id,opponent_player_id,error_count,now))
        if player_id or opponent_player_id:
            for pid in {player_id, opponent_player_id} - {""}:
                c.execute("INSERT OR IGNORE INTO match_player_stats(match_id,player_id) VALUES(?,?)", (match_id, pid))
            if error_type:
                column={"service_error":"service_faults","service_return":"service_returns","unforced_error":"unforced_errors","forced_error":"forced_errors"}[error_type]
                c.execute(f"UPDATE match_player_stats SET {column}={column}+? WHERE match_id=? AND player_id=?",
                          (error_count, match_id, player_id))
            if not error_type and score_increment:
                c.execute("UPDATE match_player_stats SET points=points+? WHERE match_id=? AND player_id=?", (score_increment, match_id, player_id))
        c.execute("UPDATE games SET score_a=?,score_b=? WHERE id=?",(score_a,score_b,g["id"]))
        transition=_apply_game_completion(c,m,g,score_a,score_b,now)
        return {"score_a":score_a,"score_b":score_b,"game_winner":transition["game_winner"],
                "match_ready":transition["match_ready"],"current_game":transition["current_game"],"match_winner":None}


def undo_point(match_id):
    with connect() as c:
        m=c.execute("SELECT * FROM matches WHERE id=?",(match_id,)).fetchone()
        if not m: raise ValueError("Match not found")
        if m["status"] != "live": raise ValueError("Only live matches can be undone")
        g=c.execute("SELECT * FROM games WHERE match_id=? AND game_no=?",(match_id,m["current_game"])).fetchone()
        if not g: raise ValueError("Current game not found")
        ev=c.execute("SELECT * FROM point_events WHERE game_id=? ORDER BY sequence_no DESC LIMIT 1",(g["id"],)).fetchone()
        if not ev: raise ValueError("Nothing to undo")
        c.execute("DELETE FROM point_events WHERE id=?",(ev["id"],))
        # Undo must reverse both the point and any player error/stat credit
        # created by the event. Error events award the opposing side a point.
        if ev["error_type"] and ev["player_id"]:
            col={"service_error":"service_faults","service_return":"service_returns","unforced_error":"unforced_errors","forced_error":"forced_errors"}.get(ev["error_type"])
            if col:
                c.execute(f"UPDATE match_player_stats SET {col}=MAX(0,{col}-?) WHERE match_id=? AND player_id=?",
                          (1,match_id,ev["player_id"]))
        if ev["error_type"]:
            score=(g["score_a"],g["score_b"])
        else:
            if ev["player_id"]:
                c.execute("UPDATE match_player_stats SET points=MAX(0,points-?) WHERE match_id=? AND player_id=?",
                          (1,match_id,ev["player_id"]))
            if ev["scoring_side"]=="A": score=(g["score_a"]-1,g["score_b"])
            else: score=(g["score_a"],g["score_b"]-1)
        c.execute("UPDATE games SET score_a=?,score_b=? WHERE id=?",(max(0,score[0]),max(0,score[1]),g["id"]))
        return {"score_a":max(0,score[0]),"score_b":max(0,score[1]),"undone_event":ev["event_type"],"undone_error_type":ev["error_type"]}


def match_detail(mid):
    """Return match details with one consistent SQLite read and one event pass.

    Preserve stored manual overrides and the legacy response shape.
    """
    with connect() as c:
        m = c.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
        if not m:
            return None
        games = c.execute("SELECT * FROM games WHERE match_id=? ORDER BY game_no", (mid,)).fetchall()
        events = c.execute("SELECT * FROM point_events WHERE match_id=? ORDER BY game_id,sequence_no", (mid,)).fetchall()
        side_ids = {side: _side_player_ids(c, m, side) for side in ("A", "B")}
        ids = list(dict.fromkeys(pid for side in ("A", "B") for pid in side_ids[side]))
        names = {x["id"]: x["name"] for x in c.execute(
            "SELECT id,name FROM players WHERE id IN (%s)" % ",".join("?" * len(ids)), ids
        ).fetchall()} if ids else {}
        overrides = {x["player_id"]: dict(x) for x in c.execute(
            "SELECT * FROM match_player_stats WHERE match_id=?", (mid,)
        ).fetchall()}

    def empty_stats():
        return {"points": 0, "unforced_errors": 0, "service_faults": 0,
                "service_returns": 0, "forced_errors": 0}

    derived_by_player = {pid: empty_stats() for pid in ids}
    error_columns = {"unforced_error": "unforced_errors", "service_error": "service_faults",
                     "service_return": "service_returns", "forced_error": "forced_errors"}
    for event in events:
        stats = derived_by_player.get(event["player_id"])
        if stats is None:
            continue
        if not event["error_type"]:
            stats["points"] += 1
        else:
            column = error_columns.get(event["error_type"])
            if column:
                stats[column] += event["error_count"]

    participants = []
    for side in ("A", "B"):
        for pid in side_ids[side]:
            derived = derived_by_player[pid]
            stored = overrides.get(pid)
            if stored is None:
                stat = derived
            elif stored.get("manual_override"):
                stat = stored
            else:
                stat = {**derived, "unforced_errors": stored["unforced_errors"],
                        "service_faults": stored["service_faults"],
                        "service_returns": stored.get("service_returns", 0),
                        "forced_errors": stored["forced_errors"]}
            participants.append({"id": pid, "name": names.get(pid, pid), "side": side,
                "points": stat["points"], "unforced_errors": stat["unforced_errors"],
                "service_faults": stat["service_faults"], "service_returns": stat.get("service_returns", 0),
                "forced_errors": stat.get("forced_errors", 0)})
    return {"match": dict(m), "games": [dict(x) for x in games],
            "events": [dict(x) for x in events], "player_stats": participants}


def player_stats(pid, since=None, until=None):
    params=[pid]
    date_clause=""
    if since is not None:
        date_clause+=" AND e.created_at>=?"; params.append(since)
    if until is not None:
        date_clause+=" AND e.created_at<?"; params.append(until)
    # Stats are based on completed matches containing the player.
    match_clause="""SELECT m.* FROM matches m
        WHERE m.status='completed'
        AND (m.player_a1_id=? OR m.player_a2_id=? OR m.player_b1_id=? OR m.player_b2_id=?
             OR m.team_a_id IN (SELECT team_id FROM team_players WHERE player_id=?)
             OR m.team_b_id IN (SELECT team_id FROM team_players WHERE player_id=?))"""
    mp=[pid,pid,pid,pid,pid,pid]
    matches=rows(match_clause,mp)
    wins=losses=0
    for m in matches:
        side = "A" if (m["player_a1_id"]==pid or m["player_a2_id"]==pid or
                        (m["team_a_id"] and row("SELECT 1 FROM team_players WHERE team_id=? AND player_id=?",(m["team_a_id"],pid)))) else "B"
        if m["winner_side"]==side: wins+=1
        else: losses+=1
    evs=rows("SELECT e.* FROM point_events e WHERE e.player_id=?"+date_clause,params)
    service_errors=sum(e["error_count"] for e in evs if e["error_type"]=="service_error")
    service_returns=sum(e["error_count"] for e in evs if e["error_type"]=="service_return")
    unforced=sum(e["error_count"] for e in evs if e["error_type"]=="unforced_error")
    forced=sum(e["error_count"] for e in evs if e["error_type"]=="forced_error")
    points=sum(1 for e in evs if e["scoring_side"] == ("A" if True else "B"))
    # A player's point total needs the match-side mapping.
    points=0
    for e in evs:
        m=row("SELECT player_a1_id,player_a2_id FROM matches WHERE id=?",(e["match_id"],))
        if m and pid in (m["player_a1_id"],m["player_a2_id"]) and e["scoring_side"]=="A": points+=1
        elif m and e["scoring_side"]=="B":
            mm=row("SELECT player_b1_id,player_b2_id FROM matches WHERE id=?",(e["match_id"],))
            if mm and pid in (mm["player_b1_id"],mm["player_b2_id"]): points+=1
    return {"matches":len(matches),"wins":wins,"losses":losses,
        "win_rate":round((wins/len(matches))*100,1) if matches else 0,
        "points_won":points,"service_errors":service_errors,"service_returns":service_returns,
        "service_faults":service_errors,
        "unforced_errors":unforced,"forced_errors":forced}


def match_has_recorded_metrics(match_id):
    """True when detailed scorer metrics were actually recorded, not just final game scores."""
    if row("SELECT 1 FROM point_events WHERE match_id=? LIMIT 1", (match_id,)):
        return True
    return bool(row("SELECT 1 FROM match_player_stats WHERE match_id=? AND manual_override=1 LIMIT 1", (match_id,)))


def period_stats(start, end, player_id="", team_id=""):
    matches=rows("SELECT * FROM matches WHERE created_at>=? AND created_at<?",(start,end))
    completed=[m for m in matches if m["status"]=="completed"]
    if player_id:
        completed=[m for m in completed if player_id in _match_player_ids(m)]
    if team_id:
        completed=[m for m in completed if team_id in (m["team_a_id"],m["team_b_id"])]
    completed_ids=[m["id"] for m in completed]
    player_totals={}
    team_totals={}
    points=games=0
    for match in completed:
        match_games=rows("SELECT score_a,score_b FROM games WHERE match_id=?", (match["id"],))
        games += len(match_games)
        points += sum(g["score_a"] + g["score_b"] for g in match_games)
        for stat in match_detail(match["id"])["player_stats"]:
            if player_id and stat["id"] != player_id:
                continue
            if team_id:
                selected_side = "A" if match["team_a_id"] == team_id else "B" if match["team_b_id"] == team_id else ""
                if stat["side"] != selected_side:
                    continue
            current=player_totals.setdefault(stat["id"], {"id":stat["id"],"name":stat["name"],"skill_level":
                row("SELECT skill_level FROM players WHERE id=?", (stat["id"],))[0],"points":0,
                "unforced_errors":0,"service_faults":0,"service_returns":0,"forced_errors":0,"matches":0,"wins":0,"games":0,"metric_games":0})
            current["matches"] += 1
            current["games"] += len(match_games)
            metrics_recorded = match_has_recorded_metrics(match["id"])
            if metrics_recorded:
                current["metric_games"] += len(match_games)
            player_side = stat["side"]
            if match["winner_side"] == player_side:
                current["wins"] += 1
            if metrics_recorded:
                for key in ("points","unforced_errors","service_faults","service_returns","forced_errors"):
                    current[key] += stat[key]
        for side, team_key in (("A", "team_a_id"), ("B", "team_b_id")):
            team=match[team_key]
            if not team: continue
            if team_id and team != team_id:
                continue
            member_levels=[x[0] for x in rows("""SELECT p.skill_level FROM players p
                JOIN team_players tp ON tp.player_id=p.id WHERE tp.team_id=?""", (team,))]
            current=team_totals.setdefault(team, {"id":team,"name":team,"skill_level":
                ", ".join(sorted(set(member_levels))) or "Not set","points":0,
                "unforced_errors":0,"service_faults":0,"service_returns":0,"forced_errors":0})
            for stat in match_detail(match["id"])["player_stats"]:
                if stat["side"] != side: continue
                for key in ("points","unforced_errors","service_faults","service_returns","forced_errors"):
                    current[key] += stat[key]
    if team_totals:
        names={x["id"]:x["name"] for x in rows("SELECT id,name FROM teams WHERE id IN (%s)" % ",".join("?"*len(team_totals)), tuple(team_totals))}
        for team_id_key, stat in team_totals.items(): stat["name"]=names.get(team_id_key, team_id_key)
    if player_id:
        points=sum(x["points"] for x in player_totals.values())
    elif team_id:
        points=sum(x["points"] for x in team_totals.values())
    totals={key:sum(x[key] for x in player_totals.values()) for key in ("service_faults","service_returns","unforced_errors","forced_errors")}
    metric_player_games=sum(int(x.get("metric_games",0) or 0) for x in player_totals.values())
    selected_denominator=(next(iter(player_totals.values())).get("metric_games",0) if player_id and player_totals else metric_player_games)
    averages={key:round(totals[key]/selected_denominator, 2) if selected_denominator else 0 for key in ("service_faults","service_returns","unforced_errors","forced_errors")}
    selected_averages=({**averages, "winning_points": round(sum(x["points"] for x in player_totals.values())/selected_denominator, 2) if selected_denominator else 0} if player_id else None)
    all_player_totals={key:sum(x[key] for x in player_totals.values()) for key in ("service_faults","service_returns","unforced_errors","forced_errors")}
    all_player_averages={key:round(all_player_totals[key]/metric_player_games, 2) if metric_player_games else 0 for key in ("service_faults","service_returns","unforced_errors","forced_errors")}
    winning_points=sum(x["points"] for x in player_totals.values())
    all_player_averages["winning_points"] = round(winning_points/metric_player_games, 2) if metric_player_games else 0
    return {"matches":len(completed),"live_matches":len(matches)-len(completed),"games":games,"points":winning_points,"winning_points":winning_points,
        "service_errors":totals["service_faults"],"service_faults":totals["service_faults"],"service_returns":totals["service_returns"],
        "unforced_errors":totals["unforced_errors"],"forced_errors":totals["forced_errors"],
        "player_stats":list(player_totals.values()),"team_stats":list(team_totals.values()),"metric_player_games":metric_player_games,
        "player_averages_per_game":selected_averages,
        "all_player_averages_per_game":all_player_averages,
        "filtered_player":player_id,"filtered_team":team_id}



def client_event_begin(client_event_id, match_id, operation):
    """Reserve a browser event id. Returns prior completed result when already applied."""
    if not client_event_id:
        return None
    import json
    with connect() as c:
        prior=c.execute("SELECT * FROM scorer_client_events WHERE client_event_id=?",(client_event_id,)).fetchone()
        if prior:
            if prior["match_id"] != match_id:
                raise ValueError("Client event id belongs to another match")
            if prior["state"] == "completed":
                try: return json.loads(prior["result_json"] or "{}")
                except Exception: return {"status":"duplicate","client_event_id":client_event_id}
            # A previous process may have died after reserving the id. Allow retry after 30 seconds.
            if _now()-int(prior["created_at"] or 0) <= 30:
                return {"status":"pending","client_event_id":client_event_id}
            c.execute("DELETE FROM scorer_client_events WHERE client_event_id=?",(client_event_id,))
        c.execute("INSERT INTO scorer_client_events(client_event_id,match_id,operation,state,created_at) VALUES(?,?,?,?,?)",
                  (client_event_id,match_id,operation,"pending",_now()))
    return None

def client_event_complete(client_event_id, result):
    if not client_event_id: return result
    import json
    payload=dict(result or {})
    payload["client_event_id"]=client_event_id
    payload["idempotent"]=True
    with connect() as c:
        c.execute("UPDATE scorer_client_events SET state='completed',result_json=?,completed_at=? WHERE client_event_id=?",
                  (json.dumps(payload,separators=(",",":")),_now(),client_event_id))
    return payload

def client_event_fail(client_event_id):
    if not client_event_id: return
    with connect() as c:
        c.execute("DELETE FROM scorer_client_events WHERE client_event_id=? AND state='pending'",(client_event_id,))

def complete_live_match(match_id):
    """Atomically validate badminton game state and finalize the live match."""
    with connect() as c:
        m=c.execute("SELECT * FROM matches WHERE id=?",(match_id,)).fetchone()
        if not m: raise ValueError("Match not found")
        if m["status"]=="completed":
            return {"status":"completed","winner_side":m["winner_side"],"already_completed":True}
        games=c.execute("SELECT * FROM games WHERE match_id=? ORDER BY game_no",(match_id,)).fetchall()
        wins={"A":0,"B":0}
        now=_now()
        for g in games:
            a,b=int(g["score_a"] or 0),int(g["score_b"] or 0)
            hi,lo=max(a,b),min(a,b)
            finished=(hi==30) or (hi>=21 and hi-lo>=2)
            if finished:
                side="A" if a>b else "B"
                wins[side]+=1
                if not g["winner_side"]:
                    c.execute("UPDATE games SET winner_side=?,ended_at=COALESCE(ended_at,?) WHERE id=?",(side,now,g["id"]))
        needed=(int(m["best_of"])//2)+1
        winner="A" if wins["A"]>=needed else ("B" if wins["B"]>=needed else "")
        if not winner:
            current=c.execute("SELECT * FROM games WHERE match_id=? AND game_no=?",(match_id,m["current_game"])).fetchone()
            a,b=(int(current["score_a"] or 0),int(current["score_b"] or 0)) if current else (0,0)
            raise ValueError(f"Match is not complete under badminton scoring rules ({a}-{b})")
        c.execute("UPDATE matches SET status='completed',winner_side=?,ended_at=? WHERE id=?",(winner,now,match_id))
        return {"status":"completed","winner_side":winner,"ended_at":now}

def _match_player_ids(match):
    ids=[match[x] for x in ("player_a1_id","player_a2_id","player_b1_id","player_b2_id") if match[x]]
    if match["team_a_id"] or match["team_b_id"]:
        team_ids=[x for x in (match["team_a_id"],match["team_b_id"]) if x]
        ids.extend(x[0] for x in rows("SELECT player_id FROM team_players WHERE team_id IN (%s)" % ",".join("?"*len(team_ids)), team_ids))
    return ids


def adjust_error(match_id, player_id, error_type, delta):
    if error_type not in {"service_error","service_return","unforced_error","forced_error"}:
        raise ValueError("Invalid error type")
    if delta not in (-1,1):
        raise ValueError("Delta must be -1 or 1")
    with connect() as c:
        m=c.execute("SELECT * FROM matches WHERE id=?",(match_id,)).fetchone()
        if not m: raise ValueError("Match not found")
        if m["status"] != "live": raise ValueError("Only live matches can be changed")
        side_ids={side:_side_player_ids(c,m,side) for side in ("A","B")}
        if player_id not in side_ids["A"]+side_ids["B"]: raise ValueError("Player is not in this match")
        g=c.execute("SELECT * FROM games WHERE match_id=? AND game_no=?",(match_id,m["current_game"])).fetchone()
        if not g: raise ValueError("Current game not found")
        if delta < 0:
            ev=c.execute("SELECT * FROM point_events WHERE game_id=? AND player_id=? AND error_type=? ORDER BY sequence_no DESC LIMIT 1",(g["id"],player_id,error_type)).fetchone()
            if not ev: raise ValueError("Nothing to decrement")
            c.execute("DELETE FROM point_events WHERE id=?",(ev["id"],))
            col={"service_error":"service_faults","service_return":"service_returns","unforced_error":"unforced_errors","forced_error":"forced_errors"}.get(error_type)
            if col:
                c.execute(f"UPDATE match_player_stats SET {col}=MAX(0,{col}-?) WHERE match_id=? AND player_id=?",(ev["error_count"],match_id,player_id))
            # Error/fault events award one point to the opponent; decrement reverses it atomically.
            recipient_side=ev["scoring_side"]
            if recipient_side=="A":
                c.execute("UPDATE games SET score_a=MAX(0,score_a-?) WHERE id=?",(ev["error_count"],g["id"]))
            elif recipient_side=="B":
                c.execute("UPDATE games SET score_b=MAX(0,score_b-?) WHERE id=?",(ev["error_count"],g["id"]))

        else:
            fault_side="A" if player_id in side_ids["A"] else "B"
            recipient_side="B" if fault_side=="A" else "A"
            recipient=side_ids[recipient_side][0] if side_ids[recipient_side] else ""
            seq=(c.execute("SELECT COALESCE(MAX(sequence_no),0)+1 FROM point_events WHERE game_id=?",(g["id"],)).fetchone()[0])
            eid=_id("evt"); now=_now()
            c.execute("INSERT INTO point_events VALUES(?,?,?,?,?,?,?,?,?,?,?)",(eid,match_id,g["id"],seq,recipient_side,"error",error_type,player_id,recipient,1,now))
            c.execute("INSERT OR IGNORE INTO match_player_stats(match_id,player_id) VALUES(?,?)", (match_id, player_id))
            if recipient:
                c.execute("INSERT OR IGNORE INTO match_player_stats(match_id,player_id) VALUES(?,?)", (match_id, recipient))
            col={"service_error":"service_faults","service_return":"service_returns","unforced_error":"unforced_errors","forced_error":"forced_errors"}[error_type]
            c.execute(f"UPDATE match_player_stats SET {col}={col}+1 WHERE match_id=? AND player_id=?", (match_id, player_id))
            # Persist the opponent point in the same transaction as the error counter.
            score_col="score_a" if recipient_side=="A" else "score_b"
            new_score=int(g[score_col] or 0)+1
            c.execute(f"UPDATE games SET {score_col}=? WHERE id=?",(new_score,g["id"]))
            score_a=new_score if recipient_side=="A" else int(g["score_a"] or 0)
            score_b=new_score if recipient_side=="B" else int(g["score_b"] or 0)
            transition=_apply_game_completion(c,m,g,score_a,score_b,now)
            return {"delta":1,"recipient_side":recipient_side,"score_a":score_a,"score_b":score_b,
                    "game_winner":transition["game_winner"],"match_ready":transition["match_ready"],
                    "current_game":transition["current_game"]}
        return {"delta":-1}

def decrement_winning_point(match_id, side, player_id):
    if side not in {"A", "B"}:
        raise ValueError("Invalid side")
    with connect() as c:
        match = c.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
        if not match:
            raise ValueError("Match not found")
        if match["status"] != "live":
            raise ValueError("Only live matches can be changed")
        if player_id not in _side_player_ids(c, match, side):
            raise ValueError("Player is not on this side")
        game = c.execute(
            "SELECT * FROM games WHERE match_id=? AND game_no=?",
            (match_id, match["current_game"]),
        ).fetchone()
        if not game:
            raise ValueError("Current game not found")
        event = c.execute(
            "SELECT * FROM point_events WHERE game_id=? AND scoring_side=? AND player_id=? AND event_type='winner' ORDER BY sequence_no DESC LIMIT 1",
            (game["id"], side, player_id),
        ).fetchone()
        if not event:
            raise ValueError("This player has no Winning Point to decrement")

        # Winning-point events are recorded one point at a time.
        decrement = 1
        c.execute("DELETE FROM point_events WHERE id=?", (event["id"],))
        c.execute(
            "UPDATE match_player_stats SET points=MAX(0,points-?) WHERE match_id=? AND player_id=?",
            (decrement, match_id, player_id),
        )

        # Preserve the opposing score and subtract exactly one from the
        # selected side's current game score.
        score_a = int(game["score_a"] or 0)
        score_b = int(game["score_b"] or 0)
        if side == "A":
            score_a = max(0, score_a - decrement)
        else:
            score_b = max(0, score_b - decrement)
        c.execute(
            "UPDATE games SET score_a=?, score_b=? WHERE id=?",
            (score_a, score_b, game["id"]),
        )
        return {"score_a": score_a, "score_b": score_b}


def decrement_side_point(match_id, side):
    if side not in {"A","B"}: raise ValueError("Invalid side")
    with connect() as c:
        m=c.execute("SELECT * FROM matches WHERE id=?",(match_id,)).fetchone()
        if not m: raise ValueError("Match not found")
        if m["status"] != "live": raise ValueError("Only live matches can be changed")
        g=c.execute("SELECT * FROM games WHERE match_id=? AND game_no=?",(match_id,m["current_game"])).fetchone()
        if not g: raise ValueError("Current game not found")
        ev=c.execute("SELECT * FROM point_events WHERE game_id=? AND scoring_side=? ORDER BY sequence_no DESC LIMIT 1",(g["id"],side)).fetchone()
        if not ev: raise ValueError(f"Team {side} has no point to decrement")
        c.execute("DELETE FROM point_events WHERE id=?",(ev["id"],))
        if ev["error_type"] and ev["player_id"]:
            col={"service_error":"service_faults","service_return":"service_returns","unforced_error":"unforced_errors","forced_error":"forced_errors"}.get(ev["error_type"])
            if col: c.execute(f"UPDATE match_player_stats SET {col}=MAX(0,{col}-1) WHERE match_id=? AND player_id=?",(match_id,ev["player_id"]))
        c.execute("UPDATE games SET score_a=MAX(0,score_a-CASE WHEN ?='A' THEN 1 ELSE 0 END), score_b=MAX(0,score_b-CASE WHEN ?='B' THEN 1 ELSE 0 END) WHERE id=?",(side,side,g["id"]))
        return {"score_a":c.execute("SELECT score_a FROM games WHERE id=?",(g["id"],)).fetchone()[0],"score_b":c.execute("SELECT score_b FROM games WHERE id=?",(g["id"],)).fetchone()[0]}


init_db()
start_daily_retention_job()

def update_scorer_admin_identity(name, email, username=None):
    name=(name or 'Scorer Administrator').strip()
    email=(email or '').strip().lower()
    username=(username or '').strip() or 'administrator'
    with connect() as c:
        duplicate=c.execute("SELECT id FROM players WHERE lower(email)=? AND id<>'__scorer_admin__' AND email<>''",(email,)).fetchone() if email else None
        if duplicate: raise ValueError('Email address is already used by another scorer account')
        duplicate_user=c.execute("SELECT id FROM players WHERE lower(username)=? AND id<>'__scorer_admin__' AND username<>''",(username.lower(),)).fetchone()
        if duplicate_user: raise ValueError('Username is already used by another scorer account')
        c.execute("UPDATE players SET name=?,email=?,username=?,updated_at=? WHERE id='__scorer_admin__'",(name,email,username,_now()))

def revoke_session(token):
    now=_now()
    with connect() as c:
        s=c.execute("SELECT * FROM scorer_sessions WHERE token=?",(token,)).fetchone()
        if not s: return False
        c.execute("UPDATE scorer_sessions SET logged_out_at=? WHERE token=?",(now,token))
    return True

def revoke_all_player_sessions(player_id):
    now=_now()
    with connect() as c:
        return c.execute("UPDATE scorer_sessions SET logged_out_at=? WHERE player_id=? AND logged_out_at IS NULL",(now,player_id)).rowcount

def delete_player_account(player_id):
    if player_id=='__scorer_admin__': return False, 'Primary scorer administrator cannot be deleted'
    with connect() as c:
        p=c.execute("SELECT id FROM players WHERE id=?",(player_id,)).fetchone()
        if not p: return False, 'Player not found'
        refs=c.execute("SELECT COUNT(*) n FROM match_player_stats WHERE player_id=?",(player_id,)).fetchone()['n']
        match_refs=c.execute("SELECT COUNT(*) n FROM matches WHERE player_a1_id=? OR player_a2_id=? OR player_b1_id=? OR player_b2_id=?",(player_id,player_id,player_id,player_id)).fetchone()['n']
        if refs or match_refs: return False, 'Player has match history. Block the account instead to preserve scorer history.'
        c.execute("DELETE FROM scorer_sessions WHERE player_id=?",(player_id,))
        c.execute("DELETE FROM team_players WHERE player_id=?",(player_id,))
        c.execute("DELETE FROM players WHERE id=?",(player_id,))
    return True, None

def admin_dashboard_summary():
    now=_now(); idle=now-SESSION_IDLE_SECONDS
    with connect() as c:
        return {
          'users': c.execute("SELECT COUNT(*) n FROM players WHERE id<>'__scorer_admin__'").fetchone()['n'],
          'admins': c.execute("SELECT COUNT(*) n FROM players WHERE role='admin'").fetchone()['n'],
          'scorers': c.execute("SELECT COUNT(*) n FROM players WHERE role='scorer'").fetchone()['n'],
          'read_only': c.execute("SELECT COUNT(*) n FROM players WHERE role='read-only'").fetchone()['n'],
          'blocked': c.execute("SELECT COUNT(*) n FROM players WHERE blocked=1 AND id<>'__scorer_admin__'").fetchone()['n'],
          'active_sessions': c.execute("SELECT COUNT(*) n FROM scorer_sessions WHERE logged_out_at IS NULL AND expires_at>? AND last_activity_at>?",(now,idle)).fetchone()['n'],
          'live_matches': c.execute("SELECT COUNT(*) n FROM matches WHERE status='live'").fetchone()['n'],
          'completed_matches': c.execute("SELECT COUNT(*) n FROM matches WHERE status='completed'").fetchone()['n'],
        }
