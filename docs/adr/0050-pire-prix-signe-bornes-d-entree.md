# ADR 0050 — Pire prix signé : bornes d'entrée en v3 de `RiskDecision` et `OrderCommand` (v1.1)

> **Erratum du 2026-12-23.** Ce texte dit que `RiskDecision` et `OrderCommand` sont en version 2 dans `main`, depuis
> l'ADR 0034. C'est inexact : l'ADR 0034 a fait passer d'autres contrats en version 2, dont `TradeIntent` et
> `ExecutionReport`, mais pas ces deux-là, restés en **version 1**. Partout où ce texte parle d'une ligne, d'une décision
> ou d'une commande « v2 » déjà enregistrée, il faut lire « version 1 ». La règle ne change pas : la version 1 se relit
> toujours, et ni l'émission ni l'envoi ne l'acceptent. Les deux contrats passent directement de la **version 1 à la
> version 3**. Le numéro 2 reste inutilisé dans `main`. Aucune protection, aucun seuil et aucune donnée enregistrée ne
> changent.

**Statut.** Approuvée le 2026-12-21, texte-proprietaire-1135.txt, avec les trois propositions.
Projet de texte de Principal, rédigé le 20/12 à partir de 23:42 UTC. La v1.1 intègre la relecture du
chantier 1 (six remarques). Le texte va ensuite au propriétaire.
- Numéro 0050, attribué à l'atterrissage.
- Rien ne se code avant l'accord écrit du propriétaire sur ce contenu.
- Base lue : `main` 730dad9.
- Sources :
  - conception de référence : `c1-plan-reprise-pire-prix-v1-782dfd3e.md` (chantier 1) ;
  - texte n° 1, approuvé le 14/12 avec 1-a et 1-b : `docs/reports/2026-12-13-projet-adr-prix-limite-signe.md`
    (`3f5c73a4…`) ;
  - décision du propriétaire du 20/12 à 23:01 : « PIRE-PRIX-V3 : préparer l'ADR ». Il demande aussi une correction
    ciblée : distinguer la protection de prix avant l'envoi des garanties du courtier ;
  - projet d'ADR du plan de phase, v2.1 (`principal-projet-adr-plan-de-phase-v2.1-3031e83e.md`), pour la séquence
    commune au point d'envoi.

## Contexte

- Le texte n° 1 a fixé des limites d'entrée signées et une taille prudente.
  - 1-a : un ordre limite d'entrée est refusé tant que `H-XM-LIMIT-FILL` n'est pas démontrée.
  - 1-b : aucune stratégie de marché n'est convertie en ordre limite sans nouvelle version, nouveau backtest et
    nouvelle validation.
- La réalisation du 15/12 (`lot1/prix-limite`) a porté `RiskDecision` et `OrderCommand` en v2 avec des bornes. Mais
  `main` a depuis une autre v2 de ces deux contrats (ADR 0034, provenance stricte). La reprise est donc une **v3**.
- Sans bornes signées, une approbation du Risk Engine reste valable quel que soit le prix au moment de l'envoi.

## Décision

1. **Un nouveau modèle `EntryBounds`**, qui porte les bornes de prix d'une entrée, calculées au pire prix par le Risk
   Engine.
2. **`RiskDecision` v3** : `bounds` est exigé pour une approbation d'entrée et interdit pour un refus.
3. **`OrderCommand` v3** : `bounds` est obligatoire pour une entrée et couvert par la signature HMAC. La version du
   contrat entre dans la signature.
4. **Compatibilité : la lecture reste, l'émission refuse.**
   - Les lignes v2 de `RiskDecision` et d'`OrderCommand` restent dans leurs tables en ajout seul. L'audit,
     l'historique et la réconciliation d'une commande `UNKNOWN` après un redémarrage, parfois des jours plus tard,
     doivent toujours pouvoir les lire.
   - Seuls l'émission et l'envoi refusent une v2 : une approbation v2 sans bornes n'est plus émise, et une commande v2
     n'est plus envoyée. Une commande vit 5 minutes au plus, et aucune n'est convertie.
   - Un refus v2 se relit tel quel.
   - `ManagementCommand` est inchangé : aucune sortie ne porte ni ne lit ces bornes.
