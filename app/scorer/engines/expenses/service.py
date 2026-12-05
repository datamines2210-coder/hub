"""Scorer Expense Engine: expense session read models, audit, attendance, and jobs.

Owns expense writes; match/team tables are queried read-only. Existing HTTP
endpoints and SQLite tables are intentionally unchanged by this extraction.
"""
from datetime import timedelta
import json
import time
import uuid
from ...core.persistence import row, rows, connect
from .calculations import _day_utc_bounds, _money_split, _expense_period_dates

def _expense_snapshot(session_id):
    s=row("SELECT * FROM expense_sessions WHERE id=?",(session_id,))
    if not s: return {}
    return {"session":dict(s),"participants":[dict(x) for x in rows(
        "SELECT * FROM expense_participants WHERE session_id=? ORDER BY player_id",(session_id,))]}

def _expense_audit(c, entity_type, entity_id, action, actor, before=None, after=None):
    c.execute("INSERT INTO expense_audit(id,entity_type,entity_id,action,actor_id,before_json,after_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
              (str(uuid.uuid4()),entity_type,entity_id,action,actor.get("player_id",""),
               json.dumps(before or {},default=str),json.dumps(after or {},default=str),int(time.time())))

def _match_players_for_date(expense_date):
    start,end=_day_utc_bounds(expense_date)
    ms=rows("SELECT * FROM matches WHERE status='completed' AND COALESCE(ended_at,started_at,created_at)>=? AND COALESCE(ended_at,started_at,created_at)<?",(start,end))
    ids=set()
    for m in ms:
        for k in ("player_a1_id","player_a2_id","player_b1_id","player_b2_id"):
            if m[k]: ids.add(m[k])
        for tid in (m["team_a_id"],m["team_b_id"]):
            if tid:
                ids.update(x["player_id"] for x in rows("SELECT player_id FROM team_players WHERE team_id=?",(tid,)))
    return sorted(ids),len(ms)


def _expense_session_item(s):
    item=dict(s)
    item["participants"]=[dict(x) for x in rows("""SELECT ep.player_id,ep.source,p.name FROM expense_participants ep
        JOIN players p ON p.id=ep.player_id WHERE ep.session_id=? ORDER BY p.name""",(s["id"],))]
    item["court_total"]=round(float(s["court_count"])*float(s["court_hours"])*float(s["court_rate"]),2)
    item["shuttle_total"]=round(float(s["shuttle_count"])*float(s["shuttle_rate"]),2)
    item["extra_items"]=[dict(x) for x in rows("SELECT item_id,item_name,unit,quantity,rate,total FROM expense_session_items WHERE session_id=? ORDER BY item_name",(s["id"],))]
    item["other_total"]=round(sum(float(x["total"]) for x in item["extra_items"]),2)
    item["calculated_total"]=round(item["court_total"]+item["shuttle_total"]+item["other_total"],2)
    item["total"]=round(float(s["override_total"]),2) if s["override_total"] is not None else item["calculated_total"]
    item["historical_rates"]={"court_rate_hour":float(s["court_rate"]),"shuttle_rate":float(s["shuttle_rate"])}
    return item


def _expense_activity_for_day(expense_date):
    """Resolve participants from completed Match History + Create Games batches."""
    start,end=_day_utc_bounds(expense_date)
    completed=rows("""SELECT * FROM matches WHERE status='completed'
        AND COALESCE(ended_at,started_at,created_at)>=? AND COALESCE(ended_at,started_at,created_at)<?""",(start,end))
    generated=rows("""SELECT * FROM matches WHERE schedule_batch_id<>''
        AND COALESCE(scheduled_start_at,started_at,created_at)>=? AND COALESCE(scheduled_start_at,started_at,created_at)<?""",(start,end))
    ids=set(); match_ids=[]; create_ids=[]; starts=[]; ends=[]
    def collect(m, target):
        target.append(m["id"])
        for k in ("player_a1_id","player_a2_id","player_b1_id","player_b2_id"):
            if m[k]: ids.add(m[k])
        for tid in (m["team_a_id"],m["team_b_id"]):
            if tid: ids.update(x["player_id"] for x in rows("SELECT player_id FROM team_players WHERE team_id=?",(tid,)))
    for m in completed:
        collect(m,match_ids)
        if m["started_at"]: starts.append(int(m["started_at"]))
        if m["ended_at"]: ends.append(int(m["ended_at"]))
    for m in generated:
        create_ids.append(m["id"])
        if m["status"] == "completed" and m["id"] not in match_ids:
            collect(m,match_ids)
            if m["started_at"]: starts.append(int(m["started_at"]))
            if m["ended_at"]: ends.append(int(m["ended_at"]))
    warning=[]
    if generated and any(m["status"]!="completed" for m in generated):
        warning.append("Create Games includes scheduled/uncompleted players; review attendance before finalizing.")
    hours=0.0
    if starts and ends and max(ends)>=min(starts):
        hours=max(0.5,round((max(ends)-min(starts))/1800)/2)
    elif completed:
        warning.append("Court hours could not be derived from a reliable completed-match time window.")
    n=len(ids)
    courts=0 if n==0 else (1 if n<=7 else (2 if n<=11 else 3))
    return {"player_ids":sorted(ids),"completed_match_ids":match_ids,"create_game_ids":create_ids,
            "match_count":len(completed),"player_count":n,"court_count":courts,"court_hours":hours,
            "window_start":min(starts) if starts else None,"window_end":max(ends) if ends else None,
            "warnings":warning}

