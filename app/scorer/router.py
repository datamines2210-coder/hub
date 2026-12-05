from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import base64
import mimetypes
import re
import csv
import json
import time
from pathlib import Path
import uuid
import itertools
import hashlib
import sqlite3
import shutil
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from pydantic import BaseModel, Field
from typing import Literal
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from .core.persistence import DB_PATH, init_db, rows, row, connect
from .core.administration import (
    set_player_access, get_player_by_login, invalidate_player_sessions,
    log_auth_event, log_rows, session_rows, cleanup_old_logs, run_daily_log_cleanup,
    SESSION_IDLE_SECONDS, create_album_item, update_album_item, delete_album_item,
    update_scorer_admin_identity, revoke_session, revoke_all_player_sessions,
    delete_player_account, admin_dashboard_summary,
)
from .engines.statistics.repository import (
    player_stats, period_stats, list_performance_benchmarks,
    save_performance_benchmarks, reset_performance_benchmarks,
)
from .engines.matches.repository import (
    create_player, update_player, create_team, update_team_players, create_match, update_match, update_match_details, delete_match, add_point, undo_point,
    match_detail, set_player_picture, create_match_batch, adjust_error, decrement_side_point, decrement_winning_point, client_event_begin, client_event_complete, client_event_fail, complete_live_match,
)
from .auth import session, player_login, admin_login, create_session, set_password, logout

from .engines.expenses.calculations import _business_today, _day_utc_bounds, _money_split, _expense_period_dates
from .engines.statistics import service as _statistics_service

router = APIRouter(prefix="/api/scorer", tags=["Badminton Scorer"])

class _ScorerConnections:
    def __init__(self):
        self.connections=set()
    async def connect(self, ws):
        await ws.accept(); self.connections.add(ws)
    def disconnect(self, ws):
        self.connections.discard(ws)
    async def broadcast(self, payload):
        dead=[]
        for ws in list(self.connections):
            try: await ws.send_json(payload)
            except Exception: dead.append(ws)
        for ws in dead: self.connections.discard(ws)

scorer_connections=_ScorerConnections()

async def _broadcast_change(kind, match_id="", version=None):
    await scorer_connections.broadcast({"kind":kind,"match_id":match_id,"version":version or int(datetime.now(timezone.utc).timestamp()*1000)})

@router.websocket("/ws")
async def scorer_ws(websocket: WebSocket, token: str=""):
    user=session(token)
    if not user:
        await websocket.close(code=1008); return
    await scorer_connections.connect(websocket)
    try:
        await websocket.send_json({"kind":"connected"})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        scorer_connections.disconnect(websocket)


def _bearer(request: Request):
    header=request.headers.get("Authorization", "")
    return header[7:] if header.startswith("Bearer ") else ""


def scorer_session_user(request: Request):
    token=_bearer(request)
    user=session(token)
    if not user:
        raise HTTPException(401, "Scorer login required")
    return user


def scorer_user(request: Request):
    user=scorer_session_user(request)
    if not user:
        raise HTTPException(401, "Scorer login required")
    if user.get("must_change_password"):
        raise HTTPException(403, "Password change required")
    return user


def scorer_admin(user=Depends(scorer_user)):
    if user.get("role") != "admin":
        raise HTTPException(403, "Administrator access required")
    return user

def expense_manager(user=Depends(scorer_user)):
    if user.get("role") not in {"admin","power-user"}:
        raise HTTPException(403, "Administrator or Power User access required")
    return user


@router.get("/admin/matches/export-jsonl")
def export_all_matches_jsonl(_: dict = Depends(scorer_admin)):
    """Export every Scorer match as portable JSON Lines (manifest + one record per match)."""
    match_rows = rows("SELECT id FROM matches ORDER BY created_at, id")
    exported_at = int(time.time())
    lines = [json.dumps({
        "record_type": "manifest",
        "format": "indian-family-scorer-matches-jsonl",
        "format_version": 1,
        "exported_at": exported_at,
        "match_count": len(match_rows),
    }, separators=(",", ":"), ensure_ascii=False)]
    for item in match_rows:
        detail = match_detail(item["id"])
        if detail is not None:
            lines.append(json.dumps({
                "record_type": "match",
                "format_version": 1,
                "data": detail,
            }, separators=(",", ":"), ensure_ascii=False))
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(
        content=payload,
        media_type="application/x-ndjson; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="scorer-matches-{stamp}.jsonl"',
            "Cache-Control": "no-store",
        },
    )


_MATCH_TRANSFER_DIR = DB_PATH.parent / "match_data_management"
_MATCH_STAGE_DIR = _MATCH_TRANSFER_DIR / "staging"
_MATCH_BACKUP_DIR = _MATCH_TRANSFER_DIR / "backups"
_MATCH_AUDIT = _MATCH_TRANSFER_DIR / "audit.jsonl"


def _transfer_dirs():
    _MATCH_STAGE_DIR.mkdir(parents=True, exist_ok=True)
    _MATCH_BACKUP_DIR.mkdir(parents=True, exist_ok=True)


def _json_canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _active_scoring_locks():
    cutoff=int(time.time())-120
    return int(row("SELECT COUNT(*) AS n FROM matches WHERE status='live' AND scoring_lock_token<>'' AND scoring_lock_at>=?",(cutoff,))["n"] or 0)


def _backup_scorer_db(reason, batch_id="", user=None):
    _transfer_dirs()
    stamp=datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_id=f"{stamp}-{uuid.uuid4().hex[:8]}"
    path=_MATCH_BACKUP_DIR/f"{backup_id}.db"
    source=sqlite3.connect(str(DB_PATH))
    target=sqlite3.connect(str(path))
    try:
        source.backup(target)
    finally:
        target.close(); source.close()
    meta={"backup_id":backup_id,"created_at":int(time.time()),"reason":reason,
          "batch_id":batch_id,"administrator":(user or {}).get("player_id",""),"filename":path.name}
    (_MATCH_BACKUP_DIR/f"{backup_id}.json").write_text(json.dumps(meta,ensure_ascii=False),encoding="utf-8")
    return meta


def _parse_transfer(content):
    records=[]; manifest=None; invalid=[]
    for line_no,line in enumerate(str(content or "").splitlines(),1):
        if not line.strip(): continue
        try: obj=json.loads(line)
        except Exception as exc:
            invalid.append({"line":line_no,"reason":f"Invalid JSON: {exc}"}); continue
        if obj.get("record_type")=="manifest":
            if manifest is None: manifest=obj
            continue
        if obj.get("record_type")!="match" or not isinstance(obj.get("data"),dict):
            invalid.append({"line":line_no,"reason":"Unsupported record type"}); continue
        records.append(obj["data"])
    if not manifest or manifest.get("format")!="indian-family-scorer-matches-jsonl" or int(manifest.get("format_version",0) or 0)!=1:
        invalid.append({"line":0,"reason":"Missing or unsupported Scorer JSONL manifest"})
    return manifest or {},records,invalid


def _transfer_analysis(content):
    manifest,records,invalid=_parse_transfer(content)
    new=[]; duplicates=[]; conflicts=[]; missing_players=set()
    known_players={x["id"] for x in rows("SELECT id FROM players")}
    dates=[]
    for detail in records:
        m=detail.get("match") or {}; mid=str(m.get("id") or "")
        if not mid:
            invalid.append({"line":0,"reason":"Match without id"}); continue
        for key in ("player_a1_id","player_a2_id","player_b1_id","player_b2_id"):
            pid=str(m.get(key) or "")
            if pid and pid not in known_players: missing_players.add(pid)
        current=match_detail(mid)
        if current is None: new.append(mid)
        elif _json_canonical(current)==_json_canonical(detail): duplicates.append(mid)
        else: conflicts.append(mid)
        ts=m.get("created_at") or m.get("started_at")
        if ts: dates.append(int(ts))
    status="blocked" if invalid or conflicts or missing_players else "ready"
    return {"status":status,"manifest":manifest,"records":len(records),"new":len(new),
            "new_ids":new,"duplicates":len(duplicates),"duplicate_ids":duplicates,
            "conflicts":len(conflicts),"conflict_ids":conflicts,"invalid":invalid,
            "missing_players":sorted(missing_players),
            "date_start":min(dates) if dates else None,"date_end":max(dates) if dates else None}


def _insert_dict(c, table, data):
    cols={x["name"] for x in c.execute(f"PRAGMA table_info({table})").fetchall()}
    payload={k:v for k,v in dict(data).items() if k in cols}
    if not payload: raise ValueError(f"No compatible fields for {table}")
    names=list(payload); marks=",".join("?" for _ in names)
    c.execute(f"INSERT INTO {table} ({','.join(names)}) VALUES ({marks})",[payload[k] for k in names])


def _merge_transfer(content):
    analysis=_transfer_analysis(content)
    if analysis["status"]!="ready":
        raise ValueError("Import is blocked. Resolve conflicts, invalid records, or missing players before approval.")
    _,records,_=_parse_transfer(content)
    new_ids=set(analysis["new_ids"])
    with connect() as c:
        for detail in records:
            m=detail.get("match") or {}
            if m.get("id") not in new_ids: continue
            _insert_dict(c,"matches",m)
            for g in detail.get("games") or []: _insert_dict(c,"games",g)
            for e in detail.get("events") or []: _insert_dict(c,"point_events",e)
            for s in detail.get("player_stats") or []:
                pid=s.get("player_id") or s.get("id")
                if not pid: continue
                stat={"match_id":m["id"],"player_id":pid,"points":s.get("points",0),
                      "unforced_errors":s.get("unforced_errors",0),"service_faults":s.get("service_faults",0),
                      "service_returns":s.get("service_returns",0),"forced_errors":s.get("forced_errors",0),
                      "manual_override":s.get("manual_override",0)}
                _insert_dict(c,"match_player_stats",stat)
    return analysis


@router.post("/admin/matches/import/stage")
def stage_matches_jsonl(data: dict, user: dict = Depends(scorer_admin)):
    content=str(data.get("content") or "")
    if not content.strip(): raise HTTPException(400,"Select a JSONL export file")
    if len(content.encode("utf-8")) > 25*1024*1024: raise HTTPException(413,"Import file exceeds 25 MB")
    analysis=_transfer_analysis(content)
    _transfer_dirs()
    batch_id=f"import-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    digest=hashlib.sha256(content.encode("utf-8")).hexdigest()
    stage={"batch_id":batch_id,"filename":str(data.get("filename") or "matches.jsonl")[:200],
           "sha256":digest,"created_at":int(time.time()),"administrator":user.get("id") or user.get("player_id",""),
           "analysis":analysis,"content":content}
    (_MATCH_STAGE_DIR/f"{batch_id}.json").write_text(json.dumps(stage,ensure_ascii=False),encoding="utf-8")
    return {k:v for k,v in stage.items() if k!="content"}


def _load_stage(batch_id):
    _transfer_dirs()
    safe=re.sub(r"[^A-Za-z0-9_-]","",batch_id)
    path=_MATCH_STAGE_DIR/f"{safe}.json"
    if not path.exists(): raise HTTPException(404,"Staged import not found")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/admin/matches/import/{batch_id}")
def review_matches_import(batch_id: str, _: dict = Depends(scorer_admin)):
    stage=_load_stage(batch_id)
    stage["analysis"]=_transfer_analysis(stage["content"])
    return {k:v for k,v in stage.items() if k!="content"}


@router.post("/admin/matches/import/{batch_id}/approve")
def approve_matches_import(batch_id: str, data: dict, user: dict = Depends(scorer_admin)):
    if str(data.get("authorization") or "")!="APPROVE":
        raise HTTPException(400,'Type APPROVE to authorize the merge')
    if _active_scoring_locks(): raise HTTPException(409,"Import blocked while live scoring is active")
    stage=_load_stage(batch_id)
    analysis=_transfer_analysis(stage["content"])
    if analysis["status"]!="ready": raise HTTPException(409,"Import review is blocked; resolve reported issues first")
    backup=_backup_scorer_db("before_import",batch_id,user)
    try:
        result=_merge_transfer(stage["content"])
    except Exception as exc:
        raise HTTPException(409,f"Merge failed; database transaction rolled back. Backup {backup['backup_id']} is available. {exc}")
    audit={"event":"import_approved","batch_id":batch_id,"backup_id":backup["backup_id"],
           "administrator":user.get("id") or user.get("player_id",""),"created_at":int(time.time()),
           "sha256":stage["sha256"],"new_matches":result["new"],"duplicates":result["duplicates"]}
    with _MATCH_AUDIT.open("a",encoding="utf-8") as f:f.write(json.dumps(audit,ensure_ascii=False)+"\n")
    return {"status":"merged","backup":backup,"analysis":result}


@router.get("/admin/matches/backups")
def list_match_backups(_: dict = Depends(scorer_admin)):
    _transfer_dirs(); items=[]
    for p in sorted(_MATCH_BACKUP_DIR.glob("*.json"),reverse=True):
        try: items.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception: pass
    return {"items":items[:50]}


@router.post("/admin/matches/backups/{backup_id}/rollback")
def rollback_match_backup(backup_id: str, data: dict, user: dict = Depends(scorer_admin)):
    if str(data.get("authorization") or "")!="ROLLBACK":
        raise HTTPException(400,'Type ROLLBACK to authorize restore')
    if _active_scoring_locks(): raise HTTPException(409,"Rollback blocked while live scoring is active")
    safe=re.sub(r"[^A-Za-z0-9_-]","",backup_id); source=_MATCH_BACKUP_DIR/f"{safe}.db"
    if not source.exists(): raise HTTPException(404,"Backup not found")
    safety=_backup_scorer_db("before_rollback",backup_id,user)
    src=sqlite3.connect(str(source)); dst=sqlite3.connect(str(DB_PATH))
    try: src.backup(dst)
    finally: dst.close(); src.close()
    with _MATCH_AUDIT.open("a",encoding="utf-8") as f:
        f.write(json.dumps({"event":"rollback","backup_id":backup_id,"safety_backup_id":safety["backup_id"],
                            "administrator":user.get("id") or user.get("player_id",""),"created_at":int(time.time())})+"\n")
    return {"status":"restored","restored_backup_id":backup_id,"safety_backup":safety}



@router.post("/auth/check")
def auth_check(data: dict):
    login=str(data.get("login", "")).strip()
    if not login:
        return {"exists": False, "message": "Enter your player first name or email address."}
    p=get_player_by_login(login)
    if not p:
        return {"exists": False, "message": "Player name or email was not found. Please contact the administrator."}
    if int(p["blocked"] or 0):
        return {"exists": True, "blocked": True, "message": "This player account is blocked. Please contact the administrator."}
    return {"exists": True, "blocked": False, "username": p["username"], "name": p["name"],
            "email": p["email"], "first_login": not bool(p["password_hash"]),
            "message": "First login: leave password blank." if not p["password_hash"] else "Enter your saved password."}


@router.post("/auth/login")
def auth_login(data: dict, request: Request):
    login_value=str(data.get("login", "")); password=str(data.get("password", ""))
    p, error=player_login(login_value, password)
    ip=request.client.host if request.client else ""; ua=request.headers.get("user-agent","")[:500]
    if error:
        log_auth_event("login_failed", False, "", login_value, "", ip, ua, error)
        raise HTTPException(401, error)
    token=create_session(p["id"], p["role"], request)
    log_auth_event("login_success", True, p["id"], login_value, token, ip, ua, "player login")
    return {"token":token,"role":p["role"],"player":{"id":p["id"],"name":p["name"],"email":p["email"],"username":p["username"],"must_change_password":bool(p["must_change_password"]),"role":p["role"]}}


