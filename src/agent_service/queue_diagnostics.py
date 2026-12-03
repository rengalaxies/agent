"""Read-only SQLite aggregates for authenticated operators, with no payloads or IDs."""

from contextlib import closing
import math
import sqlite3


# All SQL fragments are repository constants, not request or database data.
_STAGES = {
    "events": ("events", "received_at", "state='RECEIVED'", "state='RECEIVED'",
               "attempts>0", "0", "0"),
    "jobs": ("jobs", "created_at", "state IN ('QUEUED','RUNNING','ANALYZED')",
             "state='QUEUED'", "(state='QUEUED' AND attempts>0) OR attempts>1",
             "state='RUNNING' AND lease_expires<=:now", "0"),
    "publication": ("intents", "created_at", "state IN ('PENDING','UNKNOWN','BLOCKED','SENDING')",
                    "state IN ('PENDING','UNKNOWN') AND (lease_expires IS NULL OR lease_expires<=:now)",
                    "attempts>1 OR (attempts=1 AND (state='UNKNOWN' OR "
                    "(state IN ('PENDING','BLOCKED') AND lease_owner IS NULL)))",
                    "lease_expires<=:now", "state='BLOCKED'"),
}


def _cursor(value, now, period):
    if value is None:
        return dict(state="never_succeeded", age_seconds=None, overdue_seconds=None)
    try:
        tick = float(value)
    except (TypeError, ValueError):
        tick = math.nan
    if not math.isfinite(tick):
        return dict(state="invalid_checkpoint", age_seconds=None, overdue_seconds=None)
    # A wall clock reversal must not silently mark a next scheduled pass as due.
    if tick > now:
        return dict(state="clock_skew", age_seconds=None, overdue_seconds=None)
    age = now - tick
    overdue = max(0, age - period) if period is not None else None
    return dict(state="overdue" if overdue else "current" if period is not None else "age_only",
                age_seconds=round(age, 3), overdue_seconds=round(overdue, 3) if overdue is not None else None)


def queue_report(store, *, providers, reconcile_seconds=None, worker=None):
    """Read active stages and cursors in a consistent read-only SQLite transaction.

    Oldest age is since receipt/job or intent creation, not time in the current
    state. Retry counts are surviving retries, not total retry attempts.
    Reconcile age is measured from the start of the last successful provider
    pass (the existing cursor's semantics), not proof of upstream health.
    """
    now = store.clock()
    period = float(reconcile_seconds) if reconcile_seconds is not None else None
    if period is not None and (not math.isfinite(period) or period <= 0):
        period = None
    # Open in RO mode independently; calling ServiceStore.checkpoint would
    # take a write transaction even when only reading.
    with closing(sqlite3.connect(store.path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        stages = {}
        for name, (table, since, active, sched, retry, expired, blocked) in _STAGES.items():
            backlog, stamp, due, delayed, retrying, expired_leases, blocked_count = db.execute(
                f"""SELECT count(*), min({since}),
                    count(CASE WHEN ({sched}) AND not_before<=:now THEN 1 END),
                    count(CASE WHEN ({sched}) AND not_before>:now THEN 1 END),
                    count(CASE WHEN ({retry}) THEN 1 END),
                    count(CASE WHEN ({expired}) THEN 1 END),
                    count(CASE WHEN ({blocked}) THEN 1 END)
                    FROM {table} WHERE {active}""",
                {"now": now},
            ).fetchone()
            stages[name] = dict(backlog=backlog, due=due, delayed=delayed, retrying=retrying,
                                expired_leases=expired_leases, blocked=blocked_count,
                                oldest_age_seconds=round(max(0, now - stamp), 3) if stamp is not None else None)
        reconciliation = {}
        for provider in sorted(providers):
            row = db.execute("SELECT value FROM checkpoints WHERE name=?",
                             (f"reconcile:{provider}",)).fetchone()
            reconciliation[provider] = _cursor(row[0] if row else None, now, period)
    return dict(worker=worker if worker is not None else {"state": "unknown", "last_progress_age_seconds": None},
                queue_state="backlog" if any(stage["backlog"] for stage in stages.values()) else "idle",
                stages=stages, reconciliation=reconciliation)
