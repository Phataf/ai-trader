# ADR 0036, amendement 1 — Une admission repose sur des preuves recevables, et le reste

Statut : **approuvée** le 2026-12-24 par le propriétaire, qui a répondu oui aux deux points à confirmer. Texte approuvé (v6)
SHA-256 `efb198be7b0ab946b22d4a96a805865a41fff88ab3525a4bc61fd5d0b515960b` : seules ces lignes de statut ont changé depuis.
Le code suit par étapes ; tant que la migration n'est pas fusionnée, la base ne contrôle pas encore ces règles.
L'ADR 0036 reste en vigueur ; cet amendement ajoute des motifs de refus et n'en retire aucun.

Complète les ADR 0014 (laboratoire isolé), 0034 (provenance) et 0054 (service de contrôle simulé).

## Ce que ce texte apporte

| Exigence du propriétaire (23/12) | v4 | Ce texte |
| --- | --- | --- |
| Résultats simulés, coûts insuffisamment justifiés : aucune admission | règle de coûts sur XM seulement | règle de coûts sur **toute** provenance (§ 1, cas c) |
| Porte 2 effectivement satisfaite avant toute admission | remise à plus tard | exigée, recalculée depuis les valeurs (§ 2) |
| Pas de passage direct de `DRAFT` à `DEMO_ADMITTED` | permis | refusé, détours par `SUSPENDED` et par une candidature retirée compris (§ 3) |
| Preuve invalidée après l'admission | aucun effet | nouvelles entrées bloquées, sorties libres (§ 4) |
| Recherche en simulation non ralentie | non dit | écrit et essayé (§ 5) |

**Erreur de la v4 corrigée.** Elle disait que tous les essais du dépôt admettent depuis `LAB_CANDIDATE`. C'est faux :
`test_the_lab_retires_only_what_never_left_it` construit un passage direct depuis `DRAFT`. Le § 3 en tient compte.
**Oubli de la v4 corrigé.** Rien n'exigeait que les expériences citées portent sur la stratégie admise (cas e).

## Contexte

- Une admission (`DEMO_ADMITTED`) est un acte signé du propriétaire qui cite ses expériences. À l'enregistrement, on
  vérifie la signature, la spécification, la tête du journal et la fenêtre. Rien ne relit les expériences citées ; la
  base exige seulement une affirmation `MARKET`.
- `docs/REFERENCE.md`, § 11.3 et 16 : aucune stratégie n'est activée sans passer les portes. Aucun contrôle ne
  l'applique à cet endroit, et le verdict de la porte 2 n'est enregistré nulle part.
- Le Risk Engine accepte les entrées d'une stratégie `DEMO_ADMITTED` tant que son journal est intègre. Une preuve
  invalidée ensuite ne change rien.
- Aucune commande n'enregistre encore une telle décision : les contrôles doivent exister avant elle.

## Définitions

- **Résultat debout** : il n'est pas `INVALIDATED`, aucun résultat `INVALIDATED` ne le cite et, si c'est un résultat de
  décision (`decides_result_id`), le résultat d'exécution qu'il juge est debout aussi. Si ce dernier est introuvable
  dans la même expérience, ou est lui-même un résultat de décision, le résultat compte pour refuser, jamais pour
  accepter. La recherche s'arrête à un pas.
- **Mené à terme** : `COMPLETED` ou `FUTILE`.
- **Provenances d'une expérience** : `data_origins` de sa spécification **et** de chacun de ses résultats debout.
- **Preuves d'une admission** : les expériences citées par l'admission en vigueur, par la dernière candidature qui la
  précède et, le cas échéant, par la qualification offensive qui la suit.

## Décision

### 1. Expériences citées : cinq refus

Une décision du propriétaire vers `DEMO_ADMITTED` ou `OFFENSIVE_QUALIFIED` est refusée si elle ne cite aucune
expérience, ou si une seule des expériences citées est dans l'un de ces cas :

