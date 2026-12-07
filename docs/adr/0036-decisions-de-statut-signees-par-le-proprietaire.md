# ADR 0036 — Décisions de statut des stratégies signées par le propriétaire

Statut : **acceptée** le 2026-12-07. Le propriétaire a demandé cette signature et en a fixé les exigences (message de
coordination du 2026-12-07, § 2) ; la forme du document est proposée par la session de coordination et figée à la
fusion de sa PR. Mécanisme validé par le propriétaire le 2026-12-07 ; précisions du même jour aux points 6 à 8
(vérification cryptographique par les consommateurs, durées, portée) et au point 9 (intégrité dégradée).

Complète les ADR 0006 (démo et réel), 0009 (porte statistique), 0023 (documents signés), 0026 (double verrou du réel),
0034 (provenance) et 0035 (contrats du laboratoire).

## Contexte

Le journal des statuts (`StrategyStatusChange`, ADR 0035) réserve au propriétaire l'admission en démo, la
qualification offensive et la suspension (`decided_by = "OWNER"`). Rien ne prouve pourtant qu'un changement marqué
`OWNER` vient du propriétaire : le champ est déclaratif. Le chantier 2 a demandé une signature avant d'écrire le
registre des statuts (jalon 2.2).

Le propriétaire exige que la signature couvre :
- la décision ;
- la stratégie et sa version exacte, ainsi que son empreinte ;
- sa période de validité ;
- les informations nécessaires à la protection contre le rejeu.

Il exige aussi qu'une autorisation de démo ne constitue jamais une autorisation de trading réel.

`StrategyStatusChange` est figé (v1) et ne porte ni empreinte de spécification, ni fenêtre de validité, ni élément
anti-rejeu. Le signer tel quel ne répondrait pas aux exigences.

## Décision

