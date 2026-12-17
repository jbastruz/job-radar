"""Types communs aux connecteurs de sources d'offres."""
from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from bs4 import BeautifulSoup

from ..config import USER_AGENT

Logger = Callable[[str], None]


@dataclass
class Posting:
    source: str
    external_id: str
    title: str
    company: str = ""
    location: str = ""
    url: str = ""
    apply_url: str = ""
    description: str = ""
    published_at: str | None = None  # ISO date
    employment_type: str = ""
    salary: str = ""
    language: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        return make_fingerprint(self.company, self.title)


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    return text


def make_fingerprint(company: str, title: str) -> str:
    # Supprime les mentions de taux / genre fréquentes qui varient entre sources
    t = slugify(title)
    t = re.sub(r"\b(h f|f h|m w d|w m d|m f|f m|d|x|80|90|100|a)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    key = f"{slugify(company)}|{t}"
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def html_to_text(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for p in soup.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "tr"]):
        p.append("\n")
    text = soup.get_text()
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def client() -> httpx.Client:
    return httpx.Client(
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "fr-CH,fr;q=0.9,en;q=0.8",
        },
        timeout=20,
        follow_redirects=True,
    )


def polite_sleep(seconds: float = 1.0) -> None:
    time.sleep(seconds)