| Cas | Condition |
| --- | --- |
| a. Simulée | `SIMULATED` figure dans ses provenances |
| b. À coûts déclarés | un résultat debout, même interrompu, contient la clé `costs_basis`, quelle que soit sa valeur |
| c. Coûts ou données non justifiés | un résultat debout mené à terme ne remplit pas les trois conditions ci-dessous |
| d. Sans résultat | aucun résultat debout `COMPLETED` |
| e. Autre stratégie | elle ne porte pas sur la stratégie et la version exactes de la décision |

**Cas c, quelle que soit la provenance.** Les trois conditions sont celles qu'exige déjà une preuve
(`has_evidence_prudence`) :

1. le couple (`execution_prudence`, `execution_costs`) est `VERIFIED` avec `PARTIALLY_DECLARED`, ou `NOT_APPLICABLE`
   avec `MEASURED` ;
2. `server_day_measured` vaut exactement `true` ;
3. `data_quality_resolved` vaut exactement `true`.

Une clé absente, nulle, inconnue ou d'un autre type est un refus lisible, jamais une erreur de programme.

Une seule citation refusée suffit. Le refus nomme l'expérience et le cas, sans montant ni prix. La signature du
propriétaire ne lève pas ce refus : il signe une nouvelle décision qui cite d'autres expériences.

### 2. Porte 2 effectivement satisfaite

Une décision vers `DEMO_ADMITTED` est refusée si aucune des expériences citées ne satisfait la porte 2.

**Conserver la mesure.** Le résultat du backtest porte, dès son enregistrement, une clé `gate2` : version des critères,
région lue, nombre de jours de trading, nombre de trades, gain net réaliste, gain net à spreads majorés,
multiplicateur, gain net des trois tiers. Elle est écrite dans le même résultat que l'exécution, une seule fois, jamais
ajoutée après coup. Les gains y sont **exacts**, en texte décimal, sans arrondi.

**Juger les valeurs, jamais un verdict.** Le contrôle recalcule les cinq critères de la référence (§ 16) :

| Critère | Lu et recoupé |
| --- | --- |
| G1, gain net positif | valeur exacte de `gate2` ; arrondie, elle égale celle du scénario `REALISTIC` du résultat |
| G2, positif à spreads × 1,5 au moins | valeur exacte ; arrondie, elle égale celle du scénario `SPREAD_STRESS` ; même multiplicateur |
| G3, deux tiers positifs sur trois | trois gains exacts, dont la somme égale exactement le gain net réaliste de `gate2` |
| G4, 150 trades au moins | nombre égal à `n_observations` du résultat |
| G5, historique externe ou XM, coûts non déclarés | provenances et cas a et b |
| Précondition de profondeur | région égale à l'exposition enregistrée, finie au 2025-01-01, 520 jours de trading au moins, sans dépasser le nombre de jours du lundi au vendredi de la région |

- **Arrondi :** le scénario garde un gain arrondi (`_money`), la porte calcule sur des valeurs exactes. Les critères se
  jugent sur les valeurs exactes. L'arrondi ne sert qu'à comparer au scénario, avec la même règle que `_money`, en
  Python comme en base.
- **Pas de choix après coup :** tous les résultats d'exécution debout et menés à terme de cette expérience satisfont la
  porte. Un seul qui échoue, ou sans la clé, la rend insatisfaite.
- **Résultats invalidés avant l'admission :** une invalidation peut être honnête, ou écarter une exécution gênante. Le
  propriétaire en juge. Avant sa signature, on lui montre le nombre et le motif des résultats invalidés de chaque
  expérience citée, celles de la candidature comprises. S'il y en a, le motif de sa décision signée porte la ligne
  « résultats invalidés : N ». L'enregistrement est refusé si cette ligne manque ou si N n'est plus le nombre relu.
- Une valeur mal formée est un refus.
- Le motif dit « porte 2 non satisfaite » et ne nomme que G4, G5 ou la profondeur. G1 à G3 diraient le signe d'un gain.
- La porte 2 reste sans test de significativité : une décision statistique `NOT_SUPPORTED` ne la rend pas insatisfaite.
  C'est la candidature (§ 3) qui exige une conclusion favorable.

