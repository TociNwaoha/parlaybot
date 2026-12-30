"""Store useful LLM failures while excluding secrets from diagnostics."""
import os
import re
import time
from contextvars import ContextVar

retry_callback = ContextVar("llm_retry_callback", default=None)
usage_callback = ContextVar("llm_usage_callback", default=None)
output_cap = ContextVar("llm_output_cap", default=None)
thinking_mode = ContextVar("llm_thinking_mode", default=None)


def redact(value, cfg):
    text=str(value or '')
    values=[str(v) for k,v in os.environ.items() if any(s in k.upper() for s in ('KEY','TOKEN','SECRET','PASSWORD','AUTH')) and v and len(str(v))>=4]
    for attr in ('llm_api_key','pm_key_id','pm_secret_key','telegram_bot_token'):
        v=getattr(cfg,attr,None)
        if v and len(str(v))>=4: values.append(str(v))
    for secret in sorted(set(values),key=len,reverse=True):
        text=text.replace(secret,'[REDACTED]')
    text=re.sub(r'(?i)(bearer\s+)[^\s,;"\']+',r'\1[REDACTED]',text)
    text=re.sub(r'\bsk-[A-Za-z0-9_-]{8,}', '[REDACTED]',text)
    text=re.sub(r'\b[0-9]{7,}:[A-Za-z0-9_-]{20,}', '[REDACTED]',text)
    return text


def detail(exc, cfg):
    return {'error_type':getattr(exc,'error_type',type(exc).__name__),
            'message':redact(str(exc),cfg)[:600],
            'http_status':getattr(exc,'status',None),
            'body':redact(getattr(exc,'body',None),cfg)[:300]}


def call_with_retry(llm,cfg,prompt,db,run_id,agent,sleep=time.sleep,max_attempts=2):
    from .llm_budget import check_budget, BudgetStopped
    expanded_cap=None
    try:
        for attempt in range(1,max_attempts+1):
            check_budget(db,run_id,agent,prompt,cfg)
            def on_format_error(exc):
                if attempt == max_attempts:
                    raise exc
                db.save_llm_error(run_id,agent,attempt,detail(exc,cfg))
                sleep(5)
                check_budget(db,run_id,agent,prompt,cfg)
            token=retry_callback.set(on_format_error)
            def record_usage(usage,status=None):
                db.save_llm_usage(run_id,agent,getattr(cfg,"llm_provider","unknown"),cfg.picker_model,usage,status)
            usage_token=usage_callback.set(record_usage)
            try:
                return llm(cfg.llm_api_key,cfg.picker_model,prompt)
            except BudgetStopped:
                raise
            except Exception as exc:
                number=2 if getattr(exc,"already_retried",False) else attempt
                db.save_llm_error(run_id,agent,number,detail(exc,cfg))
                if attempt == max_attempts or getattr(exc,"already_retried",False):
                    raise
                if getattr(exc,"error_type",None)=="OUTPUT_CAP_HIT":
                    expanded_cap=output_cap.set((output_cap.get() or 64000)*2)
                sleep(5)
            finally:
                usage_callback.reset(usage_token)
                retry_callback.reset(token)
    finally:
        if expanded_cap is not None:
            output_cap.reset(expanded_cap)
