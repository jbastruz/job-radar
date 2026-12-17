"""Accès SQLite minimaliste (pas d'ORM) : schéma, helpers, réglages, profil."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from .config import DB_PATH, DEFAULT_SETTINGS

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT DEFAULT '',
    location TEXT DEFAULT '',
    url TEXT DEFAULT '',
    apply_url TEXT DEFAULT '',
    description TEXT DEFAULT '',
    published_at TEXT,
    language TEXT DEFAULT '',
    employment_type TEXT DEFAULT '',
    salary TEXT DEFAULT '',
    raw_json TEXT DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'new',
    score INTEGER,
    score_json TEXT,
    scored_at TEXT,
    notes TEXT DEFAULT '',
    cv_md TEXT,
    letter_md TEXT,
    cv_pdf TEXT,
    letter_pdf TEXT,
    audit_json TEXT,
    generated_at TEXT,
    applied_at TEXT,
    alt_urls TEXT DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs(fingerprint);
CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(score);

CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    found INTEGER DEFAULT 0,
    inserted INTEGER DEFAULT 0,
    filtered INTEGER DEFAULT 0,
    scored INTEGER DEFAULT 0,
    shortlisted INTEGER DEFAULT 0,
    log TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    markdown TEXT NOT NULL DEFAULT '',
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    at TEXT NOT NULL,
    type TEXT NOT NULL,
    detail TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_job ON events(job_id);
"""

# Statuts du pipeline, dans l'ordre d'affichage
STATUSES = [
    ("new", "Nouvelle"),
    ("filtered", "Hors sujet (préfiltre)"),
    ("scored", "Scorée"),
    ("shortlisted", "Shortlist"),
    ("ignored", "Ignorée"),
    ("generated", "Docs générés"),
    ("ready", "Validée (prête à envoyer)"),
    ("applied", "Candidature envoyée"),
    ("interview", "Entretien"),
    ("offer", "Offre reçue"),
    ("rejected", "Refusée"),
    ("archived", "Archivée"),
]
STATUS_LABELS = dict(STATUSES)

# Statuts « candidature faite » : ces offres restent visibles sans limite de temps.
APPLIED_STATUSES = ("applied", "interview", "offer", "rejected")
# Une offre à laquelle on n'a pas postulé disparaît de toute l'app EXPIRE_DAYS jours après sa publication
# (date de première collecte si la source ne donne pas de date). La ligne reste en base pour le dédoublonnage.
EXPIRE_DAYS = 28
VISIBLE_SQL = (f"(status IN {APPLIED_STATUSES} OR COALESCE(NULLIF(published_at,''), created_at) >= date('now','-{EXPIRE_DAYS} days'))")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


_conn: sqlite3.Connection | None = None


def init_db() -> None:
    global _conn
    with _lock:
        _conn = _connect()
        _conn.executescript(SCHEMA)
        _conn.execute("INSERT OR IGNORE INTO profile(id, markdown, updated_at) VALUES (1, '', NULL)")
        cols = {r[1] for r in _conn.execute("PRAGMA table_info(jobs)")}
        for col, ddl in (
            ("outreach_md", "TEXT"), ("outreach_to", "TEXT DEFAULT ''"), ("outreach_channel", "TEXT DEFAULT ''"), ("outreach_audit", "TEXT"),
            # Suivi / relances
            ("followup_at", "TEXT"), ("followup_done_at", "TEXT"), ("followup_notified_at", "TEXT"), ("followup_count", "INTEGER DEFAULT 0"),
            # Contact recruteur (extrait de l'annonce ou saisi à la main)
            ("recruiter_name", "TEXT DEFAULT ''"), ("recruiter_role", "TEXT DEFAULT ''"), ("recruiter_email", "TEXT DEFAULT ''"),
            ("recruiter_phone", "TEXT DEFAULT ''"), ("recruiter_linkedin", "TEXT DEFAULT ''"), ("recruiter_json", "TEXT"),
        ):
            if col not in cols:
                _conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {ddl}")
        _conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_followup ON jobs(followup_at)")
        _conn.commit()
        # Rattrapage : candidatures déjà envoyées avant l'ajout du suivi → relance = envoi + N jours
        days = int(get_settings().get("followup_days") or 7)
        for row in _conn.execute("SELECT id, applied_at FROM jobs WHERE status='applied' AND followup_at IS NULL AND applied_at IS NOT NULL").fetchall():
            _conn.execute("UPDATE jobs SET followup_at=? WHERE id=?", (_plus_days(row["applied_at"], days), row["id"]))
        _conn.commit()


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """Connexion partagée, sérialisée par un verrou (SQLite + threads)."""
    if _conn is None:
        init_db()
    assert _conn is not None
    with _lock:
        try:
            yield _conn
            _conn.commit()
        except Exception:
            _conn.rollback()
            raise