### 3. Pas de passage direct de `DRAFT` à `DEMO_ADMITTED`

Une décision vers `DEMO_ADMITTED` est refusée si le journal de cette version ne contient pas un passage par
`LAB_CANDIDATE` **qui n'a pas été retiré et dont les preuves tiennent encore**.

- La règle lit le journal entier, pas seulement le statut de départ. Sinon, le détour `DRAFT` → `SUSPENDED` →
  `DEMO_ADMITTED`, que le contrat permet au propriétaire, la contournerait.
- **Une candidature retirée ne compte plus.** Le contrat permet au laboratoire de revenir de `LAB_CANDIDATE` à `DRAFT`. Si
  une ligne vers `DRAFT` suit le dernier passage par `LAB_CANDIDATE`, la décision est refusée : il faut une nouvelle
  candidature.
- Le dernier passage par `LAB_CANDIDATE` est jugé de nouveau avec les règles de candidature existantes
  (`candidate_refusals`) : confirmation préenregistrée sur segment scellé, conclusion favorable, coûts et données
  justifiés, même stratégie, aucune donnée simulée. Aujourd'hui, seul le service de la bibliothèque les applique : une
  écriture directe, ou une décision signée vers `LAB_CANDIDATE`, les évite.
- La reprise après suspension est soumise aux mêmes règles, porte 2 comprise.
- `OFFENSIVE_QUALIFIED` part toujours de `DEMO_ADMITTED` : elle est refusée si l'admission en vigueur est bloquée (§ 4).

### 4. Preuve invalidée après l'admission : nouvelles entrées bloquées

À chaque lecture d'un statut `DEMO_ADMITTED` ou `OFFENSIVE_QUALIFIED`, les règles des § 1 à 3 sont rejouées sur les
preuves de l'admission. Le statut est rendu **bloqué pour les entrées** dès que :

- l'une de ces règles refuse aujourd'hui ce qu'elle avait accepté ; ou
- depuis l'enregistrement de l'admission, un résultat d'une de ces expériences a été invalidé ; ou
- depuis cet enregistrement, une de ces expériences a reçu un résultat des cas a, b ou c, ou qui échoue à la porte 2
  dans l'expérience qui la satisfaisait, même s'il est invalidé ensuite.

**Le blocage ne se lève pas seul.** Le journal des résultats est en ajout seul : ces deux dernières conditions restent
vraies. Une session du laboratoire ne peut donc pas rouvrir les entrées. Seul le propriétaire le fait, par une
suspension puis une nouvelle admission signée. Si la preuve perdue est celle de la candidature, il signe d'abord un
retour à `LAB_CANDIDATE` qui cite de nouvelles preuves.

**Ce qui reste toujours possible :**

- fermer, réduire, resserrer un stop, annuler un ordre en attente, arrêt d'urgence : ces gestes ne lisent pas le statut
  de la stratégie, et ce texte n'ajoute aucune condition sur eux ;
- enregistrer `SUSPENDED` ou `RETIRED`, même avec une preuve refusée.

**Échec fermé.** Si les preuves ne peuvent pas être lues, le statut est indisponible et les entrées sont refusées,
comme aujourd'hui. Le refus porte son motif propre (« preuve d'admission retirée »), distinct de l'intégrité du
journal, et une alerte critique est émise. L'alerte nomme l'expérience et le résultat en cause, sans montant.

**Règle durcie plus tard.** Les règles sont rejouées à chaque lecture : une règle plus stricte peut donc bloquer les
entrées d'une admission passée. C'est voulu.

**Limite, à traiter par le contrôle.** Un ordre d'entrée **déjà en attente** chez le courtier peut encore s'exécuter
après le blocage. L'annuler est une réduction du risque, donc permise ; aucun code ne le déclenche aujourd'hui sur ce
motif. Ce comportement est exigé avant le premier trading autonome qui emploie des ordres en attente. Il relève du
service de contrôle (chantier 1).

### 5. La recherche en simulation n'est pas touchée

