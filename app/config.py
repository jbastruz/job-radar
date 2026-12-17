"""Configuration : variables d'environnement + valeurs par défaut des réglages modifiables dans l'interface."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
APP_SECRET = os.environ.get("APP_SECRET", "dev-secret-change-me")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
PORT = int(os.environ.get("PORT", "8765"))
# URL publique de l'app (liens dans les e-mails de rappel)
APP_URL = os.environ.get("APP_URL", "https://jobs.resolvae.ch").rstrip("/")
# SMTP pour les e-mails de rappel de relance (vide = e-mails désactivés)
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or 587)
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "") or SMTP_USER
SMTP_TLS = os.environ.get("SMTP_TLS", "starttls").strip().lower()  # starttls | ssl | none
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data")).resolve()
PDF_DIR = DATA_DIR / "pdf"
DB_PATH = DATA_DIR / "jobradar.sqlite3"

DATA_DIR.mkdir(parents=True, exist_ok=True)
PDF_DIR.mkdir(parents=True, exist_ok=True)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/129.0 Safari/537.36"
)

# Réglages par défaut, stockés en base (table settings) et modifiables depuis /settings.
DEFAULT_SETTINGS: dict[str, object] = {
    # Requêtes envoyées à chaque source (focus GenAI/LLM pour réduire le bruit)
    "queries": [
        "AI engineer",
        "GenAI",
        "LLM engineer",
        "generative AI",
        "intelligence artificielle ingénieur",
        "AI architect",
        "agentic",
        "RAG",
        "AI lead",
        "machine learning engineer",
        "MLOps",
    ],
    # Localisations jobup.ch (villes/cantons de Suisse romande)
    "locations_jobup": ["Genève", "Lausanne", "Vaud", "Valais", "Neuchâtel", "Fribourg"],
    # Localisations LinkedIn (format LinkedIn)
    "locations_linkedin": ["Geneva, Switzerland", "Lausanne, Switzerland"],
    # Villes swissdevjobs retenues
    "locations_swissdevjobs": ["Geneva", "Lausanne"],
    # Sources actives
    "sources": {"jobup": True, "linkedin": True, "swissdevjobs": True},
    # Pages max par (requête × localisation)
    "max_pages": 2,
    # Pages max pour LinkedIn spécifiquement (rate-limiting plus strict)
    "max_pages_linkedin": 3,
    # Âge max d'une offre à l'import (jours)
    "max_age_days": 30,
    # Mots-clés de préfiltre : au moins un doit apparaître dans titre+description pour passer au scoring LLM
    "prefilter_keywords": [
        "machine learning", "deep learning", "intelligence artificielle", "artificial intelligence",
        "ai", "ia", "ml", "llm", "llms", "nlp", "computer vision", "data science", "data scientist",
        "mlops", "genai", "generative", "rag", "transformer", "neural", "réseaux de neurones",
        "agentic", "agents", "pytorch", "tensorflow", "langchain", "data engineer", "scientist",
    ],
    # Exclusions dures du préfiltre : regex appliquées au TITRE uniquement (insensibles à la casse)
    # Une offre dont le titre matche une exclusion passe en status='filtered' sans appel LLM
    "prefilter_exclude_title": [
        r"\bstage\b", r"\binternship\b", r"\bintern\b", r"\bapprentissage\b", r"\bapprenti\b",
        r"\balternance\b", r"\bgraduate\b", r"\bphd\b", r"\bdoctoral\b", r"\bdoctorant\b",
        r"\bpostdoc\b", r"\bpost-doc\b", r"\bthèse\b", r"\bthesis\b", r"\bjunior\b",
    ],
    # Score minimal pour proposer automatiquement l'offre en shortlist
    "shortlist_threshold": 70,
    # Modèles OpenRouter
    "model_scoring": "anthropic/claude-sonnet-5.5",
    "model_generation": "anthropic/claude-sonnet-5.5",
    # Fréquence du scan automatique (heures) ; 0 = désactivé
    "scan_interval_hours": 6,
    # Nombre max d'offres scorées par scan (maîtrise des coûts)
    "max_scored_per_scan": 60,
    # Langue par défaut des documents générés si la langue de l'offre est ambiguë
    "default_language": "fr",
    # Couleur d'accent du CV / de la lettre (nom, titres, filets). Corps du texte toujours noir sur blanc.
    "cv_accent": "#1f4e79",
    # Suivi des candidatures : délai (jours) après « Candidature envoyée » avant de proposer une relance
    "followup_days": 7,
    # Heure (Europe/Zurich) de la vérification quotidienne des relances dues
    "followup_hour": 8,
    # Envoyer un e-mail récapitulatif quand des relances sont dues (nécessite SMTP_* dans .env)
    "followup_email": True,
    # Adresse destinataire des rappels (vide = SMTP_FROM)
    "notify_email": "",
    # Chercher automatiquement les contacts RH (annonce + web) au passage en shortlist et à « Candidature envoyée »
    "auto_find_recruiter": True,
    # Compléter par une recherche web (OpenRouter + Exa : ~0,4 ct par résultat, moteur à coût fixe) des recruteurs / RH de l'entreprise
    "recruiter_web": True,
    # Nombre de résultats web par recherche (1-10)
    "recruiter_web_results": 5,
    # Déduire l'e-mail des contacts trouvés sur le web à partir du format d'adresse de l'entreprise (2e recherche web, ~1 ct ; marqué « déduit »)
    "recruiter_emails": True,
}

# Presets de couleur d'accent : toutes ≥ 7:1 de contraste sur blanc (WCAG AAA) et sûres pour le daltonisme rouge-vert.
CV_ACCENT_PRESETS = [
    ("#1f4e79", "Bleu classique"),
    ("#2f4f6f", "Bleu ardoise"),
    ("#0e5f52", "Vert canard"),
    ("#1e5e3a", "Vert forêt"),
    ("#7a1f2b", "Bordeaux"),
    ("#333a45", "Anthracite"),
]
