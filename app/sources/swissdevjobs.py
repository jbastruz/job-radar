"""swissdevjobs.ch — API JSON 'jobsLight' (liste complète, ~250 offres tech en Suisse)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup

from .base import Logger, Posting, client, html_to_text, polite_sleep

NAME = "swissdevjobs"
LIST = "https://swissdevjobs.ch/api/jobsLight"
PAGE = "https://swissdevjobs.ch/jobs/{slug}"


def search(queries: list[str], locations: list[str], max_pages: int, max_age_days: int, log: Logger) -> list[Posting]:
    # L'API renvoie tout : on filtre par ville puis par mots-clés (requêtes) sur titre + technologies + catégorie.
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    wanted_cities = {c.lower() for c in locations}
    terms = [q.lower() for q in queries]
    out: list[Posting] = []
    with client() as http:
        try:
            r = http.get(LIST)
            r.raise_for_status()
            jobs = r.json()
        except Exception as e:  # noqa: BLE001
            log(f"[swissdevjobs] erreur: {e}")
            return []
    for j in jobs:
        if j.get("isPaused"):
            continue
        city = (j.get("cityCategory") or "").lower()
        if wanted_cities and city not in wanted_cities and (j.get("workplace") != "remote"):
            continue
        hay = " ".join([
            j.get("name", ""), j.get("techCategory", ""), j.get("metaCategory", ""),
            " ".join(j.get("technologies") or []),
        ]).lower()
        if terms and not any(t in hay for t in terms) and not any(k in hay for k in ("ai", "ml", "data", "machine")):
            continue
        pub = j.get("activeFrom")
        try:
            pub_dt = datetime.fromisoformat(pub) if pub else None
        except ValueError:
            pub_dt = None
        if pub_dt and pub_dt < cutoff:
            continue
        sal = ""
        if j.get("annualSalaryFrom"):
            sal = f"CHF {j['annualSalaryFrom']:,} – {j.get('annualSalaryTo', 0):,}".replace(",", "'")
        out.append(Posting(
            source=NAME,
            external_id=str(j.get("_id")),
            title=j.get("name", ""),
            company=j.get("company", ""),
            location=f"{j.get('actualCity') or j.get('cityCategory', '')} ({j.get('workplace', '')})".strip(),
            url=PAGE.format(slug=j.get("jobUrl", "")),
            apply_url=j.get("redirectJobUrl") or PAGE.format(slug=j.get("jobUrl", "")),
            published_at=pub_dt.date().isoformat() if pub_dt else None,
            employment_type=f"{j.get('jobType', '')} · {j.get('expLevel', '')}".strip(" ·"),
            salary=sal,
            language={"German": "de", "English": "en", "French": "fr"}.get(j.get("language", ""), ""),
            description="Technologies : " + ", ".join(j.get("technologies") or []),
            raw={"technologies": j.get("technologies"), "perks": j.get("perkKeys"), "companySize": j.get("companySize")},
        ))
    log(f"[swissdevjobs] {len(out)} offres retenues sur {len(jobs)}")
    return out


def fetch_detail(p: Posting, log: Logger) -> Posting:
    try:
        with client() as http:
            r = http.get(p.url)
            r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        text = ""
        # La page est rendue côté client, mais le JSON-LD (schema.org/JobPosting) contient la description complète.
        for sc in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(sc.string or "")
            except json.JSONDecodeError:
                continue
            for item in (data if isinstance(data, list) else [data]):
                if isinstance(item, dict) and item.get("@type") == "JobPosting" and item.get("description"):
                    text = html_to_text(item["description"]) if "<" in item["description"] else item["description"]
                    break
            if text:
                break
        if not text:
            # État applicatif inline : "description":"..." (chaîne JSON échappée)
            m = re.search(r'"description":"((?:[^"\\]|\\.)*)"', r.text)
            if m:
                try:
                    text = json.loads('"' + m.group(1) + '"')
                except json.JSONDecodeError:
                    text = ""
        if not text:
            main = soup.select_one("main") or soup.body
            text = html_to_text(str(main)) if main else ""
        if len(text) > 200:
            p.description = (p.description + "\n\n" + text.strip())[:12000]
    except Exception as e:  # noqa: BLE001
        log(f"[swissdevjobs] détail indisponible pour {p.external_id}: {e}")
    polite_sleep(0.5)
    return p