- Enregistrer une expérience, une exécution, une exposition ou un résultat : aucune règle nouvelle.
- `DRAFT`, `LAB_CANDIDATE` proposé par le laboratoire, `RETIRED` : aucune règle nouvelle à l'enregistrement.
- Le service simulé emploie `SimulationStatus` (ADR 0054), qui n'est pas un statut du journal : il ne lit aucune preuve
  et ne change pas. `sim-s02` et les sessions suivantes non plus.
- La voie exploratoire à coûts déclarés reste libre. Un conseil seulement : ouvrir une expérience neuve, et ne pas
  ajouter un essai à coûts déclarés à une expérience qui fonde une admission, ce qui bloquerait ses entrées.

## Où chaque règle s'applique

Les règles sont écrites une fois en Python, dans une fonction pure, et une fois en base. Un essai compare les deux.

| Règle | Code | Contrat |
| --- | --- | --- |
| 1, cas a à e | neuf : `lab/registry/admission.py` ; appelé par `PgLabRegistry.record_owner_status` (`lab/registry/store.py`), après la signature et `status_change_refusals`, avant toute écriture | aucun |
| 2, écriture de `gate2` | `lab/backtest/runner.py` et `gate2.py` : le calcul se fait avant l'enregistrement du résultat | aucun : `ExperimentResult.metrics` est libre |
| 2, contrôle | `lab/registry/admission.py` ; il rend aussi le nombre et le motif des résultats invalidés, que la future commande de décision affiche | aucun : la ligne va dans `StrategyStatusChange.reason`, texte libre |
| 3 | même module ; `candidate_refusals` passe de `lab/library/rules.py` à `lab/registry/`, réexportée à l'identique | aucun |
| 4, lecture | `PgLabRegistry.verified_status` | aucun contrat figé ; `VerifiedStatus` (`core/status_journal.py`) reçoit un champ facultatif, vide par défaut ; `StatusJournalPort` garde sa signature |
| 4, refus d'entrée | `_journal_status` dans `control/risk/rules.py` (chantier 1), même règle `RULE_STATUS`, motif distinct | aucun |
| 1 à 3, base | déclencheur de contrainte différé sur `lab.strategy_status_changes` | migration |

**Pourquoi ne pas interdire `DRAFT` → `DEMO_ADMITTED` dans le contrat ?** `StrategyStatusChange` est figé. Le changer
demanderait une version 2, ne verrait pas le détour par `SUSPENDED`, et changerait un essai existant de plus.

**Migration, une seule, numéro à fixer.** Elle contient :

- une fonction neuve et son déclencheur, `EXECUTE` retiré à `PUBLIC` et accordé à `tia_ops`. Elle verrouille
  `lab.experiment:` pour chaque expérience, dans l'ordre des identifiants, puis lit les résultats dans une instruction
  séparée. Chaque condition s'écrit `(…) IS NOT TRUE`, car une clé absente donne `NULL`. Les conversions en nombre sont
  gardées par un contrôle de forme ;
- un refus de monter si une admission déjà enregistrée viole une règle (« reprise distincte requise »). L'inventaire
  passe avant ;
- la lecture par le service de contrôle : `tia_control` ne lit aujourd'hui aucune table du laboratoire, ni le journal
  des statuts, ni les résultats. Ce droit manque déjà sans cet amendement. Proposition, avec le
  chantier 6 : une fonction bornée, qui rend seulement le statut, le blocage et son motif, plutôt qu'un droit de lire
  les tables. À confirmer avec les chantiers 1 et 3 au moment du code.

`lab.has_standing_support` et ses droits ne changent pas. Le format signé non plus.

**Documents à corriger à l'adoption :** `docs/REFERENCE.md` § 16 (ligne de la porte 2), `docs/lab/porte2.md`,
`docs/lab/contrats.md`, `docs/lab/backtest.md`.

## Ce que l'adoption entraîne

1. **Aucune stratégie ne pourra être admise en démo dans l'immédiat.** Il faudra d'abord : le segment scellé ouvert, qui
   est fermé aujourd'hui ; des coûts mesurés chez XM, ou déclarés puis jugés contre une mesure XM ; le jour du serveur
   mesuré ; aucun défaut de données ouvert ; la porte 2 satisfaite.
