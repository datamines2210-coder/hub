"""Pure expense calculations and business-date boundaries.

No match writes, scheduler imports, or database connections.
"""
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from zoneinfo import ZoneInfo
SCORER_BUSINESS_TZ = ZoneInfo("Asia/Kolkata")

def _business_today():
    return datetime.now(SCORER_BUSINESS_TZ).date()

def _day_utc_bounds(day_text):
    local_start=datetime.strptime(day_text,"%Y-%m-%d").replace(tzinfo=SCORER_BUSINESS_TZ)
    local_end=local_start+timedelta(days=1)
    return int(local_start.astimezone(timezone.utc).timestamp()), int(local_end.astimezone(timezone.utc).timestamp())

def _money_split(total, player_ids):
    """Split currency exactly to paise; deterministic remainder goes by sorted player id."""
    ordered=sorted(player_ids)
    paise=int(round(float(total)*100))
    base,extra=divmod(paise,len(ordered))
    return {pid:(base+(1 if i<extra else 0))/100 for i,pid in enumerate(ordered)}

def _expense_period_dates(period="today", start_date="", end_date="", month=0, year=0):
    today=_business_today()
    if period=="today": sd=ed=today
    elif period=="weekly": sd=today-timedelta(days=today.weekday()); ed=sd+timedelta(days=6)
    elif period=="monthly":
        y=year or today.year; m=month or today.month; sd=datetime(y,m,1).date()
        ed=(datetime(y+1,1,1) if m==12 else datetime(y,m+1,1)).date()-timedelta(days=1)
    elif period=="yearly":
        y=year or today.year; sd=datetime(y,1,1).date(); ed=datetime(y,12,31).date()
    elif period=="custom":
        if not start_date or not end_date: raise HTTPException(400,"Start and end dates are required")
        sd=datetime.strptime(start_date,"%Y-%m-%d").date(); ed=datetime.strptime(end_date,"%Y-%m-%d").date()
    else: raise HTTPException(400,"Unknown expense period")
    if ed<sd: raise HTTPException(400,"End date must not be before start date")
    return sd,ed

