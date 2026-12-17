"""Job Radar — interface web (FastAPI + Jinja2)."""
from __future__ import annotations

import logging

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, notify, recruiter, scheduler
from .config import APP_PASSWORD, APP_SECRET, CV_ACCENT_PRESETS, PDF_DIR
from .db import STATUS_LABELS, STATUSES
from .generator import audit, derobotize, generate_cv, generate_letter, generate_outreach
from .humanize import humanize, tells
from .render import build_pdf, render_document_html
from .scanner import is_running, score_pending, start_scan
from .sources import SOURCE_LABELS

BASE = Path(__file__).parent
app = FastAPI(title="Job Radar", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")
templates.env.globals.update(STATUS_LABELS=STATUS_LABELS, STATUSES=STATUSES, SOURCE_LABELS=SOURCE_LABELS, CV_ACCENT_PRESETS=CV_ACCENT_PRESETS)

COOKIE = "jr_session"


def _static_version() -> str:
    """Empreinte des fichiers statiques : change à chaque modification → URLs versionnées, plus de CSS périmé en cache."""
    h = hashlib.sha1()
    for f in sorted((BASE / "static").iterdir()):
        h.update(f"{f.name}:{int(f.stat().st_mtime)}:{f.stat().st_size}".encode())
    return h.hexdigest()[:10]


STATIC_V = _static_version()
templates.env.globals["v"] = STATIC_V
_generating: set[int] = set()
_login_failures: dict[str, list[float]] = {}


# ---------- auth ----------

def _sign(payload: str) -> str:
    return hmac.new(APP_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def _make_token() -> str:
    payload = f"ok:{int(time.time())}:{secrets.token_hex(8)}"
    return f"{payload}.{_sign(payload)}"


def _valid_token(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    payload, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(payload)):
        return False
    try:
        ts = int(payload.split(":")[1])
    except (IndexError, ValueError):
        return False
    return time.time() - ts < 30 * 86400  # 30 jours


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/static"):
        resp = await call_next(request)
        # Revalidation systématique (ETag) : ni Cloudflare ni Safari ne gardent une version périmée.
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        return resp
    if path in ("/login", "/healthz"):
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    if not _valid_token(request.cookies.get(COOKIE)):
        if path.startswith("/api/"):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return RedirectResponse(f"/login?next={path}", status_code=303)
    resp = await call_next(request)
    if not path.startswith("/jobs/") or "/pdf/" not in path:
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/", error: str = ""):
    return templates.TemplateResponse(request, "login.html", {"next": next, "error": error})


@app.post("/login")
def login(request: Request, password: str = Form(...), next: str = Form("/")):
    ip = request.client.host if request.client else "?"
    fails = [t for t in _login_failures.get(ip, []) if time.time() - t < 900]
    if len(fails) >= 8:
        return templates.TemplateResponse(request, "login.html", {"next": next, "error": "Trop de tentatives, réessaie dans 15 min."}, status_code=429)
    # hmac.compare_digest(str, str) lève TypeError si un des deux contient du non-ASCII
    # (collage iOS avec espace insécable, etc.) → comparer en bytes, réponse 401 propre.
    if not APP_PASSWORD or not hmac.compare_digest(password.encode("utf-8", "ignore"), APP_PASSWORD.encode("utf-8")):
        fails.append(time.time())
        _login_failures[ip] = fails
        time.sleep(1.0)
        return templates.TemplateResponse(request, "login.html", {"next": next, "error": "Mot de passe incorrect."}, status_code=401)
    _login_failures.pop(ip, None)
    resp = RedirectResponse(next if next.startswith("/") else "/", status_code=303)
    resp.set_cookie(COOKIE, _make_token(), httponly=True, samesite="lax", secure=request.url.scheme == "https" or "resolvae" in request.headers.get("host", ""), max_age=30 * 86400)
    return resp


@app.post("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


# ---------- helpers ----------

def _ctx(request: Request, **kw: Any) -> dict[str, Any]:
    kw.update(request=request, scan_running=is_running(), generating=sorted(_generating), msg=request.query_params.get("msg", ""),
              followup_due=db.count_due_followups())
    return kw


def _redirect(url: str, msg: str = "") -> RedirectResponse:
    from urllib.parse import quote
    if msg:
        url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
    return RedirectResponse(url, status_code=303)


# ---------- dashboard ----------

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    with db.db() as c:
        # Partout : les offres expirées (> EXPIRE_DAYS jours sans candidature) sont exclues via db.VISIBLE_SQL
        counts = {r["status"]: r["n"] for r in c.execute(f"SELECT status, COUNT(*) n FROM jobs WHERE {db.VISIBLE_SQL} GROUP BY status")}
        today = date.today().isoformat()
        new_today = c.execute(f"SELECT COUNT(*) FROM jobs WHERE created_at >= ? AND status != 'filtered' AND {db.VISIBLE_SQL}", (today,)).fetchone()[0]
        top = [db.job_to_dict(r) for r in c.execute(
            f"SELECT * FROM jobs WHERE status IN ('shortlisted','scored') AND {db.VISIBLE_SQL} ORDER BY score DESC, published_at DESC LIMIT 8")]
        to_review = [db.job_to_dict(r) for r in c.execute(
            f"SELECT * FROM jobs WHERE status='generated' AND {db.VISIBLE_SQL} ORDER BY updated_at DESC LIMIT 8")]
        ready = [db.job_to_dict(r) for r in c.execute(
            f"SELECT * FROM jobs WHERE status='ready' AND {db.VISIBLE_SQL} ORDER BY updated_at DESC LIMIT 8")]
        scans = [dict(r) for r in c.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 6")]
        weekly = [dict(r) for r in c.execute(
            f"SELECT substr(created_at,1,10) d, COUNT(*) n FROM jobs WHERE created_at >= date('now','-14 days') AND status!='filtered' AND {db.VISIBLE_SQL} GROUP BY d ORDER BY d")]
        total = c.execute(f"SELECT COUNT(*) FROM jobs WHERE {db.VISIBLE_SQL}").fetchone()[0]
    funnel = [(k, STATUS_LABELS[k], counts.get(k, 0)) for k in ("new", "scored", "shortlisted", "generated", "ready", "applied", "interview", "offer")]
    kpis = {
        "total": total, "new_today": new_today,
        "shortlisted": counts.get("shortlisted", 0), "to_review": counts.get("generated", 0),
        "ready": counts.get("ready", 0), "applied": counts.get("applied", 0) + counts.get("interview", 0) + counts.get("offer", 0) + counts.get("rejected", 0),
        "interview": counts.get("interview", 0) + counts.get("offer", 0),
    }
    profile_empty = not db.get_profile().strip()
    followups = db.due_followups()
    for j in followups:
        j["since"] = notify.days_since(j.get("applied_at"))
        j["contact"] = notify.contact_line(j)
    return templates.TemplateResponse(request, "dashboard.html", _ctx(
        request, kpis=kpis, funnel=funnel, top=top, to_review=to_review, ready=ready, scans=scans, weekly=weekly,
        next_run=scheduler.next_run(), profile_empty=profile_empty, followups=followups,
        contacts_pending=len(recruiter.pending_work(("shortlisted",))), contacts_running=len(recruiter.IN_PROGRESS)))


# ---------- jobs ----------

@app.get("/jobs", response_class=HTMLResponse)
def jobs_list(request: Request, status: str = "", source: str = "", q: str = "", min_score: int = 0, sort: str = "score", hide_filtered: int = 1, max_days: int = 0):
    where, args = [db.VISIBLE_SQL], []  # jamais d'offre expirée, quel que soit le filtre
    if max_days in (7, 14, 30):
        where.append("published_at >= date('now', ?)"); args.append(f"-{max_days} days")
    if status:
        where.append("status=?"); args.append(status)
    elif hide_filtered:
        where.append("status NOT IN ('filtered','archived','ignored')")
    if source:
        where.append("source=?"); args.append(source)
    if q:
        where.append("(title LIKE ? OR company LIKE ? OR description LIKE ?)"); args += [f"%{q}%"] * 3
    if min_score:
        where.append("score >= ?"); args.append(min_score)
    order = {"score": "score DESC NULLS LAST, published_at DESC", "date": "published_at DESC, id DESC", "updated": "updated_at DESC", "company": "company COLLATE NOCASE"}.get(sort, "score DESC")
    sql = "SELECT * FROM jobs" + (" WHERE " + " AND ".join(where) if where else "") + f" ORDER BY {order} LIMIT 500"
    with db.db() as c:
        jobs = [db.job_to_dict(r) for r in c.execute(sql, args)]
        counts = {r["status"]: r["n"] for r in c.execute(f"SELECT status, COUNT(*) n FROM jobs WHERE {db.VISIBLE_SQL} GROUP BY status")}
    contacts_pending = len(recruiter.pending_work(("shortlisted",))) if status == "shortlisted" else 0
    return templates.TemplateResponse(request, "jobs.html", _ctx(
        request, jobs=jobs, counts=counts, contacts_pending=contacts_pending, contacts_running=len(recruiter.IN_PROGRESS),
        f=dict(status=status, source=source, q=q, min_score=min_score, sort=sort, hide_filtered=hide_filtered, max_days=max_days)))


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(request: Request, job_id: int):
    job = db.job_to_dict(db.get_job(job_id))
    if not job:
        return _redirect("/jobs", "Offre introuvable")
    if not db.is_visible(job_id):
        return _redirect("/jobs", f"Offre expirée : publiée il y a plus de {db.EXPIRE_DAYS // 7} semaines sans candidature")
    with db.db() as c:
        events = [dict(r) for r in c.execute("SELECT * FROM events WHERE job_id=? ORDER BY id DESC LIMIT 30", (job_id,))]
    now = db.now_iso()
    followup = {
        "show": job["status"] in ("applied", "interview", "offer", "rejected"),
        "due": bool(job["status"] == "applied" and job.get("followup_at") and job["followup_at"] <= now),
        "since": notify.days_since(job.get("applied_at")),
        "contact": notify.contact_line(job),
        "days": int(db.get_settings().get("followup_days") or 7),
    }
    contacts = {
        "show": job["status"] in ("shortlisted", "generated", "ready", "applied", "interview", "offer", "rejected"),
        "web": ((job.get("recruiter_json") or {}).get("web") or {}) if isinstance(job.get("recruiter_json"), dict) else {},
        "web_enabled": bool(db.get_settings().get("recruiter_web", True)),
        "searching": job_id in recruiter.IN_PROGRESS,
    }
    return templates.TemplateResponse(request, "job.html", _ctx(
        request, job=job, events=events, is_generating=_busy(job_id), profile_empty=not db.get_profile().strip(), followup=followup, contacts=contacts))


@app.post("/jobs/{job_id}/status")
def job_status(job_id: int, status: str = Form(...), back: str = Form("")):
    if status not in STATUS_LABELS:
        return _redirect(f"/jobs/{job_id}", "Statut inconnu")
    before = db.job_to_dict(db.get_job(job_id)) or {}
    db.set_status(job_id, status)
    msg = f"Statut → {STATUS_LABELS[status]}"
    if status == "applied":
        job = db.job_to_dict(db.get_job(job_id)) or {}
        msg += f" · relance prévue le {(job.get('followup_at') or '')[:10]}"
    if status in ("applied", "shortlisted") and before.get("status") != status and _auto_contacts_wanted(before):
        if recruiter.start_for_job(job_id):
            msg += " · recherche des contacts RH en cours"
    return _redirect(back or f"/jobs/{job_id}", msg)


def _auto_contacts_wanted(job: dict[str, Any]) -> bool:
    """Recherche automatique de contacts activée et offre sans contact ni recherche web déjà faite."""
    if not db.get_settings().get("auto_find_recruiter"):
        return False
    if job.get("recruiter_name") or job.get("recruiter_email"):
        return False
    web = (job.get("recruiter_json") or {}).get("web") if isinstance(job.get("recruiter_json"), dict) else None
    return not (isinstance(web, dict) and web.get("searched_at") and not web.get("error"))


# ---------- suivi / relances / contact recruteur ----------

def _busy(job_id: int) -> bool:
    return job_id in _generating or job_id in recruiter.IN_PROGRESS


@app.post("/jobs/{job_id}/recruiter/find")
def job_recruiter_find(job_id: int, web: str = Form("")):
    """Recherche de contact : annonce seule (web="0"), annonce + web (web="1"), ou selon le réglage (vide)."""
    if not db.get_job(job_id):
        return _redirect("/jobs", "Offre introuvable")
    use_web = None if web == "" else web == "1"
    if use_web is None:
        use_web = bool(db.get_settings().get("recruiter_web", True))
    if use_web:
        credits = recruiter.credits_remaining()
        if credits is not None and credits < recruiter.MIN_CREDITS_USD:
            return _redirect(f"/jobs/{job_id}#contacts", f"Crédit OpenRouter insuffisant ({credits:.2f} $) pour une recherche web — recharge le compte ou lance la recherche « annonce seule »")
    if not recruiter.start_for_job(job_id, use_web):
        return _redirect(f"/jobs/{job_id}#contacts", "Une recherche est déjà en cours pour cette offre")
    return _redirect(f"/jobs/{job_id}#contacts", "Recherche des contacts RH " + ("(annonce + web, ~20 s)" if use_web else "dans l'annonce (quelques secondes)"))


@app.post("/jobs/{job_id}/recruiter/pick")
def job_recruiter_pick(job_id: int, idx: int = Form(...)):
    """Copie un contact RH trouvé sur le web dans les champs principaux de la fiche."""
    job = db.job_to_dict(db.get_job(job_id))
    if not job:
        return _redirect("/jobs", "Offre introuvable")
    contacts = ((job.get("recruiter_json") or {}).get("web") or {}).get("contacts") or []
    if not 0 <= idx < len(contacts):
        return _redirect(f"/jobs/{job_id}#contacts", "Contact introuvable")
    c = contacts[idx]
    email = c.get("email") or c.get("email_guess") or ""
    db.update_job(job_id, recruiter_name=c.get("name", "")[:120], recruiter_role=c.get("role", "")[:120],
                  recruiter_email=email[:200], recruiter_linkedin=c.get("linkedin", "")[:300])
    note = (f" — e-mail déduit ({c.get('email_basis')})" if email and not c.get("email") else "")
    db.add_event(job_id, "recruiter", f"contact retenu : {c.get('name')}" + (f" ({c.get('role')})" if c.get("role") else "") + (f" — source {c.get('source_host')}" if c.get("source_host") else "") + note)
    return _redirect(f"/jobs/{job_id}#contacts", f"Contact retenu : {c.get('name')}" + (" (e-mail déduit du format de l'entreprise, non vérifié)" if note else ""))


@app.post("/jobs/{job_id}/recruiter/emails")
def job_recruiter_emails(job_id: int):
    """(Re)lance uniquement la déduction des e-mails des contacts web déjà trouvés (~1 ct)."""
    if not db.get_job(job_id):
        return _redirect("/jobs", "Offre introuvable")
    credits = recruiter.credits_remaining()
    if credits is not None and credits < recruiter.MIN_CREDITS_USD:
        return _redirect(f"/jobs/{job_id}#contacts", f"Crédit OpenRouter insuffisant ({credits:.2f} $)")
    if not recruiter.start_work([(job_id, "emails")]):
        return _redirect(f"/jobs/{job_id}#contacts", "Une recherche est déjà en cours pour cette offre")
    return _redirect(f"/jobs/{job_id}#contacts", "Recherche du format d'adresse e-mail de l'entreprise (~15 s)")


@app.post("/recruiters/find-shortlist")
def recruiters_find_shortlist(back: str = Form("/jobs?status=shortlisted")):
    """Lance la recherche de contacts RH (annonce + web) pour toutes les offres en shortlist sans contact."""
    work = recruiter.pending_work()
    if not work:
        return _redirect(back, "Toutes les offres en shortlist ont déjà un contact (ou une recherche web) et leurs e-mails")
    credits = recruiter.credits_remaining()
    if credits is not None and credits < recruiter.MIN_CREDITS_USD:
        return _redirect(back, f"Crédit OpenRouter insuffisant ({credits:.2f} $) : recharge le compte avant de lancer la recherche des contacts RH")
    n = recruiter.start_work(work)
    n_full = sum(1 for _, m in work if m == "full")
    est = n_full * 0.03 + (n - n_full) * 0.012  # mesuré : ~1-1,5 ct contacts + ~1 ct e-mails par offre
    msg = f"Recherche lancée pour {n} offre{'s' if n > 1 else ''} ({n_full} contacts + e-mails, {n - n_full} e-mails seuls, ~{est:.2f} $ estimés"
    msg += f", crédit {credits:.2f} $)" if credits is not None else ")"
    return _redirect(back, msg)


@app.post("/jobs/{job_id}/recruiter")
def job_recruiter_save(job_id: int, name: str = Form(""), role: str = Form(""), email: str = Form(""), phone: str = Form(""), linkedin: str = Form("")):
    db.update_job(job_id, recruiter_name=name.strip()[:120], recruiter_role=role.strip()[:120], recruiter_email=email.strip()[:200],
                  recruiter_phone=phone.strip()[:60], recruiter_linkedin=linkedin.strip()[:300])
    db.add_event(job_id, "recruiter", "contact modifié à la main")
    return _redirect(f"/jobs/{job_id}#suivi", "Contact enregistré")


@app.post("/jobs/{job_id}/followup")
def job_followup(job_id: int, action: str = Form(...), days: int = Form(0), note: str = Form(""), back: str = Form("")):
    s = db.get_settings()
    default_days = int(s.get("followup_days") or 7)
    target = back or f"/jobs/{job_id}#suivi"
    if action == "done":
        nxt = db.followup_done(job_id, days if days > 0 else default_days, note.strip()[:200])
        return _redirect(target, f"Relance notée ✓ · prochaine le {nxt[:10]}" if nxt else "Relance notée ✓")
    if action == "done_stop":
        db.followup_done(job_id, 0, note.strip()[:200])
        return _redirect(target, "Relance notée ✓ · plus de rappel pour cette offre")
    if action == "snooze":
        nxt = db.followup_snooze(job_id, days if days > 0 else default_days)
        return _redirect(target, f"Rappel reporté au {nxt[:10]}")
    if action == "stop":
        db.followup_stop(job_id)
        return _redirect(target, "Rappel annulé pour cette offre")
    if action == "set":
        nxt = db.followup_snooze(job_id, days if days > 0 else default_days)
        return _redirect(target, f"Rappel programmé le {nxt[:10]}")
    return _redirect(target, "Action inconnue")


@app.get("/followups", response_class=HTMLResponse)
def followups_page(request: Request):
    due = db.due_followups()
    upcoming = db.upcoming_followups()
    for j in due + upcoming:
        j["since"] = notify.days_since(j.get("applied_at"))
        j["contact"] = notify.contact_line(j)
    with db.db() as c:
        done = [dict(r) for r in c.execute(
            "SELECT e.at, e.detail, j.id, j.title, j.company FROM events e JOIN jobs j ON j.id=e.job_id "
            "WHERE e.type='followup' AND e.detail LIKE 'relance faite%' ORDER BY e.id DESC LIMIT 30")]
        waiting = [db.job_to_dict(r) for r in c.execute(
            "SELECT * FROM jobs WHERE status IN ('interview','offer') ORDER BY updated_at DESC LIMIT 30")]
    s = db.get_settings()
    return templates.TemplateResponse(request, "followups.html", _ctx(
        request, due=due, upcoming=upcoming, done=done, waiting=waiting, s=s,
        email_ok=notify.email_configured(), email_to=notify.recipient() if notify.email_configured() else "",
        next_check=scheduler.next_followup_check()))


@app.post("/followups/send-now")
def followups_send_now():
    try:
        n = notify.check_followups(force=True)
    except Exception as e:  # noqa: BLE001
        return _redirect("/followups", f"Envoi impossible : {e}")
    return _redirect("/followups", f"E-mail envoyé ({n} relance(s))" if n else "Aucune relance due : rien envoyé")


@app.post("/jobs/{job_id}/notes")
def job_notes(job_id: int, notes: str = Form("")):
    db.update_job(job_id, notes=notes)
    return _redirect(f"/jobs/{job_id}", "Notes enregistrées")


@app.post("/jobs/{job_id}/rescore")
def job_rescore(job_id: int):
    job = db.job_to_dict(db.get_job(job_id))
    if not job:
        return _redirect("/jobs")
    from .scoring import score_job
    s = db.get_settings()
    try:
        res = score_job(s["model_scoring"], db.get_profile(), job)
    except Exception as e:  # noqa: BLE001
        return _redirect(f"/jobs/{job_id}", f"Échec du scoring : {e}")
    new_status = job["status"]
    if job["status"] in ("new", "scored", "shortlisted", "filtered"):
        new_status = "shortlisted" if res["score"] >= int(s["shortlist_threshold"]) else "scored"
    db.update_job(job_id, score=res["score"], score_json=json.dumps(res, ensure_ascii=False), scored_at=db.now_iso(),
                  status=new_status, language=res.get("language") or job.get("language") or "")
    db.add_event(job_id, "scored", f"{res['score']} (manuel)")
    msg = f"Score : {res['score']}"
    if new_status == "shortlisted" and job["status"] != "shortlisted" and _auto_contacts_wanted(job) and recruiter.start_for_job(job_id):
        msg += " · recherche des contacts RH en cours"
    return _redirect(f"/jobs/{job_id}", msg)


log = logging.getLogger(__name__)


def _humanise(model: str, md: str, kind: str, lang: str) -> tuple[str, list[str]]:
    """Nettoyage typographique, puis réécriture ciblée si des formules toutes
    faites subsistent. Renvoie le texte et la liste des formules trouvées (pour
    le journal)."""
    md = humanize(md, kind, lang)
    trouvees = tells(md)
    if trouvees:
        try:
            md = humanize(derobotize(model, md, trouvees, lang), kind, lang)
        except Exception as e:  # noqa: BLE001 — le style ne doit jamais faire échouer la génération
            log.warning("derobotize échoué : %s", e)
    return md, trouvees


def _generate_worker(job_id: int, only: str = "") -> None:
    """Génère CV + lettre, ou seulement l'un des deux (only = "cv" | "letter")."""
    try:
        job = db.job_to_dict(db.get_job(job_id))
        if not job:
            return
        s = db.get_settings()
        profile = db.get_profile()
        lang = (job.get("language") or "")[:2].lower() or s["default_language"]
        if lang not in ("fr", "en", "de"):
            lang = s["default_language"]
        score = job.get("score_json")
        model = s["model_generation"]
        if only in ("cv", "letter"):
            audits = job.get("audit_json") or {}
            if only == "cv":
                cv, _ = _humanise(model, generate_cv(model, profile, job, lang, score), "cv", lang)
                audits["cv"] = audit(model, profile, cv, "CV")
                pdf = build_pdf("cv", cv, job_id, job["company"], f"CV – {job['title']}")
                db.update_job(job_id, cv_md=cv, cv_pdf=pdf.name, audit_json=json.dumps(audits, ensure_ascii=False), generated_at=db.now_iso())
            else:
                d = date.today()
                if lang == "en":
                    today = f"{d.day} {d.strftime('%B')} {d.year}"
                elif lang == "de":
                    today = d.strftime("%d.%m.%Y")
                else:
                    mois = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
                    today = f"{'1er' if d.day == 1 else d.day} {mois[d.month - 1]} {d.year}"
                letter, _ = _humanise(model, generate_letter(model, profile, job, lang, today, score), "letter", lang)
                audits["letter"] = audit(model, profile, letter, "lettre de motivation")
                pdf = build_pdf("letter", letter, job_id, job["company"], f"Lettre – {job['title']}")
                db.update_job(job_id, letter_md=letter, letter_pdf=pdf.name, audit_json=json.dumps(audits, ensure_ascii=False), generated_at=db.now_iso())
            db.add_event(job_id, "generated", f"{'CV' if only == 'cv' else 'lettre'} régénéré(e) ({lang}) ; audit={audits[only].get('overall')}")
            return
        d = date.today()
        if lang == "en":
            today = f"{d.day} {d.strftime('%B')} {d.year}"
        elif lang == "de":
            today = d.strftime("%d.%m.%Y")
        else:
            mois = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
            today = f"{'1er' if d.day == 1 else d.day} {mois[d.month - 1]} {d.year}"
        cv, _ = _humanise(model, generate_cv(model, profile, job, lang, score), "cv", lang)
        letter, _ = _humanise(model, generate_letter(model, profile, job, lang, today, score), "letter", lang)
        audits = {"cv": audit(model, profile, cv, "CV"), "letter": audit(model, profile, letter, "lettre de motivation")}
        cv_pdf = build_pdf("cv", cv, job_id, job["company"], f"CV – {job['title']}")
        letter_pdf = build_pdf("letter", letter, job_id, job["company"], f"Lettre – {job['title']}")
        db.update_job(job_id, cv_md=cv, letter_md=letter, cv_pdf=cv_pdf.name, letter_pdf=letter_pdf.name,
                      audit_json=json.dumps(audits, ensure_ascii=False), generated_at=db.now_iso(), status="generated", language=lang)
        db.add_event(job_id, "generated", f"CV + lettre ({lang}) ; audit CV={audits['cv'].get('overall')} lettre={audits['letter'].get('overall')}")
    except Exception as e:  # noqa: BLE001
        db.add_event(job_id, "error", f"génération : {e}")
    finally:
        _generating.discard(job_id)


@app.post("/jobs/{job_id}/generate")
def job_generate(job_id: int, only: str = Form("")):
    if not db.get_profile().strip():
        return _redirect(f"/jobs/{job_id}", "Remplis d'abord ton profil (menu Profil)")
    if job_id in _generating:
        return _redirect(f"/jobs/{job_id}", "Génération déjà en cours")
    _generating.add(job_id)
    threading.Thread(target=_generate_worker, args=(job_id, only), daemon=True).start()
    what = {"cv": "du CV", "letter": "de la lettre"}.get(only, "CV + lettre")
    return _redirect(f"/jobs/{job_id}", f"Génération {what} lancée (environ 1 minute)")


def _outreach_worker(job_id: int, channel: str, recipient: str) -> None:
    try:
        job = db.job_to_dict(db.get_job(job_id))
        if not job:
            return
        s = db.get_settings()
        profile = db.get_profile()
        lang = (job.get("language") or "")[:2].lower() or s["default_language"]
        if lang not in ("fr", "en", "de"):
            lang = s["default_language"]
        model = s["model_generation"]
        if not recipient:
            recipient = " ".join(x for x in (job.get("recruiter_name"), f"({job['recruiter_role']})" if job.get("recruiter_role") else "") if x).strip()
        extra = ""
        if channel in ("followup", "followup_linkedin"):
            applied = (job.get("applied_at") or "")[:10]
            since = notify.days_since(job.get("applied_at"))
            extra = f"- Candidature envoyée le {applied or 'date inconnue'} (il y a {since} jours) via le canal officiel, sans réponse à ce jour.\n- Relance n°{int(job.get('followup_count') or 0) + 1}."
        text = generate_outreach(model, profile, job, lang, channel, recipient, job.get("score_json"), extra)
        text = humanize(text, "outreach", lang)
        if channel == "linkedin_note" and len(text) > 200:
            text = generate_outreach(model, profile, job, lang, channel, recipient + " (ATTENTION : 200 caractères maximum, la version précédente était trop longue)", job.get("score_json"), extra)
            text = humanize(text, "outreach", lang)
        context = (profile + "\n\n# FAITS CONTEXTUELS ADMIS (ne pas signaler)\n"
                   "- Le candidat a déjà postulé à cette offre via le canal officiel de l'entreprise.\n"
                   + (extra + "\n" if extra else "")
                   + f"- Tout ce qui décrit le poste ou l'entreprise provient de l'annonce ci-dessous.\n\n# ANNONCE\n{(job.get('description') or '')[:6000]}")
        au = audit(model, context, text, "message d'approche")
        db.update_job(job_id, outreach_md=text, outreach_to=recipient, outreach_channel=channel, outreach_audit=json.dumps(au, ensure_ascii=False))
        db.add_event(job_id, "outreach", f"message d'approche ({channel}, {lang}) ; audit={au.get('overall')}")
    except Exception as e:  # noqa: BLE001
        db.add_event(job_id, "error", f"message d'approche : {e}")
    finally:
        _generating.discard(job_id)


@app.post("/jobs/{job_id}/outreach")
def job_outreach(job_id: int, channel: str = Form("email"), recipient: str = Form("")):
    if not db.get_profile().strip():
        return _redirect(f"/jobs/{job_id}", "Remplis d'abord ton profil (menu Profil)")
    if job_id in _generating:
        return _redirect(f"/jobs/{job_id}", "Génération déjà en cours")
    if channel not in ("email", "linkedin", "linkedin_note", "followup", "followup_linkedin"):
        channel = "email"
    _generating.add(job_id)
    threading.Thread(target=_outreach_worker, args=(job_id, channel, recipient.strip()[:200]), daemon=True).start()
    return _redirect(f"/jobs/{job_id}#outreach", "Rédaction du message d'approche lancée (30 s environ)")


@app.post("/jobs/{job_id}/outreach/save")
def job_outreach_save(job_id: int, outreach_md: str = Form("")):
    db.update_job(job_id, outreach_md=outreach_md)
    db.add_event(job_id, "edited", "message d'approche modifié")
    return _redirect(f"/jobs/{job_id}#outreach", "Message enregistré")


@app.post("/jobs/{job_id}/docs")
def job_save_docs(job_id: int, cv_md: str = Form(""), letter_md: str = Form(""), reaudit: str = Form("")):
    job = db.job_to_dict(db.get_job(job_id))
    if not job:
        return _redirect("/jobs")
    fields: dict[str, Any] = {"cv_md": cv_md, "letter_md": letter_md}
    try:
        fields["cv_pdf"] = build_pdf("cv", cv_md, job_id, job["company"], f"CV – {job['title']}").name
        fields["letter_pdf"] = build_pdf("letter", letter_md, job_id, job["company"], f"Lettre – {job['title']}").name
    except Exception as e:  # noqa: BLE001
        db.add_event(job_id, "error", f"PDF : {e}")
    if reaudit:
        s = db.get_settings()
        profile = db.get_profile()
        fields["audit_json"] = json.dumps({"cv": audit(s["model_generation"], profile, cv_md, "CV"),
                                           "letter": audit(s["model_generation"], profile, letter_md, "lettre")}, ensure_ascii=False)
    db.update_job(job_id, **fields)
    db.add_event(job_id, "edited", "documents modifiés manuellement")
    return _redirect(f"/jobs/{job_id}#docs", "Documents enregistrés, PDF régénérés")


@app.get("/jobs/{job_id}/pdf/{kind}")
def job_pdf(job_id: int, kind: str):
    job = db.job_to_dict(db.get_job(job_id))
    name = job and job.get("cv_pdf" if kind == "cv" else "letter_pdf")
    if not name or not (PDF_DIR / name).exists():
        return Response("PDF introuvable", status_code=404)
    return FileResponse(PDF_DIR / name, media_type="application/pdf", filename=name)


@app.get("/jobs/{job_id}/preview/{kind}", response_class=HTMLResponse)
def job_preview(job_id: int, kind: str):
    job = db.job_to_dict(db.get_job(job_id))
    if not job:
        return Response(status_code=404)
    md = job.get("cv_md" if kind == "cv" else "letter_md") or ""
    return HTMLResponse(render_document_html(kind, md, job["title"]))


# ---------- profile ----------

@app.get("/profile", response_class=HTMLResponse)
def profile_form(request: Request):
    return templates.TemplateResponse(request, "profile.html", _ctx(request, profile=db.get_profile(), template=PROFILE_TEMPLATE))


@app.get("/profile/preview-cv", response_class=HTMLResponse)
def profile_preview_cv(accent: str = ""):
    """Aperçu du gabarit CV appliqué au profil (sans appel LLM) ; ?accent=#rrggbb pour tester une couleur."""
    md = re.sub(r"## Ce que je cherche.*?(?=\n## )", "", db.get_profile(), flags=re.S)
    return HTMLResponse(render_document_html("cv", md, "Aperçu CV", accent=accent or None))


@app.post("/profile")
def profile_save(markdown: str = Form("")):
    db.set_profile(markdown)
    db.add_event(None, "profile", "profil mis à jour")
    return _redirect("/profile", "Profil enregistré")


@app.post("/profile/upload")
async def profile_upload(file: UploadFile):
    data = await file.read()
    name = (file.filename or "").lower()
    text = ""
    try:
        if name.endswith(".pdf"):
            import io
            from pypdf import PdfReader
            text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
        elif name.endswith(".docx"):
            import io
            import docx
            d = docx.Document(io.BytesIO(data))
            text = "\n".join(p.text for p in d.paragraphs)
            for t in d.tables:
                for row in t.rows:
                    text += "\n" + " | ".join(c.text for c in row.cells)
        else:
            text = data.decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        return _redirect("/profile", f"Extraction impossible : {e}")
    current = db.get_profile()
    db.set_profile((current + "\n\n" if current.strip() else "") + f"<!-- importé de {file.filename} -->\n" + text.strip())
    return _redirect("/profile", f"Texte importé depuis {file.filename} — relis et structure-le")


PROFILE_TEMPLATE = """# Prénom Nom
Titre professionnel actuel · Ville, Suisse
email@exemple.ch · +41 79 000 00 00 · linkedin.com/in/… · github.com/…

## Ce que je cherche
- Type de poste : (ex. ML Engineer, AI Lead, Data Scientist senior…)
- Localisation : Suisse romande (Genève, Lausanne…), télétravail partiel OK
- Contrat : CDI 80-100 %
- Disponibilité : (préavis, date)
- Secteurs préférés / à éviter :

## Résumé
3-5 lignes : parcours, spécialités, ce qui te distingue.

## Compétences
- **IA / ML** : …
- **LLM / GenAI** : …
- **Data / MLOps** : …
- **Langages & outils** : …
- **Cloud / infra** : …
- **Gestion / soft skills** : …

## Expériences
### Poste — Entreprise · Lieu · mois AAAA – mois AAAA
Contexte en une ligne.
- Réalisation chiffrée 1
- Réalisation chiffrée 2
- Technologies : …

### Poste précédent — Entreprise · Lieu · AAAA – AAAA
- …

## Projets personnels / open source
- **Nom** : description, techno, lien

## Formation
- **Diplôme** — Établissement, année

## Certifications
- …

## Langues
- Français : natif · Anglais : C1 · Allemand : B1

## Publications / conférences
- …
"""


# ---------- settings ----------

@app.get("/settings", response_class=HTMLResponse)
def settings_form(request: Request):
    return templates.TemplateResponse(request, "settings.html", _ctx(
        request, s=db.get_settings(), next_run=scheduler.next_run(), email_ok=notify.email_configured(),
        smtp_from=notify.SMTP_FROM, next_check=scheduler.next_followup_check()))


@app.post("/settings/test-email")
def settings_test_email():
    try:
        to = notify.recipient()
        notify.send_email(to, "[Job Radar] Test d'envoi", "Ceci est un e-mail de test envoyé depuis Job Radar. Les rappels de relance arriveront à cette adresse.")
    except Exception as e:  # noqa: BLE001
        return _redirect("/settings", f"Échec de l'envoi : {e}")
    return _redirect("/settings", f"E-mail de test envoyé à {to}")


def _lines(v: str) -> list[str]:
    return [x.strip() for x in v.replace(",", "\n").splitlines() if x.strip()]


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    db.set_setting("queries", _lines(str(form.get("queries", ""))))
    db.set_setting("locations_jobup", _lines(str(form.get("locations_jobup", ""))))
    db.set_setting("locations_linkedin", [x.strip() for x in str(form.get("locations_linkedin", "")).splitlines() if x.strip()])
    db.set_setting("locations_swissdevjobs", _lines(str(form.get("locations_swissdevjobs", ""))))
    db.set_setting("prefilter_keywords", [x.strip() for x in str(form.get("prefilter_keywords", "")).splitlines() if x.strip()])
    db.set_setting("sources", {k: bool(form.get(f"src_{k}")) for k in SOURCE_LABELS})
    for key, cast in (("max_pages", int), ("max_age_days", int), ("shortlist_threshold", int), ("scan_interval_hours", float), ("max_scored_per_scan", int)):
        try:
            db.set_setting(key, cast(form.get(key, 0)))
        except (TypeError, ValueError):
            pass
    for key in ("model_scoring", "model_generation", "default_language"):
        db.set_setting(key, str(form.get(key, "")).strip())
    for key, lo, hi in (("followup_days", 1, 60), ("followup_hour", 0, 23)):
        try:
            db.set_setting(key, max(lo, min(hi, int(form.get(key, 0)))))
        except (TypeError, ValueError):
            pass
    db.set_setting("followup_email", bool(form.get("followup_email")))
    db.set_setting("auto_find_recruiter", bool(form.get("auto_find_recruiter")))
    db.set_setting("recruiter_web", bool(form.get("recruiter_web")))
    db.set_setting("recruiter_emails", bool(form.get("recruiter_emails")))
    try:
        db.set_setting("recruiter_web_results", max(1, min(10, int(form.get("recruiter_web_results", 5)))))
    except (TypeError, ValueError):
        pass
    db.set_setting("notify_email", str(form.get("notify_email", "")).strip()[:200])
    accent = str(form.get("cv_accent", "")).strip().lower()
    from .render import contrast_on_white
    if re.fullmatch(r"#[0-9a-f]{6}", accent) and contrast_on_white(accent) >= 4.5:
        db.set_setting("cv_accent", accent)
    scheduler.reschedule()
    return _redirect("/settings", "Réglages enregistrés")


# ---------- scans ----------

@app.get("/scans", response_class=HTMLResponse)
def scans_list(request: Request):
    with db.db() as c:
        scans = [dict(r) for r in c.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 50")]
    return templates.TemplateResponse(request, "scans.html", _ctx(request, scans=scans, next_run=scheduler.next_run()))


@app.post("/scan")
def scan_now(back: str = Form("/")):
    ok = start_scan("manual")
    return _redirect(back, "Scan lancé" if ok else "Un scan est déjà en cours")


@app.post("/score-pending")
def score_now(back: str = Form("/")):
    def worker():
        score_pending(int(db.get_settings()["max_scored_per_scan"]), lambda m: None)
    threading.Thread(target=worker, daemon=True).start()
    return _redirect(back, "Scoring des offres en attente lancé")


@app.get("/api/status")
def api_status():
    with db.db() as c:
        last = c.execute("SELECT id, status, log FROM scans ORDER BY id DESC LIMIT 1").fetchone()
    return {"scan_running": is_running(), "generating": sorted(_generating | recruiter.IN_PROGRESS), "contacts_running": len(recruiter.IN_PROGRESS),
            "last_scan": dict(last) if last else None, "followup_due": db.count_due_followups()}


# ---------- lifecycle ----------

@app.on_event("startup")
def _startup() -> None:
    db.init_db()
    scheduler.reschedule()
