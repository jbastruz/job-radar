"""Recherche d'un contact recruteur pour une offre : indices de la source, regex sur l'annonce, puis extraction LLM."""
from __future__ import annotations

import json
import re
import subprocess
import threading
import unicodedata
from typing import Any
from urllib.parse import quote_plus, urlparse

from . import db
from .llm import chat_json, chat_json_web, credits_remaining

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)
PHONE_RE = re.compile(r"(?:\+41|0041|\b0)\s?\(?\d{2}\)?[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}\b")
LINKEDIN_RE = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[\w%-]+/?", re.I)
NOREPLY = ("noreply", "no-reply", "donotreply", "notification", "unsubscribe", "privacy", "support@linkedin", "jobs-noreply")
GENERIC_LOCAL = ("jobs", "job", "career", "careers", "recrutement", "recruiting", "recruitment", "hr", "rh", "talent", "info", "contact", "candidature", "bewerbung", "apply", "hello")

SYSTEM = """Tu extrais le CONTACT RECRUTEUR d'une annonce d'emploi : la personne (ou à défaut l'adresse) à laquelle un candidat peut s'adresser pour suivre sa candidature.
Cherche : nom complet, rôle (ex. "Talent Acquisition Partner", "HR Business Partner", "consultant du cabinet", "responsable de l'équipe"), e-mail, téléphone, URL LinkedIn.
N'INVENTE RIEN : chaque valeur doit apparaître textuellement dans l'annonce. Si rien n'est indiqué, mets null.
Si l'annonce vient d'un cabinet de recrutement, dis-le (is_agency) : le contact est alors le consultant du cabinet.

JSON attendu :
{
  "name": "<Prénom Nom | null>",
  "role": "<rôle tel qu'écrit | null>",
  "email": "<e-mail nominatif de la personne | null>",
  "phone": "<téléphone | null>",
  "linkedin": "<URL LinkedIn de la personne | null>",
  "generic_email": "<adresse générique du service recrutement si présente (careers@, jobs@…) | null>",
  "is_agency": <true|false>,
  "evidence": "<citation courte de l'annonce qui justifie le contact, ou null>",
  "confidence": "<high|medium|low|none>"
}"""


def _clean_email(e: str) -> str:
    e = e.strip().rstrip(".,;:)")
    return e.lower()


def heuristics(job: dict[str, Any]) -> dict[str, Any]:
    """Indices gratuits : contacts de la source (jobup) + regex sur la description."""
    text = job.get("description") or ""
    raw = job.get("raw_json") or {}
    out: dict[str, Any] = {"emails": [], "phones": [], "linkedin": [], "source_contacts": []}
    for e in EMAIL_RE.findall(text):
        e = _clean_email(e)
        if any(n in e for n in NOREPLY) or e in out["emails"]:
            continue
        out["emails"].append(e)
    out["phones"] = list(dict.fromkeys(m.strip() for m in PHONE_RE.findall(text)))[:3]
    out["linkedin"] = list(dict.fromkeys(LINKEDIN_RE.findall(text)))[:3]
    for key in ("contact_person", "contacts"):
        v = raw.get(key) if isinstance(raw, dict) else None
        if v:
            out["source_contacts"].append(v)
    addr = raw.get("template_contact_address") if isinstance(raw, dict) else None
    if addr:
        out["source_contacts"].append(addr)
    return out


def linkedin_search_url(company: str, role_hint: str = "") -> str:
    kw = f"{company} {role_hint or 'recruiter OR \"talent acquisition\" OR HR'}".strip()
    return "https://www.linkedin.com/search/results/people/?keywords=" + quote_plus(kw)


