# Intégration Google Workspace Interne

Ce document fixe **le découplage** entre l'authentification Google Workspace
**Interne** (ressources de notre propre domaine) et l'**ingestion externe**
(plateformes tierces, webhooks, boîtes `@gmail.com` externes).

## Le principe

| Couche | Rôle | Modules | Sens |
|---|---|---|---|
| **Amont (externe)** | *Apporter* des données à HORIZON | `oauth_connectors.py`, `mayela_feed.py`, webhooks, n8n, transfert depuis une boîte externe | entrant |
| **Interne (Workspace)** | *Déposer* des données normalisées dans l'espace du domaine | `google_workspace.py` | sortant |

**Règle** : la couche amont **ne connaît pas** Workspace ; la couche interne
**ne sait pas d'où viennent** les données. On peut changer de source externe sans
toucher à Workspace, et changer de cible Workspace sans toucher aux sources.

## Les mécanismes d'accès

| Mécanisme | Ce qu'il ouvre | Consentement | Vérification | CASA |
|---|---|---|---|---|
| **Compte de service** | ressources Workspace **partagées** avec son adresse | aucun | aucune | non |
| **Délégation domain-wide** | ressources d'un utilisateur du domaine (incarné) | aucun | aucune | non |
| **Clé d'API** | API publiques (YouTube, Maps…) | aucun | aucune | non |
| **IMAP / SMTP** | Gmail : lire, envoyer | aucun | aucune | non |
| OAuth utilisateur | données personnelles non partageables | oui | oui | si portée restreinte |

Là où un mécanisme **sans consentement** suffit, on l'utilise (voir
`GOOGLE_APIS_ROADMAP.md`).

## Le mode Interne (écran de consentement)

« **Interne** » n'est disponible que si le projet Google Cloud appartient à une
**organisation** — donc à un **Google Workspace** ou un **Cloud Identity**
(source : documentation Google Cloud, *Resource Manager*).

- **Interne** → seule une app **Interne** (ou **Personal**) évite la vérification
  Google ; c'est aussi ce qui supprime l'expiration des jetons au bout de 7 jours
  propre aux apps *External* en statut *Testing*.
- Rien à configurer dans la **console Admin** pour que les API répondent : le
  réglage vit dans **Google Cloud Console** (*Google Auth Platform → Audience*).
- La **délégation domain-wide** se règle, elle, dans la **console Admin**
  (*Sécurité → Contrôle des accès API → Délégation domain-wide*) : on y autorise
  le **numéro de client** du compte de service pour les portées voulues.

## Configuration (serveur uniquement, jamais dans le dépôt)

```
HORIZON_GOOGLE_SA_FILE=/opt/horizon/secrets/google-sa.json   # ou HORIZON_GOOGLE_SA_JSON
HORIZON_GOOGLE_CLOUD_PROJECT=le-projet-du-domaine
HORIZON_GOOGLE_WORKSPACE_DOMAIN=exemple.com
HORIZON_GOOGLE_IMPERSONATE_USER=contact@exemple.com          # délégation domain-wide
HORIZON_GOOGLE_SHEETS_ID=…                                   # cible par défaut
HORIZON_GOOGLE_DRIVE_FOLDER_ID=…                             # cible par défaut
```

Aucune de ces variables n'est obligatoire : **sans elles, le module fonctionne en
simulation** et le serveur démarre normalement (avertissement au démarrage, aucune
erreur bloquante).

## L'interface d'ingestion (`google_workspace.py`)

| Fonction | Action | Idempotence |
|---|---|---|
| `append_to_sheet(tableur, plage, lignes)` | ajoute des lignes | non (append) |
| `read_range(tableur, plage)` | lit une plage | — |
| `upsert_record(tableur, plage, key_column, enregistrement)` | insère **ou** met à jour selon une clé | **oui** |
| `upload_to_drive(nom, contenu, folder_id=…)` | dépose un fichier | non |

Chaque fonction accepte `dry_run=True|False`. Par défaut, `dry_run` vaut **vrai**
tant qu'aucun identifiant n'est configuré : les payloads entrants sont donc
testables **immédiatement**, sans rien écrire.

## Erreurs, quotas, jetons

- **429 (limite de débit)** : nouvelle tentative automatique (3 essais), en
  respectant l'en-tête `Retry-After` s'il est présent, sinon backoff exponentiel
  borné — voir `_retry_apres_429` dans `google_cloud.py`.
- **401 / 403** : message explicite (API désactivée, ressource non partagée,
  délégation absente) — jamais de trace technique brute.
- **401 sur le jeton** : l'erreur nomme la cause (clé invalide/révoquée, API
  désactivée) ; en délégation, elle rappelle qu'il faut autoriser le client.
- **Journaux** : structurés (`workspace.<action> …`), **sans jamais** journaliser
  de jeton, clé ou secret.

## Ce qui restera à brancher

1. **Vérifier le domaine** dans Google Workspace / Cloud Identity (si pas déjà fait).
2. **Créer un compte de service** dans le projet, télécharger sa clé JSON.
3. Renseigner `HORIZON_GOOGLE_SA_FILE` (ou `_SA_JSON`) et `HORIZON_GOOGLE_CLOUD_PROJECT`.
4. **Activer** les API voulues (Drive, Sheets, Calendar…).
5. *Si délégation* : autoriser le **numéro de client** du compte de service dans la
   console Admin, et renseigner `HORIZON_GOOGLE_IMPERSONATE_USER`.
6. *Sinon* : **partager** chaque ressource (dossier Drive, tableur) avec l'adresse
   `…@….iam.gserviceaccount.com`.
7. Vérifier avec un appel réel : `GET /api/v1/tools` (fiche `ready`) puis un appel
   de bout en bout — le message d'erreur, s'il y en a un, **nomme la cause**.