1. **Nouveau document signé `StrategyStatusDecision`** (`core/contracts/documents.py`, version 1), transporté dans une
   `SignedEnvelope` et signé par une clé `owner-*`. La clé de la porte ne peut pas le signer (table des rôles). Il
   porte :
   - la décision : `from_status` et `to_status`, `reason`, `evidence_experiment_ids`, et `certificate_ref` pour une
     qualification offensive ;
   - la stratégie : `strategy_id`, la `version` exacte et `strategy_spec_sha256`, l'empreinte de la `StrategySpec`
     visée telle qu'elle est enregistrée au registre du laboratoire (`payload_sha256` de `lab.strategies`, forme
     canonique du registre, qui admet les flottants finis ; le noyau les refuse) ; la base vérifie l'égalité à
     l'enregistrement ;
   - la validité : `valid_from` et `valid_until`, une fenêtre d'enregistrement de 7 jours au plus. Elle commence au
     plus tôt à l'émission. Elle ne fixe pas la durée du statut, qui vaut jusqu'au changement suivant du journal ;
   - l'anti-rejeu :
     - `decision_id`, consommé une seule fois par le registre des statuts (contrainte d'unicité, jalon 2.2) ;
     - `previous_change_id`, la tête du journal de cette version au moment de la décision : après tout autre
       changement, la décision ne s'applique plus ;
     - la signature couvre en outre le type, la version du document et la clé (ADR 0023) ;
   - la portée : `scope = "DEMO"`, seule valeur admise.
2. **Les règles de transition sont celles du journal.** Une décision qui ne pourrait pas être enregistrée comme
   `StrategyStatusChange` est refusée dès sa construction : par exemple, `OFFENSIVE_QUALIFIED` sans certificat ou hors
   de `DEMO_ADMITTED`, une admission sans expériences, ou une transition depuis `RETIRED`.
3. **Enregistrement.** Tout `StrategyStatusChange` décidé par le propriétaire est enregistré avec l'enveloppe vérifiée
   de sa décision (`open_envelope`), dont l'empreinte est conservée. `status_change_refusals` refuse le changement
   s'il n'est pas exactement celui que la décision autorise, ou dans l'un des cas suivants :
   - la spécification enregistrée diffère de l'empreinte signée ;
   - la tête du journal a bougé ;
   - la date de décision ou l'heure d'enregistrement, mesurée par l'horloge du service, sort de la fenêtre.
4. **Démo seulement.** Une décision de statut n'est jamais une autorisation de trading réel. Le réel exige ses propres
   documents et verrous, que ce document ne remplace ni n'allège :
   - mandat réel signé ;
   - certificat de la porte statistique signé par la clé de la porte (ADR 0009) ;
   - budget global de perte ;
   - document de déverrouillage, inutilisable tant que `REAL_TRADING_AVAILABLE` est faux (ADR 0006 et 0026).

   `OFFENSIVE_QUALIFIED` cite le certificat de la porte et ne le remplace pas. Le document ne nomme aucun compte.
5. **Enveloppe en version 2.** `SignedEnvelope` admet ce sixième type de document. Son format signé ne change pas
   (`envelope_version` reste 1) : toute enveloppe existante reste valide et vérifiable telle quelle (ADR 0034 §7).
6. **Vérification cryptographique par chaque consommateur.** La base ne peut pas vérifier une signature Ed25519 :
   elle contrôle la présence de l'enveloppe, sa structure, la concordance avec le changement, l'empreinte de la
   spécification, la fenêtre et l'unicité de `decision_id`. Une enveloppe bien formée mais mal signée passerait ces
   contrôles. Donc :
   - **à l'écriture**, le seul chemin d'enregistrement d'une décision du propriétaire (commande d'administration,
     rôle `tia_ops`) appelle `open_envelope(envelope, StrategyStatusDecision, clés owner)` **avant** toute écriture,
     puis `status_change_refusals`, et enregistre l'enveloppe telle quelle avec son empreinte ;
   - **à la lecture**, tout consommateur qui fonde une action sur un statut décidé par le propriétaire (Risk Engine,
     agent, laboratoire, interface quand elle l'affiche comme acquis) revérifie l'enveloppe stockée par
     `open_envelope`, recalcule son empreinte, et traite une ligne dont la vérification échoue comme **inexistante**
     (le statut retombe au dernier changement vérifié), avec une alerte critique ;
   - les clés acceptées sont les clés publiques `owner-*` de `config/keys`, jamais une clé fournie par la ligne
     lue ;
   - tests obligatoires : une enveloppe structurellement valide mais à signature invalide, signée par une clé
     inconnue, ou par une clé `gate-*`, est acceptée par la base (preuve de la limite) et **refusée** par le chemin
     d'écriture comme par le lecteur.
7. **Deux durées distinctes** (ADR 0020 : les durées sont indépendantes) :
   - la **fenêtre de validité du document** (`valid_from`, `valid_until`, 7 jours au plus) borne seulement le
     moment où la décision peut être **enregistrée** ; une décision non enregistrée à temps est caduque ; une
     décision enregistrée ne devient pas caduque quand sa fenêtre se ferme ;
   - la **durée de l'autorisation accordée** est celle du statut dans le journal : il vaut jusqu'au changement
     suivant (suspension, retrait, nouvelle décision). Sa remise en cause périodique relève des fenêtres
     d'évaluation (`config/control/evaluation_windows.yaml`), en jours de trading ou en trades, jamais d'une
     échéance de document ;
   - pour `OFFENSIVE_QUALIFIED`, l'effet sur le risque dépend en plus du certificat de la porte, valable 90 jours au
     plus (`MAX_CERTIFICATE_VALIDITY`) : un certificat expiré retire l'effet du statut sans réécrire le journal.
8. **Portée.** Une décision de statut n'est **ni une qualification statistique ni une autorisation de trading
   réel** :
   - le Risk Engine ne croit jamais un statut déclaré (`StrategyRef.declared_status`, ADR 0022 C7) ; pour le
     risque offensif, il exige un `QualificationCertificate` valide signé par la clé de la porte (ADR 0009) ;
   - `OFFENSIVE_QUALIFIED` enregistre l'accord du propriétaire **sur** un certificat existant ; il ne le crée ni ne
     le remplace ;
   - le réel reste soumis à ses propres documents et verrous (point 4).
9. **Intégrité dégradée** (exigence du propriétaire du 2026-12-07). Quand une décision ou une partie de la chaîne
   d'une version de stratégie est invalide (signature, empreinte, concordance, lien avec la tête du journal) :
   - le dernier statut vérifié peut être **affiché à titre informatif**, jamais présenté comme acquis ;
   - il n'autorise **aucune nouvelle prise de risque** : la stratégie concernée passe en état d'intégrité dégradée,
     une alerte critique est émise et le Risk Engine **bloque ses nouvelles entrées** jusqu'à résolution par le
     propriétaire ; les sorties, les réductions de risque et la protection des positions ouvertes restent permises ;
   - la vérification est une fonction unique du noyau (`traderia.core.status_journal`), lue par le laboratoire et
     par le Risk Engine au moyen d'un port de lecture (`StatusJournalPort`) ; son résultat porte un drapeau
     d'intégrité que le Risk Engine traite comme bloquant pour les entrées ;
   - tests obligatoires : une chaîne dont une ligne échoue donne l'état dégradé, l'alerte et le refus d'une entrée,
     tout en laissant passer une sortie.

| Partie | Responsable | Quand |
| --- | --- | --- |
| Contrat, rôle de signature, `status_change_refusals`, tests, schémas | Coordination | PR des contrats v2 |
| Registre des statuts : enveloppe exigée pour `OWNER`, `decision_id` unique, tête du journal sous verrou | Chantier 2 | Jalon 2.2 |
| Chemin d'écriture `tia_ops` avec `open_envelope` avant écriture, lecteur vérifié des statuts, tests de signature invalide (point 6) | Chantier 2 | Avant tout enregistrement d'une décision du propriétaire et avant tout consommateur (au plus tard avec le jalon 1.6) |
| Vérification dans le noyau (`traderia.core.status_journal`), `StatusJournalPort`, drapeau d'intégrité (point 9) | Coordination, relue par le chantier 2 | Avant le jalon 1.6 |
| Lecture des statuts par le Risk Engine : lecteur vérifié seulement, certificat exigé pour le risque offensif, entrées bloquées en intégrité dégradée (point 9) | Chantier 1 | Jalon 1.6 |
| Commande de la CLI du propriétaire qui prépare la décision à signer (sans jamais manipuler la clé privée hors de son poste) | Chantier 1 avec la coordination | Avec la CLI de signature |

## Conséquences

- Un statut « propriétaire » du journal est prouvé par une signature du propriétaire, liée à la spécification exacte
  et non rejouable.
- Changer la spécification après la décision, rejouer une ancienne décision ou l'appliquer hors de sa fenêtre est
  refusé.
- La démo et le réel restent séparés : aucune décision de statut ne lève un verrou du réel.

## Alternatives écartées

- **Signer `StrategyStatusChange` directement** : le contrat figé ne porte ni empreinte, ni fenêtre, ni anti-rejeu ;
  il aurait fallu une version 2 du journal, que le laboratoire écrit aussi pour ses propres décisions.
- **Durée de validité du statut lui-même** (admission qui expire) : change la sémantique du journal figé ; la
  revue périodique d'une stratégie admise relève des fenêtres d'évaluation (`config/control/evaluation_windows.yaml`).
- **Champ « portée réelle » réservé pour plus tard** : une valeur inutilisable aujourd'hui serait une porte
  d'entrée ; la portée réelle, si elle devait exister, passerait par une nouvelle ADR.
