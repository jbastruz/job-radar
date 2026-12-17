"""Génération du CV et de la lettre de motivation adaptés à une offre, puis audit anti-invention."""
from __future__ import annotations

from typing import Any

from .llm import chat, chat_json

# Consignes de style communes : ce qui fait reconnaître un texte généré à la
# première lecture (demande de JB, 2026-10-08). Le nettoyage déterministe de
# humanize.py rattrape le reste, mais autant que le modèle n'écrive pas ces
# choses au départ.
STYLE_RULES = """
STYLE — ÉCRIS COMME UNE PERSONNE, PAS COMME UN MODÈLE :
- Aucun tiret cadratin (—) ni demi-cadratin (–) dans les phrases : utilise une virgule, deux-points ou un point. Aucun tiret insécable, aucun espace insécable, aucun emoji, apostrophe droite (').
- Pas de formules toutes faites : « Fort de », « Passionné par », « Je suis convaincu que », « n'hésitez pas », « véritable », « au cœur de », « synergie », « mettre à profit », « non seulement… mais », « dans un monde en constante évolution », « riche de », « apporter ma pierre ». En anglais : « leverage », « seamless », « robust », « proven track record », « I am excited / thrilled ».
- Pas de triplets systématiques (trois adjectifs, trois exemples) ni de phrases qui commencent toutes par un connecteur (« De plus, », « Enfin, », « Ainsi, »).
- Des phrases de longueur variable, concrètes, qui disent ce qui a été fait et avec quel résultat. Les chiffres du profil sont cités tels quels.
- Pas de superlatifs ni d'adjectifs d'auto-promotion (excellent, exceptionnel, solide, avéré) : le fait suffit.
"""

CV_SYSTEM = """Tu es un expert en rédaction de CV pour les métiers de l'IA / data (marché suisse romand).
Tu rédiges un CV ADAPTÉ à une offre précise, à partir du PROFIL fourni.

RÈGLES ABSOLUES — HONNÊTETÉ :
1. N'invente RIEN : aucune expérience, diplôme, certification, entreprise, date, chiffre, technologie ou résultat qui n'est pas dans le profil.
2. Tu peux REFORMULER, RÉORDONNER, METTRE EN AVANT ou RÉSUMER les éléments du profil. Tu ne peux pas en AJOUTER.
3. Une compétence demandée par l'offre mais absente du profil ne doit pas apparaître. Si une compétence proche existe dans le profil, utilise la formulation exacte du profil.
4. Si le profil est trop maigre pour une section, la section est courte. Jamais de remplissage.

STRATÉGIE :
- Reprends le vocabulaire de l'offre quand il décrit fidèlement une expérience du profil (optimisation ATS).
- Compatibilité ATS : titres de sections standards, aucune mise en page en colonnes, tableau, icône ou emoji ; chaque expérience sur le modèle exact "### Poste — Entreprise · Lieu · mois AAAA – mois AAAA" ; développe chaque acronyme important une fois (ex. "RAG (Retrieval-Augmented Generation)") ; dans Compétences, une ligne par catégorie "- **Catégorie** : outil, outil, outil" avec les mots-clés exacts de l'offre quand le profil les couvre.
- Longueur : 650 mots maximum au total (deux pages A4 en corps 10), 4 à 6 puces courtes pour l'expérience la plus pertinente, 2 à 3 pour les autres, projets limités aux 3 plus pertinents pour l'offre.
- Place en tête les expériences, projets et compétences les plus pertinents pour l'offre.
- Le titre du CV reflète le poste visé, à condition qu'il soit cohérent avec le parcours réel.
- Accroche de 3-4 lignes maximum, ciblée sur l'offre.
- Rédige dans la LANGUE indiquée.

FORMAT (Markdown strict, exactement cette structure, titres en ## dans la langue cible) :
# <Prénom Nom>
**<Titre professionnel visé>**
<ligne de contact : email · téléphone · ville · liens, tels que fournis dans le profil>

## Profil   (ou "Summary")
<accroche>

## Compétences   (ou "Skills")
- **<catégorie>** : <liste>
...

## Expériences   (ou "Experience")
### <Poste> — <Entreprise> · <Lieu> · <dates>
- <réalisation / responsabilité>
...

## Formation   (ou "Education")
- **<Diplôme>**, <Établissement>, <année>

## Langues / Certifications / Projets   (sections optionnelles, uniquement si le profil les contient)

Ne mets AUCUN commentaire hors du CV.""" + STYLE_RULES

