# Passerelle de modèles d'IA — fonctionnement, hypothèses et suite

Jalon 3.1, chantier 3. Décision : ADR 0037. Code : `src/traderia/models_gateway/`. Contrats :
`src/traderia/core/contracts/models.py`. Interface : `ModelGatewayPort` dans `core/ports.py`.

## 1. Ce que fait la passerelle

L'agent et le laboratoire appellent `ModelGatewayPort.complete(ModelRequest)`. Ils ne voient ni les clés, ni les
fournisseurs, ni les adaptateurs. Pour chaque requête, la passerelle procède dans cet ordre :

1. **Idempotence.** Un même `request_id` rend la même réponse, sans nouvel appel ni nouvelle facturation. Un second
   appel concurrent attend le premier. Un `request_id` réutilisé pour une autre requête est refusé.
2. **Relecture.** En mode `DECISION_REPLAY`, elle relit la réponse enregistrée, sans génération ni coût.
3. **Garde des secrets.** Toute valeur secrète qu'elle détient (comparaison exacte) et tout motif de clé connu sont
   refusés (`SECRET_REFUSED`), où qu'ils apparaissent : messages, outils, objet, corrélation.
4. **Choix du modèle et politique.** Elle vérifie :
   - le modèle : demandé, ou actif du rôle ;
   - le rôle autorisé ;
   - les classes de données autorisées ;
   - les capacités : outils, sortie structurée, taille de sortie ;
   - un fournisseur distant activé (Anthropic seul) et son adresse officielle ;
   - la longueur de la requête ;
   - l'existence d'un adaptateur ;
   - la date de connaissance, en évaluation historique.

   Un refus de politique ne déclenche jamais de repli.
5. **Tentatives.** Pour chacune : contrôle du relevé de tarifs daté et de l'enveloppe, réservation du coût maximal contre tous les plafonds, appel, régularisation, puis une
   écriture au journal des appels et, si un coût est imputé, une `CostEntry`.
6. **Nouvelles tentatives et repli.** Un échec transitoire est retenté avec un délai croissant (2 tentatives par
   modèle par défaut). **Pour un modèle distant**, donc payant : ni relance ni repli après une facturation incertaine ou un
   refus du compte (clé, crédit, plafond), et aucun repli non qualifié à l'avance. Ensuite vient le repli déclaré, s'il respecte toute la politique et offre la même garantie
   temporelle.
7. **Sortie structurée.** Elle est validée contre le schéma nommé. Une sortie invalide donne le statut
   `INVALID_OUTPUT`, jamais une exception.

Adaptateurs : Anthropic (`/v1/messages`), compatibles OpenAI (OpenAI, DeepSeek, Qwen, Ollama, vLLM : `/chat/completions`),
Google (`generateContent`) et fournisseur factice (tests). Ils appellent les API REST officielles avec un client `httpx`
injecté :
- sans reprise automatique ;
- sans lecture de l'environnement ;
- sans redirection ;
- clé dans un en-tête.

Pourquoi pas les SDK : voir l'ADR 0037. L'extra `models` qui les déclarait est retiré ; seul `httpx`, déjà épinglé,
sert aux adaptateurs.

## 2. Budgets

Plafonds (`config/models/budget.yaml`), tous en USD :

| Portée | Clé | Durée |
| --- | --- | --- |
| Requête | `per_request_max_usd` et `budget_usd_max` de la requête (le plus petit) | Toutes tentatives et replis de la requête |
| Global | `global_daily_usd` | Jour UTC |
| Rôle | `per_role_daily_usd` | Jour UTC |
| Expérience de trading | `per_experiment_daily_usd` (trader-a, -b, -c) | Jour UTC |
| Ombre | `shadow_daily_usd` (0 = aucune ombre) | Jour UTC |
| Expérience du laboratoire | `ExperimentSpec.model_budget_usd`, enregistré une fois | Toute la vie de l'expérience |

**Réservation.** Le montant réservé est un majorant :
- entrée : octets UTF-8 de tous les textes, plus une marge par message, par outil et pour la consigne de sortie
  structurée ;
- sortie : `max_output_tokens`.

**Imputation selon l'issue de l'appel :**

