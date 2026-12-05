import secrets
import time
from app.common.security import hash_password, verify_password
from .database import connect, get_player_by_login, row, log_auth_event, SESSION_IDLE_SECONDS, run_daily_log_cleanup

SESSION_DAYS = 7


def create_session(player_id, role, request=None):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with connect() as c:
        ip=(request.client.host if request and request.client else "")
        ua=request.headers.get("user-agent","")[:500] if request else ""
        c.execute("INSERT INTO scorer_sessions(token,player_id,role,expires_at,created_at,last_activity_at,ip_address,user_agent) VALUES(?,?,?,?,?,?,?,?)",
                  (token, player_id, role, now + SESSION_DAYS * 86400, now, now, ip, ua))
    return token


def create_admin_session(email, request=None):
    token=create_session("__scorer_admin__", "admin", request)
    log_auth_event("login_success", True, "__scorer_admin__", email, token, request.client.host if request and request.client else "", request.headers.get("user-agent","")[:500] if request else "", "administrator login")
    return token


def player_login(login, password):
    p = get_player_by_login(login)
    if not p:
        return None, "Player name or email was not found. Please contact the administrator."
    if int(p["blocked"] or 0):
        return None, "This player account is blocked. Please contact the administrator."
    saved = p["password_hash"] or ""
    if not saved:
        if password != "":
            return None, "This is the first login. Leave the password blank, then set a new password."
        return dict(p), None
    if not verify_password(password, saved):
        return None, "Invalid password."
    return dict(p), None


def admin_login(login, password, request=None):
    ip=request.client.host if request and request.client else ""
    ua=request.headers.get("user-agent","")[:500] if request else ""
    identity=(login or "").strip().lower()
    admin=row("SELECT * FROM players WHERE id='__scorer_admin__'")
    valid_identity = bool(admin) and identity in {
        (admin["username"] or "").strip().lower(),
        (admin["email"] or "").strip().lower(),
    }
    if not admin or int(admin['blocked'] or 0) or not valid_identity or not verify_password(password, admin['password_hash'] or ''):
        log_auth_event("login_failed", False, "__scorer_admin__", login, "", ip, ua, "invalid administrator credentials")
        return None
    return create_admin_session(login, request)


def set_password(player_id, current_password, new_password):
    p = row("SELECT * FROM players WHERE id=?", (player_id,))
    if not p or int(p["blocked"] or 0):
        return False, "Player account is unavailable."
    saved = p["password_hash"] or ""
    if saved and not verify_password(current_password, saved):
        return False, "Current password is incorrect."
    with connect() as c:
        c.execute("UPDATE players SET password_hash=?,must_change_password=0,updated_at=? WHERE id=?",
                  (hash_password(new_password), int(time.time()), player_id))
    return True, None


def session(token):
    if not token:
        return None
    run_daily_log_cleanup()
    now = int(time.time())
    s = row("SELECT * FROM scorer_sessions WHERE token=? AND expires_at>?", (token, now))
    if not s:
        return None
    if now - int(s["last_activity_at"] or s["created_at"]) > SESSION_IDLE_SECONDS:
        log_auth_event("session_idle_timeout", True, s["player_id"], s["player_id"], token, s["ip_address"], s["user_agent"], "idle for more than 4 hours")
        with connect() as c: c.execute("UPDATE scorer_sessions SET logged_out_at=? WHERE token=?", (now,token))
        return None
    with connect() as c: c.execute("UPDATE scorer_sessions SET last_activity_at=? WHERE token=?", (now,token))
    if s["player_id"] == "__scorer_admin__":
        admin=row("SELECT * FROM players WHERE id='__scorer_admin__'")
        return {"token": token, "player_id": s["player_id"], "role": "admin", "name": admin["name"] if admin else "Scorer Administrator", "email": admin["email"] if admin else "", "username": "__scorer_admin__", "must_change_password": False, "last_activity_at":now}
    p = row("SELECT * FROM players WHERE id=?", (s["player_id"],))
    if not p or int(p["blocked"] or 0):
        with connect() as c: c.execute("UPDATE scorer_sessions SET logged_out_at=? WHERE token=?", (now,token))
        return None
    return {"token": token, "player_id": p["id"], "role": p["role"], "name": p["name"], "email": p["email"],
            "username": p["username"], "must_change_password": bool(p["must_change_password"]), "last_activity_at":now}


def logout(token):
    if not token: return
    now=int(time.time())
    s=row("SELECT * FROM scorer_sessions WHERE token=?",(token,))
    if s:
        log_auth_event("logout", True, s["player_id"], s["player_id"], token, s["ip_address"], s["user_agent"], "explicit logout")
        with connect() as c: c.execute("UPDATE scorer_sessions SET logged_out_at=? WHERE token=?", (now,token))
