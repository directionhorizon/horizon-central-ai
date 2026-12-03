# Connecteurs à brancher — checklist opérationnelle (2026-01-12)

État vérifié en ligne le 2026-01-12 : **1 connecteur connecté sur 20** — Gmail
(envoi). Meta, TikTok et MAYELA CRM sont déclarés mais non configurés ; Drive,
YouTube, LinkedIn, Notion n'existent **nulle part** dans le code.

## 1. Le principe, en une phrase

Un connecteur, ce n'est pas un bouton : c'est **une identité chez le fournisseur**
(à créer par vous, dans sa console) **+ un gestionnaire dans le code** (à livrer).
Sans le second, le connecteur affiche `not_configured` et ne fait rien.

`ready` sur un outil signifie **« un gestionnaire existe »**, pas « la connexion
fonctionne ». Preuve : Facebook/Instagram/TikTok sont `ready` alors que leurs
fournisseurs OAuth sont `configured: false` → l'appel échouera.

## 2. La règle appliquée ici : aucune configuration morte

Le déploiement ne reçoit **que** les variables qui servent déjà :

| Variable (GitHub secret) | Effet |
|---|---|
| `HORIZON_GOOGLE_SCOPES` | élargit le fournisseur Google (défaut : `gmail.send` seul) |
| `HORIZON_META_SCOPES` | élargit Meta (défaut : pages + Instagram) |
| `HORIZON_TIKTOK_SCOPES` | élargit TikTok (défaut : `user.info.basic,video.publish`) |

Aucune autre n'est câblée tant que son gestionnaire n'existe pas : pas de secret
inutile, pas de faux état.

## 3. Le pack Google — à faire en premier (aucun nouveau client)

Le client OAuth Google **existe déjà** (il sert à Gmail). Google Drive, Sheets,
Calendar, YouTube et Business Profile se branchent donc **sans créer de client, ni
de nouvelle URL de redirection** : il suffit d'élargir les scopes.

**Étape 1 — Console Google Cloud** (projet du client Gmail existant) :
`APIs et services` → `Écran de consentement OAuth` → `Scopes` → **Ajouter ou
supprimer des scopes**, puis ajouter :

```
https://www.googleapis.com/auth/drive.file
https://www.googleapis.com/auth/spreadsheets
https://www.googleapis.com/auth/calendar.events
https://www.googleapis.com/auth/youtube.readonly
https://www.googleapis.com/auth/business.manage
```

Puis `APIs et services` → `Bibliothèque` : **activer** les API correspondantes
(Google Drive API, Google Sheets API, Google Calendar API, YouTube Data API v3,
Business Profile API).

**Étape 2 — secret GitHub** (Settings → Secrets and variables → Actions → New
repository secret) : `HORIZON_GOOGLE_SCOPES` =

```
https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/drive.file https://www.googleapis.com/auth/spreadsheets https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/business.manage
```

⚠️ **Répétez `gmail.send`** : l'élargissement **remplace** le défaut (il ne le
cumule pas silencieusement — vérifié par test). Sans cette répétition, l'envoi
d'e-mail cesse de fonctionner.

**Étape 3** — redéployer, puis dans l'app : menu **Capacités → « Connexions »**
(adresse directe : `/integrations`) → carte **Google** → bouton de connexion. Une seule
autorisation couvre toutes les capacités ci-dessus.

Note : `drive.file` = accès **uniquement** aux fichiers créés/ouverts par HORIZON
(moindre privilège, le plus sûr). `HORIZON_GOOGLE_REDIRECT_URI` ne change pas.

## 3bis. GitHub — **déjà livré** (2 mains, rien à coder de plus)

Deux mains sont attribuées à l'assistant conversationnel — donc utilisables **dans
l'application web ET sur Telegram** :

| Main | Permissions | Risque |
|---|---|---|
| `tool-github` | lecture : `repos`, `repo`, `issues`, `pulls`, `commits`, `branches`, `file`, `search`, `runs`, `me` | low |
| `tool-github-write` | action : `issue`, `comment`, `pr`, `file` | medium |

**Ce qu'il reste à faire (une seule fois, ~5 min) :**

**1. Créer le jeton** — le plus simple, le jeton *classique* :
`https://github.com/settings/tokens/new` → cocher **`repo`** et **`workflow`** →
`Generate token` → copier `ghp_…`.

*(Variante *fine-grained* : `https://github.com/settings/personal-access-tokens/new` —
libellés FR : **Sommaire** = Contents, **Problèmes** = Issues, **Demandes d'extraction**
= Pull requests, **Actions** = Actions. À régler en `Read and write` sauf **Actions** en
`Read-only`.)*

**2. Déposer les secrets** —
`https://github.com/directionhorizon/horizon-central-ai/settings/secrets/actions`

| Secret (nom exact) | Valeur |
|---|---|
| `HORIZON_GITHUB_TOKEN` | le jeton (`ghp_…` ou `github_pat_…`) |
| `HORIZON_GITHUB_REPO` | `directionhorizon/horizon-central-ai` |

**3. Redéployer** —
`https://github.com/directionhorizon/horizon-central-ai/actions/workflows/deploy-app.yml`
→ `Run workflow`.

Sans jeton, la main échoue **explicitement** (« Aucun jeton GitHub configuré
(HORIZON_GITHUB_TOKEN)… ») : jamais de faux résultat.

## 3ter. Les bouches autorisées — **en base, jamais figées dans le code**

Les voies par lesquelles l'administrateur commande HORIZON sont décrites dans la table
`channels` (source de vérité) : **`app`** (application web) et **`telegram`** (bot).