@router.post("/auth/admin-login")
def auth_admin_login(data: dict, request: Request):
    login_value=str(data.get("login", data.get("email", ""))); password=str(data.get("password", ""))
    token=admin_login(login_value, password, request)
    if not token: raise HTTPException(401, "Invalid administrator credentials")
    admin=row("SELECT * FROM players WHERE id='__scorer_admin__'")
    return {"token":token,"role":"admin","admin":{"name":admin["name"],"role":"admin","email":admin["email"],"username":admin["username"]}}


@router.get("/auth/me")
def auth_me(user=Depends(scorer_user)):
    return user


@router.post("/auth/password")
def auth_password(data: dict, user=Depends(scorer_session_user)):
    new=str(data.get("new_password", ""))
    if len(new)<8: raise HTTPException(400,"Password must be at least 8 characters")
    ok,error=set_password(user["player_id"],str(data.get("current_password", "")),new)
    if not ok: raise HTTPException(400,error)
    return {"status":"updated"}


@router.post("/auth/logout")
def auth_logout(request: Request):
    logout(_bearer(request)); return {"status":"logged_out"}

@router.get("/admin/identity")
def admin_identity(_: dict = Depends(scorer_admin)):
    p=row("SELECT id,name,email,username,role,created_at,updated_at FROM players WHERE id='__scorer_admin__'")
    return {"admin":dict(p) if p else {}}

@router.put("/admin/identity")
def admin_identity_update(data: dict, user: dict = Depends(scorer_admin)):
    name=str(data.get("name","")).strip() or "Scorer Administrator"
    email=str(data.get("email","")).strip().lower()
    username=str(data.get("username","")).strip() or "administrator"
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$",email): raise HTTPException(400,"Enter a valid administrator email address")
    if not re.match(r"^[A-Za-z0-9._-]{3,64}$",username): raise HTTPException(400,"Administrator username must be 3-64 characters using letters, numbers, dot, underscore or hyphen")
    try: update_scorer_admin_identity(name,email,username)
    except ValueError as exc: raise HTTPException(409,str(exc))
    log_auth_event("identity_updated",True,"__scorer_admin__",email,user.get("token",""),details="administrator name/username/email updated")
    return {"status":"updated","name":name,"email":email,"username":username}

@router.get("/admin/overview")
def admin_overview(_: dict = Depends(scorer_admin)):
    return admin_dashboard_summary()

@router.post("/admin/sessions/{token}/revoke")
def admin_revoke_session(token: str, user: dict = Depends(scorer_admin)):
    if token==user.get("token"): raise HTTPException(400,"Use Logout to end your current administrator session")
    if not revoke_session(token): raise HTTPException(404,"Session not found")
    log_auth_event("session_revoked",True,user.get("id") or user.get("player_id",""),details="administrator revoked a session")
    return {"status":"revoked"}

@router.post("/players/{player_id}/revoke-sessions")
def admin_revoke_player_sessions(player_id: str, _: dict = Depends(scorer_admin)):
    if not row("SELECT id FROM players WHERE id=?",(player_id,)): raise HTTPException(404,"Player not found")
    return {"status":"revoked","count":revoke_all_player_sessions(player_id)}

@router.delete("/players/{player_id}")
def admin_delete_player(player_id: str, _: dict = Depends(scorer_admin)):
    ok,error=delete_player_account(player_id)
    if not ok: raise HTTPException(409 if error and 'history' in error else 404,error)
    log_auth_event("account_deleted",True,player_id,details="player account deleted by administrator")
    return {"status":"deleted"}



class PlayerPictureIn(BaseModel):
    source: str = Field(default="album", pattern=r"^(album|external|none)$")
    album_id: str = Field(default="", max_length=120)
    image: str = Field(default="", max_length=15_000_000)


class PlayerIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(default="", max_length=200)
    username: str = Field(default="", max_length=80)
    phone: str = Field(default="", max_length=30)
    club: str = Field(default="", max_length=120)
    skill_level: str = Field(default="Intermediate", pattern=r"^(Professional|Advanced|Intermediate\+\+|Intermediate|Coach)$")
    notes: str = Field(default="", max_length=1000)
    album_id: str = Field(default="", max_length=120)
    role: str = Field(default="scorer", pattern=r"^(read-only|scorer|power-user|admin)$")
    blocked: bool = False


class ExpenseSessionIn(BaseModel):
    expense_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    player_ids: list[str] = Field(min_length=1)
    manual_player_ids: list[str] = Field(default_factory=list)
    court_count: float = Field(default=1, ge=0)
    court_hours: float = Field(default=1, ge=0)
    shuttle_count: float = Field(default=0, ge=0)
    notes: str = Field(default="", max_length=1000)
    idempotency_key: str = Field(default="", max_length=120)
    override_total: float | None = Field(default=None, ge=0, le=100000000)
    override_reason: str = Field(default="", max_length=1000)

class ExpenseLedgerIn(BaseModel):
    settlement_start: str = ""
    settlement_end: str = ""
    player_id: str
    entry_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    entry_type: str = Field(pattern=r"^(payment|community_fund|expense_adjustment|credit|refund|other)$")
    amount: float = Field(gt=0)
    notes: str = Field(default="", max_length=1000)

class ExpenseConfigIn(BaseModel):
    court_rate_hour: float = Field(ge=0)
    shuttle_rate: float = Field(ge=0)

class ExpenseItemIn(BaseModel):
    name: str = Field(min_length=1,max_length=80)
    unit: str = Field(default="each",pattern=r"^(each|hour|half_hour|fixed)$")
    rate: float = Field(ge=0)
    active: bool = True

class ExpenseJobIn(BaseModel):
    period: str = Field(default="today",pattern=r"^(today|weekly|monthly|yearly|custom)$")
    start_date: str = ""
    end_date: str = ""

class TeamIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    captain_player_id: str = ""
    player_ids: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=1000)
    album_id: str = Field(default="", max_length=120)


class MatchIn(BaseModel):
    match_type: str = Field(pattern="^(singles|doubles|team)$")
    best_of: Literal[1,3,5] = 3
    team_a_id: str = ""
    team_b_id: str = ""
    player_a1_id: str = ""
    player_a2_id: str = ""
    player_b1_id: str = ""
    player_b2_id: str = ""
    match_note: str = Field(default="", max_length=160)


class GenerateMatchesIn(BaseModel):
    match_type: str = Field(default="doubles", pattern="^(singles|doubles)$")
    player_ids: list[str] = Field(min_length=2)
    skill_levels: list[str] = Field(default_factory=lambda: ["Intermediate","Intermediate++","Advanced","Coach"])
    start_at: int
    end_at: int
    duration_minutes: int = Field(default=20, ge=5, le=180)
    best_of: Literal[1,3,5] = 1
    preview: bool = False


class BulkDeleteMatchesIn(BaseModel):
    match_ids: list[str] = Field(min_length=1)

class GameEditIn(BaseModel):
    id: str
    score_a: int = Field(ge=0, le=30)
    score_b: int = Field(ge=0, le=30)
    winner_side: str = Field(default="", pattern="^(|A|B)$")


class MatchEditIn(BaseModel):
    best_of: Literal[1, 3, 5] | None = None
    status: str | None = Field(default=None, pattern="^(live|completed)$")
    winner_side: str | None = Field(default=None, pattern="^(|A|B)$")
    current_game: int | None = Field(default=None, ge=1)
    team_a_id: str | None = None
    team_b_id: str | None = None
    player_a1_id: str | None = None
    player_a2_id: str | None = None
    player_b1_id: str | None = None
    player_b2_id: str | None = None
    match_note: str | None = Field(default=None, max_length=160)
    games: list[GameEditIn] = Field(default_factory=list)
    player_stats: list[dict] = Field(default_factory=list)


class PointIn(BaseModel):
    side: str = Field(pattern="^(A|B)$")
    event_type: str = Field(default="point", pattern="^(point|winner|error)$")
    error_type: str = Field(default="", pattern="^(|service_error|service_return|unforced_error|forced_error)$")
    player_id: str = ""
    opponent_player_id: str = ""
    point_count: int = Field(default=1, ge=1, le=9999)
    error_count: int = Field(default=1, ge=1, le=9999)


class PeriodIn(BaseModel):
    period: str = Field(pattern="^(weekly|monthly|yearly)$")

class ErrorAdjustIn(BaseModel):
    player_id: str
    error_type: str = Field(pattern="^(service_error|service_return|unforced_error|forced_error)$")
    delta: Literal[-1, 1] = 1
    client_event_id: str = Field(default="", max_length=120)


@router.get("/health")
def scorer_health(_: dict = Depends(scorer_user)):
    return {"status": "ok", "service": "badminton-scorer"}


@router.get("/players")
def players(_: dict = Depends(scorer_user)):
    items=[dict(x) for x in rows("SELECT p.*, a.image AS album_image FROM players p LEFT JOIN album a ON a.id=p.album_id WHERE p.id<>'__scorer_admin__' ORDER BY p.name COLLATE NOCASE")]
    profiles=[]
    for item in items:
        stats=player_stats(item["id"])
        matches=max(1, int(stats["matches"] or 0))
        error_total=sum(int(stats[key] or 0) for key in ("service_faults", "service_returns", "unforced_errors", "forced_errors"))
        profiles.append({**item, "wins":stats["wins"], "losses":stats["losses"], "matches":stats["matches"], "win_rate":stats["win_rate"],
                        "error_average_per_game":round(error_total/matches, 2) if stats["matches"] else 0,
                        "error_total":error_total})
    ranked=sorted(profiles, key=lambda x:(x["error_average_per_game"], x["error_total"], -x["win_rate"], -x["matches"] if "matches" in x else 0, -x["wins"], x["name"].lower()))
    rank_by_id={item["id"]:index for index,item in enumerate(ranked, 1)}
    return {"items":[{**item, "rank":rank_by_id[item["id"]]} for item in profiles]}


def _validate_player_album(album_id: str):
    album_id = (album_id or "").strip()
    if album_id and not row("SELECT id FROM album WHERE id=?", (album_id,)):
        raise HTTPException(400, "Selected album picture was not found")
    return album_id


@router.post("/players")
def add_player(data: PlayerIn, _: dict = Depends(scorer_admin)):
    data.album_id = _validate_player_album(data.album_id)
    if row("SELECT id FROM players WHERE lower(trim(name))=lower(trim(?))", (data.name,)):
        raise HTTPException(409, "A player with this name already exists")
    try:
        player_id=create_player(data.model_dump())
    except ValueError as exc:
        raise HTTPException(409,str(exc))
    return {"id":player_id,"username":(data.username.strip().lower() if data.username else data.name.strip().split()[0].lower()),"status":"created","must_change_password":True}


@router.put("/players/{player_id}")
def edit_player(player_id: str, data: PlayerIn, _: dict = Depends(scorer_admin)):
    data.album_id = _validate_player_album(data.album_id)
    if not row("SELECT id FROM players WHERE id=?", (player_id,)):
        raise HTTPException(404, "Player not found")
    try: update_player(player_id, data.model_dump())
    except ValueError as exc: raise HTTPException(409,str(exc))
    set_player_access(player_id, blocked=data.blocked, role=data.role)
    return {"id": player_id, "status": "updated"}


@router.put("/players/{player_id}/picture")
def edit_player_picture(player_id: str, data: PlayerPictureIn, _: dict = Depends(scorer_admin)):
    current = row("SELECT * FROM players WHERE id=?", (player_id,))
    if not current:
        raise HTTPException(404, "Player not found")
    old_external = current["profile_image"] or ""
    if data.source == "album":
        album_id = _validate_player_album(data.album_id)
        if not album_id:
            raise HTTPException(400, "Select an Album picture or choose External computer picture")
        new_image = ""
    elif data.source == "external":
        album_id = ""
        new_image = _save_player_image(data.image)
    else:
        album_id = ""
        new_image = ""
    if old_external and old_external.startswith("/static/scorer_player_photos/"):
        old_file = PLAYER_PHOTO_DIR / Path(old_external).name
        if old_file.exists():
            old_file.unlink()
    set_player_picture(player_id, album_id=album_id, profile_image=new_image)
    return {"status": "updated", "id": player_id}


@router.post("/players/{player_id}/reset-password")
def reset_password(player_id: str, _: dict = Depends(scorer_admin)):
    p=row("SELECT * FROM players WHERE id=?", (player_id,))
    if not p: raise HTTPException(404,"Player not found")
    set_player_access(player_id, password_hash="", must_change=1)
    invalidate_player_sessions(player_id)
    return {"status":"reset","username":p["username"],"must_change_password":True}


@router.post("/players/{player_id}/block")
def block_player(player_id: str, data: dict, _: dict = Depends(scorer_admin)):
    p=row("SELECT id FROM players WHERE id=?", (player_id,))
    if not p: raise HTTPException(404,"Player not found")
    blocked=bool(data.get("blocked", True))
    set_player_access(player_id, blocked=blocked)
    if blocked: invalidate_player_sessions(player_id)
    return {"status":"blocked" if blocked else "unblocked","blocked":blocked}


@router.get("/players/{player_id}")
def player(player_id: str, _: dict = Depends(scorer_user)):
    p = row("SELECT * FROM players WHERE id=?", (player_id,))
    if not p:
        raise HTTPException(404, "Player not found")
    return {"player": dict(p), "statistics": player_stats(player_id)}


@router.get("/players/{player_id}/statistics")
def player_statistics(player_id: str, period: str = "", _: dict = Depends(scorer_user)):
    if not row("SELECT id FROM players WHERE id=?", (player_id,)):
        raise HTTPException(404, "Player not found")
    if period:
        now = datetime.now(timezone.utc)
        if period == "week":
            start = now - timedelta(days=7)
        elif period == "month":
            start = now - timedelta(days=30)
        elif period == "year":
            start = now - timedelta(days=365)
        else:
            raise HTTPException(400, "period must be week, month or year")
        return player_stats(player_id, int(start.timestamp()), int(now.timestamp()) + 1)
    return player_stats(player_id)


SCORER_BUSINESS_TZ = ZoneInfo("Asia/Kolkata")




from .engines.expenses.service import (
    _expense_snapshot, _expense_audit, _match_players_for_date,
    _expense_session_item, _expense_activity_for_day,
    _upsert_automatic_expense, _run_expense_job, _create_batch_expense,
)

from .expense_scheduler import start_expense_scheduler
start_expense_scheduler(_run_expense_job, SCORER_BUSINESS_TZ)

@router.post("/expenses/jobs/run")
def run_expense_job(data: ExpenseJobIn, user: dict = Depends(expense_manager)):
    return _run_expense_job(data.period,data.start_date,data.end_date,"manual",user.get("player_id") or user.get("id") or "__scorer_admin__")

@router.get("/expenses/jobs")
def expense_jobs(page: int=1, limit: int=10, status: str="", trigger: str="", _: dict = Depends(expense_manager)):
    page=max(1,page); limit=max(1,min(limit,100))
    where=[]; params=[]
    if status:
        where.append("status=?");params.append(status)
    if trigger:
        where.append("trigger_type=?");params.append(trigger)
    clause=(" WHERE "+" AND ".join(where)) if where else ""
    total=row("SELECT COUNT(*) AS n FROM expense_jobs"+clause,tuple(params))["n"]
    items=[dict(x) for x in rows("SELECT * FROM expense_jobs"+clause+" ORDER BY started_at DESC,id DESC LIMIT ? OFFSET ?",tuple(params+[limit,(page-1)*limit]))]
    return {"items":items,"total":total,"page":page,"limit":limit}

