"""Markdown -> HTML (gabarits CV / lettre) -> PDF via Chrome headless (Playwright, canal 'chrome')."""
from __future__ import annotations

import re
from pathlib import Path

import markdown
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import PDF_DIR


def _hex_ok(h: str) -> bool:
    return bool(re.fullmatch(r"#[0-9a-fA-F]{6}", h or ""))


def _rel_lum(h: str) -> float:
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contrast_on_white(h: str) -> float:
    return 1.05 / (_rel_lum(h) + 0.05)


def _tint(h: str, amount: float) -> str:
    """Mélange la couleur avec du blanc (amount = part de couleur, 0.08 → teinte très claire)."""
    r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
    mix = lambda c: round(255 - (255 - c) * amount)  # noqa: E731
    return f"#{mix(r):02x}{mix(g):02x}{mix(b):02x}"


def _shade(h: str, amount: float) -> str:
    r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
    return f"#{round(r * amount):02x}{round(g * amount):02x}{round(b * amount):02x}"


def theme(accent: str | None) -> dict[str, str]:
    """Palette du document à partir d'une couleur d'accent ; repli sur le bleu par défaut si invalide ou trop claire."""
    from .config import DEFAULT_SETTINGS
    accent = (accent or "").strip()
    if not _hex_ok(accent) or contrast_on_white(accent) < 4.5:
        accent = str(DEFAULT_SETTINGS["cv_accent"])
    return {"accent": accent, "accent_dark": _shade(accent, 0.75), "accent_soft": _tint(accent, 0.08), "accent_rule": _tint(accent, 0.35)}

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(["html"]),
)


