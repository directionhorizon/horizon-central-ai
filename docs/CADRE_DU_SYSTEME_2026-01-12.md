# Cadre du système (spec + soul) rendu opérant — 2026-01-12

## Le problème résolu

`spec.md` et `soul.md` (ceux de MARKETING 360, comme ceux déposés par l'assistant
d'enregistrement) étaient créés et stockés, mais **lus par aucun code au moment
d'exécuter une mission** : le soul ne changeait donc rien au comportement réel.
Le cadre est désormais lu dans la mémoire documentaire et injecté dans les prompts
d'exécution.

## La chaîne, telle qu'elle est

1. **Mémoire documentaire** — un document de cadre porte le tag `spec` ou `soul`
   **et** le tag `system:<identifiant du système>`. L'assistant d'enregistrement
   écrit `spec,system:<id>` et `soul,system:<id>`.
2. `repositories/documents.list_for_system(db, system_id)` — documents actifs dont
   les tags contiennent `system:<id>`.
3. `native_engine.system_frame(db, system_id)` — assemble deux blocs :
   `SPÉCIFICATION DU SYSTÈME …` (borné à 2 000 caractères) et
   `SOUL DU SYSTÈME — RÈGLES NON NÉGOCIABLES : …` (borné à 1 200 caractères).
   **Sans document : chaîne vide — aucune règle n'est inventée.**
4. **Injection, à chaque mission :**

   | Où | Fichier | Effet |
   |---|---|---|
   | Planificateur (découpage + routage) | `orchestrator_engine.plan_steps` | ne planifie pas ce que le soul interdit |
   | Agent d'étape (exécution) | `native_engine._build_system_prompt` | cadre placé **avant** les compétences |
   | Consolidation finale | `orchestrator_engine.consolidate` | la synthèse finale respecte le cadre |

## Coût et limites — à connaître

- Bornes : 2 000 + 1 200 caractères (≈ 900 jetons), ajoutés à chaque appel d'agent.
- Les documents sont relus à chaque mission (une requête SQL) : **modifier un
  `soul.md` change l'exécution suivante, sans redéploiement**.
- Un cadre est un texte : HORIZON ne vérifie pas la conformité de la sortie au soul
  mot à mot. Il la rend contraignante côté prompt — ce n'est pas une garantie formelle.

## Preuves

- `backend/tests/test_system_frame.py` : 5 tests, fournisseur simulé (aucun appel
  réseau), dont un test de bout en bout vérifiant que le planificateur, chaque agent
  d'étape **et** la consolidation reçoivent bien le cadre ; plus les cas
  « sans document », « sans spec », « cadre borné », « identifiant inconnu ».
- Suite complète : **186 tests passent**.

## Topologie réelle (relevée par l'API en ligne, `GET /api/v1/admin/diagnostics`)

- moteur et interface servis par le **même processus** ; racine de déploiement `/opt/horizon` ;
- interface bâtie dans `/opt/horizon/dist` (`ui_bundled = true`) ;
- base : `data/horizon.db` (chemin **relatif**, 6 548 Ko au 2026-01-12), résolu depuis
  le répertoire de travail du service systemd (`HORIZON_DATABASE_PATH` n'étant pas
  défini en ligne).