def find_recruiter(model: str, job: dict[str, Any]) -> dict[str, Any]:
    """Renvoie un dict : name, role, email, phone, linkedin, generic_email, is_agency, confidence, evidence, source, search_url."""
    h = heuristics(job)
    result: dict[str, Any] = {"name": "", "role": "", "email": "", "phone": "", "linkedin": "", "generic_email": "",
                              "is_agency": False, "confidence": "none", "evidence": "", "source": "", "heuristics": h,
                              "search_url": linkedin_search_url(job.get("company") or "")}
    desc = (job.get("description") or "").strip()
    extra = ""
    if h["source_contacts"]:
        extra = "\n\n## Données de contact fournies par la source (fiables)\n" + "\n".join(str(x) for x in h["source_contacts"])
    if len(desc) > 80 or extra:
        user = f"Entreprise : {job.get('company')}\nPoste : {job.get('title')}\nSource : {job.get('source')}\n\n## Annonce\n{desc[:9000]}{extra}"
        try:
            data = chat_json(model, SYSTEM, user, max_tokens=800)
            for k in ("name", "role", "email", "phone", "linkedin", "generic_email", "evidence", "confidence"):
                v = data.get(k)
                result[k] = str(v).strip() if v not in (None, "null", "", False) else ""
            result["is_agency"] = bool(data.get("is_agency"))
            result["source"] = "llm"
        except Exception as e:  # noqa: BLE001
            result["error"] = str(e)
    # Garde-fous : l'e-mail / le téléphone / LinkedIn doivent exister dans le texte (anti-invention)
    hay = (desc + "\n" + extra).lower()
    for k in ("email", "phone", "linkedin"):
        v = result.get(k, "")
        if v and v.lower().replace(" ", "") not in hay.replace(" ", ""):
            result[k] = ""
    if result["email"]:
        result["email"] = _clean_email(result["email"])
    if result["generic_email"]:
        result["generic_email"] = _clean_email(result["generic_email"])
    # Repli regex : première adresse nominative sinon générique
    if not result["email"] and not result["generic_email"]:
        for e in h["emails"]:
            local = e.split("@")[0]
            if local in GENERIC_LOCAL or any(local.startswith(g) for g in GENERIC_LOCAL):
                result["generic_email"] = result["generic_email"] or e
            else:
                result["email"] = result["email"] or e
        if (result["email"] or result["generic_email"]) and not result["source"]:
            result["source"] = "regex"
    if not result["phone"] and h["phones"]:
        result["phone"] = h["phones"][0]
    if not result["linkedin"] and h["linkedin"]:
        result["linkedin"] = h["linkedin"][0]
    if result["confidence"] not in ("high", "medium", "low"):
        result["confidence"] = "medium" if (result["name"] or result["email"]) else ("low" if result["generic_email"] else "none")
    if result["name"] or result["role"]:
        result["search_url"] = linkedin_search_url(job.get("company") or "", f'"{result["name"]}"' if result["name"] else result["role"])
    return result


# ---------- contacts RH via recherche web (shortlist) ----------

WEB_SYSTEM = """Tu identifies les CONTACTS RH / RECRUTEMENT d'une entreprise à partir de RÉSULTATS DE RECHERCHE WEB fournis dans la conversation
(profils LinkedIn publics, page équipe / carrières du site de l'entreprise, annuaires d'entreprise).
Objectif : donner au candidat des personnes à qui s'adresser pour une candidature : recruteur, Talent Acquisition, HR Business Partner,
responsable RH, ou le responsable du département qui recrute. Pour un cabinet de recrutement, le consultant du cabinet.

RÈGLES STRICTES :
- N'INVENTE RIEN. Chaque contact doit être nommé textuellement dans l'un des résultats fournis ; indique l'URL exacte de ce résultat (source_url).
- Ne déduis pas un e-mail : ne le renseigne que s'il figure dans un résultat.
- Ne retiens que des personnes rattachées à CETTE entreprise (pas un homonyme, pas une autre société). En cas de doute, confidence "low".
- 0 contact est une réponse valable : {"contacts": []}.
- 5 contacts maximum, les plus pertinents d'abord (recrutement / RH avant management).

JSON attendu :
{
  "contacts": [
    {"name": "<Prénom Nom>", "role": "<rôle tel qu'écrit>", "linkedin": "<URL du profil LinkedIn si c'est la source, sinon null>",
     "email": "<e-mail s'il figure dans un résultat, sinon null>", "source_url": "<URL exacte du résultat>",
     "confidence": "<high|medium|low>", "why": "<en quoi ce contact est pertinent, 1 phrase>"}
  ],
  "careers_url": "<URL de la page carrières / recrutement de l'entreprise si elle apparaît, sinon null>",
  "is_agency": <true|false>
}"""

_LI_PROFILE = re.compile(r"^https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[\w%.-]+/?$", re.I)


