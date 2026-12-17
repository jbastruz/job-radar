"""jobup.ch (groupe jobs.ch) — API JSON publique utilisée par leur front."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from .base import Logger, Posting, client, html_to_text, polite_sleep

NAME = "jobup"
SEARCH = "https://www.jobup.ch/api/v1/public/search"
DETAIL = "https://www.jobup.ch/api/v1/public/search/job/{id}"

EMPLOYMENT_TYPES = {"1": "CDI", "2": "CDD", "3": "Freelance", "4": "Stage", "5": "Apprentissage"}


def search(queries: list[str], locations: list[str], max_pages: int, max_age_days: int, log: Logger) -> list[Posting]:
    out: dict[str, Posting] = {}
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    with client() as http:
        for q in queries:
            for loc in locations or [""]:
                for page in range(1, max_pages + 1):
                    params = {"query": q, "page": page, "rows": 20}
                    if loc:
                        params["location"] = loc
                    try:
                        r = http.get(SEARCH, params=params)
                        r.raise_for_status()
                        data = r.json()
                    except Exception as e:  # noqa: BLE001
                        log(f"[jobup] erreur {q!r}/{loc!r} p{page}: {e}")
                        break
                    docs = data.get("documents", [])
                    for d in docs:
                        jid = d.get("job_id") or d.get("datapool_id")
                        if not jid or jid in out:
                            continue
                        pub = d.get("publication_date") or d.get("initial_publication_date")
                        try:
                            pub_dt = datetime.fromisoformat(pub) if pub else None
                        except ValueError:
                            pub_dt = None
                        if pub_dt and pub_dt < cutoff:
                            continue
                        links = d.get("_links", {})
                        url = (links.get("detail_fr") or links.get("detail_en") or {}).get("href", "")
                        et = ", ".join(EMPLOYMENT_TYPES.get(str(x), str(x)) for x in d.get("employment_type_ids", []))
                        grades = d.get("employment_grades") or []
                        if grades:
                            et = f"{et} {min(grades)}-{max(grades)}%".strip() if len(set(grades)) > 1 else f"{et} {grades[0]}%".strip()
                        out[jid] = Posting(
                            source=NAME,
                            external_id=jid,
                            title=d.get("title", "").strip(),
                            company=(d.get("company_name") or "").strip(),
                            location=(d.get("place") or "").strip(),
                            url=url,
                            published_at=pub_dt.date().isoformat() if pub_dt else None,
                            employment_type=et,
                            raw={"query": q, "location_query": loc},
                        )
                    if page >= int(data.get("num_pages", 1)):
                        break
                    polite_sleep(0.5)
    log(f"[jobup] {len(out)} offres uniques")
    return list(out.values())


def fetch_detail(p: Posting, log: Logger) -> Posting:
    with client() as http:
        r = http.get(DETAIL.format(id=p.external_id))
        r.raise_for_status()
        data, _ = json.JSONDecoder().raw_decode(r.text)
    p.description = html_to_text(data.get("template_text") or "")
    if not p.description:
        p.description = html_to_text(data.get("template") or "")
    p.apply_url = data.get("application_url") or data.get("external_url") or p.url
    p.raw.update({
        "application_method": data.get("application_method"),
        "publication_end_date": data.get("publication_end_date"),
        "skills": data.get("skills"),
        "contact_person": data.get("contact_person") or None,
        "contacts": data.get("contacts") or None,
        "template_contact_address": data.get("template_contact_address") or None,
    })
    return p