# ---------- settings ----------

def get_settings() -> dict[str, Any]:
    out = dict(DEFAULT_SETTINGS)
    with db() as c:
        for row in c.execute("SELECT key, value FROM settings"):
            try:
                out[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                pass
    return out


def set_setting(key: str, value: Any) -> None:
    with db() as c:
        c.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )


# ---------- profile ----------

def get_profile() -> str:
    with db() as c:
        row = c.execute("SELECT markdown FROM profile WHERE id=1").fetchone()
        return row["markdown"] if row else ""


def set_profile(markdown: str) -> None:
    with db() as c:
        c.execute("UPDATE profile SET markdown=?, updated_at=? WHERE id=1", (markdown, now_iso()))


# ---------- jobs ----------

def add_event(job_id: int | None, type_: str, detail: str = "") -> None:
    with db() as c:
        c.execute("INSERT INTO events(job_id, at, type, detail) VALUES (?,?,?,?)", (job_id, now_iso(), type_, detail))


def update_job(job_id: int, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = now_iso()
    cols = ", ".join(f"{k}=?" for k in fields)
    with db() as c:
        c.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def _plus_days(iso: str, days: float) -> str:
    try:
        base = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        base = datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return (base + timedelta(days=days)).replace(microsecond=0).isoformat()


def set_status(job_id: int, status: str, detail: str = "") -> None:
    extra: dict[str, Any] = {}
    if status == "applied":
        now = now_iso()
        extra["applied_at"] = now
        days = int(get_settings().get("followup_days") or 7)
        extra["followup_at"] = _plus_days(now, days)
        extra["followup_notified_at"] = None
    update_job(job_id, status=status, **extra)
    add_event(job_id, "status", f"{status} {detail}".strip())
    if status == "applied":
        add_event(job_id, "followup", f"relance prévue le {extra['followup_at'][:10]} (J+{days})")


# ---------- suivi / relances ----------

def due_followups() -> list[dict[str, Any]]:
    """Candidatures envoyées dont la date de relance est atteinte."""
    with db() as c:
        return [job_to_dict(r) for r in c.execute(
            "SELECT * FROM jobs WHERE status='applied' AND followup_at IS NOT NULL AND followup_at <= ? ORDER BY followup_at", (now_iso(),))]


def upcoming_followups(limit: int = 50) -> list[dict[str, Any]]:
    with db() as c:
        return [job_to_dict(r) for r in c.execute(
            "SELECT * FROM jobs WHERE status='applied' AND followup_at IS NOT NULL AND followup_at > ? ORDER BY followup_at LIMIT ?", (now_iso(), limit))]


def count_due_followups() -> int:
    with db() as c:
        return int(c.execute("SELECT COUNT(*) FROM jobs WHERE status='applied' AND followup_at IS NOT NULL AND followup_at <= ?", (now_iso(),)).fetchone()[0])


def followup_done(job_id: int, days_next: int, note: str = "") -> str | None:
    """Marque la relance comme faite ; reprogramme une suivante dans `days_next` jours (0 = aucune)."""
    job = get_job(job_id)
    if not job:
        return None
    nxt = _plus_days(now_iso(), days_next) if days_next > 0 else None
    update_job(job_id, followup_done_at=now_iso(), followup_count=int(job["followup_count"] or 0) + 1, followup_at=nxt, followup_notified_at=None)
    add_event(job_id, "followup", (f"relance faite{(' — ' + note) if note else ''}" + (f" ; prochaine le {nxt[:10]}" if nxt else " ; plus de relance prévue")))
    return nxt


def followup_snooze(job_id: int, days: int) -> str:
    nxt = _plus_days(now_iso(), days)
    update_job(job_id, followup_at=nxt, followup_notified_at=None)
    add_event(job_id, "followup", f"relance reportée au {nxt[:10]}")
    return nxt


def followup_stop(job_id: int) -> None:
    update_job(job_id, followup_at=None)
    add_event(job_id, "followup", "relance annulée")


def is_visible(job_id: int) -> bool:
    """Faux si l'offre est expirée (plus de EXPIRE_DAYS jours sans candidature) ou inconnue."""
    with db() as c:
        return c.execute(f"SELECT 1 FROM jobs WHERE id=? AND {VISIBLE_SQL}", (job_id,)).fetchone() is not None


def get_job(job_id: int) -> sqlite3.Row | None:
    with db() as c:
        return c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()


def job_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for k in ("score_json", "audit_json", "raw_json", "alt_urls", "outreach_audit", "recruiter_json"):
        try:
            d[k] = json.loads(d[k]) if d.get(k) else None
        except (json.JSONDecodeError, TypeError):
            d[k] = None
    return d
