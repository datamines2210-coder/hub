"""Public read-only transport for the original Scorer UI. No session or role is granted.
The allowlist is deliberately explicit. All original protected routes remain protected.
"""
import inspect
from fastapi import APIRouter, Request, HTTPException
from fastapi.params import Depends as DependsParam
from fastapi.responses import Response
from . import router as original

router = APIRouter(prefix='/api/scorer/public-view', tags=['Public Scorer original UI'])
# Only routes used by the three public views; no arbitrary GET proxy.
ALLOWED = {
    'players': 'players',
    'teams': 'teams',
    'statistics': 'statistics',
    'statistics/performance': 'statistics_performance',
    'performance-benchmarks': 'performance_benchmarks',
    'rankings': 'rankings',
    'rankings/pdf': 'rankings_pdf',
    'expenses/records': 'expense_records',
    'expenses/report': 'expense_report',
    'expenses/report/export/pdf': 'expense_players_pdf',
}

def _call(name, request, path_values=None):
    if name not in ALLOWED and name not in ('expenses/profile/{player_id}',):
        raise HTTPException(404, 'Not published')
    function=getattr(original, ALLOWED.get(name, 'expense_profile'))
    arguments={}
    values=dict(request.query_params)
    values.update(path_values or {})
    for key, parameter in inspect.signature(function).parameters.items():
        if isinstance(parameter.default, DependsParam):
            arguments[key]=None  # Bypass auth only for these explicitly approved GET functions.
        elif key in values:
            raw=values[key]
            try:
                arguments[key]=int(raw) if parameter.annotation is int else raw
            except (ValueError, TypeError):
                raise HTTPException(422, 'Invalid parameter: '+key)
        elif parameter.default is inspect.Parameter.empty:
            raise HTTPException(422, 'Missing parameter: '+key)
    result=function(**arguments)
    if name=='players':
        # Never publish passwords, login identifiers, phone, email, or session-related fields.
        keep=('id','name','skill_level','rank','matches','wins','losses','win_rate','error_total','error_average_per_game')
        result={'items':[{k:p[k] for k in keep if k in p} for p in result.get('items',[])]}
    if name=='teams':
        # Teams are sporting data, but do not expose extra internal columns.
        result={'items':[{k:v for k,v in team.items() if k not in ('email','phone','password','password_hash','token')} for team in result.get('items',[])]}
    if isinstance(result, Response):
        result.headers['Cache-Control']='no-store'
        result.headers['X-Robots-Tag']='noindex, nofollow'
        return result
    from fastapi.responses import JSONResponse
    from fastapi.encoders import jsonable_encoder
    return JSONResponse(jsonable_encoder(result), headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow'})

@router.get('/expenses/profile/{player_id}')
def public_profile(player_id: str, request: Request):
    return _call('expenses/profile/{player_id}',request,{'player_id':player_id})

@router.get('/{path:path}')
def public_readonly(path: str, request: Request):
    return _call(path,request)

@router.post('/expenses/records/export/pdf')
async def public_records_pdf(request: Request):
    # Existing PDF exporter is computation-only; POST is used for selected IDs, not mutation.
    from .router import ExpenseRecordsPdfIn, expense_records_pdf
    try:
        payload=await request.json()
        data=ExpenseRecordsPdfIn(**payload)
    except Exception:
        raise HTTPException(422,'Invalid PDF selection')
    params=dict(request.query_params)
    kwargs={'data':data,'_':None}
    for key,p in inspect.signature(expense_records_pdf).parameters.items():
        if key in kwargs: continue
        if key in params:
            try: kwargs[key]=int(params[key]) if p.annotation is int else params[key]
            except (ValueError,TypeError): raise HTTPException(422,'Invalid parameter: '+key)
    response=expense_records_pdf(**kwargs)
    response.headers['Cache-Control']='no-store'
    response.headers['X-Robots-Tag']='noindex, nofollow'
    return response
