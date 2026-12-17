"""Rendre les documents générés moins « IA » : typographie et formules.

Deux passes complémentaires :

- `humanize(md, kind, lang)` : nettoyage DÉTERMINISTE après génération. Tirets
  cadratins et demi-cadratins dans la prose, tirets et espaces insécables,
  apostrophes typographiques, guillemets anglais, points de suspension en un
  caractère, emojis. Ce que le modèle laisse passer malgré les consignes.
- `tells(md)` : repérage des formules toutes faites (« Fort de », « Je suis
  convaincu que »…). Ne réécrit rien : la liste sert à un second passage LLM
  ciblé (voir generator.derobotize) et au journal.

Le CV garde une convention STRUCTURELLE : « ### Poste — Entreprise · Lieu · dates ».
Ce tiret-là n'est pas de la prose, c'est un séparateur que render.py lit pour
mettre les dates à droite ; on ne le touche pas (voir `_PROTEGE`).
"""

from __future__ import annotations

import re

# Formules qui signent une rédaction machine. Insensible à la casse ; chaque
# entrée est une regex. Garder la liste courte et sûre : un faux positif
# déclenche une réécriture inutile, pas une erreur.
TELLS: list[str] = [
    r"\bfort(e)? de\b", r"\bpassionn[ée]e? par\b", r"\bje suis (convaincu|persuad)[ée]?e?\b",
    r"\bn'h[ée]sitez pas\b", r"\bconstante [ée]volution\b", r"\bv[ée]ritable\b",
    r"\bau c[œo]ur de\b", r"\bsynergie", r"\briche de\b", r"\bje me permets\b",
    r"\bmettre (?:à|a) profit\b", r"\bpleinement\b", r"\bapporter ma pierre\b",
    r"\bcontribuer activement\b", r"\bs'inscri(?:t|re) (?:parfaitement|pleinement)\b",
    r"\bnon seulement\b", r"\bdans ce contexte\b", r"\bc'est avec (?:un grand )?(?:plaisir|enthousiasme|intérêt)\b",
    r"\benthousias", r"\bun atout\b", r"\bexpertise (?:avérée|reconnue|solide)\b",
    r"\bsolide expérience\b", r"\bje serais ravi\b", r"\bje reste à votre (?:entière )?disposition\b",
    r"\bI am (?:excited|thrilled|passionate)\b", r"\bleverag", r"\bI am confident that\b",
    r"\bproven track record\b", r"\bseamless", r"\bdelve\b", r"\brobust\b", r"\bin today's\b",
]
_TELLS_RE = [re.compile(t, re.I) for t in TELLS]

_EMOJI = re.compile(r"[\U0001F000-\U0001FAFF☀-➿️‍]")
_PROTEGE = re.compile(r"^(#{1,6} .*|\*\*Objet.*|\*\*Subject.*|\*\*Betreff.*)$")   # titres et lignes d'objet : structure, pas prose
# « mars 2021 – juin 2023 », « 2019–2021 », « 09/2021 – 06/2023 » : une plage de dates garde un tiret simple.
_PLAGE = re.compile(r"(?<=[\w)])\s*[–—]\s*(?=(?:\d|janv|févr|fév|mars|avr|mai|juin|juil|août|sept|oct|nov|déc|jan|feb|mar|apr|may|jun|jul|aug|sep|dec|aujourd|present|présent|heute|now))", re.I)
_MOIS_PLAGE = re.compile(r"^(.*\b(?:\d{4}|\d{2}/\d{4}))\s[–—]\s((?:[a-zéû.]+\s)?\d{4}|aujourd'hui|présent|present|heute|now)\b", re.I)


def _prose(line: str, lang: str) -> str:
    # tirets insécables et espaces insécables : jamais dans un texte humain tapé au clavier
    line = line.replace("‑", "-").replace(" ", " ").replace(" ", " ")
    line = line.replace("’", "'").replace("‘", "'")
    line = line.replace("…", "...")
    if lang == "fr":
        line = re.sub(r"[“”]", '"', line)   # le modèle mélange ; les guillemets droits passent partout
    else:
        line = re.sub(r"[“”«»]", '"', line)
    line = _EMOJI.sub("", line)
    # plages de dates : « 2021 – 2023 » devient « 2021 - 2023 »
    line = _PLAGE.sub(" - ", line)
    # tiret cadratin ou demi-cadratin dans la prose : une virgule. « Master, ISFA, 2017 »
    # se lit comme écrit à la main ; « Master : ISFA » non.
    line = re.sub(r"\s*[—–]\s*", ", ", line)
    # espaces multiples À L'INTÉRIEUR de la ligne seulement : deux espaces en fin
    # de ligne sont un retour à la ligne Markdown (blocs d'adresse de la lettre).
    line = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", line)
    line = re.sub(r"(?<=\S)\s+,", ",", line)
    return line


def humanize(md: str, kind: str = "letter", lang: str = "fr") -> str:
    """Nettoyage typographique ligne à ligne. `kind` ∈ {cv, letter, outreach}."""
    out = []
    for line in (md or "").replace("\r\n", "\n").split("\n"):
        if kind == "cv" and _PROTEGE.match(line.strip()):
            # titre de CV : on garde le séparateur structurel, mais pas les insécables
            out.append(line.replace("‑", "-").replace(" ", " ").replace(" ", " ").replace("’", "'"))
            continue
        out.append(_prose(line, lang))
    return "\n".join(out)


def tells(md: str) -> list[str]:
    """Formules toutes faites présentes, dédoublonnées, dans l'ordre du texte."""
    vus: list[str] = []
    for rx in _TELLS_RE:
        for m in rx.finditer(md or ""):
            t = m.group(0)
            if t.lower() not in (v.lower() for v in vus):
                vus.append(t)
    return vus
