"""Guard model calls using reported usage and an estimated next prompt."""
import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

class BudgetStopped(Exception):
    pass

def check_budget(db, run_id, agent, prompt, cfg):
    from .picker import SYSTEM
    from .llm_usage import estimate_cost
    now=datetime.now(timezone.utc)
    et=now.astimezone(ZoneInfo("America/New_York"))
    start=datetime(et.year,et.month,et.day,tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
    end=(start.astimezone(ZoneInfo("America/New_York"))+timedelta(days=1)).astimezone(timezone.utc)
    # Requested approximation; no future completion is counted as already used.
    prompt_estimate=math.ceil((len(prompt)+len(SYSTEM))/4)
    run_cap=max(0,int(os.getenv("LLM_RUN_TOKEN_CAP","800000")))
    day_cap=max(0,int(os.getenv("LLM_DAILY_TOKEN_CAP","3000000")))
    usd_cap=max(0,float(os.getenv("LLM_DAILY_USD_CAP","3.00")))
    run_used=db.conn.execute("SELECT COALESCE(SUM(COALESCE(prompt_tokens,0)+COALESCE(completion_tokens,0)),0) FROM llm_usage WHERE run_id=?",(run_id,)).fetchone()[0]
    day_used,spent=db.conn.execute("SELECT COALESCE(SUM(COALESCE(prompt_tokens,0)+COALESCE(completion_tokens,0)),0),COALESCE(SUM(estimated_usd),0) FROM llm_usage WHERE created_at>=? AND created_at<?",(start.isoformat(),end.isoformat())).fetchone()
    run_row=db.conn.execute("SELECT created_at FROM runs WHERE id=?",(run_id,)).fetchone()
    try:
        slate_time=datetime.fromisoformat(run_row[0].replace("Z","+00:00")).astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %I:%M %p ET")
    except (TypeError,ValueError,AttributeError,IndexError):
        slate_time=et.strftime("%Y-%m-%d %I:%M %p ET")
    if run_used+prompt_estimate>run_cap:
        raise BudgetStopped(f"run token cap: used {run_used:,}, prompt estimate {prompt_estimate:,}, limit {run_cap:,}; slate {slate_time}")
    if day_used+prompt_estimate>day_cap:
        raise BudgetStopped(f"daily token cap: used {day_used:,}, prompt estimate {prompt_estimate:,}, limit {day_cap:,}; slate {slate_time}")
    prompt_cost=estimate_cost(getattr(cfg,"llm_provider",""),getattr(cfg,"picker_model",""),prompt_estimate,0,0) or 0
    if spent+prompt_cost>usd_cap:
        raise BudgetStopped(f"daily USD cap: used ${spent:.4f}, prompt estimate ${prompt_cost:.4f}, limit ${usd_cap:.2f}; slate {slate_time}")

# Compatibility for callers that still use the old names; never reserve future tokens.
def reserve(db, run_id, agent, prompt, output_tokens):
    from types import SimpleNamespace
    check_budget(db,run_id,agent,prompt,SimpleNamespace(llm_provider="",picker_model=""))
    return None,None

def complete(db, reservation, before, run_id, agent):
    return None