5. **Séquence au point d'envoi**, commune avec le plan de phase :
   1. réserver le quota du courtier ;
   2. lire le prix, puis contrôler sa fraîcheur et les bornes ;
   3. seulement ensuite, dans une seule transaction : l'inscription « envoyée », le décompte de la phase et la
      consommation du rang, et le refus `PHASE_CEILING` s'il y a lieu ;
   4. envoyer.

   Un refus de prix (tick périmé ou hors bornes) est un **refus local** : la demande n'est pas comptée comme envoyée,
   et le rang n'est pas consommé. Le créneau de quota réservé reste consommé : c'est plus simple et sûr. Le refus est
   inscrit au journal des commandes.
6. **Fraîcheur.** Le contrôle exige un tick frais, dans la limite de fraîcheur du contrôle qui existe déjà. Un tick
   périmé est refusé.
7. **Taille.** La taille est calculée au pire prix borné, au plus petit des trois capitaux (ADR 0021). La marge totale
   reste à 50 % du capital de trading au plus.
8. **Ordre de recette (`ACCEPTANCE_TEST`).** Le volume reste le minimum du symbole, et les bornes sont calculées au
   pire prix pour ce volume.
   - Une borne dépassée refuse l'entrée, jamais ne la réduit sous le minimum.
   - Si, au volume minimal, le risque au pire prix borné dépasse le risque permis par position ou le budget de la
     phase, l'ordre est refusé. Il n'est jamais accepté parce qu'il est un ordre de recette.
9. **Ordres limites d'entrée** : toujours refusés, par 1-a, sans exception codée.
10. **Seuils.** La tolérance de 20 points et la réserve de 0,1 % sur la valeur du pas sont des seuils de contrôle
    provisoires.
    - Ils vivent dans la configuration de contrôle (`config/compliance.yaml`) ou dans le mandat signé, **jamais en
      constante dans le code**. Le choix se fait à la réalisation, et il est soumis.
    - Chaque valeur porte le nom de son hypothèse (`docs/runbook/xm-facts.md`) et sera mesurée en démo. Aucune n'est
      réputée vraie avant la mesure.
    - Un changement suit la règle habituelle : un resserrement s'applique tout de suite, tout le reste passe en revue.

## Ce que le pire prix protège, et ce qu'il ne garantit pas

- **Avant l'envoi**, les bornes signées protègent par rapport au **prix lu**, pas au prix à l'arrivée chez le courtier.
  Aucune entrée ne part si le prix lu, frais, sort des bornes. C'est une protection du système, vérifiée par le code.
- **Résidu nommé** : le marché bouge entre la lecture et l'arrivée de l'ordre chez le courtier. Les bornes ne couvrent
  pas cette latence.
- **Mode d'exécution, hypothèse nommée `H-XM-EXECUTION-MODE`**, lue dans le mode d'exécution du symbole :
  - en exécution instantanée ou sur demande, l'écart (`deviation`) envoyé peut être aligné sur les bornes. Le courtier
    refuse alors au-delà ;
  - en exécution au marché, l'écart est ignoré, et rien ne plafonne le prix d'exécution.
- **À l'exécution, le courtier ne garantit pas ce prix.** Un ordre au marché peut être exécuté à un autre prix
  (glissement), selon la liquidité et la politique d'exécution du courtier.
  - Le glissement d'exécution est une **constatation mesurée en démo**, jamais une garantie.
  - Il est consigné à chaque exécution, en points et **en risque** : le risque réalisé au prix d'exécution, comparé au
    risque prévu, en USD. Une exécution hors bornes signifie que la position a risqué plus que ce que la
    `RiskDecision` avait approuvé.
  - Un glissement hors bornes est un constat à rapporter, pas un refus possible : l'ordre est déjà exécuté.
- **Le stop serveur reste la protection** de chaque position. Il est posé dès l'entrée, relu, et jamais élargi.
- Aucun texte, aucun rapport et aucune interface ne présente les bornes comme un prix garanti.

## Ce que cette ADR ne change pas

- La chaîne `TradeIntent` → Risk Engine → Compliance Engine → `OrderCommand` signée → passerelle.
- Les règles de sortie, les stops et les réductions d'exposition.
- Les règles 1-a et 1-b du texte n° 1.
- Les 300 ordres d'AC1-29 et les fenêtres d'évaluation.

## Réalisation (après l'accord)

Tests d'abord, sur une branche neuve depuis `main`. La branche du 15/12 sert de lecture, jamais de source : pas de
cherry-pick, pas de `git apply` d'anciens diffs, pas de fusion. Deux PR, une à la fois :

