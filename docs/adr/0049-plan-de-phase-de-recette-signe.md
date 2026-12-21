# ADR 0049 — Plan de phase de recette signé : plafonds de demandes et budget de perte par phase (v2.1)

**Statut.** Approuvée le 2026-12-21, texte-proprietaire-1135.txt, avec les trois propositions.
Projet de texte de Principal, rédigé le 20/12 à partir de 23:39 UTC. La v2 intègre la relecture du
chantier 1 (remarques R1 à R7) et celle du chantier 6 (`c6-relecture-adr-plan-de-phase-v1`, remarques R-A à R-E). La
v2.1 ajoute les trois précisions du chantier 1 sur la v2 (rang consommé, appariement d'un rang, limite du budget). Le
texte va ensuite au propriétaire.
- Numéro 0049, attribué à l'atterrissage.
- Rien ne se code avant l'accord écrit du propriétaire sur ce contenu.
- Base lue : `main` 730dad9.
- Sources :
  - conception de référence : `c1-compteurs-plafonds-demandes-v1-d07952e9.md` (chantier 1) ;
  - protocole de recette 1.11 v4 (`c6-protocole-recette-1.11-v4-2c221e52.md`, § 6 et § 7.1) ;
  - projet R1, révision 3.2 (`principal-projet-mandat-recette-r1-v3.2-b1e1fb53.md`).

## Contexte

- Le protocole de recette exige des plafonds signés d'avance :
  - phase 1 : au plus 30 demandes de trading au total, 18 tentatives d'ouverture, 12 ouvertures et 25 ordres de
    recette ;
  - phase 2 : au plus 1 000 demandes et 450 tentatives, **en cumul de la campagne**.
- Un plafond atteint arrête la phase pour de bon, et une limite ne se relève jamais en cours de phase.
- Sur `main`, rien ne porte ces plafonds.
  - `Mandate` (contrat figé) a `max_trades_per_day`, `max_positions` et un `LossBudget` global, sans notion de phase.
  - `max_trades_per_day` compte des ouvertures, pas des demandes.
  - Le budget durable du courtier (migration 0007) est une fenêtre glissante d'une heure au plus, purgée après la
    rétention : il protège contre les rafales, pas contre un cumul.
- Le `loss_budget` du mandat ne distingue pas les phases.

## Décision

1. **Un nouveau document signé, le plan de phase de recette**, distinct du mandat et rattaché à lui par
   (`mandate_id`, `version`).
   - C'est un nouveau type de document dans `SignedEnvelope` (`SignedDocumentType`, contrat figé), comme l'ADR 0046
     l'a fait pour `CalendarVerification`. Il faut donc une montée de version de l'enveloppe, un nouveau contrat et
     l'export des schémas.
   - Le plan porte :
     - `campaign_id` et `phase_id`, et le compte de recette ;
     - `valid_from` et `valid_until`, en UTC à fuseau explicite ;
     - les plafonds, chacun avec sa **portée**, `PHASE` ou `CAMPAIGN` : demandes de trading, tentatives d'ouverture,
       ouvertures, ordres de recette ;
     - la **réserve de fermeture**, si le propriétaire retient l'option du point 4 ;
     - **la liste des rangs** : pour chacun, le symbole, le sens, le type, la taille minimale, le stop, la fenêtre
       d'envoi signée (début et fin en UTC) et le résultat attendu ;
     - le budget de perte **de la phase**, coûts compris, et le budget de la campagne ;
     - `max_positions` = 1 ;
     - la durée maximale, nommée par son unité, celle qui fait foi : 3 jours de trading pour la phase 1
       (`*_trading_days`), 14 jours calendaires pour la campagne (`*_calendar_days`).
2. **Règles du document.**
   - Une nouvelle version ne peut que resserrer. Un plafond n'est jamais relevé dans la même phase.
   - Un plan absent, expiré, mal signé ou rattaché à un autre mandat refuse toute **entrée** de recette.
   - Le budget de la phase ne dépasse jamais le `loss_budget.total_usd` du mandat rattaché. C'est vérifié à
     l'enregistrement du plan, avec la version du mandat, puis **à chaque usage**, parce qu'une version plus récente
     du mandat peut abaisser son budget.
   - Si le `loss_budget.total_usd` du mandat est nul (permis en démo), le plan est refusé. Le mandat de recette R1
     porte donc un total.
   - **Aucun ordre hors plan.** Une entrée de recette n'est admise que sur un rang du plan qui n'a pas encore été
     consommé. Le rang est consommé dans la même transaction que l'inscription « envoyée ». Un rang ne part qu'une
     fois, et une intention qui ne correspond à aucun rang est refusée.
     - **Appariement** : l'intention doit égaler le rang sur le symbole, le sens, le type et le stop. Sa taille doit
       être égale au minimum du symbole. Elle est émise dans la fenêtre d'envoi signée du rang. Hors de la fenêtre,
       elle est refusée. Aucun seuil de temps n'est fixé par le code : la fenêtre est signée dans le plan.
     - **Un rang consommé n'est jamais libéré**, même si la réconciliation prouve ensuite que son ordre n'est pas
       parti. C'est le sens prudent. Rejouer un rang demande une nouvelle phase, sous un nouveau plan signé, puisqu'une
       version du même plan ne peut que resserrer.
   - **Aucun plan de la même campagne ne lève l'arrêt d'une campagne.** Les plafonds et le budget de portée
     `CAMPAIGN` se comptent sur tous les plans du même `campaign_id`.
3. **Comptage depuis la base, au point d'envoi, par étiquette.**
   - Une demande compte dès qu'elle est inscrite au **journal des commandes** comme envoyée, avant l'appel au
     terminal, quelle que soit son issue : exécutée, refusée par le courtier ou `UNKNOWN`. Une issue inconnue compte,
     puisqu'elle a pu partir.
   - À l'inscription, chaque ligne reçoit l'étiquette (`campaign_id`, `phase_id`, SHA-256 de l'enveloppe du plan).
     Le compte se fait **par étiquette**, jamais par fenêtre de temps : il ne dépend ni des horloges ni du
     chevauchement de deux versions.
   - Un plafond de portée `CAMPAIGN` relit le total de toutes les phases de la campagne.
   - Une demande refusée localement n'est pas envoyée et ne compte pas. Les sorties faites par le courtier (stop ou
     objectif atteint) ne sont pas des demandes.
   - **Un fait générateur par plafond.**
     - Demandes et tentatives d'ouverture : au point d'envoi.
     - Ouvertures : à l'exécution constatée.
     - Ordres de recette : constatés et rapprochés.
     - Au point d'envoi, les ouvertures et les ordres de recette se comptent au pire, en y ajoutant les issues
       inconnues.
   - **Budget de perte de la phase.**
     - La perte de la phase se calcule depuis la base, coûts compris (spread, commission et swap, comme dans la règle
       du mandat) : le réalisé, plus la perte au stop de la position ouverte (règle T1).
     - Une entrée qui ferait dépasser ce budget est refusée.
     - Le budget atteint pose `PHASE_CEILING`. Les sorties restent libres.
     - **Limite écrite** : un stop n'est pas garanti (écart d'ouverture, glissement). La perte réalisée peut donc
       dépasser la perte calculée. Le budget arrête les entrées nouvelles, mais il ne peut pas plafonner une perte
       déjà en cours.
   - Aucun compteur en mémoire, aucune table de compteurs à part.