def _upsert_automatic_expense(expense_date, job_id, actor):
    activity=_expense_activity_for_day(expense_date)
    if not activity["player_ids"]: return None,["No players found from Match History or Create Games."]
    vals={x["key"]:x["value"] for x in rows("SELECT key,value FROM expense_config")}
    court_rate=float(vals.get("court_rate_hour",300)); shuttle_rate=float(vals.get("shuttle_rate",200))
    idem=f"auto:{expense_date}:v1"
    old=row("SELECT id,override_total FROM expense_sessions WHERE idempotency_key=?",(idem,))
    if old and old["override_total"] is not None:
        return old["id"],["Existing manually adjusted expense retained; automatic recalculation skipped."]
    sid=old["id"] if old else str(uuid.uuid4()); now=int(time.time())
    court_total=round(activity["court_count"]*activity["court_hours"]*court_rate,2)
    cs=_money_split(court_total,activity["player_ids"])
    warning_text=" ".join(activity["warnings"]); status="warning" if warning_text else "success"
    with connect() as c:
        if old:
            c.execute("""UPDATE expense_sessions SET court_count=?,court_hours=?,court_rate=?,generation_mode='automatic',
                job_id=?,window_start=?,window_end=?,status=?,warning_text=?,source_match_ids=?,updated_by=?,updated_at=? WHERE id=?""",
                (activity["court_count"],activity["court_hours"],court_rate,job_id,activity["window_start"],activity["window_end"],
                 status,warning_text,json.dumps(activity["completed_match_ids"]),actor,now,sid))
            c.execute("DELETE FROM expense_participants WHERE session_id=?",(sid,))
        else:
            c.execute("""INSERT INTO expense_sessions(id,expense_date,court_count,court_hours,shuttle_count,court_rate,shuttle_rate,notes,
                created_by,created_at,updated_by,updated_at,idempotency_key,source_match_ids,generation_mode,job_id,window_start,window_end,status,warning_text)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (sid,expense_date,activity["court_count"],activity["court_hours"],0,court_rate,shuttle_rate,
                 "Automatic expense derived from Match History + Create Games",actor,now,actor,now,idem,
                 json.dumps(activity["completed_match_ids"]),"automatic",job_id,activity["window_start"],activity["window_end"],status,warning_text))
        for pid in activity["player_ids"]:
            source="match" if pid in set(_match_players_for_date(expense_date)[0]) else "create_games"
            c.execute("INSERT INTO expense_participants(session_id,player_id,source,court_share,shuttle_share) VALUES(?,?,?,?,0)",
                      (sid,pid,source,cs[pid]))
        _expense_audit(c,"session",sid,"automatic_recalculate",{"player_id":actor},after={"activity":activity,"court_total":court_total})
    return sid,activity["warnings"]

def _batch_expense_inputs(c, batch_id):
    matches=c.execute("SELECT * FROM matches WHERE schedule_batch_id=? ORDER BY schedule_sequence,id",(batch_id,)).fetchall()
    if not matches:
        return None
    ids=sorted({m[key] for m in matches for key in ("player_a1_id","player_a2_id","player_b1_id","player_b2_id") if m[key]})
    if not ids:
        return None
    # A batch's expense date is the scheduled start in India, never the match completion date.
    from datetime import datetime
    from zoneinfo import ZoneInfo
    starts=[int(m["scheduled_start_at"]) for m in matches if m["scheduled_start_at"] is not None]
    if not starts:
        return None
    day=datetime.fromtimestamp(min(starts),ZoneInfo("Asia/Kolkata")).date().isoformat()
    n=len(ids)
    courts=1 if n<=7 else (2 if n<=11 else 3)
    return {"batch_id":batch_id,"player_ids":ids,"expense_date":day,"court_count":courts,
            "court_hours":1.5,"shuttle_count":courts,"match_ids":[m["id"] for m in matches],
            "window_start":min(starts),"window_end":max(int(m["scheduled_end_at"] or m["scheduled_start_at"]) for m in matches)}


def _create_batch_expense(batch_id, actor="__scorer_admin__", trigger_type="create_games"):
    """Idempotent batch expense + job creation in one SQLite write transaction."""
    now=int(time.time())
    job_id="create_games:expense:"+batch_id
    idem="create_games:"+batch_id
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        info=_batch_expense_inputs(c,batch_id)
        if info is None:
            return {"status":"skipped","records":0,"reason":"No scheduled Create Games matches for batch"}
        existing=c.execute("SELECT * FROM expense_sessions WHERE idempotency_key=? ORDER BY created_at DESC LIMIT 1",(idem,)).fetchone()
        if existing:
            return {"status":"existing","records":1,"session_id":existing["id"],"job_id":existing["job_id"],"batch_id":batch_id}
        # An intentionally voided session is not recreated by the noon reconciliation.
        vals={r["key"]:r["value"] for r in c.execute("SELECT key,value FROM expense_config")}
        court_rate=float(vals.get("court_rate_hour",300)); shuttle_rate=float(vals.get("shuttle_rate",200))
        court_total=round(info["court_count"]*info["court_hours"]*court_rate,2)
        shuttle_total=round(info["shuttle_count"]*shuttle_rate,2)
        court_split=_money_split(court_total,info["player_ids"])
        shuttle_split=_money_split(shuttle_total,info["player_ids"])
        sid=str(uuid.uuid4())
        c.execute("""INSERT INTO expense_jobs(id,job_type,period,start_date,end_date,trigger_type,status,records,warnings,details,started_at,completed_at,progress)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (job_id,"create_games_expense","today",info["expense_date"],info["expense_date"],trigger_type,
                   "success",1,0,json.dumps([{"date":info["expense_date"],"session_id":sid,"batch_id":batch_id}]),now,now,100))
        c.execute("""INSERT INTO expense_sessions(id,expense_date,court_count,court_hours,shuttle_count,court_rate,shuttle_rate,notes,
                   created_by,created_at,updated_by,updated_at,idempotency_key,source_match_ids,generation_mode,job_id,window_start,window_end,status,warning_text)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (sid,info["expense_date"],info["court_count"],1.5,info["shuttle_count"],court_rate,shuttle_rate,
                   "Automated expense from Create Games batch "+batch_id,actor,now,actor,now,idem,json.dumps(info["match_ids"]),
                   "automatic",job_id,info["window_start"],info["window_end"],"success",""))
        for pid in info["player_ids"]:
            c.execute("""INSERT INTO expense_participants(session_id,player_id,source,court_share,shuttle_share,adjustment_share)
                         VALUES(?,?,?,?,?,0)""",(sid,pid,"create_games",court_split[pid],shuttle_split[pid]))
        _expense_audit(c,"session",sid,"create_games_expense",{"player_id":actor},after={"batch_id":batch_id,"inputs":info,"total":round(court_total+shuttle_total,2)})
        return {"status":"success","records":1,"session_id":sid,"job_id":job_id,"batch_id":batch_id,
                "total":round(court_total+shuttle_total,2),"players":len(info["player_ids"])}


def _run_expense_job(period, start_date="", end_date="", trigger_type="manual", actor="__scorer_admin__"):
    """Noon reconciliation only processes Create Games batches; never manual matches.

    Immediate batch creation is the primary path. No-match days create no job row.
    Existing (including manually overridden/voided) batch expenses are left untouched.
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo
    sd,ed=_expense_period_dates(period,start_date,end_date)
    start,_=_day_utc_bounds(sd.isoformat())
    _,end=_day_utc_bounds(ed.isoformat())
    batch_rows=rows("""SELECT DISTINCT schedule_batch_id FROM matches
        WHERE schedule_batch_id<>'' AND scheduled_start_at>=? AND scheduled_start_at<?
        ORDER BY schedule_batch_id""",(start,end))
    if not batch_rows:
        return {"status":"skipped","records":0,"warnings":0,"details":[],"reason":"No Create Games batches; no job created"}
    details=[];created=0;warnings=0
    for r in batch_rows:
        batch=r["schedule_batch_id"]
        try:
            result=_create_batch_expense(batch,actor,trigger_type="create_games")
            created+=int(result.get("status")=="success")
            details.append(result)
        except Exception as exc:
            warnings+=1
            details.append({"batch_id":batch,"status":"failed","error":str(exc)})
    return {"status":"warning" if warnings else ("success" if created else "existing"),
            "records":created,"warnings":warnings,"details":details}