1. **Contrats v3 et Risk Engine** (`core/contracts`, `control/risk`, `control/commands.py`, `control_service/judge.py`,
   schémas, types de l'interface, `docs/contracts/README.md`). Les contrats et leur producteur arrivent ensemble :
   une commande v3 sans bornes ne peut pas exister.
2. **Contrôle à l'envoi** (`mt5/` : relecture après le quota, fraîcheur, refus hors bornes, constat d'exécution ;
   `FakeBroker`), avec les tests de panne de `tests/fault`.

Entre les deux PR, la commande porte des bornes signées que la passerelle ne vérifie pas encore. C'est déjà plus strict
qu'aujourd'hui, et la passerelle n'est branchée sur aucun compte.

Les tests existants touchés (contrats v2, chemin du service de contrôle, dispatch) sont soumis à Principal, chacun
avec l'empreinte de son diff, avant leur commit.

## Tests exigés, en échec d'abord

1. Une approbation d'entrée sans `bounds` est refusée par le contrat ; un refus avec `bounds` aussi.
2. Une commande v3 sans `bounds` ne se construit pas. L'émission et l'envoi refusent une commande v2.
3. Les bornes sont couvertes par la signature : les altérer invalide la commande.
4. La taille est au pire prix borné, au plus petit des trois capitaux.
5. Au point d'envoi, une entrée hors bornes ou sur un tick périmé est refusée : rien n'est envoyé, la demande n'est pas
   comptée, le rang n'est pas consommé, et le refus est inscrit.
6. a. Un ordre de recette garde le volume minimal. Une borne dépassée le refuse, sans le réduire.
   b. Au volume minimal, un risque au pire prix borné supérieur au risque permis par position ou au budget de la phase
   refuse l'ordre de recette.
7. Un ordre limite d'entrée est refusé (1-a).
8. Une sortie, un stop ou une réduction d'exposition ne lisent jamais les bornes.
9. a. Le constat d'exécution est un champ nommé (par exemple `observed_slippage_points`, avec le risque réalisé
   comparé au risque prévu, en USD), qui porte son `data_origin`.
   b. Un constat `SIMULATED` (FakeBroker) ne met jamais à jour les hypothèses nommées de `xm-facts` (règle 8).
   c. Garde de formulation : aucune docstring, aucun document et aucune étiquette de l'interface ne présente les
   bornes comme un « prix garanti », ni comme « garanti ».
10. Une commande v2 enregistrée se relit toujours pour la réconciliation, et une issue peut encore être consignée pour
    elle.
11. Les seuils provisoires sont lus dans la configuration ou le mandat. Aucune constante de seuil n'existe dans le code.

## Conséquences

- Les contrats figés `RiskDecision` et `OrderCommand` passent en v3, avec un nouveau modèle `EntryBounds` et l'export
  des schémas.
- L'interface régénère ses types (`npm run contracts:gen`), puis passe `contracts:check` et `check`.
- Une hypothèse nommée de plus dans `xm-facts` : `H-XM-EXECUTION-MODE`.
- Le pire prix est une des preuves exigées avant le premier ordre technique sur R (P4).

## Alternatives écartées

- **Un champ facultatif en v2.** Une approbation sans bornes resterait valable, ce qui affaiblirait la garantie.
- **Reprendre la branche du 15/12 par fusion ou cherry-pick.** Elle a 839 commits de retard, et `main` a changé (ADR
  0045, `entry_gate.py`, `control_service`, journal durable).
- **Refuser aussi la lecture des v2.** La réconciliation d'une commande `UNKNOWN` ancienne deviendrait impossible.

## Questions au propriétaire

1. Accord pour cette ADR : v3 de `RiskDecision` et `OrderCommand`, avec `EntryBounds`.
2. Les valeurs de 20 points et 0,1 % restent provisoires, dans la configuration ou le mandat, et seront mesurées en
   démo.
3. Rang de la reprise dans l'ordre des jetons. Proposition du chantier 1 et de moi : après PR-A et PR-B (le refus au
   point d'envoi s'inscrit au journal durable des commandes), et avant le premier ordre sur R.

Aucun secret, mot de passe, clé, jeton, login, numéro de compte, serveur, solde ni chemin du coffre dans ce texte.