4. **Ce qui est refusé, et ce qui est seulement compté.**
   - **Jamais refusé, toujours compté** : une fermeture, une réduction partielle, un déplacement protecteur du stop
     (un stop ne s'élargit jamais), la suppression d'un ordre en attente.
   - **Refusé au plafond** : une tentative d'ouverture, et toute modification qui ne réduit pas l'exposition.
   - **Option proposée au propriétaire (question 3)** : refuser une entrée quand le total + 1 + la réserve dépasse le
     plafond. La réserve est le nombre de demandes de fermeture qu'une position ouverte peut demander ; avec
     `max_positions` = 1, c'est un petit nombre fixe, signé dans le plan. Un dépassement n'arrive alors que sur des
     reprises, et il est déclaré.
   - Une fermeture qui dépasse le plafond part quand même, et l'arrêt de la phase est déclaré au rapport.
5. **Où le refus se fait.**
   - **Le refus qui fait foi est au point d'envoi**, dans la passerelle. Il se fait dans la même transaction que
     l'inscription « envoyée » et la réservation du budget du courtier : si la règle du point 4 refuse, rien n'est
     inscrit ni envoyé.
   - Un verrou consultatif par compte de recette empêche deux envois concurrents de passer ensemble sous le plafond.
     Comme pour le journal des sorties, aucune temporisation SQL ne borne la durée de tenue de ce verrou. C'est une
     limite écrite.
   - Un refus anticipé au Compliance Engine, sur le même total, évite de signer une commande qui ne pourra pas
     partir. Ce n'est qu'une commodité.
6. **Plafond atteint : `PHASE_CEILING`.**
   - C'est un blocage durable des **entrées seulement**, au sens de `PAUSE_ENTRIES` : il ne bloque jamais une
     fermeture, un stop ni une réduction d'exposition.
   - Il vit dans une table durable dédiée, en ajout seul, portée par (compte, `campaign_id`, `phase_id`). Il est posé
     dans la même transaction que le refus. `EntryGate` et la passerelle le lisent.
   - Ce n'est **pas** une nouvelle valeur de `KillSwitchOrigin`, énumération figée. Ce n'est pas non plus un genre de
     `tia.durable_blocks` (0015), qui est lié aux séquences des lectures et dont aucun blocage ne se lève.
   - Il arrête la phase pour de bon. Comme il est porté par la phase, une **nouvelle** phase, sous un nouveau plan
     signé, n'en hérite pas. Un plafond de portée `CAMPAIGN` atteint arrête la campagne.
7. **Survie au redémarrage.** Le total se relit en base au démarrage. Les lignes d'une phase et de sa campagne ne sont
   jamais purgées tant que la campagne et son rapport ne sont pas clos.
8. **Arrêts du palier (protocole, § 7.3).** Cette ADR code les plafonds, le budget et les rangs. Les autres arrêts du
   palier restent un contrôle tenu à la main, consigné dans le rapport de séance. C'est une limite écrite. Un arrêt
   qu'on voudrait coder plus tard fera un texte à part.

## Ce que cette ADR ne change pas

- Les débits du Compliance Engine (`config/compliance.yaml`) restent en vigueur. Les plafonds de phase s'y ajoutent et
  ne les dépassent jamais.
- `max_trades_per_day` du mandat reste tenu par le Risk Engine.
- Les 300 ordres d'AC1-29 et les fenêtres d'évaluation sont inchangés. Rien n'accélère les transactions.
- Les résultats de recette portent `XM_DEMO` et `ACCEPTANCE_TEST`. Ils restent hors des fenêtres et de la porte
  statistique (ADR 0009).

## Dépendances

- L'inscription « envoyée » relève du **journal des commandes**, sur PostgreSQL (PR-B), qui vient après S4/S5 (journal
  des sorties, migration 0017). S4/S5 ne compte ici que parce que la commande d'une sortie passe aussi par le point
  d'envoi.