| Action | Chemin exact |
|---|---|
| Lister les bouches | `GET /api/v1/channels` |
| Voir une bouche | `GET /api/v1/channels/telegram` |
| Régler à chaud (état, accès) | `PATCH /api/v1/channels/telegram` |
| Depuis la conversation | main `tool-channels` (`list`, `get`, `update`) |

États possibles : `active`, `paused`, `disabled`.

L'environnement (`HORIZON_TELEGRAM_CHAT_ID`) ne sert plus que d'**amorçage** et de
repli ; les réglages faits en base ne sont **jamais écrasés** par un redéploiement.
Ajouter une bouche future (WhatsApp, Slack…) = une ligne en base, aucun code à toucher.


## 4. Les 20 connecteurs — qui fait quoi

`<redirection>` = `https://horizon.mayela-crm.com/api/v1/integrations/oauth/<fournisseur>/callback`
(à déclarer **à l'identique** dans chaque console).

### Vague 1 — ton métier, tout de suite

| # | Connecteur | Identifiant à créer (toi) | Où | Code à livrer (moi) |
|---|---|---|---|---|
| 1 | **Google (client existant)** | *rien* — scopes seulement | §3 ci-dessus | *fait* (scopes élargissables) |
| 2 | Google Drive | idem client Google | §3 | ✅ **livré** (liste, lecture, dépôt) |
| 3 | Google Sheets | idem | §3 | ✅ **livré** (lecture de plage, ajout de lignes) |
| 4 | Google Calendar | idem | §3 | ✅ **livré** (liste, création d'événement) |
| 5 | Google Business Profile | idem | §3 | à livrer (fiches, avis) |
| 6 | YouTube | idem | §3 | à livrer (mes vidéos, stats) |
| 7 | **MAYELA CRM** | *existe au registre* : `bearer` à renseigner | fiche connecteur dans l'app | *fait* (lecture seule déjà codée) |

### Vague 2 — le dispositif complet

| # | Connecteur | Identifiant à créer | Où | Secret(s) GitHub |
|---|---|---|---|---|
| 8 | **Meta** (Facebook/Instagram) | app `id` + `secret` | developers.facebook.com | `HORIZON_META_APP_ID` · `HORIZON_META_APP_SECRET` · `HORIZON_META_REDIRECT_URI` |
| 9 | **TikTok** | `client key` + `secret` | developers.tiktok.com | `HORIZON_TIKTOK_CLIENT_KEY` · `_SECRET` · `_REDIRECT_URI` |
| 10 | LinkedIn | client OAuth (Share + Marketing) | developer.linkedin.com | `HORIZON_LINKEDIN_CLIENT_ID` · `_CLIENT_SECRET` · `_REDIRECT_URI` |
| 11 | WhatsApp Business Cloud | token permanent + `phone id` | developers.facebook.com (WhatsApp) | `HORIZON_WHATSAPP_TOKEN` · `_PHONE_ID` |
| 12 | Brevo (ex-Sendinblue) | clé API | app.brevo.com | `HORIZON_BREVO_API_KEY` |
| 13 | Mailchimp | clé API | admin.mailchimp.com | `HORIZON_MAILCHIMP_API_KEY` |
| 14 | Google Ads | idem client Google **+** jeton développeur Ads | §3 + ads.google.com | `HORIZON_GOOGLE_ADS_DEVELOPER_TOKEN` |

### Vague 3 — la suite

| # | Connecteur | Identifiant à créer | Où | Secret(s) GitHub |
|---|---|---|---|---|
| 15 | Slack | app OAuth | api.slack.com/apps | `HORIZON_SLACK_CLIENT_ID` · `_CLIENT_SECRET` |
| 16 | Notion | intégration interne (token) ou OAuth | notion.so/my-integrations | `HORIZON_NOTION_TOKEN` |
| 17 | GitHub | ✅ **livré** — voir **§3bis** (jeton personnel) | github.com/settings/tokens | `HORIZON_GITHUB_TOKEN` · `HORIZON_GITHUB_REPO` |
| 18 | Airtable | clé API + `base id` | airtable.com/create/tokens | `HORIZON_AIRTABLE_API_KEY` · `_BASE_ID` |
| 19 | Telegram Bot | **token de bot** (outil déjà `ready`) | @BotFather | `HORIZON_TELEGRAM_BOT_TOKEN` |
| 20 | Pexels (ou Unsplash) | clé API | pexels.com/api | `HORIZON_PEXELS_API_KEY` |

## 5. Le raccourci : MCP

Le client MCP est **déjà écrit** (`tool-mcp`, canal `mcp`, statut `ready`) et
`GET /api/v1/mcp/servers` répond `items: []` : **aucun serveur branché**.

Un serveur MCP (Notion, Slack, GitHub, Drive…) couvre souvent **une app entière
sans écrire un gestionnaire par action**. Pour #15, #16, #17 c'est la voie la
moins coûteuse : **1 enregistrement** au lieu de N gestionnaires.

## 6. Ordre de travail que je propose

1. **Google** : tu poses les scopes (§3, ~5 min) → les **7 mains Drive/Sheets/Calendar
   sont déjà livrées** (voir §4) ; il ne reste qu'à autoriser, puis elles servent
   immédiatement.
2. **MAYELA CRM** : tu renseignes le `bearer` → c'est ton CRM, le gain est immédiat.
3. **Meta + TikTok** : tu configures les apps (les fournisseurs sont déjà déclarés)
   → publication et mesure.
4. **MCP** : on choisit 1 serveur → plusieurs apps d'un coup.
5. Le reste, par vagues, **au fur et à mesure que le code suit**.