def _norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def find_hr_contacts_web(model: str, job: dict[str, Any], max_results: int = 5) -> dict[str, Any]:
    """Recherche web (OpenRouter + Exa) des contacts RH de l'entreprise. Chaque contact est vérifié contre les citations renvoyées.

    Renvoie : {"contacts": [...], "citations": [{url,title}], "careers_url", "is_agency", "cost", "error", "searched_at"}.
    """
    company = (job.get("company") or "").strip()
    out: dict[str, Any] = {"contacts": [], "citations": [], "careers_url": "", "is_agency": False, "cost": None, "error": "",
                           "searched_at": db.now_iso(), "model": model}
    if not company:
        out["error"] = "entreprise inconnue"
        return out
    loc = (job.get("location") or "").split(",")[0].strip()
    user = (f'Contacts recrutement / RH de l\'entreprise "{company}"{(" (" + loc + ", Suisse)") if loc else " (Suisse)"} '
            f'pour le poste "{job.get("title") or ""}". Cherche des profils LinkedIn "Talent Acquisition", "Recruiter", "HR Business Partner", '
            f'"Responsable RH" de {company}, et la page carrières / équipe du site de l\'entreprise.')
    try:
        data, citations, cost = chat_json_web(model, WEB_SYSTEM, user, max_results=max_results)
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)[:300]
        return out
    out["cost"] = cost
    out["citations"] = [{"url": c["url"], "title": c["title"][:150]} for c in citations]
    out["careers_url"] = str(data.get("careers_url") or "").strip() if isinstance(data, dict) else ""
    out["is_agency"] = bool(isinstance(data, dict) and data.get("is_agency"))
    cite_urls = {c["url"].rstrip("/") for c in citations}
    hay = _norm_name(" ".join(c["title"] + " " + c["content"] for c in citations))
    seen: set[str] = set()
    for c in (data.get("contacts") if isinstance(data, dict) else None) or []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if not name or _norm_name(name) in seen:
            continue
        src = str(c.get("source_url") or "").strip()
        linkedin = str(c.get("linkedin") or "").strip()
        email = _clean_email(str(c.get("email") or "")) if c.get("email") not in (None, "null", "") else ""
        # Vérifications anti-invention : nom présent dans les résultats et/ou URL source citée par le moteur
        name_in = _norm_name(name) in hay
        src_in = bool(src) and src.rstrip("/") in cite_urls
        li_in = bool(linkedin) and linkedin.rstrip("/") in cite_urls
        if not (name_in or src_in or li_in):
            continue
        if linkedin and not _LI_PROFILE.match(linkedin):
            linkedin = linkedin if "linkedin.com/in/" in linkedin else ""
        if email and _norm_name(email) not in hay and email.lower() not in (ct.get("content", "").lower() for ct in citations):
            email = ""  # jamais un e-mail déduit
        if not linkedin and src and _LI_PROFILE.match(src):
            linkedin = src
        seen.add(_norm_name(name))
        out["contacts"].append({
            "name": name[:120], "role": str(c.get("role") or "").strip()[:120], "linkedin": linkedin[:300], "email": email[:200],
            "source_url": src[:300], "source_host": urlparse(src).netloc.replace("www.", "") if src else "",
            "confidence": c.get("confidence") if c.get("confidence") in ("high", "medium", "low") else "low",
            "verified": bool(name_in and (src_in or li_in or not src)),
            "why": str(c.get("why") or "").strip()[:200],
        })
        if len(out["contacts"]) >= 5:
            break
    return out


# ---------- exécution en arrière-plan (fiche + lot shortlist) ----------

IN_PROGRESS: set[int] = set()
_batch_lock = threading.Lock()
MIN_CREDITS_USD = 0.30  # en dessous, on ne lance pas de recherche web (le plugin facture chaque résultat)