| Issue | Facturation | Imputé |
| --- | --- | --- |
| Réponse reçue | `BILLED` | Coût constaté (jetons × prix, arrondi au millionième supérieur) |
| Refus avant traitement : connexion, 400, 401, 402, 403, 404, 413, 422, redirection | `NOT_BILLED` | 0 |
| Délai dépassé, coupure, 500, 502, 504, réponse illisible, refus de sécurité du modèle | `UNCERTAIN` | Réservation entière |
| Surcharge ou limite de débit : 429, 503, 529 (H-MODELS-01, non documentée) | `UNCERTAIN` | Réservation entière, gardée jusqu'à réconciliation ; aucun second envoi externe |
| Interruption du service pendant l'appel | `UNCERTAIN` | Réservation entière, puis l'interruption est propagée |
| Refus de politique ou de budget (rien n'est envoyé) | `NOT_BILLED` | 0, appel journalisé quand même |

**Alertes.** Une alerte est émise une fois par plafond à 80 %. Le refus intervient à 100 % (`BUDGET_REFUSED`).

**Montant signé (ADR 0041, décision V17-k du propriétaire, code hors ligne).** Avant chaque réservation payante, la porte
signée (`SignedSpendGate.authorize`) vérifie l'autorisation et rend deux montants signés : le quotidien et celui de
l'enveloppe de l'appel (traders, laboratoire ou commun). Le grand livre les applique dans la même opération atomique
que la réservation :

- en mémoire, sous le même verrou ;
- en base, par `tia.reserve_model_budget_signed`, sous la ligne du bail et les verrous des clés, puis délégation à
  `tia.reserve_model_budget`.

Le plafond effectif est donc le plus petit de la base et de la signature. Un plafond relevé en base par `tia_ops` ne
relève jamais la dépense. Refus : `BUDGET_REFUSED`, classe `budget:signed`.

**Porte revue à l'envoi.** Juste avant l'envoi effectif, après la lecture de la clé, la passerelle revoit le relevé de
tarifs, puis rappelle l'autorisation signée (`authorize`, le contrôle complet). Dans chaque cas, rien ne part et la
réservation est libérée sans facturation :

- une autorisation retirée, révoquée ou échue depuis la réservation arrête l'appel (classe
  `budget:send-authorization`) ;
- une autorisation changée depuis la réservation ne laisse partir l'appel que si ses montants couvrent encore ceux de
  la réservation (`SpendBound.covers`) : même enveloppe, mêmes rôles, et un montant quotidien et un montant
  d'enveloppe au moins égaux. Sinon, l'appel est refusé (classe `budget:send-caps-lowered`) et la requête suivante
  réserve sous les nouveaux montants. Des montants égaux ou plus hauts, un renouvellement par exemple, ne bloquent
  rien : l'engagé vérifié sous les anciens montants tient sous les nouveaux.

`admit` reste dans le port comme forme booléenne d'`authorize`, sans appelant en production. Un test vérifie qu'aucun
module de `src` ne l'appelle sur une porte.

**Appel distant jamais gratuit.** La porte est consultée, à la réservation comme à l'envoi, dès que le modèle fait
sortir des données du poste, quel que soit le coût estimé. Une réservation distante nulle est refusée avant tout
(classe `budget:remote-zero-estimate`), comme un prix distant non déclaré. Seul un modèle du poste à coût nul ne
demande rien à la porte.