@router.get("/expenses/jobs/export")
def export_expense_jobs(status: str="", trigger: str="", start_date: str="", end_date: str="", _: dict = Depends(expense_manager)):
    """Export all filtered executions, not just the current UI page."""
    where=[]; params=[]
    if status:
        where.append("status=?");params.append(status)
    if trigger:
        where.append("trigger_type=?");params.append(trigger)
    if start_date:
        try: date.fromisoformat(start_date)
        except ValueError: raise HTTPException(400,"Invalid start_date")
        where.append("end_date>=?");params.append(start_date)
    if end_date:
        try: date.fromisoformat(end_date)
        except ValueError: raise HTTPException(400,"Invalid end_date")
        where.append("start_date<=?");params.append(end_date)
    clause=(" WHERE "+" AND ".join(where)) if where else ""
    import io
    out=io.StringIO(newline="")
    writer=csv.writer(out)
    writer.writerow(["Job ID","Period","Start","End","Trigger","Status","Progress (%)","Records","Warnings","Started At","Completed At","Details"])
    for job in rows("SELECT * FROM expense_jobs"+clause+" ORDER BY started_at DESC,id DESC",tuple(params)):
        writer.writerow([job["id"],job["period"],job["start_date"],job["end_date"],job["trigger_type"],job["status"],job["progress"],job["records"],job["warnings"],job["started_at"],job["completed_at"],job["details"]])
    return Response(content="\ufeff"+out.getvalue(),media_type="text/csv; charset=utf-8",headers={"Content-Disposition":'attachment; filename="expense-jobs.csv"'})


class ExpenseJobCleanupIn(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=100)

@router.post("/admin/expenses/jobs/cleanup")
def cleanup_duplicate_expense_jobs(data: ExpenseJobCleanupIn, user: dict = Depends(scorer_admin)):
    """Remove eligible older duplicate job history, retaining the newest per group.

    Mixed selections are processed partially rather than rejected as a whole.
    Financial expense sessions and allocations are never changed.
    """
    ids = list(dict.fromkeys(data.job_ids))
    if len(ids) > 100:
        raise HTTPException(400, "Select at most 100 jobs")
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        found = c.execute("SELECT * FROM expense_jobs WHERE id IN (" + ",".join("?" for _ in ids) + ")", ids).fetchall()
        by_id = {j["id"]: j for j in found}
        removed = []
        skipped = []
        groups = {}
        for job_id in ids:
            j = by_id.get(job_id)
            if j is None:
                skipped.append({"id": job_id, "reason": "Job no longer exists"})
                continue
            if j["status"] in ("running", "queued"):
                skipped.append({"id": job_id, "reason": "Active job protected"})
                continue
            key = (j["job_type"], j["period"], j["start_date"], j["end_date"], j["trigger_type"])
            if key not in groups:
                groups[key] = c.execute("""SELECT id,status,started_at FROM expense_jobs
                    WHERE job_type=? AND period=? AND start_date=? AND end_date=? AND trigger_type=?
                    ORDER BY started_at DESC,id DESC""", key).fetchall()
            group = groups[key]
            if len(group) < 2 or group[0]["id"] == job_id:
                skipped.append({"id": job_id, "reason": "Newest or only job retained"})
                continue
            removed.append(job_id)
        for job_id in removed:
            _expense_audit(c, "expense_job", job_id, "duplicate_cleanup", user,
                           before=dict(by_id[job_id]), after={"reason": "older duplicate history"})
        if removed:
            c.execute("DELETE FROM expense_jobs WHERE id IN (" + ",".join("?" for _ in removed) + ")", removed)
    return {"removed": len(removed), "ids": removed, "skipped": skipped,
            "skipped_count": len(skipped)}


class ExpenseJobUpdateIn(BaseModel):
    notes: str = Field(default="", max_length=1000)

@router.put("/admin/expenses/jobs/{job_id}")
def modify_expense_job(job_id: str, data: ExpenseJobUpdateIn, user: dict = Depends(scorer_admin)):
    """Edit job annotations only; financial amounts use the linked expense Modify form."""
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        old=c.execute("SELECT * FROM expense_jobs WHERE id=?",(job_id,)).fetchone()
        if not old: raise HTTPException(404,"Expense job not found")
        if old["status"] in ("running","queued"): raise HTTPException(409,"Active jobs cannot be modified")
        detail=json.loads(old["details"] or "[]")
        if not isinstance(detail,list): detail=[]
        detail.append({"admin_note":data.notes,"updated_at":int(time.time())})
        c.execute("UPDATE expense_jobs SET details=? WHERE id=?",(json.dumps(detail),job_id))
        _expense_audit(c,"expense_job",job_id,"admin_note",user,before=dict(old),after={"note":data.notes})
    return {"status":"updated"}

@router.delete("/admin/expenses/jobs/{job_id}")
def delete_expense_job(job_id: str, user: dict = Depends(scorer_admin)):
    """Delete history only, never linked financial sessions; audit persists."""
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        old=c.execute("SELECT * FROM expense_jobs WHERE id=?",(job_id,)).fetchone()
        if not old: raise HTTPException(404,"Expense job not found")
        if old["status"] in ("running","queued"): raise HTTPException(409,"Active jobs cannot be deleted")
        _expense_audit(c,"expense_job",job_id,"admin_delete",user,before=dict(old),after={"financial_records_preserved":True})
        c.execute("DELETE FROM expense_jobs WHERE id=?",(job_id,))
    return {"status":"deleted","financial_records_preserved":True}

@router.get("/expenses/jobs/{job_id}/report")
def expense_job_report(job_id: str, _: dict = Depends(expense_manager)):
    job=row("SELECT * FROM expense_jobs WHERE id=?",(job_id,))
    if not job: raise HTTPException(404,"Expense job not found")
    out=BytesIO(); import io
    wrapper=io.TextIOWrapper(out,encoding="utf-8-sig",newline="",write_through=True)
    writer=csv.writer(wrapper)
    writer.writerow(["Job ID","Period","Start","End","Trigger","Status","Records","Warnings","Progress"])
    writer.writerow([job["id"],job["period"],job["start_date"],job["end_date"],job["trigger_type"],job["status"],job["records"],job["warnings"],job["progress"]])
    writer.writerow([]);writer.writerow(["Date","Session ID","Warnings / Error"])
    for detail in json.loads(job["details"] or "[]"):
        writer.writerow([detail.get("date",""),detail.get("session_id",""),"; ".join(detail.get("warnings",[])) or detail.get("error","")])
    wrapper.flush()
    return Response(content=out.getvalue(),media_type="text/csv; charset=utf-8",headers={"Content-Disposition":f'attachment; filename="expense-job-{job_id}.csv"'})


@router.get("/expenses/records")
def expense_records(period: str="today", start_date: str="", end_date: str="", month: int=0, year: int=0,
                    player_id: str="", source: str="", _: dict = Depends(scorer_user)):
    sd,ed=_expense_period_dates(period,start_date,end_date,month,year)
    sessions=[_expense_session_item(s) for s in rows("SELECT * FROM expense_sessions WHERE voided=0 AND expense_date>=? AND expense_date<=? ORDER BY expense_date DESC,created_at DESC",(sd.isoformat(),ed.isoformat()))]
    if player_id: sessions=[s for s in sessions if any(p["player_id"]==player_id for p in s["participants"])]
    # Filter by the session's creation mode, not the individual players' provenance.
    # Existing legacy sessions default to manual after the additive schema migration.
    if source in ("manual", "automatic"):
        sessions=[s for s in sessions if (s.get("generation_mode") or "manual")==source]
    return {"period":period,"start":sd.isoformat(),"end":ed.isoformat(),"sessions":sessions}

class ExpenseRecordsPdfIn(BaseModel):
    session_ids: list[str] = Field(default_factory=list, max_length=500)

