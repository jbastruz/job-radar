"""Orchestration d'un scan : collecte -> dédoublonnage -> détail -> préfiltre -> scoring -> shortlist auto."""
from __future__ import annotations

import json
import threading
import traceback
from datetime import datetime, timezone
from typing import Any

from . import db
from .scoring import score_job
from .sources import SOURCES
from .sources.base import Posting

_running = threading.Lock()


def is_running() -> bool:
    locked = _running.acquire(blocking=False)
    if locked:
        _running.release()
    return not locked


def start_scan(trigger: str = "manual") -> bool:
    """Lance un scan en arrière-plan. Renvoie False si un scan est déjà en cours."""
    if not _running.acquire(blocking=False):
        return False
    t = threading.Thread(target=_run_locked, args=(trigger,), daemon=True)
    t.start()
    return True


def _run_locked(trigger: str) -> None:
    try:
        run_scan(trigger)
    finally:
        _running.release()


def _prefilter_ok(p: Posting, keywords: list[str]) -> bool:
    """Au moins un mot-clé présent (frontières de mots, insensible à la casse) dans titre + description."""
    import re
    hay = f"{p.title}\n{p.description}".lower()
    for k in keywords:
        k = k.strip().lower()
        if not k:
            continue
        if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", hay):
            return True
    return False


def _title_excluded(title: str, exclude_patterns: list[str]) -> bool:
    """Vérifie si le titre matche une regex d'exclusion dure.
    Exception : 'junior' n'exclut pas si 'senior', 'confirmé' ou 'expérimenté' est présent."""
    import re
    title_lower = title.lower()
    # Garde-fou : si senior/confirmé/expérimenté est dans le titre, pas d'exclusion sur 'junior'
    has_senior = bool(re.search(r"\b(senior|confirmé|expérimenté)\b", title_lower))
    for pattern in exclude_patterns:
        # Si le pattern contient 'junior' et que le titre contient senior/confirmé/expérimenté, on skip
        if r"junior" in pattern.lower() and has_senior:
            continue
        if re.search(pattern, title_lower):
            return True
    return False


def _insert(p: Posting) -> int | None:
    """Insère l'offre si inconnue. Renvoie l'id inséré, None si doublon."""
    now = db.now_iso()
    with db.db() as c:
        dup = c.execute("SELECT id, alt_urls FROM jobs WHERE fingerprint=? OR (source=? AND external_id=?)",
                        (p.fingerprint, p.source, p.external_id)).fetchone()
        if dup:
            try:
                alts = json.loads(dup["alt_urls"] or "[]")
            except json.JSONDecodeError:
                alts = []
            if p.url and p.url not in alts:
                alts.append(p.url)
                c.execute("UPDATE jobs SET alt_urls=? WHERE id=?", (json.dumps(alts), dup["id"]))
            return None
        cur = c.execute(
            """INSERT INTO jobs(source, external_id, fingerprint, title, company, location, url, apply_url, description,
               published_at, language, employment_type, salary, raw_json, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'new',?,?)""",
            (p.source, p.external_id, p.fingerprint, p.title, p.company, p.location, p.url, p.apply_url, p.description,
             p.published_at, p.language, p.employment_type, p.salary, json.dumps(p.raw, ensure_ascii=False), now, now),
        )
        return int(cur.lastrowid)


def score_pending(limit: int, log, settings: dict[str, Any] | None = None) -> tuple[int, int]:
    """Score les offres en statut 'new' (déjà préfiltrées). Renvoie (scorées, shortlistées)."""
    settings = settings or db.get_settings()
    profile = db.get_profile()
    model = settings["model_scoring"]
    threshold = int(settings["shortlist_threshold"])
    with db.db() as c:
        # Pas d'appel LLM pour une offre déjà expirée (invisible dans l'app)
        rows = [dict(r) for r in c.execute(f"SELECT * FROM jobs WHERE status='new' AND {db.VISIBLE_SQL} ORDER BY (length(description) > 300) DESC, published_at DESC, id DESC LIMIT ?", (limit,))]
    scored = shortlisted = 0
    new_shortlisted: list[int] = []
    for job in rows:
        try:
            res = score_job(model, profile, job)
        except Exception as e:  # noqa: BLE001
            log(f"[score] échec #{job['id']} {job['title']!r}: {e}")
            continue
        status = "shortlisted" if res["score"] >= threshold and res.get("is_ai_role", True) else "scored"
        db.update_job(job["id"], score=res["score"], score_json=json.dumps(res, ensure_ascii=False),
                      scored_at=db.now_iso(), status=status, language=res.get("language") or job.get("language") or "")
        db.add_event(job["id"], "scored", f"{res['score']} → {status}")
        scored += 1
        if status == "shortlisted":
            shortlisted += 1
            new_shortlisted.append(job["id"])
        log(f"[score] #{job['id']} {res['score']:3d} {job['title']} — {job['company']}")
    # Contacts RH des nouvelles offres en shortlist (annonce + web), en arrière-plan, séquentiel
    if new_shortlisted and settings.get("auto_find_recruiter"):
        from . import recruiter
        n = recruiter.start_batch(new_shortlisted)
        log(f"[contacts] recherche des contacts RH lancée pour {n} offre(s) en shortlist")
    return scored, shortlisted