def _normalize_md(md: str) -> str:
    """Rend le Markdown tolérant : liste collée à un paragraphe, et retours à la ligne durs dans l'en-tête (titre, contact)."""
    lines = (md or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    in_header = False
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        is_item = stripped.startswith(("- ", "* ", "+ ")) or (stripped[:2].isdigit() and ". " in stripped[:4])
        prev = out[-1] if out else ""
        prev_s = prev.lstrip()
        prev_item = prev_s.startswith(("- ", "* ", "+ ")) or (prev_s[:2].isdigit() and ". " in prev_s[:4])
        if is_item and prev.strip() and not prev_item and not prev_s.startswith("#"):
            out.append("")  # ligne vide requise avant une liste
        if stripped.startswith("# "):
            in_header = True
            out.append(line)
            continue
        if in_header:
            if not line.strip() or stripped.startswith("#"):
                in_header = False
            else:
                line = line.rstrip() + "  "  # retour à la ligne dur
        out.append(line)
    return "\n".join(out)


def md_to_html(md: str) -> str:
    return markdown.markdown(_normalize_md(md), extensions=["extra", "sane_lists"])


def _enhance_cv_html(html: str) -> str:
    """Enrichit le HTML du CV pour la mise en page, sans rien changer au texte (compatibilité ATS)."""
    # 1. Barre sous l'en-tête : après la ligne de contact (le 2e <p> qui suit le <h1>)
    html = re.sub(r"(</h1>\s*<p>.*?</p>\s*<p>.*?</p>)", r"\1<div class='header-rule'></div>", html, count=1, flags=re.S)
    # 2. Titres d'expérience "Poste — Entreprise · Lieu · dates" → rôle + méta (dates à droite)
    def split_h3(m: re.Match) -> str:
        inner = m.group(1)
        for sep in (" — ", " – ", " - "):
            if sep in inner:
                role, meta = inner.split(sep, 1)
                # « Entreprise · Lieu · dates » : les points médians font machine, une virgule suffit.
                meta = re.sub(r"\s*·\s*", ", ", meta.strip())
                return f"<h3><span class='role'>{role.strip()}</span><span class='meta'>{meta}</span></h3>"
        return m.group(0)
    html = re.sub(r"<h3>(.*?)</h3>", split_h3, html, flags=re.S)
    # 3. Listes de compétences : <li><strong>Catégorie</strong> : liste → grille (on retire le " : " décoratif)
    def skills_ul(m: re.Match) -> str:
        h2, ul = m.group(1), m.group(2)
        if re.search(r"comp[ée]tences|skills|kompetenzen|technolog", h2, re.I) and re.search(r"<li>\s*<strong>[^<]*</strong>\s*:", ul):
            ul = re.sub(r"(<li>\s*<strong>[^<]*</strong>)\s*:\s*", r"\1", ul)
            ul = ul.replace("<ul>", "<ul class='skills'>", 1)
        return h2 + ul
    html = re.sub(r"(<h2>[^<]*</h2>\s*)(<ul>.*?</ul>)", skills_ul, html, flags=re.S)
    # 4. Accroche : le paragraphe qui suit directement le premier <h2>
    html = re.sub(r"(<h2>[^<]*</h2>)\s*<p>(.*?)</p>", r"\1<div class='summary'><p>\2</p></div>", html, count=1, flags=re.S)
    return html


_DATE_RE = re.compile(r"(\b\d{1,2}[./]\d{1,2}[./]\d{4}\b|\b\d{1,2}(er)?\s+(janvier|février|mars|avril|mai|juin|juillet|août|septembre|octobre|novembre|décembre|january|february|march|april|may|june|july|august|september|october|november|december|januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember)\s+\d{4})", re.I)
_OBJET_RE = re.compile(r"^\**\s*(objet|subject|betreff|re)\s*:", re.I)


def _inline(md_line: str) -> str:
    """Markdown en ligne (gras, liens) → HTML, sans <p>."""
    html = markdown.markdown(md_line.strip(), extensions=["extra"])
    return re.sub(r"^<p>|</p>$", "", html.strip())


def parse_letter(md: str) -> dict | None:
    """Découpe une lettre (blocs séparés par des lignes vides) en expéditeur / date / destinataire / objet / corps / signature.
    Renvoie None si la structure n'est pas reconnue (rendu générique)."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", (md or "").replace("\r\n", "\n")) if b.strip()]
    if len(blocks) < 5:
        return None
    sender = [l.strip() for l in blocks[0].splitlines() if l.strip()]
    rest = blocks[1:]
    date = ""
    recipient: list[str] = []
    objet = ""
    i = 0
    # jusqu'à l'objet : blocs date / destinataire dans un ordre quelconque
    while i < len(rest) and i < 4:
        b = rest[i]
        if _OBJET_RE.match(b.strip()):
            break
        lines = [l.strip() for l in b.splitlines() if l.strip()]
        if len(lines) == 1 and _DATE_RE.search(lines[0]) and not date:
            date = lines[0]
        elif not recipient:
            recipient = lines
        i += 1
    if i < len(rest) and _OBJET_RE.match(rest[i].strip()):
        objet = rest[i].strip()
        i += 1
    if not objet or not recipient:
        return None
    body_blocks = rest[i:]
    signature: list[str] = []
    if body_blocks:
        last = [l.strip() for l in body_blocks[-1].splitlines() if l.strip()]
        if 1 <= len(last) <= 3 and all(len(l) < 60 for l in last) and not last[-1].endswith((".", "!", "?", ",")):
            signature = last
            body_blocks = body_blocks[:-1]
    body_html = md_to_html("\n\n".join(body_blocks))
    body_html = re.sub(r"^<p>", "<p class='salutation'>", body_html, count=1)
    strip_b = lambda t: re.sub(r"^\*\*(.*)\*\*$", r"\1", t.strip())  # noqa: E731
    return {
        "sender": [_inline(strip_b(l)) for l in sender],
        "date": _inline(date),
        "recipient": [_inline(strip_b(l)) for l in recipient],
        "objet": _inline(strip_b(objet)),
        "body": body_html,
        "signature": [_inline(strip_b(l)) for l in signature],
    }


def render_document_html(kind: str, md: str, title: str, accent: str | None = None) -> str:
    if accent is None:
        from . import db
        accent = str(db.get_settings().get("cv_accent", ""))
    tpl = _env.get_template("pdf_cv.html" if kind == "cv" else "pdf_letter.html")
    body = md_to_html(md)
    letter = None
    if kind == "cv":
        body = _enhance_cv_html(body)
    else:
        letter = parse_letter(md)
    return tpl.render(body=body, title=title, letter=letter, **theme(accent))


def _safe(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", s or "").strip("-")
    return s[:60] or "doc"


def html_to_pdf(html: str, out: Path) -> Path:
    from playwright.sync_api import sync_playwright

    out.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page()
            page.set_content(html, wait_until="load")
            page.pdf(path=str(out), format="A4", print_background=True,
                     margin={"top": "14mm", "bottom": "14mm", "left": "14mm", "right": "14mm"})
        finally:
            browser.close()
    return out


def build_pdf(kind: str, md: str, job_id: int, company: str, title: str) -> Path:
    html = render_document_html(kind, md, title)
    name = f"{job_id}-{_safe(company)}-{'CV' if kind == 'cv' else 'Lettre'}.pdf"
    return html_to_pdf(html, PDF_DIR / name)
