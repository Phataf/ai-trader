# ADR 0040 — Positions opposées dans un même compte (couverture interne)

Statut : **proposée**, texte final du 2026-12-13 (chantier 1), à valider par le propriétaire. Rien ne change dans le code
ni dans `config/compliance.yaml` avant cette validation ; le refus provisoire actuel reste en place, comme décidé le
2026-12-08 (« Conserve le refus provisoire des nouvelles couvertures internes jusqu'au gel de politique »).

Précise la règle absolue 6 et l'ADR 0024 (Compliance Engine).

## Contexte

- En mode couverture, le serveur accepte qu'un compte détienne sur un même symbole une position acheteuse et une
  position vendeuse. Le mode réel du compte A n'est pas encore relevé.
- `config/compliance.yaml` interdit la couverture **entre** comptes (`inter_account_hedging`, clause 67.4). Il ne dit
  rien de la couverture **dans** un même compte.
- Le Compliance Engine la refuse déjà, à titre provisoire (`compliance.same_account_hedging`), par une valeur par
  défaut du code qu'un réglage peut désactiver. La règle actuelle ne regarde que les **positions** : deux ordres en
  attente de sens opposé, ou deux intentions presque simultanées, lui échappent.
- Une position opposée ne réduit pas le risque mesuré : deux stops, deux jambes à gérer, et un résultat figé qui peut
  masquer une perte. Elle permet de « verrouiller » une perte au lieu de la prendre, contre l'esprit de la règle 6.

## Décision

**Refus permanent**, en démo comme en réel, de toute ouverture opposée dans le même compte.

Le propriétaire choisit entre ce refus (option A, recommandée) et une autorisation encadrée par le mandat signé, avec
plafonds et contrôle du risque combiné (option B). L'option B n'est pas recommandée avant le jalon 1.12 : elle demande un
modèle de risque des positions liées et des preuves en démo, et aucune stratégie du cadrage n'en a besoin.

### 1. Invariants

1. Une `TradeIntent` est refusée si le compte a déjà, sur le même symbole et en sens opposé : une position ; un ordre en
   attente ; ou une commande d'ouverture envoyée dont l'issue n'est pas réconciliée (`UNKNOWN` compris).
2. Aucun réglage, mandat ou mode ne désactive la règle.
3. Positions, ordres ou commandes du compte inconnus ou périmés : nouvelle entrée refusée.
4. La règle ne concerne que les ouvertures. Elle ne refuse jamais une fermeture totale ou partielle, un stop
   resserré, une annulation, l'arrêt d'urgence ni une action du gardien.
5. La passerelle (jalon 1.7) refait ce contrôle juste avant l'envoi : deux intentions approuvées au même instant ne
   peuvent pas passer toutes les deux.

### 2. Contrats et versions

| Contrat | Version | Changement |
| --- | --- | --- |
| `RateLimitPolicy` (figé, chargé depuis `config/compliance.yaml`) | 1 → 2 | `same_account_hedging` rejoint les pratiques interdites **obligatoires** ; une configuration qui l'omet est refusée. Aucun champ ajouté ; schéma JSON identique |

`config/compliance.yaml` gagne une ligne dans `forbidden_practices`. La version précédente de ce texte disait qu'aucun
contrat figé ne changeait : c'était inexact, car ce fichier est lu par un contrat figé qui refuse toute clé inconnue.

### 3. Ce que cette ADR ne change pas

- Les limites de débit, le traitement des positions opposées **entre** comptes (avertissement en démo, refus en réel)
  et les autres pratiques interdites.
- `TradeIntent`, `ComplianceDecision` et les commandes : ni forme ni version.
- Les positions opposées qui existeraient déjà (ouvertes à la main, par exemple) : rien ne les ferme ; elles bloquent
  seulement de nouvelles ouvertures opposées sur ce symbole.
- Les comptes en compensation (« netting ») : toujours refusés ; aucun contrat ne s'ouvre à eux.

### 4. Migration

Aucune : la politique n'est ni signée ni enregistrée en base sous cette forme.

## Conséquences

- Code : le réglage `same_account_hedging_refused` et le mot « provisoire » disparaissent ; la garde de la pratique
  rejoint `PRACTICE_GUARDS` ; `ComplianceContext` reçoit les ordres en attente et les commandes non réconciliées.
- Tests : refus face à une position, un ordre en attente et une commande `UNKNOWN` ; ouverture de même sens acceptée par
  cette règle ; données absentes refusées ; aucune action de gestion refusée ; configuration sans la pratique refusée.
- Une stratégie qui veut se retourner doit d'abord fermer, puis attendre la réconciliation avant d'ouvrir dans l'autre
  sens.
- Revenir sur ce choix demande une nouvelle ADR.

## Alternatives écartées

- **Garder la règle provisoire** : une règle de contrôle doit être fixée avant le premier ordre en démo.
- **Avertir seulement en démo** : les mesures de démo doivent refléter ce qui serait permis en réel, sinon la porte
  statistique est faussée.
- **Une clé dédiée dans la configuration** (`same_account_hedging: reject`) : elle ajoute un champ au contrat pour une
  seule valeur permise. La liste des pratiques interdites dit la même chose.
