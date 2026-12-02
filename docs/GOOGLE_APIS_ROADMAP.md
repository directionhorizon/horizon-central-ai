# Feuille de route — API Google de HORIZON CENTRAL AI

Objectif : ouvrir **14 API Google** sans écran d'avertissement, **sans vérification
d'application Google, sans évaluation de sécurité (CASA)**, et de façon **progressive**.

## Le principe qui décide de tout

| Mécanisme | Ce qu'il ouvre | Consentement | Vérification | CASA |
|---|---|---|---|---|
| **Compte de service** | API Google Cloud + ressources Workspace **partagées** | aucun | **aucune** | **non** |
| **Clé d'API** | API publiques (YouTube, Maps…) | aucun | aucune | non |
| **IMAP / SMTP** | Gmail : lire, chercher, envoyer | aucun | aucune | non |
| OAuth utilisateur | données personnelles non partageables | **oui** | **oui** | si portée restreinte |

D'où la règle : **partout où un mécanisme sans consentement suffit, on l'utilise.**

## L'état, API par API

| API | Mécanisme retenu | Mains concernées | État du code |
|---|---|---|---|
| **Gmail** | IMAP + SMTP | `tool-email-send` ✔, `tool-email-read` à écrire, recherche à écrire | envoi fait (SMTP déjà présent) |
| **Drive** | compte de service | `tool-drive-list`, `-read`, `-upload` ✔ | mains faites, jeton à brancher |
| **Sheets** | compte de service | `tool-sheets-read`, `-append` ✔ | mains faites, jeton à brancher |
| **Calendar** | compte de service | `tool-calendar-list`, `-create` ✔ | mains faites, jeton à brancher |
| **YouTube** | clé d'API (public) | `tool-youtube-list`, `-stats` ✔ | clé à brancher |
| **Analytics** | compte de service | `tool-analytics-report` à écrire | à faire |
| **Search Console** | compte de service | `tool-searchconsole-query` à écrire | à faire |
| **Vision** | compte de service | `tool-vision-analyze` à écrire | à faire |
| **Docs** | compte de service | `tool-docs-create`, `-read` à écrire | à faire |
| **Document AI** | compte de service | `tool-docai-process` à écrire | à faire |
| **OCR** | Vision (TEXT_DETECTION) | `tool-ocr` à écrire | à faire (réutilise Vision) |
| **Speech-to-Text** | compte de service | `tool-audio-stt` à écrire | à faire |
| **Text-to-Speech** | compte de service | `tool-audio-tts` à écrire | à faire |
| **FCM** | compte de service | `tool-notifications` (envoi push) | à étendre |

## Les phases

- **Phase 1 — faite (commit `3005749`)** : le socle d'accès hors consentement
  (`backend/horizon/google_cloud.py`) : JWT RS256 signé localement, échange contre un
  jeton d'accès, cache 1 h, appels par compte de service ou clé d'API, erreurs
  explicites. 8 tests, dont la vérification de la signature par la clé publique.
- **Phase 2 — brancher les mains qui existent déjà** sur le compte de service :
  Drive, Sheets, Calendar (aucune main à écrire, seulement l'authentification).
- **Phase 3 — YouTube par clé d'API** (les deux mains existantes, sans OAuth).
- **Phase 4 — Gmail par IMAP** : lecture et recherche (l'envoi SMTP existe déjà).
- **Phase 5 — les nouvelles mains** : Vision + OCR, Docs, Speech-to-Text,
  Text-to-Speech, Analytics, Search Console, Document AI, FCM.

## Configuration serveur (jamais dans le dépôt)

```
HORIZON_GOOGLE_SA_FILE=/opt/horizon/secrets/google-sa.json   # ou HORIZON_GOOGLE_SA_JSON
HORIZON_GOOGLE_CLOUD_PROJECT=le-projet-qui-porte-le-compte-de-service
HORIZON_GOOGLE_API_KEY=la-cle-des-api-publiques
```

Côté Google, une seule fois :
1. créer un **compte de service** dans le projet, télécharger sa clé JSON ;
2. **partager** avec son adresse (`...@....iam.gserviceaccount.com`) le dossier Drive,
   le tableur Sheets et l'agenda Calendar à ouvrir — en **écrivain** si HORIZON doit écrire ;
3. **activer** les API voulues dans ce projet (Drive, Sheets, Calendar, Docs, Vision,
   Speech, Text-to-Speech, Analytics Data, Search Console, Document AI, FCM) ;
4. creuser une **clé d'API** pour YouTube.

## Comment savoir que ça marche

- `GET /api/v1/tools` : la fiche d'une main passe à `ready` dès que son gestionnaire existe.
- Un appel réel par famille (un fichier Drive listé, un document Docs créé, une image
  analysée) — et le message d'erreur, s'il y en a un, **nomme la cause** : API
  désactivée, ressource non partagée, clé absente.

## Ce que cette feuille de route évite

Aucune portée OAuth restreinte n'est nécessaire : la seule qui l'était (`gmail.send`)
peut être remplacée par SMTP. **Le dossier CASA devient donc inutile** pour l'usage du
propriétaire. L'OAuth Google ne redeviendra nécessaire que pour publier HORIZON à des
tiers — et là seulement on figera une liste de portées et on déposera la vérification.