2. **Ce n'est pas un cercle.** Les mesures de coûts viennent des lectures et des ordres techniques, qui ne sont pas des
   ordres de stratégie. Le premier ordre technique sur R n'attend donc pas cet amendement.
3. **L'historique externe ne suffit plus.** Ses coûts sont des hypothèses, jamais jugées contre une mesure : il entre
   dans le cas c, sauf si tous ses coûts sont mesurés. Il reste utile à la recherche. La référence (§ 16) l'admet à la
   porte 2 ; ce texte ne change pas la porte, il refuse l'admission qui ne reposerait que sur elle.

## Points à confirmer par le propriétaire

1. **Historique externe à coûts déclarés.** J'ai lu « coûts insuffisamment justifiés » comme valant aussi pour lui.
   Proposition : oui. Sinon, le cas c se limite à XM, et une telle expérience pourrait satisfaire la porte 2 ; la
   candidature exigerait quand même des coûts justifiés.
2. **Levée du blocage par vous seul.** Proposition : oui. Sinon, le laboratoire pourrait rouvrir les entrées en
   invalidant le résultat gênant.

## Essais exigés, en échec d'abord

Avec une décision correctement signée ; après un refus, rien n'est écrit au journal. Sauf mention, en Python et en base.

1. Chaque cas a à e est refusé ; une citation refusée parmi plusieurs bonnes suffit ; aucune citation est refusée.
2. Provenances : un résultat `SIMULATED` que la spécification ne déclare pas est pris en compte.
3. Cas c : pour chaque clé et pour le couple, valeur absente, nulle, inconnue, d'un autre type, liste et objet compris,
   sont refusées, sur XM et sur historique externe. Les deux couples justifiés passent.
4. Cas b : clé présente avec une valeur nulle, et sur un résultat interrompu.
5. Porte 2 : chaque critère manqué seul est refusé, aux bornes (gain nul, 149 et 150 trades, multiplicateur 1,49 et 1,5,
   519 et 520 jours, région finie après le 2025-01-01). Clé absente, valeur mal formée, valeur différente du scénario
   ou de l'exposition : refus. Un second résultat qui échoue rend la porte insatisfaite. Aucun motif ne contient un
   montant. Arrondi : trois tiers dont la somme arrondie diffère de la somme des arrondis passent ; un gain exact nul ou
   négatif que l'arrondi rendrait acceptable est refusé.
6. Passage direct depuis `DRAFT` : refusé ; détour par `SUSPENDED` : refusé ; candidature signée ou écrite sans preuves
   recevables, puis admission : refusée ; candidature retirée (`LAB_CANDIDATE` → `DRAFT`), puis admission, directe ou par
   `SUSPENDED` : refusée ; candidature retirée, puis nouvelle candidature : acceptée ; parcours complet : accepté.
7. Reprise après suspension : mêmes règles.
8. Après l'admission : invalidation d'une preuve de l'admission, puis d'une preuve de la candidature ; ajout d'un
   résultat à coûts déclarés. Chaque fois, une entrée est refusée avec son motif, et une fermeture, une réduction, un
   stop resserré et une annulation passent.
9. Le blocage reste après l'invalidation du résultat gênant ; il cesse après une nouvelle admission signée.
10. Preuves illisibles : entrée refusée, sortie permise.
11. `SUSPENDED` et `RETIRED` passent avec des preuves refusées.
12. Recherche : expérience, exécution, résultat et session simulés s'enregistrent comme avant ; le statut de simulation
    ne lit aucune preuve.
13. Course : un résultat refusé enregistré en même temps que l'admission ne passe pas entre les deux.
14. Python et la base donnent le même verdict sur chaque cas. La migration refuse de monter sur une admission fautive.
15. Résultat de décision dont la base est invalidée, introuvable, ou qui se cite lui-même : jamais favorable, sans
    boucle.
