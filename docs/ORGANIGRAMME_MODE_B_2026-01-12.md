# ORGANIGRAMME — HORIZON CENTRAL AI en **logique B** (hybride) — 2026-01-12

Suite de `ORGANIGRAMME_HORIZON.md` (qui décrit la hiérarchie de coordination).
Ici : la même maison **vue en logique B**, c'est-à-dire quand le poste peut reprendre
le travail hors ligne au lieu de seulement afficher le serveur.

## 1. Ce que « logique B » veut dire, dans les mots du projet

Source : `HORIZON.ps1`

```powershell
# --- Mode HYBRIDE (B) : HORIZON EN LIGNE d'abord ; le local n'est qu'un secours.
# Le serveur en ligne fait foi (meme version, memes donnees) : aucune mise a jour
# a gerer sur ce PC. Si Internet manque, on demarre le moteur local hors ligne.
$mode = 'online'   # 'online' = A (serveur en ligne uniquement) ; 'hybride' = B (local en secours)
```

- **Mode A** (actif aujourd'hui) : un seul moteur, celui du serveur. Le poste n'est
  qu'une fenêtre. Serveur injoignable ⇒ écran d'erreur local (`desktop/desktop-error.html`).
- **Mode B** (hybride) : en ligne d'abord ; **si Internet manque, le moteur local démarre**
  (`backend/.venv`, Uvicorn sur `127.0.0.1:8000`, base `backend/data/horizon.db`).

**Conséquence structurelle, à assumer :** en B il n'y a plus *un* moteur mais **deux**
(celui du VPS et celui du poste). La phrase « mêmes données » n'est vraie qu'en A ;
en B, deux sites écrivent, donc il faut **une règle de réconciliation explicite**.

Relevé en ligne le 2026-01-12 (`GET /api/v1/sync/status`, nécessite le jeton admin) :

```json
{ "mode": "hybrid_remote_first", "primary_store": "supabase", "secondary_store": "sqlite",
  "provider_configured": true, "online": true, "worker_active": true,
  "queue": { "pending": 0, "synced": 11, "failed": 0, "conflicts": 5 },
  "last_sync_at": "2026-12-01T03:53:03Z" }
```

**Le pôle en ligne fonctionne donc déjà en logique B** : Supabase est le stockage de
référence, la base SQLite du VPS en est la copie locale. Et **5 conflits attendent une
décision humaine**.

## 2. Organigramme B

```mermaid
flowchart TB
  subgraph REF["Référence — fait foi (si le fournisseur est configuré)"]
    SUP["Supabase (PostgREST)<br/>primary_store = supabase<br/>stockage de référence"]
  end

  subgraph VPS["VPS — /opt/horizon (moteur 1, toujours actif)"]
    CORE1["HORIZON CORE (core.py)<br/>planifie · route · supervise · journalise"]
    SYS1["Systèmes d orchestration enregistrés<br/>MARKETING 360 · FIRST AGENTIC SYSTEM"]
    EXE1["Exécution : orchestrator_engine · native_engine<br/>+ gate d outils · approbations · événements"]
    DB1["SQLite /opt/horizon/backend/data/horizon.db<br/>secondary_store = sqlite (copie)"]
    UI1["Interface /opt/horizon/dist<br/>(servie par le même processus)"]
  end

  subgraph PC["Poste Windows (moteur 2, seulement en secours)"]
    WIN["Fenêtre Edge/Chrome en mode application"]
    CORE2["HORIZON CORE local (même code)"]
    EXE2["Exécution locale (même code)"]
    DB2["SQLite backend/data/horizon.db (496 Ko)<br/>copie du poste"]
    OUT["sync_outbox · sync_conflicts<br/>file locale des écritures"]
  end

  LLM["Fournisseur LLM (Gemini) — distant"]

  SUP <-->|"push / pull · conflits jamais écrasés"| DB1
  CORE1 --> SYS1 --> EXE1 --> DB1
  UI1 --> DB1
  WIN -->|"en ligne : tout passe par le VPS"| UI1
  WIN -.->|"hors ligne : bascule"| CORE2
  CORE2 --> EXE2 --> DB2
  DB2 --> OUT
  OUT -.->|"❌ non raccordé aujourd hui (pas de HORIZON_SUPABASE_URL/KEY sur le poste)"| SUP
  EXE1 <--> LLM
  EXE2 -.->|"hors ligne : aucun modèle joignable<br/>⇒ pas de plan, pas de mission"| LLM
```

## 3. Organigramme lisible, de haut en bas

**Le dessin** : ouvrir `docs/ORGANIGRAMME_MODE_B.svg` (même style que
`ORGANIGRAMME_HORIZON.svg`). **La version texte**, dans l'ordre de lecture :

```
1. RÉFÉRENCE — fait foi
      Supabase (PostgREST) — primary_store = supabase
      · ce qui monte : la file locale, poussée par le worker actif
      · règle : un conflit n'est jamais écrasé, un humain tranche

2. VPS — /opt/horizon — MOTEUR 1, toujours actif
      2.1 HORIZON CORE (core.py) ......... planifie · route · supervise · journalise
      2.2 Systèmes enregistrés ........... MARKETING 360 · FIRST AGENTIC SYSTEM
      2.3 Exécution ...................... orchestrator_engine · native_engine · gate d'outils
      2.4 SQLite (copie locale) .......... + interface /opt/horizon/dist, même processus

3. POSTE — mode A, ce qui existe aujourd'hui
      3.1 fenêtre Edge/Chrome en mode application
      3.2 en ligne : tout passe par le VPS, aucun moteur local

4. POSTE — MOTEUR 2, uniquement si on active la logique B (hors ligne)
      4.1 HORIZON CORE local (même code) . mais aucun modèle joignable : pas de mission
      4.2 backend/data/horizon.db ........ copie du poste (496 Ko), séparée de celle du VPS
      4.3 sync_outbox · sync_conflicts ... les écritures s'empilent, rien ne part tout seul
      4.4 Raccordement à la référence .... MANQUANT (ni HORIZON_SUPABASE_URL ni _KEY)

5. RESSOURCE EXTERNE — les deux moteurs en dépendent pour l'IA
      Fournisseur LLM (Gemini) — distant : hors ligne, no_model
```

## 4. Qui fait foi, selon le régime

| Régime | Qui fait foi | Ce que peut faire le poste | Ce qui se passe à la reprise |
|---|---|---|---|
| **En ligne** (mode A comme mode B) | Supabase (référence), via le VPS | tout (lire, écrire, lancer une mission) | rien à faire : le VPS synchronise (worker) |
| **Hors ligne** (secours local, B seulement) | la **copie du poste** | lire, écrire, consulter la mémoire documentaire ; **pas** planifier ni exécuter (aucun modèle joignable) | les écritures s'empilent dans `sync_outbox` |
| **Retour du réseau** | la référence, **après réconciliation** | pousse la file (`/sync/push`) ; les divergences deviennent des **conflits** | un humain tranche : **aucun écrasement automatique** |

## 5. Ce qui existe déjà / ce qui manque pour que B soit sûr

| Élément | État | Preuve |
|---|---|---|
| Bascule en ligne → local | ✅ présent, **inactif** (`$mode='online'`) | `HORIZON.ps1`, `HORIZON.bat`, `HORIZON-Stop.ps1` |
| Moteur local complet (même code) | ✅ | `backend/.venv`, `backend/data/horizon.db` (496 Ko sur le poste) |
| Écran d'erreur local (jamais de fenêtre vide) | ✅ | `desktop/desktop-error.html` |
| File d'écritures locale | ✅ | `sync_outbox`, `sync_conflicts`, `sync_state` |
| Référence distante opérationnelle | ✅ | `mode=hybrid_remote_first`, `synced=11`, worker actif |
| **Raccordement du poste à la référence** | ❌ **absent** | le `.env` du poste ne contient que le flux MAYELA (lecture seule) : `HORIZON_MAYELA_SUPABASE_*`. Ni `HORIZON_SUPABASE_URL`, ni `HORIZON_SUPABASE_KEY` ⇒ sans ça, `mode` vaudrait `local_cache_only` et les écritures du poste resteraient dans la file |
| Résolution des conflits | 🟡 humaine uniquement | **5 conflits** en attente (relevé du 2026-01-12) |
| `pull` qui écrit en local | ❌ non implémenté (limite assumée) | `OFFLINE_FIRST_ARCHITECTURE.md` §9 : « le `pull` consigne les divergences mais n'écrit pas les données distantes en local » |
| IA hors ligne | ❌ impossible par nature | Gemini est distant : hors ligne, CORE ne peut pas planifier (`no_model` / erreur réseau) |

## 6. Les quatre arbitrages à trancher (décisions produit, pas techniques)

1. **Un seul écrivain à la référence, ou deux ?** Aujourd'hui le VPS *et* un poste
   pourraient pousser vers Supabase. Le plus sûr : **le poste ne parle jamais à
   Supabase** — il parle au VPS (même API), le VPS reste le seul écrivain de la référence.
2. **Qui gagne sur un conflit ?** La doctrine actuelle — *jamais d'écrasement, un humain
   tranche* — tient, mais elle demande une file de conflits réellement traitée (5 en attente).
3. **Que peut faire le poste hors ligne ?** Proposition cohérente avec l'existant :
   **lire, écrire, consulter** — jamais **planifier** ni **exécuter** une mission (sans modèle).
4. **La copie du poste est-elle une copie ou un silo ?** Si elle n'est pas raccordée
   (point 5 du tableau), c'est un silo : au retour du réseau, il faut une reprise
   explicite, sinon les deux histoires divergent définitivement.

## 7. Preuves relevées

| Relevé | Commande | Résultat |
|---|---|---|
| Mode et références | `GET /api/v1/sync/status` | `hybrid_remote_first` · `primary=supabase` · `secondary=sqlite` · `worker_active=true` · `synced=11` · `conflicts=5` |
| Choix du système par la direction | `GET /api/v1/core/route` | `selected` → `system-marketing-360` |
| Systèmes enregistrés | `GET /api/v1/orchestrators` | 2 (`MARKETING 360`, `FIRST AGENTIC SYSTEM`), `kind=horizon`, actifs |
| Topologie du déploiement | `GET /api/v1/admin/diagnostics` | interface `/opt/horizon/dist` (`ui_bundled=true`), base `data/horizon.db` (6 548 Ko), version `0.4.0` |
| Déclencheurs du mode | `HORIZON.ps1` | `$mode = 'online'` (A) ; `'hybride'` (B) prévu au même endroit |
| Écran d'erreur local | `desktop/desktop-error.html` | présent |

