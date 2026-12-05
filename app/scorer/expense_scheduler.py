"""Optional single-process development scheduler for Scorer expenses.

Disabled by default. For multi-worker/GoDaddy deployments use one external
cron invocation of the authenticated expense job endpoint instead.
"""
from __future__ import annotations
import logging
import os
import threading
import time
from datetime import datetime

log = logging.getLogger(__name__)
_started = False
_lock = threading.Lock()

def start_expense_scheduler(runner, business_tz):
    """Start only if explicitly opted in; never implicitly schedule per worker."""
    global _started
    if os.getenv("SCORER_EXPENSE_INTERNAL_SCHEDULER", "0").strip().lower() not in ("1", "true", "yes"):
        log.info("Scorer internal expense scheduler disabled; configure one external scheduler")
        return False
    with _lock:
        if _started:
            return False
        _started = True

    def loop():
        last_attempt = None
        while True:
            try:
                now = datetime.now(business_tz)
                key = now.date().isoformat()
                if now.hour >= 12 and key != last_attempt:
                    last_attempt = key
                    result = runner("today", trigger_type="scheduled", actor="__scorer_admin__")
                    if result.get("status") in ("failed", "warning"):
                        log.warning("Expense scheduler job %s: %s", result.get("id"), result.get("status"))
            except Exception:
                log.exception("Expense scheduler execution failed")
            time.sleep(60)

    threading.Thread(target=loop, name="scorer-expense-scheduler", daemon=True).start()
    return True