def run_for_job(job_id: int, web: bool | None = None, emails_only: bool = False) -> dict[str, Any] | None:
    """Recherche de contact pour une offre : annonce (regex + LLM) puis, si activé, recherche web des contacts RH,
    puis déduction des e-mails (format d'adresse de l'entreprise). emails_only : ne refait que la déduction d'e-mails.

    Ne remplace jamais une saisie manuelle. Renvoie le recruiter_json stocké (ou None si l'offre n'existe pas).
    """
    job = db.job_to_dict(db.get_job(job_id))
    if not job:
        return None
    s = db.get_settings()
    model = s["model_scoring"]
    if web is None:
        web = bool(s.get("recruiter_web", True))
    previous = job.get("recruiter_json") or {}
    if emails_only:
        return _run_emails(job, model, previous)
    try:
        res = find_recruiter(model, job)
        fields: dict[str, Any] = {}
        for k in ("name", "role", "email", "phone", "linkedin"):
            if res.get(k) and not job.get(f"recruiter_{k}"):
                fields[f"recruiter_{k}"] = res[k]
        found = res.get("name") or res.get("email") or res.get("generic_email")
        if web:
            credits = credits_remaining()
            if credits is not None and credits < MIN_CREDITS_USD:
                res["web"] = previous.get("web") or {"contacts": [], "citations": [], "error": f"crédit OpenRouter insuffisant ({credits:.2f} $)"}
                db.add_event(job_id, "error", f"contacts RH : crédit OpenRouter insuffisant ({credits:.2f} $) — recherche web ignorée")
            else:
                res["web"] = find_hr_contacts_web(model, job, int(s.get("recruiter_web_results") or 5))
        else:
            res["web"] = previous.get("web")  # on garde une recherche web précédente
        web_res = res.get("web") or {}
        n_web = len(web_res.get("contacts") or [])
        parts = [f"annonce : {found} (confiance {res.get('confidence')})" if found else "annonce : aucun contact"]
        if web:
            if web_res.get("error"):
                parts.append(f"web : échec ({web_res['error'][:120]})")
            else:
                parts.append(f"web : {n_web} contact{'s' if n_web > 1 else ''} RH" + (f" ({web_res['cost'] * 100:.1f} ct)" if web_res.get("cost") else ""))
        # E-mails : format d'adresse de l'entreprise appliqué aux contacts (déduit, jamais présenté comme certain)
        if web and n_web and not web_res.get("error") and s.get("recruiter_emails", True):
            ep = find_email_pattern(model, job, res, web_res)
            web_res["email_pattern"] = ep
            apply_email_guesses(web_res)
            parts.append(_email_summary(ep, web_res))
        fields["recruiter_json"] = json.dumps(res, ensure_ascii=False)
        db.update_job(job_id, **fields)
        db.add_event(job_id, "recruiter", " · ".join(parts))
        return res
    except Exception as e:  # noqa: BLE001
        db.add_event(job_id, "error", f"recherche de contact : {e}")
        return None


def start_for_job(job_id: int, web: bool | None = None) -> bool:
    """Lance la recherche dans un thread. False si une recherche est déjà en cours pour cette offre."""
    with _batch_lock:
        if job_id in IN_PROGRESS:
            return False
        IN_PROGRESS.add(job_id)

    def _w() -> None:
        try:
            run_for_job(job_id, web)
        finally:
            IN_PROGRESS.discard(job_id)

    threading.Thread(target=_w, daemon=True).start()
    return True


def _needs_web(job: dict[str, Any]) -> bool:
    rj = job.get("recruiter_json") or {}
    web = rj.get("web") if isinstance(rj, dict) else None
    return not isinstance(web, dict) or not web.get("searched_at") or bool(web.get("error"))


def pending_shortlist_ids(statuses: tuple[str, ...] = ("shortlisted", "generated", "ready")) -> list[int]:
    """Offres visibles en shortlist (ou plus loin, non envoyées) sans contact saisi et sans recherche web réussie."""
    with db.db() as c:
        rows = [db.job_to_dict(r) for r in c.execute(
            f"SELECT * FROM jobs WHERE status IN ({','.join('?' * len(statuses))}) AND {db.VISIBLE_SQL} ORDER BY score DESC, id DESC", statuses)]
    return [j["id"] for j in rows if j and not (j.get("recruiter_name") or j.get("recruiter_email")) and _needs_web(j) and j["id"] not in IN_PROGRESS]


def start_batch(job_ids: list[int], web: bool | None = None) -> int:
    """Traite une liste d'offres séquentiellement dans un seul thread (respect du débit API). Renvoie le nombre pris en charge."""
    with _batch_lock:
        todo = [j for j in dict.fromkeys(job_ids) if j not in IN_PROGRESS]
        IN_PROGRESS.update(todo)
    if not todo:
        return 0

    def _w() -> None:
        for jid in todo:
            try:
                run_for_job(jid, web)
            finally:
                IN_PROGRESS.discard(jid)

    threading.Thread(target=_w, daemon=True).start()
    return len(todo)