- Le mandat R1 se signe avant le chargement du gardien sur R. Le plan de la phase 1 se signe après la phase 0 close, à
  son propre SHA, avec revérification de R1 à ce SHA (projet R1, révision 3.2, § 0).

## Tests exigés, en échec d'abord (après l'accord)

1. Le plafond refuse l'ouverture `n + 1`, et rien n'est inscrit ni envoyé.
2. Une issue `UNKNOWN` et un refus du courtier comptent ; un refus local ne compte pas.
3. Deux envois concurrents au plafond moins un : un seul passe (PostgreSQL, en CI).
4. Après un redémarrage au milieu d'une phase : même total, même refus.
5. Une purge du budget du courtier ne change pas le total.
6. Un plan de version plus récente qui relève un plafond est refusé.
7. `PHASE_CEILING` ne bloque ni une fermeture, ni une réduction partielle, ni un déplacement protecteur du stop, ni la
   suppression d'un ordre en attente.
8. Un plan absent, expiré, mal signé ou rattaché à un autre mandat refuse toute entrée de recette.
9. a. À l'enregistrement : un plan dont le budget dépasse celui du mandat rattaché est refusé, et un mandat sans total
   rend tout plan refusé.
   b. À l'usage : après une version du mandat qui abaisse son budget sous celui de la phase, les entrées sont refusées.