@router.post("/expenses/records/export/pdf")
def expense_records_pdf(data: ExpenseRecordsPdfIn, period: str="today", start_date: str="", end_date: str="", month: int=0, year: int=0,
                        player_id: str="", source: str="", _: dict = Depends(scorer_user)):
    """PDF of the same filtered, all-page expense records as the browser CSV export."""
    from xml.sax.saxutils import escape as xml_escape
    sd, ed = _expense_period_dates(period, start_date, end_date, month, year)
    sessions = [_expense_session_item(s) for s in rows(
        "SELECT * FROM expense_sessions WHERE voided=0 AND expense_date>=? AND expense_date<=? ORDER BY expense_date DESC,created_at DESC",
        (sd.isoformat(), ed.isoformat()))]
    if player_id:
        sessions = [s for s in sessions if any(p["player_id"] == player_id for p in s["participants"])]
    if source in ("manual", "automatic"):
        sessions = [s for s in sessions if (s.get("generation_mode") or "manual") == source]
    if data.session_ids:
        selected = set(data.session_ids)
        sessions = [s for s in sessions if s["id"] in selected]
    styles = getSampleStyleSheet()
    small = ParagraphStyle("ExpenseCell", parent=styles["Normal"], fontSize=7, leading=9)
    header = ParagraphStyle("ExpenseHead", parent=small, fontName="Helvetica-Bold", textColor=colors.white)
    def cell(value, style=small):
        return Paragraph(xml_escape(str(value)), style)
    columns = ["Date", "Created", "Players", "Source", "Courts", "Hours", "Shuttles", "Total", "Per Head"]
    table_data = [[cell(v, header) for v in columns]]
    for s in sessions:
        unique_players = len({p["player_id"] for p in s["participants"] if p.get("player_id")})
        per_head = f"{float(s['total'])/unique_players:,.2f}" if unique_players else "—"
        created = datetime.fromtimestamp(int(s["created_at"]), tz=ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y %I:%M %p") if s.get("created_at") else "—"
        values = [s["expense_date"], created, ", ".join(p["name"] for p in s["participants"]),
                  "Automated" if s.get("generation_mode") == "automatic" else "Manual",
                  s["court_count"], s["court_hours"], s["shuttle_count"],
                  f"{float(s['total']):,.2f}", per_head]
        table_data.append([cell(v) for v in values])
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=22, rightMargin=22, topMargin=28, bottomMargin=25)
    story = [Paragraph("Scorer Expense Records", styles["Title"]),
             Paragraph(f"{xml_escape(sd.isoformat())} to {xml_escape(ed.isoformat())} | {len(sessions)} record(s) | Amounts in INR", styles["Normal"]), Spacer(1, 12)]
    t = Table(table_data, colWidths=[65, 94, 218, 65, 43, 42, 47, 63, 63], repeatRows=1, hAlign="LEFT")
    t.setStyle(TableStyle([("BACKGROUND", (0,0),(-1,0),colors.HexColor("#145443")),
                           ("VALIGN", (0,0),(-1,-1),"TOP"),
                           ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f2f8f5")]),
                           ("BOTTOMPADDING",(0,0),(-1,-1),7),
                           ("TOPPADDING",(0,0),(-1,-1),7),
                           ("LINEBELOW",(0,0),(-1,0),0.5,colors.HexColor("#d5e3da"))]))
    story.append(t)
    doc.build(story)
    return Response(content=buf.getvalue(), media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="expense-records.pdf"'})

class BulkRemoveExpenseSessionsIn(BaseModel):
    session_ids: list[str] = Field(min_length=1, max_length=500)

@router.post("/expenses/sessions/bulk-remove")
def bulk_remove_expense_sessions(data: BulkRemoveExpenseSessionsIn, user: dict = Depends(scorer_admin)):
    """Remove selected active sessions atomically, retaining audit snapshots for recovery."""
    ids=data.session_ids
    if len(ids)!=len(set(ids)):
        raise HTTPException(400,"Duplicate expense record IDs")
    now=int(time.time());actor=user.get("id") or user.get("player_id","")
    with connect() as c:
        found=c.execute("SELECT * FROM expense_sessions WHERE id IN ("+",".join("?" for _ in ids)+") AND voided=0",tuple(ids)).fetchall()
        if len(found)!=len(ids):
            raise HTTPException(409,"Some selected expense records no longer exist or were already removed. Refresh and retry.")
        for old in found:
            session_id=old["id"]
            participants=[dict(p) for p in c.execute("SELECT * FROM expense_participants WHERE session_id=? ORDER BY player_id",(session_id,)).fetchall()]
            before={"session":dict(old),"participants":participants}
            c.execute("UPDATE expense_sessions SET voided=1,voided_by=?,voided_at=?,void_reason=?,updated_by=?,updated_at=? WHERE id=? AND voided=0",(actor,now,"Removed from Expense Records",actor,now,session_id))
            _expense_audit(c,"session",session_id,"remove",user,before=before,after={"void_reason":"Removed from Expense Records"})
    return {"status":"removed","removed":len(ids)}

@router.get("/expenses/sessions/{session_id}")
def expense_session_detail(session_id: str, _: dict = Depends(scorer_user)):
    s=row("SELECT * FROM expense_sessions WHERE id=?",(session_id,))
    if not s: raise HTTPException(404,"Expense session not found")
    return _expense_session_item(s)

@router.get("/expenses/day")
def expense_day(expense_date: str, _: dict = Depends(expense_manager)):
    match_ids,match_count=_match_players_for_date(expense_date)
    ps=rows("SELECT id,name FROM players WHERE id<>? ORDER BY name",("__scorer_admin__",))
    sessions=[_expense_session_item(s) for s in rows("SELECT * FROM expense_sessions WHERE voided=0 AND expense_date=? ORDER BY created_at DESC",(expense_date,))]
    return {"expense_date":expense_date,"match_player_ids":match_ids,"match_count":match_count,
            "players":ps,"sessions":sessions}

@router.get("/expenses/config")
def expense_config(_: dict = Depends(expense_manager)):
    vals={x["key"]:x["value"] for x in rows("SELECT key,value FROM expense_config")}
    return {"court_rate_hour":float(vals.get("court_rate_hour",300)),"shuttle_rate":float(vals.get("shuttle_rate",200)),
            "items":[dict(x) for x in rows("SELECT id,name,unit,rate,active,system_key FROM expense_items ORDER BY system_key DESC,name COLLATE NOCASE")]}

@router.put("/expenses/config")
def update_expense_config(data: ExpenseConfigIn, user: dict = Depends(scorer_admin)):
    now=int(time.time())
    with connect() as c:
        for k,v in (("court_rate_hour",data.court_rate_hour),("shuttle_rate",data.shuttle_rate)):
            c.execute("INSERT INTO expense_config(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(k,float(v),now))
        c.execute("UPDATE expense_items SET rate=?,updated_at=? WHERE system_key='court'",(float(data.court_rate_hour),now))
        c.execute("UPDATE expense_items SET rate=?,updated_at=? WHERE system_key='shuttle'",(float(data.shuttle_rate),now))
        _expense_audit(c,"config","expense_rates","update",user,after=data.model_dump())
    return expense_config(user)

@router.post("/expenses/config/items")
def add_expense_item(data: ExpenseItemIn, user: dict = Depends(scorer_admin)):
    iid=str(uuid.uuid4());now=int(time.time())
    with connect() as c:
        c.execute("INSERT INTO expense_items(id,name,unit,rate,active,system_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                  (iid,data.name.strip(),data.unit,float(data.rate),1 if data.active else 0,"",now,now))
        _expense_audit(c,"config_item",iid,"create",user,after=data.model_dump())
    return {"id":iid,"status":"created"}

@router.put("/expenses/config/items/{item_id}")
def update_expense_item(item_id: str, data: ExpenseItemIn, user: dict = Depends(scorer_admin)):
    old=row("SELECT * FROM expense_items WHERE id=?",(item_id,))
    if not old: raise HTTPException(404,"Expense item not found")
    now=int(time.time())
    with connect() as c:
        c.execute("UPDATE expense_items SET name=?,unit=?,rate=?,active=?,updated_at=? WHERE id=?",
                  (data.name.strip(),data.unit,float(data.rate),1 if data.active else 0,now,item_id))
        if old["system_key"]=="court":
            c.execute("INSERT INTO expense_config(key,value,updated_at) VALUES('court_rate_hour',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(float(data.rate),now))
        elif old["system_key"]=="shuttle":
            c.execute("INSERT INTO expense_config(key,value,updated_at) VALUES('shuttle_rate',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(float(data.rate),now))
        _expense_audit(c,"config_item",item_id,"update",user,before=dict(old),after=data.model_dump())
    return {"status":"updated"}

@router.post("/expenses/sessions")
def add_expense_session(data: ExpenseSessionIn, user: dict = Depends(expense_manager)):
    vals={x["key"]:x["value"] for x in rows("SELECT key,value FROM expense_config")}
    config={"court_rate_hour":float(vals.get("court_rate_hour",300.0)),"shuttle_rate":float(vals.get("shuttle_rate",200.0))}
    match_ids,match_count=_match_players_for_date(data.expense_date)
    selected=list(dict.fromkeys(data.player_ids))
    if not selected: raise HTTPException(400,"At least one player is required")
    valid={x["id"] for x in rows("SELECT id FROM players")}
    if any(x not in valid for x in selected): raise HTTPException(400,"Unknown player selected")
    manual=set(data.manual_player_ids); manual.update(x for x in selected if x not in match_ids)
    # Exact duplicates are blocked server-side even if the browser retries.
    for s in rows("SELECT id FROM expense_sessions WHERE voided=0 AND expense_date=? AND court_count=? AND court_hours=? AND shuttle_count=?",
                  (data.expense_date,data.court_count,data.court_hours,data.shuttle_count)):
        existing={x["player_id"] for x in rows("SELECT player_id FROM expense_participants WHERE session_id=?",(s["id"],))}
        if existing==set(selected): raise HTTPException(409,"Exact duplicate expense session already exists")
    if data.idempotency_key:
        existing=row("SELECT id FROM expense_sessions WHERE idempotency_key=?",(data.idempotency_key,))
        if existing: return {"id":existing["id"],"status":"existing"}
    sid=str(uuid.uuid4()); now=int(time.time())
    court_total=round(data.court_count*data.court_hours*config["court_rate_hour"],2)
    shuttle_total=round(data.shuttle_count*config["shuttle_rate"],2)
    court_shares=_money_split(court_total,selected); shuttle_shares=_money_split(shuttle_total,selected)
    # Snapshot match ids/provenance at generation time; later match edits do not rewrite history.
    day_start,day_end=_day_utc_bounds(data.expense_date)
    source_matches=[x["id"] for x in rows("SELECT id FROM matches WHERE status='completed' AND COALESCE(ended_at,started_at,created_at)>=? AND COALESCE(ended_at,started_at,created_at)<?",(day_start,day_end))]
    with connect() as c:
        c.execute("""INSERT INTO expense_sessions(id,expense_date,court_count,court_hours,shuttle_count,court_rate,shuttle_rate,notes,created_by,created_at,updated_by,updated_at,idempotency_key,source_match_ids)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(sid,data.expense_date,data.court_count,data.court_hours,data.shuttle_count,config["court_rate_hour"],config["shuttle_rate"],data.notes,user.get("id") or user.get("player_id",""),now,user.get("id") or user.get("player_id",""),now,data.idempotency_key,json.dumps(source_matches)))
        for pid in selected:
            c.execute("INSERT INTO expense_participants(session_id,player_id,source,court_share,shuttle_share) VALUES(?,?,?,?,?)",
                      (sid,pid,"manual" if pid in manual else "match",court_shares[pid],shuttle_shares[pid]))
        _expense_audit(c,"session",sid,"create",user,after=_expense_snapshot(sid) or data.model_dump())
    return {"id":sid,"status":"created","court_total":court_total,"shuttle_total":shuttle_total,
            "allocated_total":round(sum(court_shares.values())+sum(shuttle_shares.values()),2),"match_count":match_count}

@router.post("/expenses/check-duplicate")
def check_expense_duplicate(data: ExpenseSessionIn, _: dict = Depends(expense_manager)):
    selected=set(data.player_ids)
    found=[]
    for s in rows("SELECT * FROM expense_sessions WHERE voided=0 AND expense_date=?",(data.expense_date,)):
        existing={x["player_id"] for x in rows("SELECT player_id FROM expense_participants WHERE session_id=?",(s["id"],))}
        overlap=sorted(selected & existing)
        if overlap:
            found.append({"session_id":s["id"],"overlap_count":len(overlap),"same_players":existing==selected,
                          "created_at":s["created_at"]})
    return {"duplicates":found}

@router.post("/expenses/generate")
def generate_expense(data: ExpenseSessionIn, user: dict = Depends(expense_manager)):
    """Generate and persist a dated expense from match-derived/manual player selection."""
    return add_expense_session(data,user)

@router.put("/expenses/sessions/{session_id}")
def edit_expense_session(session_id: str, data: ExpenseSessionIn, user: dict = Depends(expense_manager)):
    selected=list(dict.fromkeys(data.player_ids))
    if not selected: raise HTTPException(400,"At least one player is required")
    if data.override_total is not None and not data.override_reason.strip():
        raise HTTPException(400,"Adjustment reason is required for a manual total override")
    now=int(time.time())
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        old=c.execute("SELECT * FROM expense_sessions WHERE id=? AND voided=0",(session_id,)).fetchone()
        if not old: raise HTTPException(404,"Expense session not found")
        valid={x["id"] for x in c.execute("SELECT id FROM players")}
        if any(pid not in valid for pid in selected): raise HTTPException(400,"Unknown player selected")
        old_participants=[dict(x) for x in c.execute("SELECT * FROM expense_participants WHERE session_id=? ORDER BY player_id",(session_id,))]
        before={"session":dict(old),"participants":old_participants}
        old_sources={x["player_id"]:x["source"] for x in old_participants}
        manual=set(data.manual_player_ids)
        ct=round(data.court_count*data.court_hours*float(old["court_rate"]),2)
        st=round(data.shuttle_count*float(old["shuttle_rate"]),2)
        extra=round(sum(float(x["total"]) for x in c.execute("SELECT total FROM expense_session_items WHERE session_id=?",(session_id,))),2)
        calculated=round(ct+st+extra,2)
        adjustment=round(data.override_total-calculated,2) if data.override_total is not None else 0
        cs=_money_split(ct,selected);ss=_money_split(st,selected);ads=_money_split(adjustment,selected)
        c.execute("""UPDATE expense_sessions SET expense_date=?,court_count=?,court_hours=?,shuttle_count=?,notes=?,
                     override_total=?,override_reason=?,updated_by=?,updated_at=? WHERE id=? AND voided=0""",
                  (data.expense_date,data.court_count,data.court_hours,data.shuttle_count,data.notes,
                   data.override_total,data.override_reason.strip() if data.override_total is not None else "",
                   user.get("id") or user.get("player_id",""),now,session_id))
        c.execute("DELETE FROM expense_participants WHERE session_id=?",(session_id,))
        for pid in selected:
            source=old_sources.get(pid,"manual" if pid in manual else "manual")
            c.execute("INSERT INTO expense_participants(session_id,player_id,source,court_share,shuttle_share,adjustment_share) VALUES(?,?,?,?,?,?)",
                      (session_id,pid,source,cs[pid],ss[pid],ads[pid]))
        after={"session":dict(c.execute("SELECT * FROM expense_sessions WHERE id=?",(session_id,)).fetchone()),
               "participants":[dict(x) for x in c.execute("SELECT * FROM expense_participants WHERE session_id=? ORDER BY player_id",(session_id,))]}
        _expense_audit(c,"session",session_id,"update_total_override" if data.override_total is not None else "update",user,before=before,after=after)
    return {"status":"updated","allocated_total":round(ct+st+extra+adjustment,2),"total":round(data.override_total if data.override_total is not None else calculated,2)}

@router.delete("/expenses/sessions/{session_id}")
def delete_expense_session(session_id: str, reason: str="Voided from Expenses", user: dict = Depends(expense_manager)):
    old=row("SELECT * FROM expense_sessions WHERE id=? AND voided=0",(session_id,))
    if not old: raise HTTPException(404,"Expense session not found")
    before=_expense_snapshot(session_id); now=int(time.time()); actor=user.get("id") or user.get("player_id","")
    with connect() as c:
        c.execute("UPDATE expense_sessions SET voided=1,voided_by=?,voided_at=?,void_reason=?,updated_by=?,updated_at=? WHERE id=?",
                  (actor,now,reason,actor,now,session_id))
        _expense_audit(c,"session",session_id,"void",user,before=before,after={"void_reason":reason})
    return {"status":"voided"}

@router.get("/expenses/ledger/history")
def expense_ledger_history(player_id: str = "", entry_type: str = "", period: str = "all", page: int = 1, limit: int = 10, _: dict = Depends(expense_manager)):
    """Paginated, non-voided payment ledger shared with Expense Profile and reports."""
    if page < 1 or not 1 <= limit <= 100: raise HTTPException(422, "Invalid pagination")
    if period not in ("all", "today", "weekly", "monthly", "yearly"): raise HTTPException(422, "Invalid period")
    if entry_type and entry_type not in ("payment", "community_fund", "expense_adjustment", "credit", "refund", "other"):
        raise HTTPException(422, "Invalid entry type")
    conditions=["l.voided=0"]; params=[]
    if player_id: conditions.append("l.player_id=?"); params.append(player_id)
    if entry_type: conditions.append("l.entry_type=?"); params.append(entry_type)
    if period != "all":
        start,end=_expense_period_dates(period, "", "", 0, 0)
        conditions.append("l.entry_date BETWEEN ? AND ?");params.extend([start,end])
    where=" AND ".join(conditions)
    total=row("SELECT COUNT(*) AS n FROM expense_ledger l WHERE "+where,tuple(params))["n"]
    entries=rows("SELECT l.id,l.player_id,p.name AS player_name,l.entry_date,l.entry_type,l.amount,l.notes,l.settlement_start,l.settlement_end "
                 "FROM expense_ledger l JOIN players p ON p.id=l.player_id WHERE "+where+
                 " ORDER BY l.entry_date DESC,l.created_at DESC,l.id DESC LIMIT ? OFFSET ?",tuple(params+[limit,(page-1)*limit]))
    totals=rows("SELECT entry_type,COALESCE(SUM(amount),0) AS amount FROM expense_ledger WHERE voided=0 GROUP BY entry_type")
    summary={x["entry_type"]:round(float(x["amount"] or 0),2) for x in totals}
    return {"items":entries,"total":total,"page":page,"limit":limit,"summary":{"payments":summary.get("payment",0),"community_fund":summary.get("community_fund",0)}}

@router.post("/expenses/ledger")
def add_expense_ledger(data: ExpenseLedgerIn, user: dict = Depends(expense_manager)):
    _validate_settlement(data)
    if not row("SELECT id FROM players WHERE id=?",(data.player_id,)): raise HTTPException(404,"Player not found")
    eid=str(uuid.uuid4());now=int(time.time())
    with connect() as c:
        c.execute("INSERT INTO expense_ledger(id,player_id,entry_date,entry_type,amount,notes,created_by,created_at,updated_by,updated_at,settlement_start,settlement_end) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (eid,data.player_id,data.entry_date,data.entry_type,data.amount,data.notes,user.get("id") or user.get("player_id",""),now,user.get("id") or user.get("player_id",""),now,data.settlement_start,data.settlement_end))
        _expense_audit(c,"ledger",eid,"create",user,after=data.model_dump())
    return {"id":eid,"status":"created"}

@router.delete("/expenses/ledger/{entry_id}")
def delete_expense_ledger(entry_id: str, user: dict = Depends(expense_manager)):
    old=row("SELECT * FROM expense_ledger WHERE id=? AND voided=0",(entry_id,))
    if not old: raise HTTPException(404,"Expense ledger entry not found")
    now=int(time.time()); actor=user.get("id") or user.get("player_id","")
    with connect() as c:
        c.execute("UPDATE expense_ledger SET voided=1,voided_by=?,voided_at=?,void_reason=?,updated_by=?,updated_at=? WHERE id=?",
                  (actor,now,"Voided from Expenses",actor,now,entry_id))
        _expense_audit(c,"ledger",entry_id,"void",user,before=dict(old),after={"void_reason":"Voided from Expenses"})
    return {"status":"voided"}

@router.put("/expenses/ledger/{entry_id}")
def edit_expense_ledger(entry_id: str, data: ExpenseLedgerIn, user: dict = Depends(expense_manager)):
    _validate_settlement(data)
    old=row("SELECT * FROM expense_ledger WHERE id=? AND voided=0",(entry_id,))
    if not old: raise HTTPException(404,"Expense ledger entry not found")
    if not row("SELECT id FROM players WHERE id=?",(data.player_id,)): raise HTTPException(404,"Player not found")
    now=int(time.time())
    with connect() as c:
        c.execute("UPDATE expense_ledger SET player_id=?,entry_date=?,entry_type=?,amount=?,notes=?,updated_by=?,updated_at=?,settlement_start=?,settlement_end=? WHERE id=?",
                  (data.player_id,data.entry_date,data.entry_type,data.amount,data.notes,user.get("id") or user.get("player_id",""),now,data.settlement_start,data.settlement_end,entry_id))
        _expense_audit(c,"ledger",entry_id,"update",user,before=dict(old),after=data.model_dump())
    return {"status":"updated"}

def _validate_settlement(data):
    from math import isfinite
    try:
        date.fromisoformat(data.entry_date)
        if not isfinite(data.amount): raise ValueError()
        if bool(data.settlement_start) != bool(data.settlement_end): raise ValueError()
        if data.settlement_start and date.fromisoformat(data.settlement_start) > date.fromisoformat(data.settlement_end): raise ValueError()
    except ValueError:
        raise HTTPException(422, "Invalid payment amount or settlement dates")


def _expense_extra_allocations(session_ids):
    """Allocate optional item costs deterministically in cents, including older sessions."""
    allocations = {}
    for session_id in set(session_ids):
        participants = [r["player_id"] for r in rows(
            "SELECT player_id FROM expense_participants WHERE session_id=? ORDER BY player_id", (session_id,))]
        if not participants:
            continue
        item_totals = rows("SELECT total FROM expense_session_items WHERE session_id=?", (session_id,))
        total_cents = sum(round(float(r["total"]) * 100) for r in item_totals)
        allocations[session_id] = _money_split(total_cents / 100, participants)
    return allocations

@router.get("/expenses/profile/{player_id}")
def expense_profile(player_id: str, _: dict = Depends(scorer_user)):
    p=row("SELECT id,name FROM players WHERE id=?",(player_id,))
    if not p: raise HTTPException(404,"Player not found")
    shares=rows("""SELECT s.expense_date,s.id session_id,p.source,p.court_share,p.shuttle_share,p.adjustment_share
                   FROM expense_participants p JOIN expense_sessions s ON s.id=p.session_id
                   WHERE s.voided=0 AND p.player_id=? ORDER BY s.expense_date DESC""",(player_id,))
    ledger=rows("SELECT * FROM expense_ledger WHERE voided=0 AND player_id=? ORDER BY entry_date DESC,created_at DESC",(player_id,))
    extra_allocations = _expense_extra_allocations(x["session_id"] for x in shares)
    history=[]
    for share in shares:
        x=dict(share)
        x["other_share"]=extra_allocations.get(x["session_id"],{}).get(player_id,0)
        x["total_share"]=round(float(x["court_share"])+float(x["shuttle_share"])+float(x["other_share"])+float(x["adjustment_share"]),2)
        history.append(x)
    from .engines.expenses.reconciliation import reconcile
    result = reconcile(history, ledger)
    return {"player":p,"expense_history":history,"ledger":ledger,"summary":result[0]}

@router.get("/expenses/report/export/pdf")
def expense_players_pdf(period: str="monthly", start_date: str="", end_date: str="", month: int=0, year: int=0, _: dict = Depends(scorer_user)):
    """Export the same all-player report as the UI, including all pagination pages."""
    from xml.sax.saxutils import escape as xml_escape
    report = expense_report(period=period, start_date=start_date, end_date=end_date, month=month, year=year, _=_)
    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle("PlayerExpenseCell", parent=styles["Normal"], fontSize=6.5, leading=8)
    head_style = ParagraphStyle("PlayerExpenseHead", parent=cell_style, fontName="Helvetica-Bold", textColor=colors.white)
    def c(v, style=cell_style):
        return Paragraph(xml_escape(str(v)), style)
    fields = ["player", "playing_days", "matches", "court_expense", "shuttle_expense", "expense_total", "payments", "community_fund", "other", "balance"]
    labels = ["Player", "Days", "Matches", "Court", "Shuttle", "Expense", "Payments", "Fund", "Other", "Balance"]
    data = [[c(v, head_style) for v in labels]]
    totals = {k: 0.0 for k in fields[3:]}
    for item in report.get("items", []):
        data.append([c(item.get(k, "") if k in fields[:3] else "%.2f" % float(item.get(k) or 0)) for k in fields])
        for k in totals:
            totals[k] += float(item.get(k) or 0)
    data.append([c("TOTAL", head_style), c("", head_style), c("", head_style)] + [c("%.2f" % totals[k], head_style) for k in fields[3:]])
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=20, rightMargin=20, topMargin=26, bottomMargin=24)
    story = [Paragraph("Scorer Player Expenses", styles["Title"]),
             Paragraph("%s to %s | %s player(s) | Amounts in INR" % (xml_escape(str(report.get("start", ""))), xml_escape(str(report.get("end", ""))), len(report.get("items", []))), styles["Normal"]), Spacer(1, 10)]
    t = Table(data, colWidths=[100, 42, 44, 78, 78, 85, 78, 78, 75, 80], repeatRows=1, hAlign="LEFT")
    t.setStyle(TableStyle([("BACKGROUND", (0,0),(-1,0),colors.HexColor("#145443")),
                           ("BACKGROUND", (0,-1),(-1,-1),colors.HexColor("#145443")),
                           ("ROWBACKGROUNDS", (0,1),(-1,-2),[colors.white,colors.HexColor("#f2f8f5")]),
                           ("VALIGN", (0,0),(-1,-1),"TOP"), ("TOPPADDING",(0,0),(-1,-1),6),
                           ("BOTTOMPADDING",(0,0),(-1,-1),6)]))
    story.append(t)
    doc.build(story)
    return Response(content=buf.getvalue(), media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="expense-players.pdf"'})

@router.get("/expenses/report")
def expense_report(period: str="monthly", start_date: str="", end_date: str="", month: int=0, year: int=0, _: dict = Depends(scorer_user)):
    sd,ed=_expense_period_dates(period,start_date,end_date,month,year)
    start_day,end_day=sd.isoformat(),ed.isoformat()
    start,_=_day_utc_bounds(sd.isoformat())
    _,end=_day_utc_bounds(ed.isoformat())
    ps=rows("SELECT id,name FROM players WHERE id<>? ORDER BY name",("__scorer_admin__",))
    allm=rows("""SELECT * FROM matches WHERE status='completed'
                 AND COALESCE(ended_at,started_at,created_at)>=?
                 AND COALESCE(ended_at,started_at,created_at)<?""",(start,end))
    # Playing Days is the union of verified completed-match dates and dates on which
    # the player was included in a non-voided expense session (manual or automatic).
    # Counting unique calendar dates avoids double-counting matches and expense entries.
    expense_attendance_by_player = {}
    for attendance_row in rows("""SELECT ep.player_id, s.expense_date
                                  FROM expense_participants ep
                                  JOIN expense_sessions s ON s.id=ep.session_id
                                  WHERE s.voided=0 AND s.expense_date>=? AND s.expense_date<=?
                                  GROUP BY ep.player_id, s.expense_date""", (start_day,end_day)):
        expense_attendance_by_player.setdefault(attendance_row["player_id"],set()).add(attendance_row["expense_date"])
    out=[]
    for p in ps:
        shares=rows("""SELECT s.expense_date,s.id session_id,ep.court_share,ep.shuttle_share,ep.adjustment_share,ep.source
                       FROM expense_participants ep JOIN expense_sessions s ON s.id=ep.session_id
                       WHERE s.voided=0 AND ep.player_id=? AND s.expense_date>=? AND s.expense_date<=?""",(p["id"],start_day,end_day))
        profile = expense_profile(p["id"], _=None)
        from .engines.expenses.reconciliation import reconcile
        _, buckets = reconcile(profile["expense_history"], profile["ledger"])
        lm = {}
        for day, types in buckets.items():
            if start_day <= day <= end_day:
                for kind, amount in types.items(): lm[kind] = lm.get(kind,0) + amount / 100
        match_count=0; match_days=set()
        for mrow in allm:
            ids={mrow[k] for k in ("player_a1_id","player_a2_id","player_b1_id","player_b2_id") if mrow[k]}
            for tid in (mrow["team_a_id"],mrow["team_b_id"]):
                if tid: ids.update(x["player_id"] for x in rows("SELECT player_id FROM team_players WHERE team_id=?",(tid,)))
            if p["id"] in ids:
                match_count+=1
                ts=int(mrow["ended_at"] or mrow["started_at"] or mrow["created_at"] or 0)
                if ts: match_days.add(datetime.fromtimestamp(ts,timezone.utc).astimezone(SCORER_BUSINESS_TZ).date().isoformat())
        court=round(sum(float(x["court_share"]) for x in shares),2)
        shuttle=round(sum(float(x["shuttle_share"]) for x in shares),2)
        allocated_adjustment=round(sum(float(x["adjustment_share"]) for x in shares),2)
        extra_allocations = _expense_extra_allocations(x["session_id"] for x in shares)
        optional_items=round(sum(extra_allocations.get(x["session_id"],{}).get(p["id"],0) for x in shares),2)
        expense_total=round(court+shuttle+optional_items+allocated_adjustment,2)
        payments=round(lm.get("payment",0),2); fund=round(lm.get("community_fund",0),2)
        adjustment=round(lm.get("expense_adjustment",0)+lm.get("other",0),2)
        credit=round(lm.get("credit",0),2); refund=round(lm.get("refund",0),2); other=adjustment
        expense_days={x["expense_date"] for x in shares}
        if shares or match_count or any(lm.values()):
            out.append({"player_id":p["id"],"player":p["name"],"playing_days":len(expense_days),
                        "expense_days":len(expense_days),"matches":match_count,"court_expense":court,
                        "shuttle_expense":shuttle,"optional_items_expense":optional_items,"override_adjustment":allocated_adjustment,"expense_total":expense_total,"payments":payments,
                        "community_fund":fund,"other":other,"credit":credit,"refund":refund,"balance":round(expense_total+adjustment-payments-credit+refund,2),
                        "validation":"Match Verified" if expense_days and expense_days.issubset(match_days)
                          else ("No Expense Entry" if match_count and not shares else ("Manual / Review" if shares else "Ledger Only"))})
    return {"period":period,"start":start_day,"end":end_day,"items":out}


@router.get("/admin/expenses/audit")
def expense_audit_history(page: int=1, limit: int=10, _: dict = Depends(scorer_admin)):
    page=max(1,page);limit=max(1,min(limit,100))
    total=row("SELECT COUNT(*) AS n FROM expense_audit")["n"]
    items=[dict(x) for x in rows("SELECT * FROM expense_audit ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",(limit,(page-1)*limit))]
    return {"items":items,"total":total,"page":page,"limit":limit}

@router.get("/admin/power-users")
def admin_power_users(_: dict = Depends(scorer_admin)):
    return {"items":[dict(x) for x in rows("SELECT id,name,username,email,role,blocked FROM players WHERE role='power-user' ORDER BY name COLLATE NOCASE")]}

@router.put("/admin/power-users/{player_id}/remove")
def remove_power_user(player_id: str, _: dict = Depends(scorer_admin)):
    p=row("SELECT id,role FROM players WHERE id=?",(player_id,))
    if not p: raise HTTPException(404,"Player not found")
    if p["role"]!="power-user": raise HTTPException(400,"Player is not a Power User")
    with connect() as c: c.execute("UPDATE players SET role='scorer',updated_at=? WHERE id=?",(int(time.time()),player_id))
    return {"status":"updated","role":"scorer"}

@router.get("/teams")
def teams(_: dict = Depends(scorer_user)):
    result=[]
    for t in rows("SELECT * FROM teams ORDER BY name COLLATE NOCASE"):
        d=dict(t)
        d["players"]=[dict(x) for x in rows("""SELECT p.* FROM players p
            JOIN team_players tp ON tp.player_id=p.id WHERE tp.team_id=? ORDER BY p.name""",(t["id"],))]
        result.append(d)
    return {"items":result}


@router.get("/teams/rankings")
def team_rankings(start_date: str = "", end_date: str = "", _: dict = Depends(scorer_user)):
    """Derive exact two-player teams from completed doubles matches and rank performance."""
    if bool(start_date) != bool(end_date): raise HTTPException(400, "Both start_date and end_date are required")
    params=[]; date_sql=""
    if start_date and end_date:
        try:
            start_dt=datetime.strptime(start_date,"%Y-%m-%d").replace(tzinfo=SCORER_BUSINESS_TZ)
            end_dt=datetime.strptime(end_date,"%Y-%m-%d").replace(tzinfo=SCORER_BUSINESS_TZ)+timedelta(days=1)
            if end_dt<=start_dt: raise ValueError
        except ValueError as exc: raise HTTPException(400,"Invalid Teams date range") from exc
        date_sql=" AND COALESCE(ended_at,started_at,created_at)>=? AND COALESCE(ended_at,started_at,created_at)<?"
        params=[int(start_dt.astimezone(timezone.utc).timestamp()),int(end_dt.astimezone(timezone.utc).timestamp())]

    player_names={x["id"]:x["name"] for x in rows("SELECT id,name FROM players")}

    # Stable derived names are assigned from the first all-time completed doubles
    # appearance of each exact pair, never from the current ranking position.
    pair_numbers={}
    next_pair_number=1
    for historical in rows("SELECT id FROM matches WHERE status='completed' AND match_type='doubles' ORDER BY COALESCE(ended_at,started_at,created_at),id"):
        historical_detail=match_detail(historical["id"])
        if not historical_detail: continue
        historical_sides={"A":[],"B":[]}
        for stat in historical_detail.get("player_stats",[]):
            if stat.get("side") in historical_sides: historical_sides[stat["side"]].append(stat)
        for historical_side in ("A","B"):
            historical_ids=tuple(sorted({x.get("id") for x in historical_sides[historical_side] if x.get("id")}))
            if len(historical_ids)==2 and historical_ids not in pair_numbers:
                pair_numbers[historical_ids]=next_pair_number
                next_pair_number+=1

    derived={}
    for m in rows("SELECT * FROM matches WHERE status='completed' AND match_type='doubles'"+date_sql+" ORDER BY COALESCE(ended_at,started_at,created_at),id",tuple(params)):
        detail=match_detail(m["id"])
        if not detail: continue
        side_stats={"A":[],"B":[]}
        for stat in detail.get("player_stats",[]):
            if stat.get("side") in side_stats: side_stats[stat["side"]].append(stat)
        game_count=len(detail.get("games",[]))
        metrics_recorded=bool(detail.get("events")) or bool(row("SELECT 1 FROM match_player_stats WHERE match_id=? AND manual_override=1 LIMIT 1",(m["id"],)))
        match_ts=int(m["ended_at"] or m["started_at"] or m["created_at"] or 0)
        for side in ("A","B"):
            stats=side_stats[side]; ids=sorted({x.get("id") for x in stats if x.get("id")})
            if len(ids)!=2: continue
            key=tuple(ids)
            names=[player_names.get(pid,next((str(x.get("name") or pid) for x in stats if x.get("id")==pid),pid)) for pid in ids]
            item=derived.setdefault(key,{"id":"pair:"+":".join(ids),"name":f"Team_{pair_numbers.get(key, 0)}",
                "players":[{"id":pid,"name":name} for pid,name in zip(ids,names)],"matches":0,"wins":0,"games":0,
                "telemetry_matches":0,"winning_points":0,"service_faults":0,"service_returns":0,
                "unforced_errors":0,"forced_errors":0,"match_history":[]})
            item["matches"]+=1
            if m["winner_side"]==side:item["wins"]+=1
            hist={"match_id":m["id"],"timestamp":match_ts,"won":m["winner_side"]==side,"games":game_count,"metrics_recorded":metrics_recorded}
            if metrics_recorded and game_count:
                item["telemetry_matches"]+=1; item["games"]+=game_count; wp=0
                errs={"service_faults":0,"service_returns":0,"unforced_errors":0,"forced_errors":0}
                for stat in stats:
                    wp+=int(stat.get("points",0) or 0)
                    for k in errs:errs[k]+=int(stat.get(k,0) or 0)
                item["winning_points"]+=wp
                for k,v in errs.items():item[k]+=v
                hist.update({"winning_points":wp,"errors":sum(errs.values())})
            item["match_history"].append(hist)

    items=[]
    for item in derived.values():
        keys=("service_faults","service_returns","unforced_errors","forced_errors")
        item["error_total"]=sum(item[k] for k in keys); games=item["games"]
        item["win_rate"]=round(item["wins"]/item["matches"]*100,1)
        item["win_points_avg_per_game"]=round(item["winning_points"]/games,2) if games else None
        item["error_average_per_game"]=round(item["error_total"]/games,2) if games else None
        labels={"service_faults":"Service Fault","service_returns":"Service Return Error","unforced_errors":"Unforced Error","forced_errors":"Forced Error"}
        breakdown=[{"key":k,"label":labels[k],"count":item[k]} for k in keys]
        largest=max(breakdown,key=lambda x:x["count"]) if item["error_total"] else None
        if largest:
            pct=round(largest["count"]/item["error_total"]*100)
            improvement=f'{largest["label"]} is the largest recorded error area ({pct}% of team errors).'
        elif games: improvement="No recorded errors in the selected period; focus on sustaining winning-point production."
        else: improvement="Detailed point/error telemetry is unavailable for these historical matches."
        if item["win_rate"]>=75: strength=f'Results are the current strength ({item["win_rate"]}% win rate).'
        elif games and item["win_points_avg_per_game"]>item["error_average_per_game"]: strength="Winning-point production is currently higher than recorded errors per game."
        elif games: strength="Error control is the clearest measurable opportunity to improve results."
        else: strength="More detailed scored matches are needed to identify a measurable strength."
        telemetry=[x for x in item["match_history"] if x["metrics_recorded"] and x["games"]]
        trend="Not enough detailed matches for a trend comparison."
        if len(telemetry)>=2:
            split=max(1,len(telemetry)//2); earlier=telemetry[:split]; recent=telemetry[split:]
            def avg(group,key):
                g=sum(x["games"] for x in group)
                return sum(x.get(key,0) for x in group)/g if g else 0
            rw,ow=avg(recent,"winning_points"),avg(earlier,"winning_points"); re_,oe=avg(recent,"errors"),avg(earlier,"errors")
            if rw>ow and re_<=oe: trend="Improving: recent winning points/game increased without increasing errors/game."
            elif re_<oe: trend="Improving error control: recent errors/game are lower than earlier matches."
            elif rw>ow: trend="Improving attack: recent winning points/game are higher than earlier matches."
            elif rw<ow or re_>oe: trend="Recent performance has softened; review winning-point production and error control."
            else: trend="Recent detailed performance is broadly stable."
        item["analysis"]={"strength":strength,"improvement":improvement,"trend":trend,"error_breakdown":breakdown}
        items.append(item)
    def ranking_key(x):
        wp=x["win_points_avg_per_game"]; err=x["error_average_per_game"]
        return (-x["wins"],-x["win_rate"],wp is None,-(wp or 0),err is None,err if err is not None else float("inf"),-x["matches"],x["error_total"],x["name"].lower())
    items.sort(key=ranking_key)
    for index,item in enumerate(items,1):item["rank"]=index
    return {"parameter":"wins_then_win_rate_then_win_points_avg_per_game_then_lowest_error_avg_per_game",
            "start_date":start_date or None,"end_date":end_date or None,"items":items}


@router.post("/teams")
def add_team(data: TeamIn, _: dict = Depends(scorer_admin)):
    for pid in data.player_ids:
        if not row("SELECT id FROM players WHERE id=?", (pid,)):
            raise HTTPException(400, f"Player not found: {pid}")
    return {"id": create_team(data.model_dump()), "status": "created"}


@router.put("/teams/{team_id}/players")
def edit_team_players(team_id: str, player_ids: list[str], _: dict = Depends(scorer_admin)):
    if not row("SELECT id FROM teams WHERE id=?", (team_id,)):
        raise HTTPException(404, "Team not found")
    update_team_players(team_id, player_ids)
    return {"status": "updated", "team_id": team_id}


SCORING_LOCK_SECONDS = 120

def _lock_view(match, user):
    d=dict(match)
    now=int(datetime.now(timezone.utc).timestamp())
    active=bool(d.get("scoring_lock_token")) and now-int(d.get("scoring_lock_at") or 0) < SCORING_LOCK_SECONDS
    mine=active and d.get("scoring_lock_token")==user.get("token")
    owner_id=d.get("scoring_lock_player_id") or ""
    owner=row("SELECT name FROM players WHERE id=?",(owner_id,)) if owner_id else None
    d["scoring_locked"]=active
    d["scoring_locked_by_me"]=mine
    d["scoring_locked_by_name"]=(owner["name"] if owner else ("Administrator" if owner_id=="__scorer_admin__" else "")) if active else ""
    d.pop("scoring_lock_token",None)
    ids=[d.get(k) for k in ("player_a1_id","player_a2_id","player_b1_id","player_b2_id") if d.get(k)]
    names={}
    if ids:
        names={x["id"]:x["name"] for x in rows("SELECT id,name FROM players WHERE id IN (%s)" % ",".join("?"*len(ids)),ids)}
    if d.get("match_type") == "team":
        ta=row("SELECT name FROM teams WHERE id=?",(d.get("team_a_id"),)) if d.get("team_a_id") else None
        tb=row("SELECT name FROM teams WHERE id=?",(d.get("team_b_id"),)) if d.get("team_b_id") else None
        d["teams_display"]=f"{ta['name'] if ta else 'Team A'} vs {tb['name'] if tb else 'Team B'}"
    else:
        a=" / ".join(names.get(d.get(k),d.get(k) or "") for k in ("player_a1_id","player_a2_id") if d.get(k))
        b=" / ".join(names.get(d.get(k),d.get(k) or "") for k in ("player_b1_id","player_b2_id") if d.get(k))
        d["teams_display"]=f"{a} vs {b}"
    now_ts=int(datetime.now(timezone.utc).timestamp())
    d["schedule_state"]=("completed" if d.get("status")=="completed" else ("in_progress" if active else ("upcoming" if d.get("scheduled_start_at") and int(d["scheduled_start_at"])>now_ts else "ready")))
    return d

def _require_scoring_lock(match_id, user):
    m=row("SELECT * FROM matches WHERE id=?",(match_id,))
    if not m: raise HTTPException(404,"Match not found")
    if m["status"] != "live": return
    now=int(datetime.now(timezone.utc).timestamp())
    active=bool(m["scoring_lock_token"]) and now-int(m["scoring_lock_at"] or 0) < SCORING_LOCK_SECONDS
    if active and m["scoring_lock_token"] != user.get("token"):
        raise HTTPException(409,"Live scoring is currently controlled by another scorer. Parallel scoring is blocked to protect match data.")
    with connect() as c:
        if not active:
            c.execute("UPDATE matches SET scoring_lock_player_id=?,scoring_lock_token=?,scoring_lock_at=? WHERE id=?",(user.get("id") or user.get("player_id",""),user.get("token",""),now,match_id))
        else:
            c.execute("UPDATE matches SET scoring_lock_at=? WHERE id=?",(now,match_id))

@router.post("/matches/{match_id}/scoring-lock")
def claim_scoring_lock(match_id: str, user=Depends(scorer_user)):
    if user.get("role") not in {"admin","scorer"}: raise HTTPException(403,"Scorer access required")
    now=int(datetime.now(timezone.utc).timestamp())
    with connect() as c:
        m=c.execute("SELECT * FROM matches WHERE id=?",(match_id,)).fetchone()
        if not m: raise HTTPException(404,"Match not found")
        if m["status"] != "live": return {"claimed":False,"completed":True}
        active=bool(m["scoring_lock_token"]) and now-int(m["scoring_lock_at"] or 0) < SCORING_LOCK_SECONDS
        if active and m["scoring_lock_token"] != user.get("token"):
            owner=c.execute("SELECT name FROM players WHERE id=?",(m["scoring_lock_player_id"],)).fetchone()
            name=owner["name"] if owner else ("Administrator" if m["scoring_lock_player_id"]=="__scorer_admin__" else "another scorer")
            raise HTTPException(409,f"Live scoring is currently open by {name}. Wait until that scorer closes it before opening parallel scoring.")
        c.execute("UPDATE matches SET scoring_lock_player_id=?,scoring_lock_token=?,scoring_lock_at=? WHERE id=?",(user.get("id") or user.get("player_id",""),user.get("token",""),now,match_id))
    return {"claimed":True,"expires_in":SCORING_LOCK_SECONDS}

@router.delete("/matches/{match_id}/scoring-lock")
def release_scoring_lock(match_id: str, user=Depends(scorer_user)):
    with connect() as c:
        c.execute("UPDATE matches SET scoring_lock_player_id='',scoring_lock_token='',scoring_lock_at=0 WHERE id=? AND scoring_lock_token=?",(match_id,user.get("token","")))
    return {"released":True}

@router.post("/matches")
def new_match(data: MatchIn, user=Depends(scorer_user)):
    if user.get("role") not in {"admin", "scorer"}:
        raise HTTPException(403, "Scorer access required")
    if data.match_type == "singles":
        needed = [data.player_a1_id, data.player_b1_id]
    elif data.match_type == "doubles":
        needed = [data.player_a1_id, data.player_a2_id, data.player_b1_id, data.player_b2_id]
    else:
        needed = [data.team_a_id, data.team_b_id]
    if any(not x for x in needed):
        raise HTTPException(400, "All players/teams required for this match type")
    if data.match_type == "team":
        for tid in (data.team_a_id, data.team_b_id):
            if not row("SELECT id FROM teams WHERE id=?", (tid,)):
                raise HTTPException(400, f"Team not found: {tid}")
    else:
        for pid in needed:
            if not row("SELECT id FROM players WHERE id=?", (pid,)):
                raise HTTPException(400, f"Player not found: {pid}")
    mid=create_match(data.model_dump())
    return match_detail(mid)


@router.post("/matches/generate")
def generate_matches(data: GenerateMatchesIn, user=Depends(scorer_user)):
    if user.get("role") not in {"admin","scorer"}: raise HTTPException(403,"Scorer access required")
    if data.end_at <= data.start_at: raise HTTPException(400,"End time must be after start time")
    selected=list(dict.fromkeys(data.player_ids))
    if data.match_type=="doubles" and len(selected)<4: raise HTTPException(400,"Select at least four players for doubles")
    if data.match_type=="singles" and len(selected)<2: raise HTTPException(400,"Select at least two players for singles")
    placeholders=",".join("?"*len(selected))
    ps=[dict(x) for x in rows(f"SELECT id,name,skill_level FROM players WHERE id IN ({placeholders}) AND blocked=0",selected)]
    if len(ps)!=len(selected): raise HTTPException(400,"One or more selected players are missing or blocked")
    allowed=set(data.skill_levels or ["Intermediate","Intermediate++","Advanced","Coach"])
    ps=[p for p in ps if p["skill_level"] in allowed]
    if data.match_type=="doubles" and len(ps)<4: raise HTTPException(400,"Fewer than four selected players match the skill filter")
    byid={p["id"]:p for p in ps}; candidates=[]
    strength={"Intermediate":1,"Intermediate++":2,"Advanced":3,"Coach":4}
    preferred_pairs={tuple(sorted(x)) for x in [
        ("Intermediate","Intermediate++"),("Advanced","Intermediate"),
        ("Advanced","Intermediate++"),("Advanced","Advanced"),
        ("Coach","Intermediate"),("Coach","Intermediate++"),
        ("Coach","Advanced"),("Coach","Coach")
    ]}
    if data.match_type=="singles":
        candidates=[(a["id"],"",b["id"],"") for a,b in itertools.combinations(ps,2)]
    else:
        # Pairing rules are preferences, never an eligibility restriction.
        # Include every four-player subset so no selected player is silently
        # excluded simply because a preferred composition exists elsewhere.
        for four in itertools.combinations([p["id"] for p in ps],4):
            a,b,c,d=four
            for t1,t2 in (((a,b),(c,d)),((a,c),(b,d)),((a,d),(b,c))):
                candidates.append((*t1,*t2))
    if not candidates:
        raise HTTPException(400,"No valid games can be generated. Select enough eligible players and verify the skill filters.")
    duration=data.duration_minutes*60
    capacity=max(0,(data.end_at-data.start_at)//duration)
    # Coverage and appearance balance take precedence over skill preference.
    # Generate only as many games as the selected time window can hold.
    use={p["id"]:0 for p in ps}; opponents=set(); ordered=[]
    remaining=candidates[:]
    for _ in range(min(capacity,len(remaining))):
        def score(m):
            members=[x for x in m if x]
            after={pid:use[pid]+(pid in members) for pid in use}
            uncovered=sum(v==0 for v in after.values())
            spread=max(after.values())-min(after.values())
            squares=sum(v*v for v in after.values())
            a,b=m[:2],m[2:]
            balance=abs(sum(strength.get(byid[x]["skill_level"],0) for x in a if x)-sum(strength.get(byid[x]["skill_level"],0) for x in b if x))
            skills_a=tuple(sorted(byid[x]["skill_level"] for x in a if x))
            skills_b=tuple(sorted(byid[x]["skill_level"] for x in b if x))
            preferred=skills_a==skills_b and skills_a in preferred_pairs
            repeat_opponents=sum(tuple(sorted((x,y))) in opponents for x in a for y in b if x and y)
            priority={"Coach":0,"Advanced":1,"Intermediate":2,"Intermediate++":3}
            skill_tie=tuple(sorted(priority.get(byid[x]["skill_level"],9) for x in members))
            return (uncovered,spread,squares,not preferred,balance,repeat_opponents,skill_tie,m)
        best=min(remaining,key=score)
        remaining.remove(best)
        ordered.append(best)
        for pid in best:
            if pid: use[pid]+=1
        for x in best[:2]:
            for y in best[2:]:
                if x and y: opponents.add(tuple(sorted((x,y))))
    eligible_total=len(candidates)
    excluded_by_cutoff=max(0,eligible_total-len(ordered))
    batch="sch_"+uuid.uuid4().hex[:16]
    preview_items=[]
    for i,m in enumerate(ordered,1):
        preview_items.append({"sequence":i,"scheduled_start_at":data.start_at+(i-1)*duration,"scheduled_end_at":data.start_at+i*duration,"team_a":[byid[x]["name"] for x in m[:2] if x],"team_b":[byid[x]["name"] for x in m[2:] if x]})
    if data.preview:
        return {"status":"preview","created":0,"games":preview_items,"total":len(preview_items),"eligible_total":eligible_total,"excluded_by_cutoff":excluded_by_cutoff,"fits_window":len(preview_items),"exceeds_window":0,"player_appearances":[{"player_id":p["id"],"name":p["name"],"games":use[p["id"]]} for p in ps],"unscheduled_players":[p["name"] for p in ps if use[p["id"]]==0]}
    payload=[]
    for i,m in enumerate(ordered,1):
        st=data.start_at+(i-1)*duration; en=st+duration
        payload.append({"match_type":data.match_type,"best_of":data.best_of,"player_a1_id":m[0],"player_a2_id":m[1],"player_b1_id":m[2],"player_b2_id":m[3],"scheduled_start_at":st,"scheduled_end_at":en,"schedule_batch_id":batch,"schedule_sequence":i,"match_note":f"Generated schedule · Game {i}"})
    ids=create_match_batch(payload) if payload else []
    expense_result=None
    if ids:
        try:
            expense_result=_create_batch_expense(batch,user.get("player_id") or user.get("id") or "__scorer_admin__")
        except Exception as exc:
            # Never pretend an expense was created; noon reconciliation can safely recover it.
            expense_result={"status":"failed","error":str(exc),"retry":"scheduled reconciliation"}
    return {"expense_job":expense_result,"status":"created","batch_id":batch,"created":len(ids),"eligible_total":eligible_total,"excluded_by_cutoff":excluded_by_cutoff,"fits_window":len(ids),"exceeds_window":0,"match_ids":ids}


@router.get("/matches")
def matches(status: str = "", match_type: str = "", player: str = "", team: str = "", period: str = "", date: str = "", user: dict = Depends(scorer_user)):
    params=[]
    clauses=[]
    if status: clauses.append("m.status=?"); params.append(status)
    # Match History-compatible date filters. A specific date takes precedence over quick period.
    if date:
        clauses.append("date(m.created_at,'unixepoch')=?"); params.append(date)
    elif period in {"day","week","month","year"}:
        days={"day":1,"week":7,"month":30,"year":365}[period]
        clauses.append("m.created_at>=?"); params.append(int(datetime.now(timezone.utc).timestamp())-days*86400)
    if match_type: clauses.append("m.match_type=?"); params.append(match_type)
    if player:
        clauses.append("(m.player_a1_id=? OR m.player_a2_id=? OR m.player_b1_id=? OR m.player_b2_id=? OR m.team_a_id IN (SELECT team_id FROM team_players WHERE player_id=?) OR m.team_b_id IN (SELECT team_id FROM team_players WHERE player_id=?))")
        params.extend([player] * 6)
    if team: clauses.append("(m.team_a_id=? OR m.team_b_id=?)"); params.extend([team, team])
    sql="SELECT m.* FROM matches m" + (" WHERE " + " AND ".join(clauses) if clauses else "")
    sql+=" ORDER BY created_at DESC"
    return {"items":[_lock_view(x, user) for x in rows(sql,params)]}


@router.get("/matches/{match_id}")
def get_match(match_id: str, user: dict = Depends(scorer_user)):
    data=match_detail(match_id)
    if not data: raise HTTPException(404,"Match not found")
    data["match"]=_lock_view(data["match"],user)
    return data


@router.post("/matches/{match_id}/point")
def point(match_id: str, data: PointIn, user=Depends(scorer_user)):
    _require_scoring_lock(match_id,user)
    if user.get("role") not in {"admin", "scorer"}:
        raise HTTPException(403, "Scorer access required")
    try:
        return add_point(match_id, data.side, data.event_type, data.error_type,
                         data.player_id, data.opponent_player_id, data.point_count, data.error_count)
    except ValueError as exc:
        raise HTTPException(400,str(exc))


@router.post("/matches/{match_id}/undo")
def undo(match_id: str, user=Depends(scorer_user)):
    _require_scoring_lock(match_id,user)
    if user.get("role") not in {"admin", "scorer"}:
        raise HTTPException(403, "Scorer access required")
    try: return undo_point(match_id)
    except ValueError as exc: raise HTTPException(400,str(exc))

@router.post("/matches/{match_id}/error")
async def adjust_match_error(match_id: str, data: ErrorAdjustIn, user=Depends(scorer_user)):
    _require_scoring_lock(match_id,user)
    if user.get("role") not in {"admin", "scorer"}:
        raise HTTPException(403, "Scorer access required")
    prior=client_event_begin(data.client_event_id,match_id,"error")
    if prior:
        if prior.get("status")=="pending": raise HTTPException(409,"Scoring event is already being processed")
        return prior
    try:
        result=adjust_error(match_id, data.player_id, data.error_type, data.delta)
        result=client_event_complete(data.client_event_id,result)
        await _broadcast_change("score",match_id)
        return result
    except ValueError as exc:
        client_event_fail(data.client_event_id)
        raise HTTPException(400, str(exc))
    except Exception:
        client_event_fail(data.client_event_id); raise

@router.post("/matches/{match_id}/score-adjust")
async def adjust_match_score(match_id: str, data: dict, user=Depends(scorer_user)):
    _require_scoring_lock(match_id,user)
    if user.get("role") not in {"admin", "scorer"}:
        raise HTTPException(403, "Scorer access required")
    if data.get("side") not in {"A", "B"} or data.get("delta") not in {-1, 1}:
        raise HTTPException(400, "Side must be A or B and delta must be 1 or -1")
    event_id=str(data.get("client_event_id") or "")[:120]
    prior=client_event_begin(event_id,match_id,"score-adjust")
    if prior:
        if prior.get("status")=="pending": raise HTTPException(409,"Scoring event is already being processed")
        return prior
    try:
        player_id=(data.get("player_id") or "").strip()
        event_type=(data.get("event_type") or "point").strip()
        if event_type == "winner" and player_id:
            result=add_point(match_id,data["side"],event_type="winner",error_type="",player_id=player_id,opponent_player_id="",point_count=1,error_count=1) if data["delta"]==1 else decrement_winning_point(match_id,data["side"],player_id)
        elif data["delta"]==1:
            result=add_point(match_id,data["side"],event_type="point",error_type="",player_id="",opponent_player_id="",point_count=1,error_count=1)
        else:
            result=decrement_side_point(match_id,data["side"])
        result=client_event_complete(event_id,result)
        await _broadcast_change("score",match_id)
        return result
    except ValueError as exc:
        client_event_fail(event_id); raise HTTPException(400,str(exc))
    except Exception:
        client_event_fail(event_id); raise

@router.post("/matches/{match_id}/complete")
async def complete_match_atomic(match_id: str, data: dict | None = None, user=Depends(scorer_user)):
    _require_scoring_lock(match_id,user)
    if user.get("role") not in {"admin","scorer"}: raise HTTPException(403,"Scorer access required")
    try:
        expected=(data or {}).get("expected_score") or {}
        if expected:
            detail=match_detail(match_id)
            if not detail: raise ValueError("Match not found")
            m=detail["match"]; games=detail["games"]
            g=next((x for x in games if int(x["game_no"])==int(m["current_game"])),games[-1] if games else None)
            if not g: raise ValueError("Current game not found")
            a,b=int(g["score_a"] or 0),int(g["score_b"] or 0)
            if a!=int(expected.get("a",-1)) or b!=int(expected.get("b",-1)):
                raise ValueError(f"Final score changed on the server ({a}-{b}); reload before completing")
        result=complete_live_match(match_id); await _broadcast_change("completed",match_id); return result
    except ValueError as exc: raise HTTPException(400,str(exc))


# Compatibility alias; implementation owned by statistics engine.
_period_bounds = _statistics_service._period_bounds


@router.get("/statistics")
def statistics(period: str = "weekly", start_date: str = "", end_date: str = "",
               month: int = 0, year: int = 0, player: str = "", team: str = "", _: dict = Depends(scorer_user)):
    start, end = _period_bounds(period, start_date, end_date, month, year)
    return {"period":period, "start_date":start.date().isoformat(),
            "end_date":(end-timedelta(days=1)).date().isoformat(),
            "month":month or (start.month if period=="monthly" else 0), "year":year or start.year,
            **period_stats(int(start.timestamp()), int(end.timestamp()), player, team)}


# Compatibility alias; implementation owned by statistics engine.
_ranking_result = _statistics_service._ranking_result


# Compatibility alias; implementation owned by statistics engine.
_performance_group_bounds = _statistics_service._performance_group_bounds


@router.get("/statistics/performance")
def statistics_performance(period: str = "weekly", start_date: str = "", end_date: str = "",
                          month: int = 0, year: int = 0, player: str = "", team: str = "", _: dict = Depends(scorer_user)):
    start, end = _period_bounds(period, start_date, end_date, month, year)
    matches = rows(
        "SELECT * FROM matches WHERE status='completed' AND created_at>=? AND created_at<? ORDER BY created_at,id",
        (int(start.timestamp()), int(end.timestamp()))
    )
    selected = []
    for m in matches:
        side_a = _side_player_ids_from_match(m, "A")
        side_b = _side_player_ids_from_match(m, "B")
        ids = set(side_a + side_b)
        if player and player not in ids:
            continue
        if team and team not in (m["team_a_id"], m["team_b_id"]):
            continue

        selected_side = None
        if player:
            selected_side = "A" if player in side_a else "B"
        elif team:
            selected_side = "A" if m["team_a_id"] == team else "B"

        game_count = len(rows("SELECT score_a,score_b FROM games WHERE match_id=?", (m["id"],)))
        md = match_detail(m["id"])
        stats = md["player_stats"]
        events = md.get("events", [])
        metrics_recorded=bool(events) or bool(row("SELECT 1 FROM match_player_stats WHERE match_id=? AND manual_override=1 LIMIT 1", (m["id"],)))

        if player:
            # Use canonical completed-match player statistics. Legacy synchronized
            # event error_count payloads must not inflate graph averages.
            saved = next((x for x in stats if x["id"] == player), {})
            sf = max(0, int(saved.get("service_faults", 0) or 0))
            sr = max(0, int(saved.get("service_returns", 0) or 0))
            uf = max(0, int(saved.get("unforced_errors", 0) or 0))
            fe = max(0, int(saved.get("forced_errors", 0) or 0))
            winning_points = max(0, int(saved.get("points", 0) or 0))
            # Selected-player Statistics is an average per game.
            player_games = max(1, game_count)
        else:
            chosen = [x for x in stats if selected_side is None or x["side"] == selected_side]
            sf = sum(x.get("service_faults", 0) for x in chosen)
            sr = sum(x.get("service_returns", 0) for x in chosen)
            uf = sum(x.get("unforced_errors", 0) for x in chosen)
            fe = sum(x.get("forced_errors", 0) for x in chosen)
            winning_points = sum(int(x.get("points", 0) or 0) for x in chosen)
            # All-player/team averages are per player-game. A doubles game
            # therefore contributes two player-games, while singles adds one.
            player_games = game_count * max(1, len(chosen))

        wins = 1 if selected_side and m["winner_side"] == selected_side else (
            1 if not selected_side and m["winner_side"] in {"A", "B"} else 0
        )
        selected.append({
            "created_at": m["created_at"], "wins": wins, "winning_points": winning_points if metrics_recorded else 0,
            "games": game_count, "player_games": player_games if metrics_recorded else 0, "metrics_recorded": metrics_recorded,
            "service_faults": sf if metrics_recorded else 0, "service_returns": sr if metrics_recorded else 0,
            "unforced_errors": uf if metrics_recorded else 0, "forced_errors": fe if metrics_recorded else 0,
        })

    buckets = _performance_group_bounds(start, end, period)
    for item in selected:
        dt = datetime.fromtimestamp(item["created_at"], timezone.utc)
        bucket = next((b for b in buckets if b["start"] <= dt < b["end"]), None)
        if bucket is None:
            continue
        bucket["matches"] += 1
        bucket["wins"] += item["wins"]
        bucket["games"] += item["games"]
        bucket["player_games"] += item["player_games"]
        bucket["winning_points"] = bucket.get("winning_points", 0) + item["winning_points"]
        for key in ("service_faults", "service_returns", "unforced_errors", "forced_errors"):
            bucket[key] += item[key]

    groups = []
    error_keys = ("service_faults", "service_returns", "unforced_errors", "forced_errors")
    for b in buckets:
        denominator = b["player_games"]
        total_errors = sum(b[k] for k in error_keys)
        groups.append({
            "label": b["label"], "matches": b["matches"], "wins": b["wins"],
            "win_rate": round(b["wins"] / b["matches"] * 100, 1) if b["matches"] else 0,
            "games": b["games"], "player_games": denominator, "winning_points": b.get("winning_points", 0),
            **{k: b[k] for k in error_keys},
            "averages_per_game": {
                k: round(b[k] / denominator, 2) if denominator else 0 for k in error_keys
            } | {"total_errors": round(total_errors / denominator, 2) if denominator else 0},
        })

    n = len(selected)
    total_player_games = sum(x["player_games"] for x in selected)
    total_wins = sum(x["wins"] for x in selected)
    total_errors = sum(x[k] for x in selected for k in error_keys)
    summary = {
        "total_matches": n, "wins": total_wins, "losses": max(0, n - total_wins),
        "win_rate": round(total_wins / n * 100, 1) if n else 0,
        "winning_points": sum(x["winning_points"] for x in selected),
        "averages": {
            k: round(sum(x[k] for x in selected) / total_player_games, 2) if total_player_games else 0
            for k in error_keys
        } | {"total_errors": round(total_errors / total_player_games, 2) if total_player_games else 0},
    }
    return {
        "period": period, "start_date": start.date().isoformat(),
        "end_date": (end - timedelta(days=1)).date().isoformat(),
        "player": player, "team": team, "total_matches": n,
        "summary": summary, "groups": groups, "items": selected,
    }

def _side_player_ids_from_match(match, side):
    ids=[match["player_a1_id"],match["player_a2_id"]] if side=="A" else [match["player_b1_id"],match["player_b2_id"]]
    if side=="A" and match["team_a_id"]: ids += [x[0] for x in rows("SELECT player_id FROM team_players WHERE team_id=?",(match["team_a_id"],))]
    if side=="B" and match["team_b_id"]: ids += [x[0] for x in rows("SELECT player_id FROM team_players WHERE team_id=?",(match["team_b_id"],))]
    return [x for x in ids if x]


def _log_period_bounds(period="day", date="", start_date="", end_date=""):
    now=datetime.now(timezone.utc)
    try:
        if date:
            start=datetime.strptime(date,"%Y-%m-%d").replace(tzinfo=timezone.utc); end=start+timedelta(days=1)
        elif start_date or end_date:
            start=datetime.strptime(start_date,"%Y-%m-%d").replace(tzinfo=timezone.utc); end=datetime.strptime(end_date or start_date,"%Y-%m-%d").replace(tzinfo=timezone.utc)+timedelta(days=1)
        else:
            delta={"day":timedelta(days=1),"week":timedelta(days=7),"month":timedelta(days=30)}.get(period)
            if not delta: raise ValueError("period must be day, week or month")
            start=now-delta; end=now
    except ValueError as exc:
        raise HTTPException(400,"Invalid log date or period") from exc
    return int(start.timestamp()), int(end.timestamp()), start, end

@router.get("/admin/sessions")
def admin_sessions(period: str = "day", date: str = "", start_date: str = "", end_date: str = "", _: dict = Depends(scorer_admin)):
    start_ts,end_ts,start,end=_log_period_bounds(period,date,start_date,end_date)
    items=[]
    for x in session_rows(start_ts,end_ts):
        d=dict(x); d["created_at_iso"]=datetime.fromtimestamp(d["created_at"],timezone.utc).isoformat(); d["last_activity_iso"]=datetime.fromtimestamp(d["last_activity_at"],timezone.utc).isoformat(); d["logged_out_at_iso"]=datetime.fromtimestamp(d["logged_out_at"],timezone.utc).isoformat() if d.get("logged_out_at") else ""; items.append(d)
    return {"start_at":start.isoformat(),"end_at":end.isoformat(),"retention_days":60,"idle_timeout_hours":4,"items":items}

def admin_logs_query(period="day",date="",start_date="",end_date=""):
    start_ts,end_ts,start,end=_log_period_bounds(period,date,start_date,end_date)
    return {"start_at":start.isoformat(),"end_at":end.isoformat(),"start_ts":start_ts,"end_ts":end_ts,"logs":[dict(x) for x in log_rows(start_ts,end_ts)]}

@router.get("/admin/logs")
def admin_logs(period: str = "day", date: str = "", start_date: str = "", end_date: str = "", _: dict = Depends(scorer_admin)):
    data=admin_logs_query(period,date,start_date,end_date); return {"start_at":data["start_at"],"end_at":data["end_at"],"logs":data["logs"],"retention_days":60}

@router.get("/admin/logs/download")
def admin_logs_download(period: str = "day", date: str = "", start_date: str = "", end_date: str = "", _: dict = Depends(scorer_admin)):
    data=admin_logs_query(period,date,start_date,end_date)
    import io
    buf=io.StringIO(); writer=csv.writer(buf); writer.writerow(["timestamp","event_type","success","player_id","identity","ip_address","user_agent","details"])
    for x in data["logs"]:
        writer.writerow([datetime.fromtimestamp(x["occurred_at"],timezone.utc).isoformat(),x["event_type"],x["success"],x["player_id"],x["identity"],x["ip_address"],x["user_agent"],x["details"]])
    return Response(content=buf.getvalue(),media_type="text/csv",headers={"Content-Disposition":f'attachment; filename="scorer-logs-{datetime.fromtimestamp(data["start_ts"],timezone.utc).date()}-to-{datetime.fromtimestamp(data["end_ts"]-1,timezone.utc).date()}.csv"'})

@router.delete("/admin/logs")
def admin_logs_delete(period: str = "day", date: str = "", start_date: str = "", end_date: str = "", _: dict = Depends(scorer_admin)):
    data=admin_logs_query(period,date,start_date,end_date)
    from .database import DB_PATH
    with __import__('sqlite3').connect(DB_PATH) as c:
        c.execute("DELETE FROM scorer_auth_logs WHERE occurred_at>=? AND occurred_at<? AND event_type IN ('login_success','login_failed','logout','session_idle_timeout')", (data["start_ts"],data["end_ts"]))
        deleted=c.rowcount
        c.execute("DELETE FROM scorer_sessions WHERE logged_out_at IS NOT NULL AND logged_out_at>=? AND logged_out_at<?", (data["start_ts"],data["end_ts"]))
    return {"deleted":deleted,"start_at":data["start_at"],"end_at":data["end_at"]}

@router.get("/performance-benchmarks")
def performance_benchmarks(user=Depends(scorer_user)): return {"items":list_performance_benchmarks()}

@router.put("/performance-benchmarks")
def update_performance_benchmarks(data: dict, user=Depends(scorer_admin)):
    try: return {"items":save_performance_benchmarks(data.get("items") or [])}
    except ValueError as exc: raise HTTPException(400,str(exc))

@router.post("/performance-benchmarks/reset")
def reset_benchmarks(user=Depends(scorer_admin)): return {"items":reset_performance_benchmarks()}

@router.get("/rankings")
def rankings(period: str = "weekly", start_date: str = "", end_date: str = "",
             month: int = 0, year: int = 0, algorithm: str = "algo_1", _: dict = Depends(scorer_user)):
    return _ranking_result(period, start_date, end_date, month, year, algorithm)

@router.get("/rankings/pdf")
def rankings_pdf(period: str = "weekly", start_date: str = "", end_date: str = "",
                 month: int = 0, year: int = 0, algorithm: str = "algo_1", _: dict = Depends(scorer_user)):
    data=_ranking_result(period, start_date, end_date, month, year, algorithm)
    items=data["items"]
    total_matches=sum(int(x.get("matches") or 0) for x in items)
    total_wins=sum(int(x.get("wins") or 0) for x in items)
    total_errors=sum(int(x.get("error_total") or 0) for x in items)
    top=items[0]["name"] if items else "No ranked players"
    buf=BytesIO()
    doc=SimpleDocTemplate(buf, pagesize=landscape(A4), rightMargin=24, leftMargin=24, topMargin=24, bottomMargin=24,
                          title="Badminton Ranking", author="Badminton Scorer")
    styles=getSampleStyleSheet()
    title_style=ParagraphStyle("RankingTitle", parent=styles["Title"], alignment=TA_CENTER, fontName="Helvetica-Bold", fontSize=20, spaceAfter=6)
    small=ParagraphStyle("RankingSmall", parent=styles["Normal"], fontSize=8, leading=10)
    story=[Paragraph("Badminton Ranking", title_style),
           Paragraph(f"Selected period: {data['start_date']} to {data['end_date']} · {data['period'].title()} · {data['algorithm_label']}", small), Spacer(1,8),
           Paragraph(f"Summary: {len(items)} ranked player(s) · {total_matches} completed match(es) · {total_wins} win(s) · {total_errors} total error(s) · #1 {top}", small), Spacer(1,12)]
    if data["algorithm"] == "algo_3":
        header=["Rank","Player","Performance score","SF/game","SRE/game","UE+FE/game","WP/game","Win rate","Games","Status"]
        body=[header]+[[str(x.get("rank","")),str(x.get("name","")),('—' if x.get('benchmark_score') is None else f"{round(float(x.get('benchmark_score')))}%"),f"{x.get('service_faults_avg_per_game',0):.2f}",f"{x.get('service_return_errors_avg_per_game',0):.2f}",f"{x.get('rally_errors_avg_per_game',0):.2f}",f"{x.get('win_points_avg_per_game',0):.2f}",f"{x.get('win_rate',0):.1f}%",str(x.get("games") or 0),str(x.get("skill_level") or "")] for x in items]
        widths=[32,115,72,52,55,62,52,52,42,60]
    else:
        header=["Rank","Player","Matches","Wins","Win rate","Win points avg/game","Error avg/game","Total errors","Service Return Error","Service faults","Unforced","Forced"]
        body=[header]+[[str(x.get("rank", "")),str(x.get("name", "")),str(x.get("matches") or 0),str(x.get("wins") or 0),f"{x.get('win_rate',0):.1f}%",f"{x.get('win_points_avg_per_game',0):.2f}",f"{x.get('error_average_per_game',0):.2f}",str(x.get("error_total") or 0),str(x.get("service_returns") or 0),str(x.get("service_faults") or 0),str(x.get("unforced_errors") or 0),str(x.get("forced_errors") or 0)] for x in items]
        widths=[32,105,42,36,48,58,60,50,55,55,46,42]
    table=Table(body, repeatRows=1, colWidths=widths)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#102f2a")),("TEXTCOLOR",(0,0),(-1,0),colors.white),
                               ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,-1),7),("LEADING",(0,0),(-1,-1),8),
                               ("ALIGN",(0,0),(-1,-1),"CENTER"),("ALIGN",(1,1),(1,-1),"LEFT"),
                               ("GRID",(0,0),(-1,-1),0.35,colors.HexColor("#cfd9d1")),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f5f8f2")]),
                               ("VALIGN",(0,0),(-1,-1),"MIDDLE"),("TOPPADDING",(0,0),(-1,-1),5),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    story.append(table)
    doc.build(story)
    filename=f"badminton-ranking-{data['start_date']}-to-{data['end_date']}.pdf"
    return Response(content=buf.getvalue(), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{filename}"'})



PLAYER_PHOTO_DIR = Path(__file__).resolve().parents[2] / "static" / "scorer_player_photos"
PLAYER_PHOTO_MAX_BYTES = 10 * 1024 * 1024


def _save_player_image(data_url: str):
    if not data_url or not data_url.startswith("data:image/"):
        raise HTTPException(400, "A JPEG, PNG or WebP image is required")
    match = re.match(r"^data:(image/(?:jpeg|png|webp));base64,([A-Za-z0-9+/=]+)$", data_url)
    if not match:
        raise HTTPException(400, "Invalid image data")
    mime, encoded = match.groups()
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise HTTPException(400, "Invalid image data") from exc
    if not raw or len(raw) > PLAYER_PHOTO_MAX_BYTES:
        raise HTTPException(400, "Image must be between 1 byte and 10 MB")
    PLAYER_PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"player-{uuid.uuid4().hex}.{ALBUM_TYPES[mime]}"
    (PLAYER_PHOTO_DIR / filename).write_bytes(raw)
    return f"/static/scorer_player_photos/{filename}"


ALBUM_DIR = Path(__file__).resolve().parents[2] / "static" / "scorer_album"
ALBUM_MAX_BYTES = 10 * 1024 * 1024
ALBUM_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def _save_album_image(data_url: str, old_image: str = ""):
    if not data_url or not data_url.startswith("data:image/"):
        raise HTTPException(400, "A JPEG, PNG or WebP image is required")
    match = re.match(r"^data:(image/(?:jpeg|png|webp));base64,([A-Za-z0-9+/=]+)$", data_url)
    if not match:
        raise HTTPException(400, "Invalid image data")
    mime, encoded = match.groups()
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise HTTPException(400, "Invalid image data") from exc
    if not raw or len(raw) > ALBUM_MAX_BYTES:
        raise HTTPException(400, "Image must be between 1 byte and 10 MB")
    ALBUM_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"album-{uuid.uuid4().hex}.{ALBUM_TYPES[mime]}"
    (ALBUM_DIR / filename).write_bytes(raw)
    if old_image and old_image.startswith("/static/scorer_album/"):
        old_file = ALBUM_DIR / Path(old_image).name
        if old_file.exists():
            old_file.unlink()
    return f"/static/scorer_album/{filename}"


@router.get("/album")
def album(_: dict = Depends(scorer_user)):
    return {"items": [dict(x) for x in rows("SELECT * FROM album ORDER BY created_at DESC")], "can_manage": True}


@router.post("/album")
def album_create(data: dict, _: dict = Depends(scorer_admin)):
    title = str(data.get("title", "")).strip()
    if not title or len(title) > 120:
        raise HTTPException(400, "Album title is required and must be 120 characters or fewer")
    image = _save_album_image(str(data.get("image", "")))
    aid = create_album_item({"title": title, "category": str(data.get("category", "Winners")), "caption": str(data.get("caption", "")), "image": image})
    return {"status": "created", "id": aid}


@router.put("/album/{album_id}")
def album_update(album_id: str, data: dict, _: dict = Depends(scorer_admin)):
    current = row("SELECT * FROM album WHERE id=?", (album_id,))
    if not current:
        raise HTTPException(404, "Album picture not found")
    title = str(data.get("title", "")).strip()
    if not title or len(title) > 120:
        raise HTTPException(400, "Album title is required and must be 120 characters or fewer")
    image = current["image"]
    if data.get("image"):
        image = _save_album_image(str(data["image"]), image)
    update_album_item(album_id, {"title": title, "category": str(data.get("category", "Winners")), "caption": str(data.get("caption", "")), "image": image})
    return {"status": "updated", "id": album_id}


@router.delete("/album/{album_id}")
def album_delete(album_id: str, _: dict = Depends(scorer_admin)):
    current = row("SELECT * FROM album WHERE id=?", (album_id,))
    if not current:
        raise HTTPException(404, "Album picture not found")
    if current["image"].startswith("/static/scorer_album/"):
        image_file = ALBUM_DIR / Path(current["image"]).name
        if image_file.exists():
            image_file.unlink()
    delete_album_item(album_id)
    return {"status": "deleted", "id": album_id}

@router.get("/history")
def history(limit: int = 100, period: str = "", date: str = "", player: str = "", _: dict = Depends(scorer_user)):
    limit=max(1,min(limit,500))
    where=[]; params=[]
    if date:
        where.append("date(created_at,'unixepoch')=?"); params.append(date)
    elif period in {"day", "week", "month", "year"}:
        days={"day":1,"week":7,"month":30,"year":365}[period]
        where.append("created_at>=?"); params.append(int(datetime.now(timezone.utc).timestamp()) - days * 86400)
    if player:
        where.append("(player_a1_id=? OR player_a2_id=? OR player_b1_id=? OR player_b2_id=? OR team_a_id IN (SELECT team_id FROM team_players WHERE player_id=?) OR team_b_id IN (SELECT team_id FROM team_players WHERE player_id=?))")
        params.extend([player] * 6)
    sql="SELECT * FROM matches" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    matches=[dict(x) for x in rows(sql,params)]
    for m in matches:
        games=rows("SELECT game_no,score_a,score_b,winner_side FROM games WHERE match_id=? ORDER BY game_no",(m["id"],))
        m["games"]=[dict(g) for g in games]
        def side_names(side):
            tid=m.get(f"team_{side.lower()}_id") or ""
            if tid:
                t=row("SELECT name FROM teams WHERE id=?",(tid,))
                members=rows("SELECT p.name FROM players p JOIN team_players tp ON tp.player_id=p.id WHERE tp.team_id=? ORDER BY p.name",(tid,))
                return (t["name"]+": " if t else "")+" / ".join(x["name"] for x in members)
            ids=[m.get(f"player_{side.lower()}1_id"),m.get(f"player_{side.lower()}2_id")]
            names=[]
            for pid in filter(None,ids):
                p=row("SELECT name FROM players WHERE id=?",(pid,)); names.append(p["name"] if p else pid)
            return " / ".join(names)
        m["team_a_display"]=side_names("A"); m["team_b_display"]=side_names("B")
    return {"items":matches}


@router.put("/matches/{match_id}")
def edit_match(match_id: str, data: MatchEditIn, user: dict = Depends(scorer_user)):
    current = row("SELECT * FROM matches WHERE id=?", (match_id,))
    if not current: raise HTTPException(404, "Match not found")
    role = user.get("role")
    if role not in {"admin", "scorer"}:
        raise HTTPException(403, "Scorer access required")
    payload=data.model_dump(exclude_none=True)
    # Scorers can save/complete the live match they are scoring, but cannot
    # modify a result after it has been saved as completed. Administrators
    # retain full rights to modify live or completed match results.
    if role == "scorer":
        if "match_note" in payload:
            raise HTTPException(403, "Administrator access required to modify match notes")
        if current["status"] != "live":
            raise HTTPException(403, "Administrator access required to modify a completed match")
        if payload.get("status") != "completed":
            raise HTTPException(403, "Scorers can save and complete live matches; administrator access is required for other match modifications")
    if payload.get("status") == "completed":
        if payload.get("winner_side") not in {"A", "B"}:
            raise HTTPException(400, "Match winner is required before completing the match")
        if not payload.get("games"):
            raise HTTPException(400, "At least one completed game result is required")
        for game in payload["games"]:
            if game.get("winner_side") not in {"A", "B"}:
                raise HTTPException(400, "Winner is required for every game before completing the match")
            if game.get("score_a") == game.get("score_b"):
                raise HTTPException(400, "Completed game scores cannot be tied")
        if not payload.get("player_stats"):
            raise HTTPException(400, "Complete player statistics are required before completing the match")
    if any(x for x in ("team_a_id", "team_b_id", "player_a1_id", "player_a2_id", "player_b1_id", "player_b2_id") if x in payload):
        participant_ids=[payload.get(x, current[x]) for x in ("player_a1_id", "player_a2_id", "player_b1_id", "player_b2_id")]
        if current["match_type"] != "team" and any(not row("SELECT id FROM players WHERE id=?", (pid,)) for pid in participant_ids if pid):
            raise HTTPException(400, "Player not found")
    for stat in payload.get("player_stats", []):
        if not all(key in stat for key in ("player_id", "points", "unforced_errors", "service_faults", "service_returns", "forced_errors")):
            raise HTTPException(400, "Complete player statistics are required")
        if not row("SELECT id FROM players WHERE id=?", (stat["player_id"],)):
            raise HTTPException(400, "Player not found")
        if any(not isinstance(stat[key], int) or stat[key] < 0 for key in ("points", "unforced_errors", "service_faults", "service_returns", "forced_errors")):
            raise HTTPException(400, "Player statistics must be whole numbers")
    update_match_details(match_id, payload)
    return match_detail(match_id)


@router.post("/matches/bulk-delete")
def bulk_delete_matches(data: BulkDeleteMatchesIn, _: dict = Depends(scorer_admin)):
    ids=list(dict.fromkeys(x for x in data.match_ids if x))
    if not ids: raise HTTPException(400,"Select at least one match")
    placeholders=",".join("?"*len(ids))
    existing=[x["id"] for x in rows(f"SELECT id FROM matches WHERE id IN ({placeholders})",ids)]
    if not existing: raise HTTPException(404,"No selected matches were found")
    with connect() as c:
        c.execute(f"DELETE FROM matches WHERE id IN ({','.join('?'*len(existing))})",existing)
    return {"status":"deleted","deleted":len(existing),"match_ids":existing}


@router.delete("/matches/{match_id}")
def remove_match(match_id: str, _: dict = Depends(scorer_admin)):
    if not row("SELECT id FROM matches WHERE id=?", (match_id,)): raise HTTPException(404, "Match not found")
    delete_match(match_id)
    return {"status": "deleted", "id": match_id}


init_db()
run_daily_log_cleanup()
