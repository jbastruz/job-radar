"""Scoring de pertinence d'une offre par rapport au profil."""
from __future__ import annotations

from typing import Any

from .llm import chat_json

SYSTEM = """Tu es un conseiller carrière senior spécialisé dans les métiers de l'IA / data en Suisse romande.
On te donne le PROFIL d'un candidat et une OFFRE d'emploi. Évalue la pertinence de l'offre POUR CE CANDIDAT.

Barème du score (0-100) :
- 85-100 : correspondance excellente, le candidat coche l'essentiel des exigences et le poste est dans sa trajectoire.
- 70-84 : bonne correspondance, quelques écarts secondaires.
- 50-69 : correspondance partielle (séniorité, stack ou domaine en décalage notable).
- 0-49 : hors cible (autre métier, exigences bloquantes non remplies, localisation incompatible).

Sois exigeant et honnête : un titre contenant "IA" ne suffit pas. Tiens compte de la séniorité, des langues demandées, de la localisation, du type de contrat et des préférences exprimées dans le profil.

JSON attendu :
{
  "score": <int 0-100>,
  "verdict": "<une phrase>",
  "reasons": ["<3 à 5 points justifiant le score>"],
  "matched_skills": ["<compétences du profil directement demandées par l'offre>"],
  "missing_skills": ["<exigences de l'offre que le profil ne couvre pas ou peu>"],
  "red_flags": ["<éléments bloquants éventuels : langue, séniorité, permis, etc.>"],
  "language": "<fr|en|de : langue de rédaction de l'offre>",
  "seniority": "<junior|confirmé|senior|lead|direction>",
  "is_ai_role": <true|false : le poste porte réellement sur l'IA / ML / data>
}"""


def score_job(model: str, profile_md: str, job: dict[str, Any]) -> dict[str, Any]:
    user = f"""# PROFIL DU CANDIDAT
{profile_md.strip() or '(profil vide — score sur la seule pertinence IA du poste, max 60)'}

# OFFRE
Titre : {job.get('title')}
Entreprise : {job.get('company')}
Lieu : {job.get('location')}
Type : {job.get('employment_type') or 'n/c'}
Source : {job.get('source')}

## Description
{(job.get('description') or '')[:9000]}
"""
    data = chat_json(model, SYSTEM, user, max_tokens=4000)
    data["score"] = max(0, min(100, int(data.get("score", 0))))
    return data
