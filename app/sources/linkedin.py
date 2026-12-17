"""LinkedIn — endpoints 'jobs-guest' publics (sans connexion). Fragile : LinkedIn peut limiter (429)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup

from .base import Logger, Posting, client, html_to_text, polite_sleep

NAME = "linkedin"
SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"


def _tpr(max_age_days: int) -> str:
    return f"r{max(1, int(max_age_days)) * 86400}"


def search(queries: list[str], locations: list[str], max_pages: int, max_age_days: int, log: Logger) -> list[Posting]:
    out: dict[str, Posting] = {}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).date()
    with client() as http:
        for q in queries:
            for loc in locations:
                for page in range(max_pages):
                    params = {"keywords": q, "location": loc, "f_TPR": _tpr(max_age_days), "start": page * 10}
                    try:
                        r = http.get(SEARCH, params=params)
                        if r.status_code == 429:
                            log("[linkedin] 429 (rate limit) — pause 20s")
                            polite_sleep(20)
                            r = http.get(SEARCH, params=params)
                        if r.status_code in (400, 404):
                            break  # plus de résultats
                        r.raise_for_status()
                    except Exception as e:  # noqa: BLE001
                        log(f"[linkedin] erreur {q!r}/{loc!r} p{page}: {e}")
                        break
                    soup = BeautifulSoup(r.text, "html.parser")
                    cards = soup.select("div.base-card, li > div.base-search-card")
                    if not cards:
                        break
                    for c in cards:
                        urn = c.get("data-entity-urn") or ""
                        m = re.search(r"jobPosting:(\d+)", urn)
                        if not m:
                            a = c.select_one("a.base-card__full-link")
                            m = re.search(r"-(\d+)\?", a["href"]) if a and a.has_attr("href") else None
                        if not m:
                            continue
                        jid = m.group(1)
                        if jid in out:
                            continue
                        title = c.select_one(".base-search-card__title")
                        company = c.select_one(".base-search-card__subtitle")
                        place = c.select_one(".job-search-card__location")
                        tm = c.select_one("time")
                        pub = tm.get("datetime") if tm and tm.has_attr("datetime") else None
                        if pub:
                            try:
                                if datetime.fromisoformat(pub).date() < cutoff:
                                    continue
                            except ValueError:
                                pass
                        a = c.select_one("a.base-card__full-link")
                        href = a["href"].split("?")[0] if a and a.has_attr("href") else f"https://www.linkedin.com/jobs/view/{jid}/"
                        out[jid] = Posting(
                            source=NAME,
                            external_id=jid,
                            title=title.get_text(strip=True) if title else "",
                            company=company.get_text(strip=True) if company else "",
                            location=place.get_text(strip=True) if place else loc,
                            url=href,
                            apply_url=href,
                            published_at=pub,
                            raw={"query": q, "location_query": loc},
                        )
                    polite_sleep(1.5)
    log(f"[linkedin] {len(out)} offres uniques")
    return list(out.values())


def fetch_detail(p: Posting, log: Logger) -> Posting:
    with client() as http:
        r = http.get(DETAIL.format(id=p.external_id))
        if r.status_code == 429:
            polite_sleep(20)
            r = http.get(DETAIL.format(id=p.external_id))
        r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    desc = soup.select_one(".show-more-less-html__markup")
    p.description = html_to_text(str(desc)) if desc else ""
    crit = {}
    for li in soup.select(".description__job-criteria-item"):
        h = li.select_one("h3")
        v = li.select_one("span")
        if h and v:
            crit[h.get_text(strip=True)] = v.get_text(strip=True)
    p.employment_type = crit.get("Employment type") or crit.get("Type d’emploi") or ""
    p.raw["criteria"] = crit
    apply = soup.select_one("a.apply-button, a[data-tracking-control-name*='apply']")
    if apply and apply.has_attr("href") and apply["href"].startswith("http"):
        p.apply_url = apply["href"]
    polite_sleep(1.0)
    return p
