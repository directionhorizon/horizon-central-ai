"""Pages légales publiques de HORIZON CENTRAL AI.

- `/privacy` : politique de confidentialité (exigée par Google pour publier l'app)
- `/terms`   : conditions d'utilisation de l'instance

Elles sont **publiques** (aucune authentification) : un relecteur Google doit pouvoir
les ouvrir. Aucune ressource distante n'est chargée (police système, styles en ligne),
conformément à la règle offline-first du projet.
"""
from __future__ import annotations

import os

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(tags=["legal"])

UPDATED = "1er décembre 2026"

# Contact opposable exigé par la vérification Google : une adresse réelle, jamais une
# simple référence. Elle vient de l'environnement du serveur, jamais du dépôt.
CONTACT_EMAIL = (os.getenv("HORIZON_OWNER_EMAIL") or "").strip()
CONTACT = (
    f'<a href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a>'
    if CONTACT_EMAIL
    else (
        "l'adresse d'assistance déclarée dans l'écran de consentement OAuth du projet "
        '(voir aussi la <a href="https://myaccount.google.com/permissions">page des '
        "autorisations Google</a>)"
    )
)

_STYLE = """
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #030712; color: #e2e8f0;
         font-family: "Segoe UI", system-ui, Arial, sans-serif; line-height: 1.65; }
  main { max-width: 760px; margin: 0 auto; padding: 48px 24px 80px; }
  h1 { font-size: 26px; margin: 0 0 4px; }
  .eyebrow { color: #22d3ee; text-transform: uppercase; letter-spacing: .14em;
             font-size: 11px; margin: 0 0 12px; }
  .updated { color: #94a3b8; font-size: 13px; margin: 0 0 32px; }
  h2 { font-size: 17px; margin: 34px 0 8px; padding-top: 10px; border-top: 1px solid #1e293b; }
  p, li { font-size: 14.5px; color: #cbd5e1; }
  ul { padding-left: 20px; }
  strong { color: #e2e8f0; }
  code { background: #0b1220; border: 1px solid #1e293b; border-radius: 6px;
         padding: 1px 6px; font-size: 13px; color: #7dd3fc; }
  table { border-collapse: collapse; width: 100%; margin-top: 10px; }
  th, td { text-align: left; font-size: 13.5px; padding: 8px 10px;
           border-bottom: 1px solid #1e293b; vertical-align: top; color: #cbd5e1; }
  th { color: #94a3b8; font-weight: 600; }
  .card { background: #0b1220; border: 1px solid #1e293b; border-radius: 12px;
          padding: 18px 20px; margin: 18px 0; }
  .note { border-left: 3px solid #22d3ee; background: #0b1a1f; }
  a { color: #38bdf8; }
  footer { margin-top: 48px; padding-top: 16px; border-top: 1px solid #1e293b;
           color: #64748b; font-size: 12.5px; }
"""


def _page(title: str, body: str) -> HTMLResponse:
    html = f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="index, follow">
<title>{title} — HORIZON CENTRAL AI</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
<p class="eyebrow">HORIZON CENTRAL AI</p>
{body}
<footer>
  HORIZON CENTRAL AI — instance privée, propriétaire unique. Pages légales :
  <a href="/privacy">Confidentialité</a> · <a href="/terms">Conditions d'utilisation</a>
</footer>
</main>
</body>
</html>"""
    return HTMLResponse(html)


PRIVACY_BODY = f"""
<h1>Politique de confidentialité</h1>
<p class="updated">Dernière mise à jour : {UPDATED}</p>

<div class="card note">
  <strong>Utilisation limitée des données Google (exigence Google).</strong><br>
  L'utilisation par <strong>HORIZON CENTRAL AI</strong> des informations reçues des API
  Google est conforme à la <em>Google API Services User Data Policy</em>, y compris aux
  exigences d'utilisation limitée — <em>HORIZON CENTRAL AI's use and transfer to any other
  app of information received from Google APIs will adhere to the Google API Services User
  Data Policy, including the Limited Use requirements.</em>
</div>
<p><strong>En clair</strong> : les données obtenues via les API Google servent uniquement à
exécuter l'action demandée par le propriétaire. Elles ne sont ni vendues, ni louées, ni
exploitées pour la publicité ou pour l'entraînement de modèles, ni transférées à un tiers en
dehors des cas décrits au §4. C'est la règle de la
<a href="https://developers.google.com/terms/api-services-user-data-policy">politique Google
relative aux données utilisateur des services API</a>, y compris ses exigences d'usage
limité.</p>

<h2>1. Qui traite vos données</h2>
<p>HORIZON CENTRAL AI est une <strong>instance privée</strong>, exploitée par son propriétaire
unique. Il n'existe ni inscription publique, ni compte tiers, ni revente de données. L'instance
est installée sur un serveur dédié appartenant au propriétaire et n'est pas destinée au grand
public.</p>

<h2>2. Données traitées</h2>
<ul>
  <li><strong>Données de travail internes</strong> : projets, missions, étapes, agents,
      compétences, outils, documents, journaux d'opérations et conversations avec les modèles.</li>
  <li><strong>Données issues des services que le propriétaire connecte volontairement</strong> :
      compte Google (voir §3), comptes de réseaux sociaux professionnels, messagerie, paiements,
      et le flux MAYELA CRM en <em>lecture seule</em>.</li>
</ul>

