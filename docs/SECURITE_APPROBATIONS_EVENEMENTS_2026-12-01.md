# Sécurité, approbations et événements — 2026-12-01

Document **en langage simple** : ce qui a été ajouté à HORIZON, ce que ça change
concrètement, ce qui est prouvé, et ce qui reste.

## 1. Un seul point de contrôle avant toute exécution d'outil

Avant, chaque outil pouvait être exécuté par plusieurs chemins, dont deux qui ne
vérifiaient rien (une tâche planifiée, et les exécutions internes).
Maintenant, **tout passe par un contrôle unique** (`tool_runtime.run_tool` →
`tool_policy`), qui vérifie :

- l'outil existe, est **branché** et **non désactivé** ;
- **qui** demande : un agent (identifié, actif, et à qui l'outil est **attribué**)
  ou une **autorité humaine** ;
- **sans identité, rien ne s'exécute** (aucun contournement possible) ;
- le **niveau de risque** est un élément d'analyse, jamais un refus automatique :
  un administrateur n'est **jamais** bloqué pour cette seule raison.

Chaque refus est écrit dans le **journal d'opérations** (`tool.denied`) avec le
motif, l'appelant et l'origine — jamais avec des données sensibles.

## 2. Approbation humaine quand une autorité est requise

Pour une action **à risque élevé** demandée par un **agent**, HORIZON ne refuse plus
sèchement : une **demande d'approbation** peut être ouverte, puis **accordée ou
refusée** par un responsable.

Garanties réelles :

- l'approbation est liée à **l'action exacte** (outil + paramètres + agent) ;
- elle sert **une seule fois** ;
- elle **expire** (15 min par défaut, réglable) ;
- **l'auto-approbation est interdite** (le demandeur ne peut pas décider) ;
- après refus ou expiration, **aucune exécution** n'est possible ;
- **l'approbation ne contourne pas** le point de contrôle : l'agent doit toujours
  disposer de l'outil.

Pendant l'attente, la mission passe en **pause** et reprend après accord.
Tout est tracé : demandeur, décideur, date, motif.

## 3. Événements lisibles par la direction (HORIZON CORE)

Chaque étape émet un **événement** : `mission.started`, `step.started`,
`step.completed`, `step.failed`, `step.cancelled`, `mission.completed`,
`approval.requested/granted/rejected/expired`.

- identifiant **stable** (un même fait n'est jamais écrit deux fois) ;
- corrélation mission / système / étape / agent + horodatage + preuve ;
- l'émission **ne bloque jamais** une exécution ;
- les **statuts** de mission et d'étape restent la seule source de vérité.

Consultation : `GET /api/v1/events?mission_id=…`

## 4. Plafonds d'exécution

Par système, dans sa configuration : `max_steps` (2-12), `max_tokens`,
`max_duration_s` (0 = illimité). Quand un plafond est atteint, l'exécution
**s'arrête proprement** : les étapes restantes sont marquées `skipped`, un événement
`step.cancelled` porte le motif, et le motif exact (`plafond de tokens atteint (N)`)
est conservé dans l'exécution.

La mission est alors **mise en pause**. Un statut de mission dédié « plafond
atteint » nécessiterait une **migration** (contrainte `CHECK` de la base) : décision
non prise à ce jour.

## 5. Comptage de la consommation

Tous les appels au modèle sont désormais **comptés** : planification + une exécution
par étape + consolidation. La planification était auparavant **hors comptage**.

## 6. Preuves

| Preuve | Résultat |
|---|---|
| Suite de tests automatisés | **161 passed**, aucune régression |
| Dont sécurité des outils | 12 tests |
| Dont approbations | 10 tests |
| Dont événements | 6 tests |
| Dont plafonds | 2 tests |
| Dont rejeu de référence permanent | 1 test |
| Mission réelle en production | `b3c6fe17` : `completed`, **5 étapes / 5 agents**, 6 exécutions, **12 événements** réels |
| CI | workflow `Tests` ajouté (pytest + compilation) |

## 7. Ce qui reste à faire

1. **Boucle d'appel d'outils pendant une mission** : aujourd'hui les agents
   raisonnent, mais n'invoquent pas encore eux-mêmes les outils au fil des étapes.
2. Statut de mission dédié « plafond atteint » (migration à décider).
3. Reprise assistée après plafond ou approbation refusée.
4. Notification de la direction (push) : HORIZON CORE **lit** les événements, il n'est
   pas encore notifié automatiquement.