def run_scan(trigger: str = "manual") -> int:
    settings = db.get_settings()
    lines: list[str] = []
    with db.db() as c:
        scan_id = int(c.execute("INSERT INTO scans(trigger, started_at) VALUES (?, ?)", (trigger, db.now_iso())).lastrowid)

    def log(msg: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        lines.append(f"{stamp} {msg}")
        with db.db() as c:
            c.execute("UPDATE scans SET log=? WHERE id=?", ("\n".join(lines), scan_id))

    found = inserted = filtered = 0
    try:
        queries = settings["queries"]
        max_pages = int(settings["max_pages"])
        max_age = int(settings["max_age_days"])
        keywords = settings["prefilter_keywords"]
        exclude_patterns = settings.get("prefilter_exclude_title", [])
        new_ids: list[int] = []
        for name, mod in SOURCES.items():
            if not settings["sources"].get(name, False):
                continue
            locs = settings.get(f"locations_{name}", [])
            # LinkedIn a un max_pages dédié à cause du rate-limiting plus strict
            pages = int(settings.get("max_pages_linkedin", max_pages)) if name == "linkedin" else max_pages
            log(f"[{name}] collecte…")
            try:
                postings = mod.search(queries, locs, pages, max_age, log)
            except Exception as e:  # noqa: BLE001
                log(f"[{name}] ÉCHEC collecte : {e}")
                continue
            found += len(postings)
            for p in postings:
                # Évite un appel détail pour les offres déjà connues
                with db.db() as c:
                    known = c.execute("SELECT 1 FROM jobs WHERE fingerprint=? OR (source=? AND external_id=?)",
                                      (p.fingerprint, p.source, p.external_id)).fetchone()
                if known:
                    _insert(p)  # met à jour alt_urls
                    continue
                try:
                    mod.fetch_detail(p, log)
                except Exception as e:  # noqa: BLE001
                    log(f"[{name}] détail KO {p.title!r}: {e}")
                jid = _insert(p)
                if jid is None:
                    continue
                inserted += 1
                # Préfiltre : d'abord exclusions de titre dures, puis mots-clés
                if _title_excluded(p.title, exclude_patterns):
                    db.update_job(jid, status="filtered")
                    filtered += 1
                elif not _prefilter_ok(p, keywords):
                    db.update_job(jid, status="filtered")
                    filtered += 1
                else:
                    new_ids.append(jid)
        log(f"collecte terminée : {found} vues, {inserted} nouvelles, {filtered} hors préfiltre, {len(new_ids)} à scorer")
        scored = shortlisted = 0
        if new_ids:
            if not db.get_profile().strip():
                log("⚠ profil vide : scoring sur la seule pertinence IA (remplis /profile pour un vrai matching)")
            scored, shortlisted = score_pending(int(settings["max_scored_per_scan"]), log, settings)
        with db.db() as c:
            c.execute("UPDATE scans SET status='done', finished_at=?, found=?, inserted=?, filtered=?, scored=?, shortlisted=?, log=? WHERE id=?",
                      (db.now_iso(), found, inserted, filtered, scored, shortlisted, "\n".join(lines), scan_id))
        log("terminé")
    except Exception:  # noqa: BLE001
        lines.append(traceback.format_exc())
        with db.db() as c:
            c.execute("UPDATE scans SET status='error', finished_at=?, found=?, inserted=?, log=? WHERE id=?",
                      (db.now_iso(), found, inserted, "\n".join(lines), scan_id))
    return scan_id
