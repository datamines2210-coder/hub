"""Anonymous, read-only and explicitly filtered Scorer publication endpoints."""
from datetime import date
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from .engines.statistics.service import _ranking_result, _period_bounds
from .engines.statistics.repository import period_stats
from .engines.expenses.calculations import _expense_period_dates
from .core.persistence import rows
from .engines.expenses.service import _expense_session_item

router = APIRouter(prefix='/api/scorer/public', tags=['Public Scorer'])

RANK_FIELDS = ('rank','name','skill_level','matches','wins','losses','win_rate','games','metric_games','winning_points','win_points_avg_per_game','error_total','error_average_per_game','service_faults','service_returns','unforced_errors','forced_errors','ranking_status','benchmark_score')
STAT_FIELDS = ('name','skill_level','matches','wins','losses','games','metric_games','points','service_faults','service_returns','unforced_errors','forced_errors')

def _safe(items, fields):
    return [{key: item[key] for key in fields if key in item} for item in items]

def _public(data):
    return JSONResponse(data, headers={'Cache-Control':'no-store', 'X-Robots-Tag':'noindex, nofollow'})

def _bounded(start, end):
    if (end-start).days > 366:
        raise HTTPException(400, 'Public date range cannot exceed 366 days')

@router.get('/rankings')
def public_rankings(period: str='weekly', start_date: str='', end_date: str='', month: int=0, year: int=0, algorithm: str='algo_1'):
    start,end=_period_bounds(period,start_date,end_date,month,year)
    _bounded(start,end)
    data=_ranking_result(period,start_date,end_date,month,year,algorithm)
    return _public({'period':data['period'],'start_date':data['start_date'],'end_date':data['end_date'],'algorithm':data['algorithm'],'items':_safe(data['items'],RANK_FIELDS)})

@router.get('/statistics')
def public_statistics(period: str='weekly', start_date: str='', end_date: str='', month: int=0, year: int=0):
    start,end=_period_bounds(period,start_date,end_date,month,year)
    _bounded(start,end)
    data=period_stats(int(start.timestamp()),int(end.timestamp()))
    # Only aggregate totals and the explicitly approved sporting performance fields.
    summary={k:v for k,v in data.items() if k in ('matches','total_matches','completed_matches','games','total_games','players_count','total_players') and isinstance(v,(int,float))}
    return _public({'period':period,'start_date':start.date().isoformat(),'end_date':(end.date()).isoformat(),'summary':summary,'players':_safe(data.get('player_stats') or [],STAT_FIELDS)})

@router.get('/expenses/records')
def public_expense_records(period: str='monthly', start_date: str='', end_date: str='', month: int=0, year: int=0):
    sd,ed=_expense_period_dates(period,start_date,end_date,month,year)
    if (ed-sd).days > 366: raise HTTPException(400,'Public date range cannot exceed 366 days')
    # Aggregate per date only. No player names, identities, ledger, notes, references or private sessions.
    data=rows('SELECT * FROM expense_sessions WHERE voided=0 AND expense_date>=? AND expense_date<=? ORDER BY expense_date DESC',(sd.isoformat(),ed.isoformat()))
    grouped={}
    for r in data:
        key=r['expense_date']
        item=grouped.setdefault(key,{'date':key,'sessions':0,'total':0.0})
        item['sessions']+=1
        item['total']+=float(_expense_session_item(r)['total'])
    items=[{'date':x['date'],'sessions':x['sessions'],'total':round(x['total'],2)} for x in grouped.values()]
    return _public({'period':period,'start':sd.isoformat(),'end':ed.isoformat(),'items':items})

@router.get('/expenses/report')
def public_expense_report(period: str='monthly', start_date: str='', end_date: str='', month: int=0, year: int=0):
    sd,ed=_expense_period_dates(period,start_date,end_date,month,year)
    if (ed-sd).days > 366: raise HTTPException(400,'Public date range cannot exceed 366 days')
    result=rows('SELECT * FROM expense_sessions WHERE voided=0 AND expense_date>=? AND expense_date<=?',(sd.isoformat(),ed.isoformat()))
    return _public({'period':period,'start':sd.isoformat(),'end':ed.isoformat(),'sessions':len(result),'total':round(sum(float(_expense_session_item(r)['total']) for r in result),2)})