10. La phase 2 refuse à 1 000 demandes **en comptant celles de la phase 1** (portée `CAMPAIGN`).
11. Le compte suit l'étiquette, pas l'heure : deux versions du plan qui se chevauchent ne comptent pas deux fois.
12. Une nouvelle phase n'hérite pas du `PHASE_CEILING` de la précédente ; un plafond `CAMPAIGN` atteint arrête aussi
    la suivante.
13. Si l'option de réserve est retenue : une entrée est refusée quand le total + 1 + la réserve dépasse le plafond.
14. Une intention qui ne correspond à aucun rang du plan est refusée, et rien n'est inscrit.
15. Un rang déjà consommé est refusé, y compris après un redémarrage.
16. Un nouveau plan de la même campagne ne remet pas à zéro le cumul de la campagne et ne lève pas son arrêt.
17. Une entrée qui ferait dépasser le budget de la phase (réalisé + perte au stop) est refusée. Le budget atteint pose
    `PHASE_CEILING`, et une sortie part toujours.
18. Une ouverture à l'issue inconnue compte, au point d'envoi, dans le plafond des ouvertures.
19. Un rang dont l'ordre est `UNKNOWN`, puis réconcilié comme non envoyé, reste consommé.
20. Une intention qui diffère du rang sur un seul champ (symbole, sens, type, stop, taille), ou qui arrive hors de la
    fenêtre d'envoi signée, est refusée.

## Conséquences

- Un nouveau type de document signé, une montée de version de `SignedEnvelope`, l'export des schémas et des types de
  l'interface.
- **Une migration, certaine** : les colonnes d'étiquette du journal des commandes, et la table de `PHASE_CEILING`.
  - Le registre des plans peut réutiliser le registre chaîné des documents (`tia.document_registry`, qui garde le type
    de document avec l'enveloppe), comme le mandat, sans table propre. C'est à vérifier au moment de la réalisation,
    sur les flux PostgreSQL.
  - La migration prend son numéro à l'atterrissage, après 0017 et après une éventuelle migration de PR-B, avec son
    propre accord du propriétaire pour la publication.
  - Rien n'est appliqué à une base persistante.
- Chaque phase demande une signature du propriétaire : c'est voulu.

## Alternatives écartées

- **Un champ facultatif dans `Mandate`.** Le mandat est figé, et ces plafonds changent à chaque phase. Il faudrait
  re-signer le mandat, et attendre son délai pour tout ce qui n'est pas un resserrement, à chaque palier.
- **Le budget durable du courtier (0007).** Sa fenêtre est d'une heure au plus, et ses lignes sont purgées.
- **Un compteur en mémoire ou dans une table à part.** Il serait perdu au redémarrage, ou pourrait diverger du
  journal.
- **Un compte par fenêtre de temps.** Il dépendrait des horloges et des chevauchements de versions.
- **`PHASE_CEILING` comme origine de l'arrêt d'urgence.** Ce serait un changement d'énumération figée, et l'arrêt
  d'urgence n'a pas cette portée par phase.

## Questions au propriétaire

1. Accord pour un nouveau document signé « plan de phase de recette », avec cette ADR et une montée de version de
   l'enveloppe.
2. Une fermeture ou un stop au-delà du plafond part quand même, et l'arrêt est déclaré. C'est la recommandation du
   chantier 1 et la mienne.
3. La réserve de fermeture, recommandée par le chantier 1 et par moi : une entrée est refusée quand le total + 1 + la
   réserve dépasse le plafond, pour que les fermetures restent normalement sous la limite.

Aucun secret, mot de passe, clé, jeton, login, numéro de compte, serveur, solde ni chemin du coffre dans ce texte.