# ---------- e-mails : format d'adresse de l'entreprise ----------

EMAIL_SYSTEM = """Tu collectes les ADRESSES E-MAIL d'une entreprise à partir de RÉSULTATS DE RECHERCHE WEB fournis (site de l'entreprise, mentions légales,
communiqués, annuaires du type RocketReach / SignalHire / ContactOut qui indiquent le format des adresses).
Objectif : déterminer le DOMAINE e-mail de l'entreprise et le FORMAT des adresses nominatives (ex. prenom.nom@domaine).

RÈGLES STRICTES :
- Ne liste que des adresses qui figurent textuellement dans les résultats. N'en construis aucune.
- Ignore les adresses d'autres sociétés (job boards, cabinets, prestataires).
- Si un résultat indique explicitement le format (ex. "format: first.last@acme.ch" ou "la plupart des adresses sont prenom.nom"), reporte-le dans format_hint avec l'URL.

JSON attendu :
{
  "domain": "<domaine e-mail principal de l'entreprise, ex. acme.ch | null>",
  "emails": ["<adresses vues dans les résultats, nominatives ou génériques>"],
  "people_emails": [{"name": "<Prénom Nom si l'adresse est associée à une personne nommée>", "email": "<adresse>"}],
  "format_hint": {"pattern": "<first.last | firstlast | flast | first_last | first-last | first | last.first | f.last | null>", "source_url": "<URL | null>"}
}"""

JOBBOARD_HOSTS = ("linkedin.com", "jobup.ch", "jobs.ch", "swissdevjobs.ch", "indeed.", "glassdoor.", "theorg.com", "rocketreach.co", "zoominfo.com",
                  "signalhire.com", "contactout.com", "kununu.com", "welcometothejungle.", "jobscout24.ch", "jobagent.ch", "xing.com", "google.",
                  "facebook.com", "instagram.com", "twitter.com", "x.com", "youtube.com", "wikipedia.org", "apollo.io", "lusha.", "hunter.io",
                  "jobs.lever.co", "greenhouse.io", "workday", "smartrecruiters.com", "successfactors", "myworkdayjobs.com", "jobs.", "careers.")
PATTERNS = ("first.last", "firstlast", "flast", "first_last", "first-last", "first", "last.first", "f.last", "lastfirst", "last")


def _host(url: str) -> str:
    try:
        h = urlparse(url if "://" in url else "https://" + url).netloc.lower()
    except ValueError:
        return ""
    return h.split(":")[0].removeprefix("www.")


def _root_domain(host: str) -> str:
    """careers.acme.ch -> acme.ch ; acme.co.uk -> acme.co.uk (approximation : 2 labels, 3 si SLD en 2 lettres)."""
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if len(parts[-2]) <= 2 and len(parts[-1]) == 2:  # ex. acme.co.uk
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _is_jobboard(host: str) -> bool:
    return any(j in host for j in JOBBOARD_HOSTS)


def _split_name(name: str) -> tuple[str, str]:
    """"Jean-Aurélien Schwarz" -> ("jean-aurelien", "schwarz") ; nom composé : derniers mots joints."""
    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    words = [w for w in re.split(r"\s+", n.strip()) if w]
    words = [re.sub(r"[^a-z\-]", "", w) for w in words]
    words = [w for w in words if w]
    if len(words) < 2:
        return (words[0] if words else "", "")
    return words[0], "".join(words[1:])


def _apply_pattern(pattern: str, name: str, domain: str) -> str:
    first, last = _split_name(name)
    if not first or not last or not domain:
        return ""
    f0 = first[0]
    fp, lp = first.replace("-", ""), last.replace("-", "")
    local = {
        "first.last": f"{first}.{last}", "firstlast": f"{fp}{lp}", "flast": f"{f0}{lp}", "first_last": f"{first}_{last}",
        "first-last": f"{first}-{last}", "first": first, "last.first": f"{last}.{first}", "f.last": f"{f0}.{last}",
        "lastfirst": f"{lp}{fp}", "last": last,
    }.get(pattern, f"{first}.{last}")
    return f"{local}@{domain}"


