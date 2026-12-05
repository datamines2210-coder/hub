"""Statistics engine: read-only period, ranking and trend calculations.

Preserves legacy algorithm and response shape; owns no match writes.
"""
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from .repository import period_stats, list_performance_benchmarks

def _period_bounds(period: str, start_date: str = "", end_date: str = "", month: int = 0, year: int = 0):
    if period not in {"today", "weekly", "monthly", "yearly", "custom"}:
        raise HTTPException(400, "period must be today, weekly, monthly, yearly or custom")
    now=datetime.now(timezone.utc)
    try:
        if period == "today":
            start=now.replace(hour=0,minute=0,second=0,microsecond=0); end=start+timedelta(days=1)
        elif period in {"weekly", "custom"}:
            if bool(start_date) != bool(end_date): raise ValueError("Both start and end dates are required")
            if start_date and end_date:
                start=datetime.strptime(start_date,"%Y-%m-%d").replace(tzinfo=timezone.utc)
                end=datetime.strptime(end_date,"%Y-%m-%d").replace(tzinfo=timezone.utc)+timedelta(days=1)
                if end<=start: raise ValueError("End date must be on or after start date")
            else:
                start=(now-timedelta(days=now.weekday())).replace(hour=0,minute=0,second=0,microsecond=0); end=start+timedelta(days=7)
        elif period=="monthly":
            selected_year=year or now.year; selected_month=month or now.month
            if selected_month not in range(1,13): raise ValueError("month must be 1-12")
            start=datetime(selected_year,selected_month,1,tzinfo=timezone.utc)
            end=datetime(selected_year+(selected_month==12),(selected_month%12)+1,1,tzinfo=timezone.utc)
        else:
            selected_year=year or now.year
            start=datetime(selected_year,1,1,tzinfo=timezone.utc); end=datetime(selected_year+1,1,1,tzinfo=timezone.utc)
    except (ValueError,OverflowError) as exc:
        raise HTTPException(400,"Invalid statistics/ranking date, month, or year") from exc
    return start,end


def _ranking_result(period: str = "weekly", start_date: str = "", end_date: str = "",
                    month: int = 0, year: int = 0, algorithm: str = "algo_1"):
    start, end = _period_bounds(period, start_date, end_date, month, year)
    algorithm=(algorithm or "algo_1").lower()
    if algorithm not in {"algo_1","algo_2","algo_3"}:
        raise HTTPException(400, "Invalid ranking algorithm")
    stats=period_stats(int(start.timestamp()), int(end.timestamp()))["player_stats"]
    # period_stats already carries the saved Players.skill_level.
    # Preserve it so Profile (Level) reflects the player profile exactly.

    error_keys=("service_faults","service_returns","unforced_errors","forced_errors")
    qualified=[]
    for item in stats:
        games=int(item.get("metric_games", 0) or 0)
        if int(item.get("matches",0) or 0) < 1:
            continue
        qualified.append(item)
        # Completed-match participation is enough to appear in Ranking.
        # Detailed metric averages still use metric-recorded games only.
        denominator=max(1, games)
        item["error_total"]=sum(int(item.get(k,0) or 0) for k in error_keys)
        item["_error_avg_raw"]=(item["error_total"]/games) if games else None
        item["error_average_per_game"]=round(item["_error_avg_raw"],2) if games else 0
        item["winning_points"]=int(item.get("points", 0) or 0)
        item["_wp_avg_raw"]=(item["winning_points"]/games) if games else None
        item["win_points_avg_per_game"]=round(item["_wp_avg_raw"],2) if games else 0
        item["win_rate"]=round((item["wins"]/item["matches"])*100, 1) if item["matches"] else 0
        item["_sf_avg_raw"]=(int(item.get("service_faults",0) or 0)/games) if games else None
        item["_sre_avg_raw"]=(int(item.get("service_returns",0) or 0)/games) if games else None
        item["_rally_avg_raw"]=((int(item.get("unforced_errors",0) or 0)+int(item.get("forced_errors",0) or 0))/games) if games else None
        item["service_faults_avg_per_game"]=round(item["_sf_avg_raw"],2) if games else 0
        item["service_return_errors_avg_per_game"]=round(item["_sre_avg_raw"],2) if games else 0
        item["rally_errors_avg_per_game"]=round(item["_rally_avg_raw"],2) if games else 0
        item["benchmark_score"]=None
        item["ranking_status"]="Insufficient Metrics" if games < 1 else "Unqualified"
    if algorithm=="algo_3":
        benchmarks=list_performance_benchmarks()
        by_level={str(b.get("level") or "").strip().casefold():b for b in benchmarks}
        def lower_metric_score(value, low, high):
            # Lower is better. The configured range progresses from 100% at
            # the best edge to 75% at the upper edge. Beating a non-zero best
            # edge earns proportional bonus credit, capped at 150%.
            value=float(value); low=float(low); high=float(high)
            if value < low:
                if low <= 0: return 1.0
                return min(1.5, 1.0 + 0.5*((low-value)/low))
            if value <= low: return 1.0
            if high > low and value <= high:
                return 1.0 - 0.25*((value-low)/(high-low))
            if value <= 0: return 1.0
            base=max(high, 0.01)
            return max(0.0, min(0.75, 0.75*(base/value)))
        def higher_metric_score(value, low, high):
            # Higher is better. The configured range progresses from 75% at
            # its lower edge to 100% at its upper edge. Exceeding the upper
            # edge earns proportional bonus credit, capped at 150%.
            value=float(value); low=float(low); high=float(high)
            if value > high:
                base=max(high, 0.01)
                return min(1.5, 1.0 + 0.5*((value-high)/base))
            if value >= high: return 1.0
            if high > low and value >= low:
                return 0.75 + 0.25*((value-low)/(high-low))
            if low <= 0: return 1.0
            return max(0.0, min(0.75, 0.75*(value/low)))
        for x in qualified:
            if int(x.get("metric_games",0) or 0)<1:
                x["benchmark_reason"]="No detailed metric-recorded games"
                continue
            profile_level=str(x.get("skill_level") or "").strip()
            b=by_level.get(profile_level.casefold())
            if not b:
                x["benchmark_reason"]=f"No benchmark configured for {profile_level or 'profile level'}"
                continue
            sf=lower_metric_score(x["_sf_avg_raw"],b["sf_min"],b["sf_max"])
            sre=lower_metric_score(x["_sre_avg_raw"],b["sre_min"],b["sre_max"])
            err=lower_metric_score(x["_rally_avg_raw"],b["err_min"],b["err_max"])
            wp=higher_metric_score(x["_wp_avg_raw"],b["wp_min"],b["wp_max"])
            ratio=.15*sf+.15*sre+.30*err+.40*wp
            x["benchmark_score"]=round(float(b["expected_score"])*ratio,4)
            x["benchmark_level"]=b["level"]
            x["benchmark_reason"]=""

    if algorithm=="algo_2":
        ranking=sorted(qualified,key=lambda x:(-x["win_points_avg_per_game"],x["error_average_per_game"],-x["win_rate"],x["error_total"],-x["wins"],-x["matches"],x["name"].lower()))
        parameter="winning_points_avg_per_game_then_error_average_then_win_rate_then_total_errors"
        label="Algo_2 (Winning)"
    elif algorithm=="algo_3":
        ranking=sorted(qualified,key=lambda x:(-(x["benchmark_score"] if x["benchmark_score"] is not None else -1),-x["win_rate"],-x["win_points_avg_per_game"],x["error_average_per_game"],-x["games"],x["name"].lower()))
        parameter="benchmark_score_sf_15_sre_15_rally_errors_30_winning_points_40"
        label="Algo_3 (DUPR)"
    else:
        ranking=sorted(qualified,key=lambda x:(x["error_average_per_game"],x["error_total"],-x["win_points_avg_per_game"],-x["win_rate"],x["matches"],-x["wins"],x["name"].lower()))
        parameter="error_average_then_total_errors_then_win_points_avg_per_game_then_win_rate_then_matches_then_wins"
        label="Algo_1 (Error)"
    for index,item in enumerate(ranking,1): item["rank"]=index
    return {"period":period,"algorithm":algorithm,"algorithm_label":label,"parameter":parameter,
            "start_date":start.date().isoformat(),"end_date":(end-timedelta(days=1)).date().isoformat(),
            "month":month or (start.month if period=="monthly" else 0),"year":year or start.year,"items":ranking}