16. Résultat invalidé avant l'admission : ligne « résultats invalidés : N » absente ou fausse, refus ; exacte,
    acceptée ; aucune invalidation, ligne non exigée ; une invalidation arrivée entre la signature et l'enregistrement
    fait refuser.

## Essais existants qui changeraient

Liste établie par lecture, à confirmer par une exécution. Chaque diff exact sera soumis au propriétaire.

| Fichier et essai | Pourquoi |
| --- | --- |
| `tests/integration/test_lab_registry_rules.py`, `test_a_valid_owner_decision_round_trips_through_the_verified_paths` | son expérience n'a ni résultat, ni confirmation, ni porte 2 |
| même fichier, `test_status_governance_in_the_database` | même raison, refus en base |
| même fichier, `test_the_database_checks_structure_only_so_signatures_are_verified_on_write_and_read` (deux cas) | même raison, refus en base |
| même fichier, `test_a_backdated_recorded_at_does_not_reopen_an_expired_decision_window` et `test_a_gate_key_never_signs_a_status_even_when_offered` | ils vérifient des refus, mais partagent la préparation `candidate_strategy` |
| `test_pg_backup.py` (l. 111), `test_pg_identity_confidentiality.py` (l. 104), `test_pg_schema.py` (l. 336 et 348) | numéro de la dernière migration écrit en dur |

La préparation devient plus longue que dans la v4 : il faut une confirmation conclue et une porte 2 satisfaite, pas
seulement un résultat terminé. Aucune vérification de ces essais ne change.

`tests/unit/test_lab_library.py`, `test_the_lab_retires_only_what_never_left_it`, construit un passage direct depuis
`DRAFT` dans un registre en mémoire. Il ne change pas, puisque le contrat ne change pas. Ce passage y sert de
préparation ; il n'affirme pas qu'il est permis.

## Limites

- Les clés lues sont écrites par le laboratoire dans ses propres résultats. Les recoupements du § 2 détectent une valeur
  incohérente, pas un résultat entièrement faux.
- La porte 2 ne compte pas les expériences tentées avant celle qui réussit. Le registre et le budget de variantes les
  gardent ; la correction des essais multiples relève de la candidature.
- Une expérience de connaissance, sans stratégie, ne peut plus être citée par une admission (cas e). Elle reste citée
  par la mémoire.
- Le blocage vaut à partir du jugement suivant. Un ordre déjà signé part.
- Le motif d'une invalidation est écrit par le laboratoire. Le nombre est recompté, pas l'honnêteté du motif.
- La migration 0010 a un trou voisin sur les résultats de décision dont la base est invalidée, pour les connaissances et
  les régimes. À traiter à part.

## Avant tout code

1. **Adoption** par le propriétaire, après l'avis du chantier 6 sur les corrections de la v6.
2. **Calendrier** : après la fin de l'essai `437a9e8b`, dont le chemin comprend `core/`, `control/` et `storage/` ; après
   la fusion de la voie à coûts déclarés, sans laquelle `costs_basis` n'existe pas ; avant toute commande qui enregistre
   une décision de statut.
3. **Inventaire** des admissions et des résultats déjà enregistrés, en nombres seulement. Il lit une base persistante :
   autorisation propre.
4. **Migration** : base jetable de CI permise (D7) ; toute base persistante demande un accord distinct.

## Alternatives écartées

- **Retirer le statut automatiquement** quand une preuve tombe : le journal réserve ce geste au propriétaire, et une
  écriture automatique mêlerait un fait et une décision.
- **Traiter une preuve retirée comme une anomalie du journal** (`degraded`) : les entrées seraient bloquées sans rien
  changer au Risk Engine, mais le motif affiché serait faux.
- **Enregistrer un verdict « porte 2 tenue »** : il faudrait le croire. Les valeurs se recalculent.
- **Interdire seulement le statut de départ `DRAFT`** : le détour par `SUSPENDED` resterait ouvert.
- **Alléger la candidature** pour ouvrir plus tôt l'entrée en démo : cela affaiblirait une règle existante.
- **Seulement un contrôle en Python** : une écriture directe sous `tia_ops` le contournerait.