def _infer_pattern(people: list[dict[str, str]], locals_: list[str]) -> tuple[str, int]:
    """Déduit le format à partir d'adresses associées à des noms, sinon de la forme des parties locales. Renvoie (pattern, nb d'exemples)."""
    votes: dict[str, int] = {}
    for p in people:
        first, last = _split_name(p.get("name", ""))
        local = (p.get("email", "").split("@")[0] or "").lower()
        if not first or not last or not local:
            continue
        for pat in PATTERNS:
            if _apply_pattern(pat, p["name"], "x").split("@")[0] == local:
                votes[pat] = votes.get(pat, 0) + 1
                break
    if votes:
        best = max(votes, key=votes.get)
        return best, votes[best]
    shapes: dict[str, int] = {}
    for local in locals_:
        local = local.lower()
        if local in GENERIC_LOCAL or any(local.startswith(g) for g in GENERIC_LOCAL) or not re.fullmatch(r"[a-z][a-z.\-_]{2,}", local):
            continue
        if "." in local:
            a, b = local.split(".", 1)
            shapes["f.last" if len(a) == 1 else "first.last"] = shapes.get("f.last" if len(a) == 1 else "first.last", 0) + 1
        elif "_" in local:
            shapes["first_last"] = shapes.get("first_last", 0) + 1
        elif "-" in local:
            shapes["first-last"] = shapes.get("first-last", 0) + 1
    if shapes:
        best = max(shapes, key=shapes.get)
        return best, shapes[best]
    return "", 0


PLACEHOLDER_LOCALS = {"first", "last", "firstname", "lastname", "john", "jane", "doe", "smith", "prenom", "nom", "name", "initial", "f", "l", "x", "xx", "example", "user", "email"}


def _is_placeholder(local: str) -> bool:
    """john.doe@, first.last@, f.last@… (pages d'annuaires qui illustrent un format) : pas de vraies adresses."""
    parts = re.split(r"[._\-]", local.lower())
    return any(p in PLACEHOLDER_LOCALS for p in parts) or len(local) <= 1