def _performance_group_bounds(start: datetime, end: datetime, period: str):
    buckets = []

    if period == "weekly":
        cur = start
        while cur < end:
            nxt = min(cur + timedelta(days=1), end)
            buckets.append((cur, nxt, cur.strftime("%a")))
            cur = nxt
    elif period == "monthly":
        cur = start
        week_no = 1
        while cur < end:
            monday = cur - timedelta(days=cur.weekday())
            week_end = monday + timedelta(days=7)
            nxt = min(week_end, end)
            if nxt <= cur:
                nxt = min(cur + timedelta(days=1), end)
            buckets.append((cur, nxt, f"Week{week_no}"))
            cur = nxt
            week_no += 1
    elif period == "yearly":
        cur = start.replace(day=1)
        while cur < end:
            if cur.month == 12:
                nxt = cur.replace(year=cur.year + 1, month=1, day=1)
            else:
                nxt = cur.replace(month=cur.month + 1, day=1)
            nxt = min(nxt, end)
            buckets.append((cur, nxt, cur.strftime("%b")))
            cur = nxt
    else:
        span_days = (end - start).total_seconds() / 86400
        if span_days <= 62:
            cur = start
            week_no = 1
            while cur < end:
                monday = cur - timedelta(days=cur.weekday())
                week_end = monday + timedelta(days=7)
                nxt = min(week_end, end)
                if nxt <= cur:
                    nxt = min(cur + timedelta(days=1), end)
                buckets.append((cur, nxt, f"Week{week_no}"))
                cur = nxt
                week_no += 1
        else:
            cur = start.replace(day=1)
            while cur < end:
                if cur.month == 12:
                    month_end = cur.replace(year=cur.year + 1, month=1, day=1)
                else:
                    month_end = cur.replace(month=cur.month + 1, day=1)
                bucket_start = max(cur, start)
                bucket_end = min(month_end, end)
                if bucket_end > bucket_start:
                    buckets.append((bucket_start, bucket_end, cur.strftime("%b %Y")))
                cur = month_end

    return [{
        "label": label, "start": a, "end": b,
        "matches": 0, "wins": 0, "games": 0, "player_games": 0,
        "service_faults": 0, "service_returns": 0,
        "unforced_errors": 0, "forced_errors": 0,
    } for a, b, label in buckets]