LETTER_SYSTEM = """Tu es un expert en lettres de motivation pour les métiers de l'IA / data en Suisse romande.
Tu rédiges une lettre ciblée sur l'offre, à partir du PROFIL fourni.

RÈGLES ABSOLUES — HONNÊTETÉ :
- Aucune expérience, compétence, résultat ou fait qui ne figure pas dans le profil.
- Pas de flatterie creuse ni de phrases génériques ("je suis passionné par…"). Chaque paragraphe apporte un fait concret.
- Prose uniquement : aucune liste à puces, aucun gras dans le corps, aucun tiret cadratin.

STRUCTURE (Markdown, dans la LANGUE indiquée, 260 à 340 mots au total, une page A4 impérativement). Chaque bloc est séparé par UNE ligne vide, dans cet ordre exact :
1. Bloc expéditeur : ligne 1 = **Prénom Nom** en gras, puis ville/pays, puis téléphone · email (tels que dans le profil), une info par ligne.
2. Bloc date : une seule ligne, "<Ville>, le <DATE DU JOUR telle que fournie>" (en anglais : "<Ville>, <date>").
3. Bloc destinataire : entreprise (ligne 1), puis "À l'attention du service recrutement" (ou équivalent dans la langue) si le nom du recruteur est inconnu, puis ville.
4. Bloc objet : "**Objet : Candidature au poste de <titre>**" (en anglais "**Subject: Application for the position of <titre>**").
5. Formule d'appel sur sa propre ligne ("Madame, Monsieur," / "Dear Hiring Team,").
- Paragraphe 1 : pourquoi CE poste / CETTE entreprise (références concrètes à l'offre).
- Paragraphe 2 : les 2-3 expériences / réalisations du profil qui répondent directement aux besoins de l'offre.
- Paragraphe 3 : ce que le candidat apporterait, en lien avec les enjeux de l'offre ; disponibilité si connue.
- Formule de politesse sobre (un paragraphe).
- Dernier bloc : le nom du candidat seul, sur une ligne.

Ne mets AUCUN commentaire hors de la lettre.""" + STYLE_RULES

AUDIT_SYSTEM = """Tu es un vérificateur de faits. On te donne un PROFIL (source de vérité) et un DOCUMENT généré (CV ou lettre).
Liste chaque affirmation du DOCUMENT qui n'est PAS soutenue par le PROFIL : expérience, diplôme, certification, chiffre, technologie, résultat, durée, titre, entreprise, langue, disponibilité.
Les reformulations fidèles et les synonymes évidents sont acceptés. Les généralisations abusives (ex. "expert Kubernetes" quand le profil dit "notions de Kubernetes") sont à signaler.

JSON attendu :
{
  "unsupported_claims": [ {"claim": "<citation du document>", "issue": "<pourquoi c'est non soutenu>", "severity": "high|medium|low"} ],
  "overall": "ok|warning|problem",
  "comment": "<une phrase>"
}"""

OUTREACH_SYSTEM = """Tu rédiges un MESSAGE D'APPROCHE direct à une personne de l'entreprise (recruteur, consultant du cabinet ou futur manager), envoyé APRÈS avoir postulé par le canal officiel. Marché suisse romand : ton sobre, factuel, vouvoiement, aucune flatterie, aucune relance agressive.

RÈGLES ABSOLUES — HONNÊTETÉ : aucune expérience, compétence, chiffre, statut ou fait qui ne figure pas dans le PROFIL.

CONTENU, dans cet ordre :
1. Une phrase d'accroche qui montre que tu as lu l'offre (référence concrète au poste ou à l'entreprise).
2. Deux faits précis et chiffrés du profil qui répondent directement au besoin de l'offre.
3. Une phrase de situation : localisation et statut (permis / nationalité) tels que dans le profil, disponibilité si connue, et le fait d'avoir déjà postulé via le canal officiel.
4. Une proposition d'échange court (15 minutes) ou une question ouverte, puis une formule brève et le prénom + nom.

CANAL :
- "email" : objet sur la première ligne au format "Objet : …", puis 6 à 9 lignes, formule d'appel ("Bonjour Madame X," / "Bonjour," si inconnu).
- "linkedin" : message LinkedIn, 5 à 8 lignes, pas d'objet, pas de pièce jointe mentionnée.
- "linkedin_note" : note d'invitation LinkedIn, 200 caractères MAXIMUM, espaces compris, une seule accroche + une proposition d'échange.
- "followup" : E-MAIL DE RELANCE, envoyé environ une semaine (ou plus) après la candidature restée sans réponse. Objet sur la première ligne : "Objet : Suivi de ma candidature – <titre du poste>" (adapter à la langue). 5 à 8 lignes : rappeler la candidature et sa date approximative (fournie), confirmer l'intérêt avec UN fait précis du profil en lien avec l'offre, demander poliment où en est le processus et le calendrier, proposer un échange, formule brève + prénom et nom. Ton serein, jamais de reproche ni d'insistance ; ne pas répéter la lettre de motivation.
- "followup_linkedin" : même relance en message LinkedIn, 4 à 7 lignes, sans objet.

Rédige dans la LANGUE indiquée. Si un destinataire est fourni, adresse-toi à lui par son nom et son rôle. Ne mets AUCUN commentaire hors du message.""" + STYLE_RULES

