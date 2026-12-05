"""Deterministic daily allocation, recomputed from authoritative active records."""
from decimal import Decimal, ROUND_HALF_UP
from datetime import date
import calendar
import re

def cents(value):
    return int((Decimal(str(value or 0))*100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))

def reconcile(history, ledger):
    due={}; buckets={}; totals={}
    def add(day,kind,n):
        b=buckets.setdefault(day,{})
        b[kind]=b.get(kind,0)+n
    for h in history:
        day=h['expense_date'];due[day]=due.get(day,0)+cents(h['total_share'])
    expenses=sum(due.values())
    for raw in sorted(ledger,key=lambda x:(x['entry_date'],x['created_at'],x['id'])):
        x=dict(raw);kind=x['entry_type'];n=cents(x['amount']);day=x['entry_date'];totals[kind]=totals.get(kind,0)+n
        start=x.get('settlement_start');end=x.get('settlement_end')
        if not start and kind in ('payment','credit'):
            m=re.fullmatch(r'([A-Za-z]{3}) Month Expense - Paid',x.get('notes','').strip(),re.I)
            if m:
                months=[v.lower() for v in calendar.month_abbr];mon=m[1].lower()
                if mon in months:
                    month=months.index(mon);d=date.fromisoformat(day);year=d.year-(month>d.month);start=date(year,month,1).isoformat();end=date(year,month,calendar.monthrange(year,month)[1]).isoformat()
        if kind not in ('payment','credit'):
            target=start or day;add(target,kind,n)
            if kind in ('refund','expense_adjustment','other'):due[target]=due.get(target,0)+n
            continue
        for target in sorted(due):
            if start and not start<=target<=end:continue
            take=min(n,max(0,due[target]));due[target]-=take;n-=take;add(target,kind,take)
            if not n:break
        if n:add(day,kind,n)
    balance=expenses+sum(totals.get(k,0) for k in ('refund','expense_adjustment','other'))-sum(totals.get(k,0) for k in ('payment','credit'))
    return dict(playing_days=len({h['expense_date'] for h in history}),expenses=expenses/100,payments=totals.get('payment',0)/100,outstanding=max(0,balance)/100,available_credit=max(0,-balance)/100,balance=balance/100),buckets