def has_mx(domain: str) -> bool | None:
    """True si le domaine a un enregistrement MX (dig), False sinon, None si la vérification est impossible."""
    if not domain:
        return None
    try:
        r = subprocess.run(["dig", "+short", "+time=3", "+tries=1", "MX", domain], capture_output=True, text=True, timeout=8)
        if r.returncode != 0:
            return None
        return bool(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None


def _domain_candidates(job: dict[str, Any], res: dict[str, Any], web: dict[str, Any]) -> list[str]:
    """Domaines possibles pour l'e-mail, du plus sûr au moins sûr : adresses de l'annonce, URL de candidature, page carrières, sources web."""
    cands: list[str] = []
    h = (res.get("heuristics") or {}) if isinstance(res.get("heuristics"), dict) else heuristics(job)
    for e in [res.get("email"), res.get("generic_email"), *h.get("emails", [])]:
        if e and "@" in e:
            d = e.split("@")[1].lower()
            if not _is_jobboard(d):
                cands.append(d)
    for u in (job.get("apply_url"), job.get("url"), web.get("careers_url")):
        host = _host(u or "")
        if host and not _is_jobboard(host):
            cands.append(_root_domain(host))
    for c in web.get("citations") or []:
        host = _host(c.get("url", ""))
        if host and not _is_jobboard(host) and "linkedin" not in host:
            cands.append(_root_domain(host))
    return list(dict.fromkeys(d for d in cands if d and "." in d))


def find_email_pattern(model: str, job: dict[str, Any], res: dict[str, Any], web: dict[str, Any], max_results: int = 5) -> dict[str, Any]:
    """Recherche web des adresses e-mail de l'entreprise pour en déduire le domaine et le format. Rien n'est construit sans l'indiquer.

    Renvoie : {domain, pattern, basis ("observé"|"indiqué"|"supposé"|""), examples, people_examples, mx, source_url, cost, error, searched_at}.
    """
    company = (job.get("company") or "").strip()
    out: dict[str, Any] = {"domain": "", "pattern": "", "basis": "", "examples": [], "people_examples": [], "n_examples": 0, "mx": None,
                           "source_url": "", "cost": None, "error": "", "searched_at": db.now_iso(), "candidates": []}
    cands = _domain_candidates(job, res, web)
    out["candidates"] = cands[:6]
    q = (f'Adresses e-mail de l\'entreprise "{company}"' + (f' (domaine probable : {", ".join(cands[:3])})' if cands else "") +
         f' : contact, mentions légales, communiqués de presse, format des adresses e-mail des employés ("@{cands[0]}")' if cands else
         f'Adresses e-mail de l\'entreprise "{company}" (Suisse) : contact, mentions légales, communiqués, format des adresses e-mail des employés')
    citations: list[dict[str, str]] = []
    data: dict[str, Any] = {}
    try:
        data, citations, cost = chat_json_web(model, EMAIL_SYSTEM, q, max_results=max_results, max_tokens=1200)
        out["cost"] = cost
        if not isinstance(data, dict):
            data = {}
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)[:300]
    # Adresses réellement présentes dans les résultats (regex sur les contenus cités), jamais celles seulement affirmées par le modèle
    hay = "\n".join(c.get("title", "") + "\n" + c.get("content", "") for c in citations)
    seen_emails = [_clean_email(e) for e in EMAIL_RE.findall(hay)]
    seen_emails = [e for e in dict.fromkeys(seen_emails) if not any(n in e for n in NOREPLY) and not _is_jobboard(e.split("@")[1])
                   and not _is_placeholder(e.split("@")[0])]
    llm_domain = str(data.get("domain") or "").lower().strip().removeprefix("@")
    # Domaine : le plus fréquent parmi les adresses vues ; sinon domaine LLM s'il est candidat ; sinon premier candidat
    dom_votes: dict[str, int] = {}
    for e in seen_emails:
        d = e.split("@")[1]
        dom_votes[d] = dom_votes.get(d, 0) + 1
    domain = ""
    for d in sorted(dom_votes, key=dom_votes.get, reverse=True):
        if d in cands or _root_domain(d) in cands or not cands:
            domain = d
            break
    if not domain and llm_domain and (llm_domain in cands or not cands) and not _is_jobboard(llm_domain):
        domain = llm_domain
    if not domain and dom_votes:
        domain = max(dom_votes, key=dom_votes.get)
    if not domain and cands:
        domain = cands[0]
    out["domain"] = domain
    if not domain:
        out["error"] = out["error"] or "domaine e-mail introuvable"
        return out
    examples = [e for e in seen_emails if e.split("@")[1] == domain]
    out["examples"] = examples[:8]
    people = [p for p in (data.get("people_emails") or []) if isinstance(p, dict) and _clean_email(str(p.get("email") or "")) in examples and p.get("name")]
    out["people_examples"] = [{"name": str(p["name"])[:80], "email": _clean_email(str(p["email"]))} for p in people][:5]
    pattern, n = _infer_pattern(out["people_examples"], [e.split("@")[0] for e in examples])
    hint = data.get("format_hint") if isinstance(data.get("format_hint"), dict) else {}
    hint_pat = str(hint.get("pattern") or "").strip()
    hint_url = str(hint.get("source_url") or "").strip()
    if people and pattern:
        out["basis"], out["n_examples"] = "observé", n
    elif hint_pat in PATTERNS and hint_url and hint_url.rstrip("/") in {c["url"].rstrip("/") for c in citations}:
        pattern, out["basis"], out["source_url"] = hint_pat, "indiqué", hint_url
    elif pattern:
        out["basis"], out["n_examples"] = "observé", n
    else:
        pattern, out["basis"] = "first.last", "supposé"
    out["pattern"] = pattern
    out["mx"] = has_mx(domain)
    return out


def apply_email_guesses(web: dict[str, Any]) -> None:
    """Pour chaque contact web sans e-mail trouvé, propose une adresse déduite du format (marquée comme telle)."""
    ep = web.get("email_pattern") or {}
    domain, pattern = ep.get("domain", ""), ep.get("pattern", "")
    for c in web.get("contacts") or []:
        c["email_guess"] = c.get("email_guess", "")
        c["email_basis"] = c.get("email_basis", "")
        if c.get("email"):
            c["email_guess"], c["email_basis"] = "", ""
            continue
        if domain and pattern and ep.get("mx") is not False:
            guess = _apply_pattern(pattern, c.get("name", ""), domain)
            if guess:
                c["email_guess"] = guess
                c["email_basis"] = f"format {pattern} {ep.get('basis') or 'supposé'}" + (f" ({ep.get('n_examples')} ex.)" if ep.get("n_examples") else "")
                c["email_basis"] += ", domaine MX ok" if ep.get("mx") else (", MX inconnu" if ep.get("mx") is None else "")


