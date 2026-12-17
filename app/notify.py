"""Rappels de relance : e-mail récapitulatif (SMTP) + marquage en base. L'app n'écrit jamais aux recruteurs."""
from __future__ import annotations

import html
import smtplib
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any

from . import db
from .config import APP_URL, SMTP_FROM, SMTP_HOST, SMTP_PASSWORD, SMTP_PORT, SMTP_TLS, SMTP_USER


def email_configured() -> bool:
    return bool(SMTP_HOST and SMTP_FROM)


def recipient() -> str:
    return (db.get_settings().get("notify_email") or "").strip() or SMTP_FROM


def send_email(to: str, subject: str, text: str, html_body: str | None = None) -> None:
    if not email_configured():
        raise RuntimeError("SMTP non configuré (SMTP_HOST / SMTP_USER / SMTP_PASSWORD dans .env)")
    msg = EmailMessage()
    msg["From"] = f"Job Radar <{SMTP_FROM}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    ctx = ssl.create_default_context()
    if SMTP_TLS == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=30)
    else:
        server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30)
    with server:
        server.ehlo()
        if SMTP_TLS == "starttls":
            server.starttls(context=ctx)
            server.ehlo()
        if SMTP_USER:
            server.login(SMTP_USER, SMTP_PASSWORD)
        server.send_message(msg)


def days_since(iso: str | None) -> int:
    if not iso:
        return 0
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return 0
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - d).days)


def contact_line(j: dict[str, Any]) -> str:
    """Résumé texte du contact recruteur connu pour une offre."""
    parts = []
    if j.get("recruiter_name"):
        parts.append(j["recruiter_name"] + (f" ({j['recruiter_role']})" if j.get("recruiter_role") else ""))
    elif j.get("recruiter_role"):
        parts.append(j["recruiter_role"])
    if j.get("recruiter_email"):
        parts.append(j["recruiter_email"])
    if j.get("recruiter_phone"):
        parts.append(j["recruiter_phone"])
    if j.get("recruiter_linkedin"):
        parts.append(j["recruiter_linkedin"])
    if not parts:
        rj = j.get("recruiter_json") or {}
        if rj.get("generic_email"):
            parts.append(f"{rj['generic_email']} (adresse générique)")
    return " · ".join(parts)


def build_digest(jobs: list[dict[str, Any]]) -> tuple[str, str, str]:
    """(sujet, texte, html) du rappel pour les candidatures listées."""
    n = len(jobs)
    subject = f"[Job Radar] {n} relance{'s' if n > 1 else ''} à faire"
    lines = [f"{n} candidature{'s' if n > 1 else ''} sans réponse depuis au moins une semaine :", ""]
    rows = []
    for j in jobs:
        since = days_since(j.get("applied_at"))
        url = f"{APP_URL}/jobs/{j['id']}"
        contact = contact_line(j) or "contact inconnu — voir la recherche LinkedIn dans l'app"
        nth = int(j.get("followup_count") or 0)
        tag = f" (relance n°{nth + 1})" if nth else ""
        lines += [f"• {j['company']} — {j['title']}{tag}", f"  candidature envoyée il y a {since} j ({(j.get('applied_at') or '')[:10]})",
                  f"  contact : {contact}", f"  {url}", ""]
        c_html = html.escape(contact)
        if j.get("recruiter_email"):
            c_html = c_html.replace(html.escape(j["recruiter_email"]), f'<a href="mailto:{html.escape(j["recruiter_email"])}">{html.escape(j["recruiter_email"])}</a>')
        rows.append(f"<tr><td style='padding:8px 10px;border-bottom:1px solid #e3e6ea'><b>{html.escape(j['company'])}</b><br>"
                    f"<a href='{url}'>{html.escape(j['title'])}</a>{html.escape(tag)}</td>"
                    f"<td style='padding:8px 10px;border-bottom:1px solid #e3e6ea;white-space:nowrap'>J+{since}<br><span style='color:#6b7280'>{(j.get('applied_at') or '')[:10]}</span></td>"
                    f"<td style='padding:8px 10px;border-bottom:1px solid #e3e6ea'>{c_html}</td></tr>")
    lines.append(f"Tableau des relances : {APP_URL}/followups")
    lines.append("Rappel : l'app ne contacte personne, c'est toi qui écris (bouton « Rédiger la relance » sur chaque offre).")
    text = "\n".join(lines)
    html_body = f"""<div style="font-family:Inter,system-ui,sans-serif;font-size:15px;color:#1b1f27;max-width:720px">
<h2 style="font-size:18px;margin:0 0 6px">{n} relance{'s' if n > 1 else ''} à faire</h2>
<p style="margin:0 0 14px;color:#6b7280">Candidatures envoyées sans réponse depuis au moins une semaine.</p>
<table style="border-collapse:collapse;width:100%;font-size:14px"><tr>
<th style="text-align:left;padding:6px 10px;color:#6b7280;font-size:12px;text-transform:uppercase">Offre</th>
<th style="text-align:left;padding:6px 10px;color:#6b7280;font-size:12px;text-transform:uppercase">Délai</th>
<th style="text-align:left;padding:6px 10px;color:#6b7280;font-size:12px;text-transform:uppercase">Contact</th></tr>{''.join(rows)}</table>
<p style="margin:16px 0 0"><a href="{APP_URL}/followups" style="background:#00a98f;color:#fff;padding:9px 14px;border-radius:7px;text-decoration:none">Ouvrir les relances</a></p>
<p style="color:#6b7280;font-size:13px;margin-top:14px">L'app ne contacte personne : tu rédiges et envoies toi-même (bouton « Rédiger la relance » sur chaque offre).</p></div>"""
    return subject, text, html_body


def check_followups(force: bool = False) -> int:
    """Envoie un e-mail pour les relances dues pas encore notifiées. Renvoie le nombre d'offres notifiées (0 si rien / désactivé)."""
    s = db.get_settings()
    due = db.due_followups()
    pending = [j for j in due if force or not j.get("followup_notified_at") or (j["followup_notified_at"] < (j.get("followup_at") or ""))]
    if not pending:
        return 0
    if not force and not s.get("followup_email"):
        return 0
    if not email_configured():
        return 0
    subject, text, html_body = build_digest(pending)
    to = recipient()
    send_email(to, subject, text, html_body)
    now = db.now_iso()
    for j in pending:
        db.update_job(j["id"], followup_notified_at=now)
        db.add_event(j["id"], "followup", f"rappel envoyé par e-mail à {to}")
    return len(pending)
