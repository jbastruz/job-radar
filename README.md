# Job Radar

Veille d'offres d'emploi IA / data en Suisse romande, scoring par LLM, génération de CV + lettre de motivation adaptés à chaque offre (sans invention), suivi des candidatures. Interface web accessible via tunnel Cloudflare : **https://jobs.resolvae.ch**.

## Principe

1. **Scan** (manuel ou automatique, toutes les 6 h par défaut) : jobup.ch/jobs.ch (API publique), LinkedIn (endpoints invités, sans compte), swissdevjobs.ch (API).
2. **Dédoublonnage** par identifiant source et par empreinte (entreprise + titre normalisés).
3. **Préfiltre** par mots-clés (gratuit) : les offres sans rapport avec l'IA passent en « Hors sujet » sans appel LLM.
4. **Scoring** LLM (OpenRouter, Claude Sonnet par défaut) : score 0-100, verdict, atouts, manques, points bloquants, langue de l'offre. Au-delà du seuil (70), l'offre passe automatiquement en **shortlist**.
5. **Génération** à la demande : CV + lettre rédigés dans la langue de l'offre, **uniquement à partir du profil** (`/profile`). Un **audit d'honnêteté** (second passage LLM) liste chaque affirmation non soutenue par le profil.
6. **Contrôle humain** : relecture / édition Markdown avec aperçu, PDF régénérés, validation explicite. L'outil **n'envoie jamais** de candidature : il fournit le lien de la page de candidature et les PDF ; tu postules toi-même puis tu marques « Candidature envoyée ».
7. **Suivi** : envoyée → entretien → offre / refus, notes et historique par offre, tableau de bord.
8. **Expiration** : une offre publiée depuis plus de 4 semaines (`EXPIRE_DAYS` dans `app/db.py`) sans candidature envoyée disparaît de toute l'interface (dashboard, liste, compteurs, détail) et n'est plus scorée. Elle reste en base pour le dédoublonnage ; les offres envoyées / entretien / offre / refus restent visibles sans limite.
9. **Relances** : au passage en « Candidature envoyée », un rappel est programmé à J+7 (réglable). Quand le délai est écoulé : badge « Relances » dans l'app, encadré sur le tableau de bord, page `/followups`, et **e-mail récapitulatif** (SMTP, vérification quotidienne à l'heure choisie). Boutons « Relance faite » (reprogramme J+7), « Reporter », « Annuler ». Le message de relance se rédige via « Message d'approche » (canaux *Relance e-mail* / *Relance LinkedIn*), pré-adressé au contact retenu. L'app n'écrit jamais aux recruteurs.
10. **Contacts RH** : dès qu'une offre entre en **shortlist** (scan, re-scoring ou statut manuel) et à « Candidature envoyée », l'app cherche les contacts RH en arrière-plan, en deux temps : (a) dans l'annonce (regex + LLM, chaque valeur doit figurer textuellement dans le texte) ; (b) sur le **web** (plugin OpenRouter avec moteur **Exa** imposé : coût fixe ~0,4 ct par résultat ; le moteur natif Gemini/OpenAI est évité car il peut enchaîner des dizaines de recherches facturées) : profils LinkedIn « Talent Acquisition / Recruiter / HR », page carrières. Chaque contact web est **vérifié contre les citations** renvoyées par le moteur (nom présent dans la source ou URL citée) ; sinon il est écarté. Puis (c) **e-mails** : une seconde recherche web collecte les adresses réelles de l'entreprise (mentions légales, communiqués, annuaires indiquant le format) pour en déduire le domaine et le format (`prenom.nom@…`, `pnom@…`…) ; le format est qualifié *observé* (adresses associées à des noms), *indiqué* (source explicite) ou *supposé* (défaut `first.last`), le domaine est contrôlé par un enregistrement MX (`dig`). L'adresse de chaque contact est alors **déduite et marquée « déduit »** (jamais vérifiée par SMTP : le port 25 sortant est bloqué). Les contacts sont proposés dans la fiche (section « Contacts RH ») avec leur source et un bouton « Utiliser ce contact » qui remplit les champs nom / rôle / e-mail / LinkedIn ; une saisie manuelle n'est jamais écrasée. Bouton de lot « Chercher les contacts RH des N offres sans contact » sur la liste shortlist et le tableau de bord ; marqueur 👤 dans les listes. La recherche web est refusée si le crédit OpenRouter est < 0,30 $. Réglages : `auto_find_recruiter`, `recruiter_web`, `recruiter_web_results`, `recruiter_emails`.

## Arborescence

```
app/
  main.py         routes FastAPI (auth cookie, dashboard, offres, profil, réglages, scans)
  config.py       .env + réglages par défaut (DEFAULT_SETTINGS)
  db.py           SQLite (jobs, scans, settings, profile, events)
  scanner.py      orchestration d'un scan + scoring
  scoring.py      prompt de scoring
  generator.py    prompts CV / lettre / audit
  render.py       Markdown → HTML → PDF (Chrome headless via Playwright)
  scheduler.py    scan périodique + vérification quotidienne des relances (APScheduler)
  notify.py       e-mail de rappel des relances (SMTP) et marquage en base
  recruiter.py    contacts RH : extraction depuis l'annonce (regex + LLM) + recherche web (Exa) vérifiée, lot shortlist en arrière-plan
  sources/        connecteurs : jobup.py, linkedin.py, swissdevjobs.py
  templates/      Jinja2 (pdf_cv.html / pdf_letter.html = gabarits PDF)
  static/         app.css, app.js
data/             jobradar.sqlite3 + pdf/ (ignoré par git)
deploy/           services systemd utilisateur + config cloudflared
```

## Installation / exploitation

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # puis renseigner APP_PASSWORD, APP_SECRET, OPENROUTER_API_KEY (+ SMTP_* pour les rappels par e-mail)
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765
```

Services (utilisateur, sans sudo) :

```bash
systemctl --user status job-radar.service cloudflared-job-radar.service
systemctl --user restart job-radar.service          # après modification du code
journalctl --user -u job-radar.service -f
```

Le PDF utilise Google Chrome installé sur la machine (`channel="chrome"`), pas de téléchargement Playwright nécessaire.

## Ajouter une source

Créer `app/sources/<nom>.py` exposant `NAME`, `search(queries, locations, max_pages, max_age_days, log) -> list[Posting]` et `fetch_detail(posting, log) -> Posting`, puis l'enregistrer dans `app/sources/__init__.py` et ajouter `locations_<nom>` dans `DEFAULT_SETTINGS`.

## Sécurité

- Mot de passe unique (cookie HMAC signé 30 jours, 8 échecs / 15 min par IP).
- Recommandé : ajouter **Cloudflare Access** sur `jobs.resolvae.ch` (Zero Trust → Applications) pour une seconde barrière (email OTP / Google).
- La clé OpenRouter ne quitte jamais le serveur ; le profil (données personnelles) reste dans `data/jobradar.sqlite3`.

## Coûts LLM (indicatifs, Claude Sonnet via OpenRouter)

- Scoring : ~1 ct par offre (plafonné par « Offres scorées max / scan »).
- Génération CV + lettre + 2 audits : ~10-15 ct par offre.
- Contacts RH : ~1 ct (annonce) + ~1-3 ct (recherche web, 5 résultats Exa) + ~1 ct (format d'e-mail) par offre en shortlist (désactivable dans Réglages).