<h2>3. Portées Google utilisées et leur finalité</h2>
<table>
  <tr><th>Portée (scope)</th><th>Ce qu'elle permet ici</th></tr>
  <tr><td><code>gmail.send</code></td><td>Envoyer un e-mail demandé par le propriétaire
      (aucune lecture de boîte de réception).</td></tr>
  <tr><td><code>drive.file</code></td><td>Créer et lire les fichiers que l'application a
      elle-même créés ou ouverts. Portée volontairement restrictive : l'application
      <strong>n'accède pas</strong> au reste du Drive.</td></tr>
  <tr><td><code>spreadsheets</code></td><td>Lire et compléter les tableurs désignés par le
      propriétaire.</td></tr>
  <tr><td><code>calendar.events</code></td><td>Lister et créer des événements dans l'agenda du
      propriétaire.</td></tr>
  <tr><td><code>youtube.readonly</code></td><td>Lister les vidéos et lire les statistiques
      publiques de la chaîne du propriétaire.</td></tr>
</table>

<h2>4. Ce que cette instance ne fait pas</h2>
<ul>
  <li>Elle ne <strong>vend</strong>, ne <strong>loue</strong> et ne <strong>partage</strong>
      aucune donnée à des fins publicitaires ou commerciales.</li>
  <li>Elle n'utilise <strong>pas</strong> les données Google pour entraîner des modèles d'IA.</li>
  <li>Elle n'affiche <strong>aucune publicité</strong> et n'intègre <strong>aucun traceur</strong>
      ni outil d'analyse d'audience.</li>
  <li>Elle ne transmet des données à un tiers que lorsque le propriétaire déclenche
      explicitement l'action : le <strong>fournisseur de modèle d'IA</strong> configuré (les
      instructions et extraits nécessaires à l'exécution lui sont envoyés), le <strong>stockage
      de référence</strong> du propriétaire lorsque la synchronisation est activée, et le service
      concerné par une main appelée (par exemple Meta ou TikTok).</li>
</ul>

<h2>5. Accès, stockage et sécurité</h2>
<ul>
  <li>Accès réservé au <strong>propriétaire unique</strong> ; toute autre identité est refusée.</li>
  <li>Données stockées sur le serveur du propriétaire (base locale et, si activé, son stockage
      de référence distant).</li>
  <li>Clés et jetons stockés <strong>hors de l'interface</strong>, en variables d'environnement
      côté serveur ; aucun secret n'est affiché par l'application ni écrit dans un journal.</li>
  <li>Un <strong>cookie de session</strong> technique (HttpOnly, sans valeur exploitable par un
      script de page) maintient l'appareil déverrouillé. Aucun cookie tiers, aucune mesure
      d'audience.</li>
  <li>Les échanges se font en <strong>HTTPS</strong> (HSTS activé).</li>
</ul>

<h2>6. Durée de conservation et suppression</h2>
<p><strong>Données de travail internes</strong> : conservées jusqu'à leur suppression par le
propriétaire. Les suppressions faites depuis l'application sont logiques (archivage) afin de
préserver l'historique d'audit.</p>
<p><strong>Données issues de Google</strong> : le jeton d'accès est effacé du serveur dès que le
propriétaire retire la connexion Google dans l'application, ce qui rend la révocation effective
immédiatement. Sur simple demande adressée au contact du §7, toute donnée provenant des API
Google — journaux d'appels compris — est <strong>définitivement effacée sous 30 jours au
plus</strong>, sauvegardes incluses. L'accès de l'application au compte Google peut également
être révoqué à tout moment depuis
<a href="https://myaccount.google.com/permissions">myaccount.google.com/permissions</a>.</p>

<h2>7. Droits et contact</h2>
<p>Le traitement relevant d'un propriétaire unique, les demandes d'accès, de rectification ou
d'effacement se font directement depuis l'application. Pour toute question :
<strong>{CONTACT}</strong>.</p>

<h2>8. Modifications</h2>
<p>Cette politique peut être mise à jour pour refléter un changement de portées, de services
connectés ou de mode de stockage. La date de mise à jour figure en tête de page.</p>
"""

TERMS_BODY = f"""
<h1>Conditions d'utilisation</h1>
<p class="updated">Dernière mise à jour : {UPDATED}</p>

<h2>1. Objet</h2>
<p>HORIZON CENTRAL AI est une <strong>instance privée</strong> de pilotage et d'orchestration,
exploitée par son propriétaire unique. L'accès est réservé au propriétaire ; il n'est proposé ni
au public ni à des tiers.</p>

<h2>2. Accès et sécurité</h2>
<p>L'accès se fait par une identité propriétaire ou par un appareil déverrouillé. Le
propriétaire est responsable des appareils qu'il déverrouille et peut révoquer chaque session à
distance.</p>

<h2>3. Usage attendu</h2>
<ul>
  <li>Les services connectés (Google, réseaux sociaux, messagerie, paiements) sont utilisés dans
      le respect de leurs propres conditions.</li>
  <li>Les opérations sensibles (paiement, appel sortant, action irréversible) peuvent exiger une
      validation humaine explicite ; cette validation ne dispense pas du respect des règles
      ci-dessus.</li>
</ul>

<h2>4. Absence de garantie</h2>
<p>L'instance est fournie « en l'état », sans garantie de disponibilité ni d'exactitude des
résultats produits par les modèles d'IA. Le propriétaire reste juge des actions engagées en son
nom.</p>

<h2>5. Données personnelles</h2>
<p>Le traitement des données est décrit dans la
<a href="/privacy">politique de confidentialité</a>, qui fait partie intégrante des présentes
conditions.</p>

<h2>6. Modifications</h2>
<p>Ces conditions peuvent être mises à jour ; la date figure en tête de page.</p>
"""


@router.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
def privacy() -> HTMLResponse:
    """Politique de confidentialité (publique, sans authentification)."""
    return _page("Politique de confidentialité", PRIVACY_BODY)


@router.get("/terms", response_class=HTMLResponse, include_in_schema=False)
def terms() -> HTMLResponse:
    """Conditions d'utilisation (publiques, sans authentification)."""
    return _page("Conditions d'utilisation", TERMS_BODY)