def _email_summary(ep: dict[str, Any], web: dict[str, Any]) -> str:
    if ep.get("error") and not ep.get("domain"):
        return f"e-mails : {ep['error'][:100]}"
    n = sum(1 for c in web.get("contacts") or [] if c.get("email_guess") or c.get("email"))
    return (f"e-mails : {n} adresse{'s' if n > 1 else ''} ({ep.get('pattern')}@{ep.get('domain')}, format {ep.get('basis')}"
            + (f", {ep['cost'] * 100:.1f} ct" if ep.get("cost") else "") + ")")


def _run_emails(job: dict[str, Any], model: str, res: dict[str, Any]) -> dict[str, Any] | None:
    """Déduction des e-mails seule, sur une recherche web déjà faite."""
    web = res.get("web") if isinstance(res.get("web"), dict) else None
    if not web or not web.get("contacts"):
        db.add_event(job["id"], "recruiter", "e-mails : aucun contact web à compléter")
        return res
    try:
        ep = find_email_pattern(model, job, res, web)
        web["email_pattern"] = ep
        apply_email_guesses(web)
        fields: dict[str, Any] = {"recruiter_json": json.dumps(res, ensure_ascii=False)}
        summary = _email_summary(ep, web)
        # Contact déjà retenu dans la fiche sans e-mail : on complète avec l'adresse déduite (visible comme telle dans la fiche)
        if job.get("recruiter_name") and not job.get("recruiter_email"):
            for c in web.get("contacts") or []:
                if _norm_name(c.get("name", "")) == _norm_name(job["recruiter_name"]) and (c.get("email") or c.get("email_guess")):
                    fields["recruiter_email"] = (c.get("email") or c.get("email_guess"))[:200]
                    summary += f" · e-mail du contact retenu complété : {fields['recruiter_email']}" + ("" if c.get("email") else " (déduit)")
                    break
        db.update_job(job["id"], **fields)
        db.add_event(job["id"], "recruiter", summary)
    except Exception as e:  # noqa: BLE001
        db.add_event(job["id"], "error", f"déduction des e-mails : {e}")
    return res


def _needs_emails(job: dict[str, Any]) -> bool:
    rj = job.get("recruiter_json") or {}
    web = rj.get("web") if isinstance(rj, dict) else None
    return bool(isinstance(web, dict) and web.get("contacts") and not isinstance(web.get("email_pattern"), dict))


def pending_work(statuses: tuple[str, ...] = ("shortlisted", "generated", "ready", "applied", "interview", "offer")) -> list[tuple[int, str]]:
    """Travail en attente : ("full", recherche annonce + web) ou ("emails", déduction d'e-mails sur contacts déjà trouvés).
    Par défaut : shortlist et au-delà, candidatures envoyées comprises (l'e-mail sert aux relances)."""
    with db.db() as c:
        rows = [db.job_to_dict(r) for r in c.execute(
            f"SELECT * FROM jobs WHERE status IN ({','.join('?' * len(statuses))}) AND {db.VISIBLE_SQL} ORDER BY score DESC, id DESC", statuses)]
    work: list[tuple[int, str]] = []
    for j in rows:
        if not j or j["id"] in IN_PROGRESS:
            continue
        if not (j.get("recruiter_name") or j.get("recruiter_email")) and _needs_web(j):
            work.append((j["id"], "full"))
        elif _needs_emails(j):
            work.append((j["id"], "emails"))
    return work


def start_work(work: list[tuple[int, str]]) -> int:
    """Lance en arrière-plan (un seul thread, séquentiel) une liste de (job_id, mode)."""
    with _batch_lock:
        todo = [(j, m) for j, m in dict.fromkeys(work) if j not in IN_PROGRESS]
        IN_PROGRESS.update(j for j, _ in todo)
    if not todo:
        return 0

    def _w() -> None:
        for jid, mode in todo:
            try:
                run_for_job(jid, emails_only=(mode == "emails"))
            finally:
                IN_PROGRESS.discard(jid)

    threading.Thread(target=_w, daemon=True).start()
    return len(todo)
