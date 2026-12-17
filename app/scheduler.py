"""Scan automatique périodique (APScheduler, dans le process web)."""
from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler

from datetime import datetime, timedelta

from . import db
from .notify import check_followups
from .scanner import start_scan

_sched: BackgroundScheduler | None = None
JOB_ID = "auto-scan"
FOLLOWUP_ID = "followup-check"


def _tick() -> None:
    start_scan("auto")


def _followup_tick() -> None:
    try:
        n = check_followups()
        if n:
            db.add_event(None, "followup", f"rappel e-mail envoyé pour {n} relance(s)")
    except Exception as e:  # noqa: BLE001
        db.add_event(None, "error", f"rappel de relance : {e}")


def reschedule() -> None:
    global _sched
    if _sched is None:
        _sched = BackgroundScheduler(timezone="Europe/Zurich")
        _sched.start()
    hours = float(db.get_settings().get("scan_interval_hours") or 0)
    if _sched.get_job(JOB_ID):
        _sched.remove_job(JOB_ID)
    if hours > 0:
        _sched.add_job(_tick, "interval", hours=hours, id=JOB_ID, max_instances=1, coalesce=True)
    # Relances : vérification quotidienne à l'heure choisie + une fois 60 s après le démarrage (déduplication en base)
    hour = int(db.get_settings().get("followup_hour") or 8) % 24
    if _sched.get_job(FOLLOWUP_ID):
        _sched.remove_job(FOLLOWUP_ID)
    _sched.add_job(_followup_tick, "cron", hour=hour, minute=5, id=FOLLOWUP_ID, max_instances=1, coalesce=True, misfire_grace_time=3600)
    if not _sched.get_job(FOLLOWUP_ID + "-boot"):
        _sched.add_job(_followup_tick, "date", run_date=datetime.now(_sched.timezone) + timedelta(seconds=60), id=FOLLOWUP_ID + "-boot")


def next_run() -> str | None:
    if _sched and (j := _sched.get_job(JOB_ID)):
        return j.next_run_time.strftime("%d.%m.%Y %H:%M") if j.next_run_time else None
    return None


def next_followup_check() -> str | None:
    if _sched and (j := _sched.get_job(FOLLOWUP_ID)):
        return j.next_run_time.strftime("%d.%m.%Y %H:%M") if j.next_run_time else None
    return None