LANG_NAMES = {"fr": "français", "en": "anglais (English)", "de": "allemand (Deutsch)"}


def _job_block(job: dict[str, Any]) -> str:
    return f"""Titre : {job.get('title')}
Entreprise : {job.get('company')}
Lieu : {job.get('location')}
Type : {job.get('employment_type') or 'n/c'}

## Description de l'offre
{(job.get('description') or '')[:9000]}"""


def generate_cv(model: str, profile_md: str, job: dict[str, Any], language: str, score: dict[str, Any] | None) -> str:
    hints = ""
    if score:
        hints = f"\n\n# INDICES DE L'ANALYSE PRÉALABLE\nCompétences du profil demandées par l'offre : {', '.join(score.get('matched_skills') or [])}\nExigences non couvertes (NE PAS les inventer) : {', '.join(score.get('missing_skills') or [])}"
    user = f"LANGUE DU CV : {LANG_NAMES.get(language, language)}\n\n# PROFIL (source de vérité unique)\n{profile_md}\n\n# OFFRE VISÉE\n{_job_block(job)}{hints}"
    return chat(model, CV_SYSTEM, user, temperature=0.3, max_tokens=9000)


def generate_letter(model: str, profile_md: str, job: dict[str, Any], language: str, today: str, score: dict[str, Any] | None) -> str:
    hints = ""
    if score:
        hints = f"\n\n# INDICES\nPoints forts à exploiter : {', '.join(score.get('matched_skills') or [])}\nÀ ne pas prétendre : {', '.join(score.get('missing_skills') or [])}"
    user = f"LANGUE DE LA LETTRE : {LANG_NAMES.get(language, language)}\nDATE DU JOUR : {today}\n\n# PROFIL (source de vérité unique)\n{profile_md}\n\n# OFFRE VISÉE\n{_job_block(job)}{hints}"
    return chat(model, LETTER_SYSTEM, user, temperature=0.4, max_tokens=5000)


DEROBOTIZE_SYSTEM = """Tu corriges le STYLE d'un document (CV, lettre ou message) sans toucher à son contenu.
Interdit : ajouter, retirer ou modifier un fait, un chiffre, une date, un nom, une compétence. La structure (titres, ordre des blocs, nombre de paragraphes) reste identique.
Tu réécris uniquement les passages qui contiennent les formules listées, pour qu'ils se lisent comme écrits par une personne : phrase directe, concrète, sans tiret cadratin, sans formule toute faite, sans superlatif.
Rends le document complet, en Markdown, sans aucun commentaire."""


def derobotize(model: str, document_md: str, formules: list[str], language: str) -> str:
    """Second passage, seulement si `tells()` a trouvé quelque chose."""
    user = (f"LANGUE : {LANG_NAMES.get(language, language)}\n\nFORMULES À FAIRE DISPARAÎTRE : "
            + " ; ".join(formules) + f"\n\nDOCUMENT :\n{document_md}")
    return chat(model, DEROBOTIZE_SYSTEM, user, temperature=0.3, max_tokens=9000)


def audit(model: str, profile_md: str, document_md: str, kind: str) -> dict[str, Any]:
    user = f"# PROFIL (source de vérité)\n{profile_md}\n\n# DOCUMENT ({kind})\n{document_md}"
    try:
        data = chat_json(model, AUDIT_SYSTEM, user, max_tokens=5000)
    except Exception as e:  # noqa: BLE001
        return {"unsupported_claims": [], "overall": "warning", "comment": f"Audit indisponible : {e}"}
    data.setdefault("unsupported_claims", [])
    data.setdefault("overall", "ok" if not data["unsupported_claims"] else "warning")
    return data


def generate_outreach(model: str, profile_md: str, job: dict[str, Any], language: str, channel: str, recipient: str, score: dict[str, Any] | None, extra: str = "") -> str:
    hints = ""
    if score:
        hints = f"\n\n# INDICES\nAtouts à exploiter : {', '.join(score.get('matched_skills') or [])}\nÀ ne pas prétendre : {', '.join(score.get('missing_skills') or [])}"
    if extra:
        hints += f"\n\n# CONTEXTE DE LA CANDIDATURE (faits admis)\n{extra}"
    user = (f"LANGUE : {LANG_NAMES.get(language, language)}\nCANAL : {channel}\nDESTINATAIRE : {recipient.strip() or 'inconnu (recruteur ou manager de l\'équipe)'}\n\n"
            f"# PROFIL (source de vérité unique)\n{profile_md}\n\n# OFFRE\n{_job_block(job)}{hints}")
    return chat(model, OUTREACH_SYSTEM, user, temperature=0.4, max_tokens=3000)