**Rôle d'écriture du registre.** Le registre des autorisations s'écrit par ses deux fonctions seulement, sous un rôle
dédié, `tia_spend_admin` (option B avec l'interface C, décision V17-k). Ce rôle :

- est créé par la migration sans connexion ni attribut dangereux, et ce n'est pas un service : la CLI ne lui donne
  aucun mot de passe ;
- n'a aucun droit sur les plafonds de budget ni sur les objets des modèles ;
- refuse toute appartenance, dans un sens comme dans l'autre (la migration est annulée).

`tia_ops`, qui écrit les plafonds, n'a plus aucun droit sur le registre. Ouvrir la connexion de ce rôle le temps d'une
inscription est une opération du propriétaire, à décrire dans le runbook avant la première inscription réelle. Aucun
droit n'est ouvert sur une base persistante.

**Échéance, arrêt brutal et sessions restées ouvertes (E5d).** `VALID UNTIL` ne vaut qu'à l'authentification par mot
de passe et ne ferme aucune session. Les deux fonctions d'écriture revérifient donc, à chaque appel, qu'une session
ouverte sous `tia_spend_admin` correspond à un rôle encore ouvert, avec une échéance finie et future. Sinon, elles
refusent (`insufficient_privilege`).

- Après un arrêt brutal, si personne n'a refermé le rôle, une session restée ouverte au-delà de l'échéance ne peut
  plus rien inscrire.
- La fermeture (`writer_close_statements` de la migration) retire la connexion, le mot de passe et l'échéance, puis
  met fin à toutes les sessions du rôle.
- L'ouverture (`writer_open_statements` de la migration, V25) commence par cette fermeture complète, puis ouvre la
  connexion jusqu'à une échéance finie et future ; elle refuse une échéance absente, infinie, sans fuseau ou passée,
  et ne fixe jamais de mot de passe. Une session d'une ouverture précédente, restée connectée après un arrêt brutal,
  est donc terminée avant la nouvelle ouverture et ne reprend jamais ses écritures.
- **Risque résiduel nommé** : un `ALTER ROLE … LOGIN` manuel contourne cette fonction. Toute ouverture passe par elle
  (runbook PostgreSQL, section 3). Un marqueur d'ouverture en base, comparé à la naissance de la session, ne
  supprimerait pas ce risque : il dépendrait lui aussi de la procédure. Il n'est pas codé.

Tests PostgreSQL : `test_a_session_still_connected_after_the_deadline_can_no_longer_inscribe`,
`test_an_opening_without_a_finite_deadline_writes_nothing`, `test_a_role_closed_while_a_session_is_open_writes_nothing`
`test_closing_ends_every_session_of_the_writer_and_its_login`, `test_a_transaction_open_at_closing_is_ended_and_inscribes_nothing`,
`test_an_old_session_cannot_write_again_after_a_new_opening` et `test_an_opening_cycle_leaves_role_separation_and_signed_bounds_intact` ; hors base :
`tests/unit/test_spend_writer_opening.py`.

**Persistance.** Le grand livre en mémoire n'est pas durable. Il se reconstruit depuis le journal des appels
(`InMemoryBudgetLedger.restore`) avant tout nouvel appel. Avec `GatewaySettings(require_durable_ledger=True)`, la
passerelle refuse de démarrer sur un grand livre non durable. C'est le réglage prévu pour le service en démo.

## 3. Régimes temporels

| Régime | Quand | Garantie | Confirmatoire |
| --- | --- | --- | --- |
| `PROSPECTIVE` | Décision en direct | `LIVE` | Oui |
| `HISTORICAL_EVALUATION` | Rejeu ou backtest d'un modèle | `VERIFIED_CUTOFF` : tout le jour de la date de connaissance, augmentée de la marge, précède `as_of`, sinon `CUTOFF_REFUSED` | Oui |
| `RETROSPECTIVE_ANALYSIS` | Lecture d'un passé par un modèle récent | `LOOKAHEAD_POSSIBLE` | Non : exploration seulement |
| `DECISION_REPLAY` | Relecture d'une réponse enregistrée | `RECORDED` | Selon la réponse d'origine |

**Date de connaissance inconnue.** Une date de connaissance inconnue (`knowledge_cutoff: null`) est traitée comme
postérieure à tout `as_of`. Les dates des modèles d'exemple ne sont pas établies : l'évaluation historique leur est
refusée tant que le propriétaire ne les renseigne pas, sur source officielle.

**Marge.** Le registre consigne la date des données d'entraînement la plus tardive que le fournisseur déclare. La
passerelle y ajoute `cutoff_margin_calendar_days` (30 jours calendaires par défaut, jamais négatif ; une valeur
négative empêche le démarrage). Exemple : date de connaissance au 31 janvier 2026, marge de 30 jours ; l'évaluation
est refusée pour `as_of` = 2 mars 2026 à 23 h 59 et admise à partir du 3 mars 2026 à 0 h UTC.

**La marge n'est pas une garantie absolue.** Elle réduit le risque que le modèle connaisse la suite, sans le
supprimer : date déclarée inexacte, mise à jour silencieuse du modèle, savoir général postérieur. Un résultat
`VERIFIED_CUTOFF` se présente comme « date de connaissance vérifiée avec marge », jamais comme « sans biais
d'anticipation ». Seule une mesure prospective (`PROSPECTIVE`) en est exempte.

**Réponse refusée.** Elle porte la garantie que son régime demandait, non prouvée, et n'est jamais confirmatoire.

**Reproductibilité.** La passerelle conserve la version exacte rapportée par le fournisseur, l'empreinte des
paramètres, du schéma et des outils, celle de la requête et celle de la réponse. Elle ne garantit pas qu'un modèle
distant reproduise une génération : seule la relecture est exacte.

## 4. Données et sécurité

- **Classes de données.** `PUBLIC_MARKET`, `EXTERNAL_NEWS`, `INTERNAL_STRATEGY`, `LAB_KNOWLEDGE`, `ACCOUNT_STATE` et
  `OWNER_CONVERSATION` sont autorisées modèle par modèle. Dans l'exemple, les deux dernières ne vont qu'au modèle
  local.
- **Contenus externes et résultats d'outils.** Ils sont balisés `<donnees_non_fiables>` ; les balises internes sont
  neutralisées. La consigne système les déclare non exécutables.
- **Journal des appels** (`LoggingCallSink`). Il contient des métadonnées et des empreintes, jamais le texte. Les
  réponses complètes vont dans l'archive (`ResponseArchive`) ; leur conservation suit les droits d'usage.
- **Licences.** Le laboratoire vérifie `DatasetLicence.ai_transmission` avant d'envoyer des données externes. Les
  sources vérifient `LicenceRights` au jalon 3.2.
- **Refus de sécurité.** Un refus du modèle (Anthropic `stop_reason = refusal`, OpenAI `message.refusal`, Google
  `finishReason` de sécurité) est un échec facturé de façon incertaine. Il n'est pas retenté, mais le repli déclaré
  peut prendre le relais. La passerelle n'utilise pas le repli côté serveur des fournisseurs : chaque changement de
  modèle reste visible dans son journal.
- **Identifiant de requête du fournisseur.** Quand Anthropic répond, même par une erreur, l'en-tête `request-id`
  identifie la requête. L'adaptateur le lit et le porte dans son résultat ou dans son erreur. Un délai dépassé ou une
  coupure avant réponse n'en a pas.
  - La valeur est une donnée externe. Elle n'est gardée que sous une forme courte et fermée : 1 à 128 caractères parmi
    lettres, chiffres, `_` et `-`. Une valeur en forme de clé, ou qui contient une clé détenue, est écartée.
  - La passerelle la range par tentative (`call_id`) dans un `ProviderRefSink`, à part du journal des appels, dont le
    contrat est figé. Elle n'est jamais journalisée ni recopiée dans un message d'erreur.
  - Elle sert au rattachement exact de la réconciliation des facturations incertaines. Seule une destination en
    mémoire existe ; une table persistante demandera une migration, à son rang.
  - **Registre des références (V25).** Il n'écrase jamais : un second identifiant pour la même tentative est gardé à
    part et signalé (`CONFLICT`, journal `provider_ref_conflict`). Une réponse dont l'identifiant n'a pas pu être
    gardé (écriture en échec, valeur écartée par le garde) marque la référence **inconnue** ; « inconnue » n'efface
    jamais une référence connue, et un identifiant arrivé plus tard la résout.
  - **Indépendance du coût.** La passerelle écrit le journal, le grand livre et le coût **avant** la référence. Un
    registre en échec ne fait perdre aucune comptabilisation et ne déclenche aucun nouvel envoi ; l'échec est
    journalisé avec l'appel et le type d'erreur seulement (`provider_ref_unrecorded`).
  - **Aucune divulgation.** Ni `repr`, ni `str`, ni les journaux ne montrent un identifiant ; le registre et ses
    entrées refusent `pickle`, et JSON les refuse aussi. La persistance passe par `snapshot` et `from_entries`.
  - **Redémarrage et réconciliation tardive.** Le registre relu rend les mêmes états. `reconcilable(journal,
    registre)` rend les tentatives `UNCERTAIN` à rapprocher de la facture : par l'identifiant s'il est connu, sinon
    par leur fenêtre (modèle, début, fin). Elle ne règle rien : le règlement passe par une décision signée.
  - Tests : `tests/unit/test_models_provider_refs.py`.
  - Les adaptateurs OpenAI et Google ne la lisent pas : Anthropic est le seul fournisseur externe prévu.

## 5. Hypothèses à confirmer

| Code | Hypothèse | Vérification |
| --- | --- | --- |
| H-MODELS-01 | Les refus 4xx (hors 408) ne sont pas facturés. Pour 429, 503 et 529, la facturation **n'est pas documentée** (voir ci-dessous) : ils sont traités en `UNCERTAIN` | Rapprochement des factures après les premiers appels réels |
| H-MODELS-02 | Un délai dépassé ou une erreur 5xx peut être facturé jusqu'au maximum demandé | Idem |
| H-MODELS-03 | Les jetons rapportés par le fournisseur sont ceux facturés | Idem |
| H-MODELS-04 | L'écriture en cache (Anthropic) est comptée au prix d'entrée, légèrement sous le prix réel ; le cache n'est pas activé au 3.1 | À revoir avec l'activation du cache |
| H-MODELS-05 | Les modèles Claude actuels refusent `temperature` : la passerelle ne l'envoie pas à Anthropic, la valeur reste dans l'empreinte | Documentation Anthropic ; premier appel de démonstration |
| H-MODELS-06 | Prix relevés le 2026-12-14 sur la page officielle publique (`config/models/tariffs.anthropic.yaml`), valables 30 jours | Confirmation du propriétaire avant activation, puis facture |
| H-MODELS-07 | L'espace de travail traite les requêtes au tarif mondial ; le traitement aux États-Unis coûte 1,1 fois plus et n'est pas réservé | Réglage de l'espace de travail, à constater par le propriétaire |
| H-MODELS-08 | Le plafond de dépense du fournisseur bloque réellement, par un refus 400 ou 429 | À constater sur le compte ; nos tests ne montrent que la lecture de ce refus |

**H-MODELS-01, état de la source (relevé du superviseur, 2026-12-15 vers 20:45 UTC, page « Claude API errors »
de la documentation d'Anthropic).** La page dit :

- un plafond fixé par le titulaire renvoie un 400 ;
- le plafond mensuel du palier renvoie un 429 `rate_limit_error`, avec `error.details.error_code` =
  `enforced_spend_limit_reached` et sans délai de reprise ;
- un 529 signale une surcharge, et un 503 `overloaded_error` compte comme un 5xx.

Elle ne dit **rien** de la facturation de ces refus. La gratuité d'un 429, d'un 503 ou d'un 529 est donc une
hypothèse non documentée, et non un fait. Option prudente, retenue avant toute activation réelle sauf preuve
contraire (décision V20-r1) :

- ces trois codes sont réglés `UNCERTAIN` ;
- la réservation entière reste imputée jusqu'à réconciliation avec la facture ;
- la passerelle n'envoie jamais une seconde fois la même requête à un fournisseur externe, ni en relance ni en repli.

Le coût de cette prudence : une surcharge passagère d'Anthropic termine la requête au lieu de la relancer.

Les deux plafonds de dépense restent des refus du compte : la requête s'arrête, sans relance ni repli, et rien n'est
imputé. Tests : `test_an_account_refusal_stops_at_once_without_retry_or_fallback`.

**Libellé de plafond modifié.** Le plafond fixé par le titulaire n'est reconnu que par le début de son texte. Si le
fournisseur change ce texte, le 400 est lu comme un refus ordinaire. Avant le durcissement, un refus ordinaire
laissait partir le repli déclaré vers un autre modèle du même compte : il y avait deux envois, sans facturation.

Durcissement, proposé sur une branche locale : tout 400 arrête la requête, sans relance ni repli. Un 400 vient de la
requête ou du compte, jamais du modèle, puisque les capacités sont vérifiées avant l'envoi. Les 404, 413 et 422
gardent leur repli. Test : `test_a_cap_whose_wording_changed_still_never_falls_back_to_another_model`.

## 6. Utilisation par le laboratoire (chantier 2)

- **Rôles.** `RESEARCH` (hypothèses, analyse) et `EVALUATION`. Le plafond journalier de ces rôles fait office de
  plafond global du laboratoire.
- **Budget.** `lab_experiment_id` = UUID de préenregistrement. Le budget s'enregistre une fois
  (`register_lab_experiment`) et couvre toutes les exécutions, tentatives, replis et relectures. Un refus revient en
  `BUDGET_REFUSED` ; le laboratoire enregistre alors un résultat `ABORTED`.
- **Corrélation et instant simulé.** `run_id` va dans `correlation_id`. `as_of` = fin de la fenêtre de données. Le
  régime est `HISTORICAL_EVALUATION` si la conclusion doit être confirmatoire, `RETROSPECTIVE_ANALYSIS` sinon.
- **Coûts.** Chaque appel facturé produit une `CostEntry` `LAB_EXPERIMENT`, jamais imputée à une expérience de trading.

## 7. Reste à faire

| Sujet | Quand | Avec |
| --- | --- | --- |
| Grand livre PostgreSQL et table des appels : migration 0005, réservée au chantier 3 (voir section 8) | Avant le service en démo | Coordination, chantier 1 (alignement sur 0004) |
| Archive persistante des échanges, avec durée de conservation | Idem | Coordination |
| Service HTTP isolé, seul détenteur des clés, compte de service propre | Avant la démonstration opérationnelle | Coordination |
| Vue en lecture seule des refus des intentions de l'agent (D1) | Jalon 3.5 ou 3.6 | Coordination, chantier 1 |
| Règle anti-boucle : une intention refusée n'est pas resoumise en variante ; l'agent s'abstient ou escalade | Jalon 3.5 (agent) | — |
| Port de budget du laboratoire (`register_lab_experiment`, lecture du restant) injecté au laboratoire seul ; plafond lu dans `lab.experiments` (migration 0002), jamais relevé | Signature à convenir | Chantier 2, coordination |
| Classes de données dérivées des types d'entrée par l'assembleur de requêtes, avec test (ticket B1) | Jalon 3.4 | — |
| Rapprochement des factures (H-MODELS-01 à 03) | Après les premiers appels réels, sur décision du propriétaire | Propriétaire |

## 8. Déploiement

### Phase 1 : bibliothèque (jalon 3.1, actuel)

- La passerelle est une bibliothèque appelée dans le processus de l'appelant. Le point de composition lui injecte un
  `SecretStore`, le registre, la politique de budget et le grand livre ; elle n'importe pas le coffre-fort
  (`import-linter`).
- Le grand livre en mémoire ne sert qu'aux tests et au travail hors ligne. `require_durable_ledger=True` refuse le
  démarrage sans grand livre durable : c'est le réglage de tout usage en démo.
- Aucun appel réel payant n'est fait à ce stade.

### Phase 2 : service isolé (avant la démonstration opérationnelle, ticket B2)

- **Processus et compte.** Un service Windows propre, sous un compte de service dédié, sans session interactive. Ce
  compte est le **seul lecteur des clés des fournisseurs** : leurs entrées du coffre-fort sont chiffrées pour lui seul
  (portée DPAPI du compte). L'agent et le laboratoire ne les lisent pas, même indirectement.
- **Interface.** HTTP local seulement (`127.0.0.1`), qui expose `ModelGatewayPort` et rien d'autre. Les appelants
  s'authentifient ; chacun n'a accès qu'à ses rôles.
- **Base.** Un rôle PostgreSQL dédié, qui n'écrit que par les fonctions de la migration 0005 :
  - réservations écrites avant l'appel (write-ahead) ; une réservation non régularisée au redémarrage est imputée en
    entier ;
  - fonctions `SECURITY DEFINER` à `search_path` fixé ;
  - verrous consultatifs par clé de budget, pris dans l'ordre trié, comme la migration 0004 du chantier 1 ;
  - plafonds lus dans la table, pas fournis par l'appelant ;
  - journal des appels en ajout seul, sans aucun contenu ;
  - colonnes `lab_experiment_id` et `model_call_id` sur `tia.costs`.
- **Réseau.** Sorties limitées aux hôtes des fournisseurs du registre ; ni proxy ni redirection implicites.
- **Journaux.** Métadonnées seulement, filtre de rédaction ; l'archive des échanges est séparée, avec sa durée de
  conservation.
- **Mise en service.** Le propriétaire déploie ; aucun déploiement automatique. La première mise en service et le
  premier appel réel payant sont des points d'arrêt.
