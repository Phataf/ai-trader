# Revue finale avant le gel des contrats (jalon 1.0)

Date : 2026-12-06. Branche : `lot1/jalon-1.0-contrats`. Demandée par le propriétaire après lecture du rapport
`jalon-1.0.md`. Aucun élément du jalon 1.1 n'est commencé. Le gel, l'acceptation des ADR 0022 à 0030 et la version 0.3.0 ont été
validés par le propriétaire le 2026-12-06 (§14) ; la fusion de la PR du gel lui revient.

Convention : **[contrat]** = garanti dès maintenant par la validation des modèles et prouvé par un test exécuté ;
**[moteur]** = exigence qui ne sera garantie que par l'implémentation d'un moteur opérationnel, à démontrer au jalon
indiqué. Rien de ce qui relève de [moteur] n'est considéré comme validé.

## 1. Synthèse des ADR 0022 à 0029 (ADR 0030 : §13)

| ADR | Problème résolu | Décision | Alternatives écartées | Conséquences techniques | Risques résiduels | Composants | Preuves disponibles |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0022 Évolution des contrats avant le gel | Huit lacunes (C1 à C8) relevées par l'audit avant le gel | Compléter les contrats v1 en une fois avant le gel ; 52 modèles figés, 12 brouillons, 64 schémas | Geler puis corriger par versions ; règles hors contrats | Tout champ ajouté de sécurité est obligatoire ; après le gel, ADR et version pour tout changement | Un besoin découvert au jalon 1.3 ou 1.7 exigera une nouvelle version | `core/contracts/*`, `schemas/` | Tests de contrat (289 au total), test de schémas à jour et sans orphelin |
| 0023 Forme canonique, signatures, anti-rejeu, rotation | Sérialisation ambiguë, type et version non signés, rejeu d'anciens mandats, horloge du poste, rotation impossible | Forme canonique exacte ; en-tête signé ; enveloppe vérifiée avant lecture ; rôle de clé par type ; charge déjà canonique ; registre des versions ; délai de 24 h compté à la réception ; rotation par `key_id` ; procédure de partage de la clé HMAC | RFC 8785 (flottants) ; horodatage du poste ; clé unique ; clé HMAC en base | Toute signature couvre un seul texte ; vérifications en 4 étapes | **Registre des versions et contrôle d'horloge non implémentés [moteur, 1.1]** ; partage de la clé HMAC non outillé [moteur, 1.1] | `core/signing.py`, `documents.py`, `traderia.config` (1.1), `traderia.vault` (1.1) | `test_signing.py` (31), dont propriétés Hypothesis |
| 0024 Limites hiérarchiques des requêtes | Plafond global non garanti avec plusieurs terminaux ; rafales après redémarrage | Seaux à jetons à 5 niveaux ; partage statique vérifié au chargement ; seaux vides au redémarrage ; reconnexion bornée | Limiteur central ; limites par compte seules | Capacité des terminaux inactifs non réutilisée | **Limiteur non implémenté [moteur, 1.6]** ; valeurs H-RATE-01 non mesurées | `compliance.py`, `config/compliance.yaml`, Compliance Engine (1.6) | `test_compliance.py` (8) |
| 0025 Registre en ajout seul, cycles comme vues | Pas de preuve d'absence de double comptage ; flux mêlés à la performance ; budget remis à zéro | Écritures chaînées (`chain_hash`), corrections qui gardent la famille, clôtures valorisées au marché, définitions du budget et du drawdown, un registre par (mandat, compte) | État recalculé ; budget par cycle ; latent compté comme réalisé | Calculs reconstructibles depuis le registre | **Calcul du registre, des clôtures et du stop-out non implémentés [moteur, 1.6]** ; clôture pendant une commande UNKNOWN à démontrer | `ledger.py`, `journal.py`, Risk Engine et cycles (1.6) | `test_ledger.py` (27), propriété « somme des cycles = réalisé + latent final » |
| 0026 Double verrou du réel | Le propriétaire veut une protection de plus que l'ADR 0006 | `REAL_TRADING_AVAILABLE = False` refuse tout ordre, toute gestion et tout compte réels | Drapeau de configuration ; suppression du code réel | Aucune opération réelle possible au lot 1 | Un changement de code revu peut le lever (voulu) | `core/safety.py`, `orders.py`, `account.py` | `test_documents.py`, `test_management.py`, `test_market_account.py` |
| 0027 Gardien rattaché au mandat signé | Gardien indépendant de Python mais configurable sans contrôle | Règles du gardien dans le mandat ; `GuardianConfig` avec empreinte d'enveloppe ; écart = blocage des entrées ; voie d'exception documentée | Paramètres saisis au terminal ; gardien lisant la base | Toute dérive de configuration visible | **Gardien MQL5, comparaison et blocage non implémentés [moteur, 1.8]** ; essais réels requis (S3) | `guardian.py`, `mql5/`, connecteur (1.4, 1.8) | Tests de contrat seulement |
| 0028 Objectifs et limites de perte | Objectif qui bloque l'agent ; reprise automatique après la limite globale | Options configurables, aucune ne bloque l'agent ; reprise après limite de cycle selon le mandat ; budget global : aucune reprise automatique | Arrêt obligatoire à l'objectif ; reprise automatique | Combinaisons incohérentes refusées | **Application par le gestionnaire de cycles [moteur, 1.6]** | `cycles.py`, `control.py`, gestionnaire de cycles | `test_cycles.py`, `test_documents.py` |
| 0029 Environnement local | Passage au poste Windows, ressources limitées, PostgreSQL 18 à préserver | Windows natif ; PostgreSQL 16.15 dans Docker sur `127.0.0.1:5434` ; outils installés par winget ; `.wslconfig` proposé seulement | Réutiliser PostgreSQL 18 ; tout sous WSL2 | Tests d'intégration à la demande | Réglage WSL2 global partagé avec d'autres projets | `ops/dev/`, runbook | Installation vérifiée (§6) ; compose validé, non démarré |

**Vision du trader IA autonome** : aucune ADR ne réduit la liberté de décision à l'intérieur du mandat. L'agent choisit
toujours symboles, horizons, approches et stratégies parmi ceux autorisés (une liste vide de stratégies signifie
« toutes ») ; les objectifs ne le bloquent jamais (ADR 0028) ; les cycles restent hebdomadaires, mensuels,
personnalisés ou continus ; scalping, intrajournalier, swing et position restent permis. Les contraintes ajoutées
portent sur la preuve (signatures, certificats), la comptabilité et le mode réel. Deux restrictions nouvelles sont à
connaître : un mandat **réel** vise un seul compte, et un certificat ne couvre que les règles de dimensionnement
qualifiées. L'évolution reste ouverte : nouveaux types de documents, nouvelles clés et nouveaux contrats passent par
une version et une ADR.

## 2. Conformité des corrections C1 à C8

| Correction | Exigence du propriétaire | Garanti par le contrat | Reste à démontrer [moteur] |
| --- | --- | --- | --- |
| C1 | Commande de gestion signée ; le stop ne s'élargit jamais ; fermetures d'urgence ; chemin du gardien | Commande HMAC avec `key_id` ; stop strictement resserré par rapport au stop lu ; clôture partielle inférieure au volume ; urgence = fermeture ou annulation ; commentaire dérivé de `command_id` | Relecture de la position au terminal juste avant l'envoi et refus si l'état diffère (1.7) ; nouveau stop compatible avec le prix courant et la distance minimale (1.7) ; sérialisation des commandes par position (1.7) |
| C2 | Journal en ajout seul | `DealRecord` (codes bruts, origine, commande obligatoire pour la passerelle), `TradeRecord` (net, R, révisions, transactions uniques) | Unicité des tickets en base et droits `INSERT` seuls (1.2) ; reconstitution des positions et exécutions partielles (1.7) |
| C3 | Registre, clôtures, budget, latent, flux, pas de double comptage | Invariants d'écriture, de clôture et d'état ; corrections qui gardent leur famille ; chaînage | Calcul effectif et stop-out émulé (1.6) ; vérification de chaîne (1.2) |
| C4 | Modes du symbole lus dynamiquement | Valeurs brutes et décodées concordantes ; séances ; triple swap | Lecture réelle (S1, 1.4 et 1.5) |
| C5 | Modes du compte, CONTEST, trading algorithmique, refus | `blocking_reasons` avec 9 motifs | Refus d'ordre et alerte sur blocage (1.4, AC1-08) |
| C6 | Documents signés, réarmement, déverrouillage (contrats et refus) | Enveloppe, rôles de clé, charge canonique ; réarmement d'un arrêt précis en 24 h au plus ; déverrouillage inutilisable | Registre anti-rejeu et chargement au démarrage (1.1, AC1-04) |
| C7 | Certificat lié à l'artefact ; statut déclaré jamais cru | Empreintes, version, instruments, horizons, risque, dimensionnement, coûts, résultats, validité ; `covers()` | Vérification de la signature de la porte par le Risk Engine (1.6) ; évaluateur de la porte (lot 5) |
| C8 | Échéance des ordres en attente, `key_id` | Échéance obligatoire, au plus 31 jours ; `key_id` signé | Choix expiration serveur ou annulation par le système (1.7) |

## 3. Résultats de la revue critique

### Signatures et canonicalisation

- **Collisions de décimaux** : aucune. La forme est exacte (propriété Hypothesis : la valeur relue est égale à la
  valeur d'origine) ; seules deux écritures d'une même valeur (`1.10` et `1.1`) donnent le même texte, ce qui est voulu.
  Décimal et entier ne se confondent pas (texte contre nombre JSON) ; types distincts dans un même contrat fixés par
  le modèle. **[contrat]**
- **Écart trouvé : malléabilité Unicode.** La charge d'une enveloppe était normalisée (NFC) avant vérification : on
  pouvait remplacer « é » par sa forme décomposée sans invalider la signature. Corrigé : la charge doit être déjà
  canonique. **[contrat]**
- **Écart trouvé : séparation des signataires.** Rien n'empêchait la clé de la porte de signer un mandat si un
  trousseau mélangeait les clés. Corrigé : rôle de clé imposé par type de document. **[contrat]**
- Type, version et clé signés ; HMAC lié au type (une signature d'`OrderCommand` ne vaut pas pour une
  `ManagementCommand`) ; flottant injecté dans une charge refusé ; clés HMAC de moins de 32 octets refusées.
  **[contrat]**
- **Réutilisation d'anciens mandats** : le contrat fournit la chaîne de versions, l'échéance obligatoire et
  l'empreinte d'enveloppe ; un ancien mandat correctement signé **reste ouvrable** tant que le registre des versions
  (jalon 1.1) n'existe pas. **[moteur, 1.1]**
- **Rotation** : vérification par `key_id` parmi les clés actives ; chevauchement HMAC au moins égal à la durée de vie
  des commandes. Outil de dépôt et de rotation **[moteur, 1.1]**.

### Comptabilité, budget et latent

- **Écart trouvé : corrections du registre.** Une `CORRECTION` n'appartenait à aucune famille : corriger un résultat
  réalisé n'aurait pas modifié la performance ni le budget de perte. Corrigé : `corrected_kind` obligatoire.
  **[contrat]**
- **Écart trouvé : date effective.** Une écriture pouvait porter une date effective future. Corrigé. **[contrat]**
- **Écart trouvé : portée du budget.** Un mandat à plusieurs comptes aurait eu un registre et un budget par compte,
  multipliant la perte acceptable. Corrigé pour le réel (un seul compte) ; en démo, un registre par (mandat, compte)
  est documenté (ADR 0025). **[contrat]**
- Positions à cheval sur plusieurs cycles : latent valorisé à la borne et reporté une fois (propriété testée).
  **[contrat]** ; égalité du latent reporté avec la clôture précédente **[moteur, 1.6]**.
- Gains latents jamais en réserve ni retirables ; budget consommé par les pertes latentes, jamais reconstitué par les
  gains latents ; verrou du budget maintenu après remontée. **[contrat]**
- Un nouvel identifiant de mandat ouvre un nouveau registre : décision signée du propriétaire, documentée comme risque
  résiduel (§10).

### Ordres, réconciliation, gestion

- **Écart trouvé : commentaire d'ordre.** Le commentaire n'était pas lié à `command_id` alors que la réconciliation
  d'une commande UNKNOWN repose sur lui. Corrigé pour les commandes d'ouverture et de gestion. **[contrat]**
- **Écart trouvé : ordres au marché.** Sans prix d'entrée, l'ordre stop/objectif n'était pas vérifié (achat avec
  objectif sous le stop accepté). Corrigé. **[contrat]**
- Doublons : `command_id` clé d'idempotence, durée de vie de 5 minutes, signature liée au contenu. Unicité en base et
  machine à états « au plus une fois » **[moteur, 1.2 et 1.7, AC1-12]**.
- Exécutions partielles : `PARTIALLY_FILLED` exige prix et volume ; un volume exécuté supérieur à la commande, le
  reliquat d'un ordre en attente et l'agrégation des transactions d'entrée **[moteur, 1.7]**.
- Concurrence : deux commandes de gestion sur une même position (par exemple fermeture et rapprochement du stop)
  doivent être sérialisées par position **[moteur, 1.7]** ; la passerelle relit l'état avant l'envoi.
- Redémarrages et opérations interrompues : statut UNKNOWN puis réconciliation par commentaire et numéro magique,
  jamais de renvoi ; clôture de cycle après réconciliation **[moteur, 1.6 et 1.7 ; S3]**.

### Limites, réel, coffre-fort, certificats

- Limites hiérarchiques : partage statique vérifié ; toute requête consomme à tous les niveaux ; au redémarrage, seaux
  vides (le débit reste borné par le remplissage). **[contrat]** ; limiteur **[moteur, 1.6]**.
- Réel : ordres, gestion et comptes réels refusés par le code ; aucun document ni configuration réels dans le dépôt
  (test). **[contrat]**
- Coffre-fort : deux contrats import-linter ; `ScopedSecretStore` par préfixe ; noms validés. **[contrat]** ; DPAPI par
  compte de service **[moteur, 1.1, AC1-05]**.
- **Écart trouvé : certificats.** `covers()` ignorait les règles de dimensionnement qualifiées : un mandat au plafond
  de dimensionnement plus élevé aurait été couvert. Corrigé. **[contrat]** ; vérification de la signature de la porte
  et du registre des certificats **[moteur, 1.6 ; lot 5]**.

## 4. Anomalies supplémentaires identifiées

| N° | Anomalie | Gravité | Traitement |
| --- | --- | --- | --- |
| R1 | Malléabilité Unicode des enveloppes signées | Moyenne | Corrigée |
| R2 | Rôle des clés non lié au type de document | Haute | Corrigée |
| R3 | Corrections du registre hors performance et budget | Haute | Corrigée |
| R4 | Date effective future dans le registre | Faible | Corrigée |
| R5 | Budget démultiplié par un mandat à plusieurs comptes | Haute | Corrigée en réel ; documentée en démo |
| R6 | Commentaire d'ordre non lié à `command_id` | Haute | Corrigée |
| R7 | Ordre stop/objectif non vérifié au marché | Moyenne | Corrigée |
| R8 | Certificat ignorant le dimensionnement | Moyenne | Corrigée |
| R9 | Port 5433 déclaré par le projet Epicure | Moyenne | Port 5434 par défaut, variable `TRADERIA_PG_PORT` |
| R10 | Devise du compte supposée USD (budget en USD, registre dans la devise du compte) | Moyenne | Hypothèse H-ACC-02, vérification en S1 |
| R11 | Définition d'origine des expériences S1 à S3 non transmise | Faible | Définition reconstituée, à confirmer |
| R12 | `.wslconfig` global écrit par le projet BRVM (10 Go, 6 processeurs) | Information | Proposition, rien d'appliqué |
| R13 | Plusieurs règles de refus non exercées par les tests | Faible | 23 tests ajoutés ; couverture des contrats 97 % |

## 5. Corrections complémentaires réalisées

Toutes avec tests, sans affaiblir aucun test existant :

- `SignedEnvelope` : rôle de clé par type (`SIGNER_ROLE_BY_DOC_TYPE`) ;
- `open_envelope` : charge déjà canonique exigée ;
- `chain_hash` : empreinte des enregistrements chaînés ;
- `LedgerEntry` : `corrected_kind`, `effective_kind`, `effective_at <= recorded_at` ;
- `OrderCommand` et `ManagementCommand` : commentaire `order_comment(command_id)` ;
- `_check_levels` : stop et objectif au marché ;
- `QualificationCertificate.covers(..., sizing=...)` ;
- `Mandate` réel : un seul compte.

Côté exploitation et documentation :

- `ops/dev/docker-compose.yml` :
  - port 5434 par défaut ;
  - image `postgres:16.15` épinglée par empreinte ;
  - plafonds de 1 Go et 2 processeurs.
- Runbook :
  - `install-poste-dev.md` : installations faites, constat des ports, étude WSL2 ;
  - `experiences-s1-s3.md` : nouvelle ;
  - `xm-facts.md` : hypothèse H-ACC-02.
- ADR 0022, 0023, 0025, 0029 et `docs/contracts/README.md` mis à jour.

## 6. CI Linux et Windows

La PR n°1 (`lot1/jalon-1.0-contrats` → `main`) a été ouverte et **fusionnée dans `main` par le compte du
propriétaire** (`Phataf`) le 2026-12-06 à 11:39 UTC, avant cette revue (commit de fusion `044daa6`, qui contient
`5e7ef4f`). La CI a tourné deux fois, toutes deux **réussies** (constat par l'API publique de GitHub) :

| Exécution | Déclencheur | Commit | Linux (`ubuntu-latest`) | Windows (`windows-latest`) | Gitleaks |
| --- | --- | --- | --- | --- | --- |
| 47644868585 | PR n°1 | `5e7ef4f` | Réussie (18 s) | Réussie (54 s) | Réussie |
| 47644989084 | Poussée sur `main` | `044daa6` | Réussie (15 s) | Réussie (51 s) | Réussie |
| 47648080782 | PR n°2 | `aaa5e92` (commits de la revue) | Réussie | Réussie | Réussie |

Étapes réussies sur chaque système : `uv sync --locked` (cohérence d'`uv.lock`), `ruff check`, `ruff format --check`,
`mypy`, `lint-imports`, `pytest -m "not demo"` avec couverture (y compris la validation des 64 schémas JSON),
`check_branch_coverage.py`.

Les deux premières exécutions portent sur l'état d'avant la revue. La PR n°2 (commits de la revue `7e39b66`,
`6ff9581`, `aaa5e92`) a été vérifiée par l'exécution 47648080782 : **toutes les étapes réussies** sous Linux et
Windows, Gitleaks compris.

## 7. Gitleaks

Gitleaks 8.29.1 installé localement (§ installation) :

- `gitleaks git --config .gitleaks.toml --redact` : 4 commits analysés, **aucune fuite** ;
- `gitleaks git --pre-commit` : modifications en cours, **aucune fuite** ;
- `gitleaks dir .` : 26 signalements, **tous dans `.venv`** (bibliothèques tierces ignorées par git : exemples de
  clés de tests de `numpy`, `pyarrow`, `google-auth`, etc.), aucun dans les fichiers du dépôt.

En CI (gitleaks-action, 8.29.1) : réussi sur la PR n°1, sur `main` et sur la PR n°2.

## 8. Résultats définitifs des tests (poste Windows)

| Contrôle | Résultat |
| --- | --- |
| `uv lock --check` | Réussi |
| `pytest -m "not demo"` | **289 réussis**, 0 échec, 0 ignoré |
| Couverture | 97 % au total (contrats : `ledger.py` et `documents.py` 100 %, `orders.py` 99 %, `control.py` 98 %, `signing.py` 98 %) |
| Branches critiques | Contrôle et passerelle sans code : « en attente » |
| ruff, ruff format | Propres |
| mypy strict | Aucune erreur (63 fichiers) |
| lint-imports | 7 contrats respectés |
| Schémas | 64 à jour |
| Tests `demo`, `windows` dépendant de MT5 | **Non exécutés** (aucun terminal) |

## 9. Critères d'acceptation

| Critère | État |
| --- | --- |
| AC1-01 (vérifications Linux et Windows, CI verte) | **Satisfait** : CI verte sous Linux et Windows pour `5e7ef4f`, `044daa6` et la PR n°2 (`aaa5e92`) |
| AC1-02 (contrats figés, schémas à jour, ADR) | Satisfait sauf l'acte de gel lui-même (décision du propriétaire) |
| AC1-03 (aucun secret dans l'historique) | Volet historique satisfait localement (Gitleaks) ; volet « faux secret absent des journaux et tables » : jalons 1.1 et 1.2 |
| AC1-04 (mandat non signé ou altéré empêche le démarrage) | Mécanisme de vérification prêt et testé ; démarrage : 1.1 |
| AC1-09 (réel refusé) | Refus par le code testé ; contrôle complet de l'ADR 0006 : 1.4 |
| AC1-11, AC1-14 (signature, échéance, gestion du stop) | Partie contrat satisfaite ; passerelle : 1.7 |
| AC1-10 (reconnexion) | Paramètres contractuels conformes ; comportement : 1.4 |
| Autres critères de la porte 1 | En attente de leurs jalons |

## 10. Risques résiduels

1. Rejeu d'un ancien mandat valide tant que le registre des versions n'existe pas (1.1) ; aucun service ne charge de
   mandat avant ce jalon.
2. Nouveaux identifiants de mandat : chacun ouvre un registre et un budget neufs ; c'est une décision signée du
   propriétaire, à rendre visible dans les rapports.
3. Hypothèses XM non vérifiées (H-ACC-01, H-ACC-02, H-SYM-01, H-SYM-02, H-RATE-01, H-VAULT-01) : un écart peut
   exiger une nouvelle version d'un contrat figé.
4. Garanties [moteur] listées au §3 : au plus une fois, sérialisation par position, réconciliation, clôture pendant
   une commande UNKNOWN, gardien.
5. Configuration WSL2 partagée entre projets : toute modification affecte BRVM, ziga, Epicure et vision-plateforme.
6. `main` contient déjà le jalon 1.0 d'avant la revue (PR n°1 fusionnée) : tant que la PR n°2 n'est pas fusionnée,
   `main` ne contient pas les 8 corrections de contrat de la revue. Aucun service ne s'exécute à partir de `main`
   à ce stade, donc sans effet opérationnel.

## 11. État de la pull request

- PR n°1 : **fusionnée** dans `main` le 2026-12-06 à 11:39 UTC par le compte du propriétaire, CI verte.
- Commits de la revue (`7e39b66`, `6ff9581`) poussés sur `lot1/jalon-1.0-contrats`, hors de `main`, sans conflit.
- PR n°2 (https://github.com/Phataf/ai-trader/pull/2) : ouverte le 2026-12-06 après `gh auth login` par le
  propriétaire ; **fusionnée par le compte du propriétaire à 12:16:36 UTC** (commit de fusion `e8a88f7`). Elle
  contenait les quatre commits de la revue (`7e39b66`, `6ff9581`, `aaa5e92`, `dc79b0c`). Le job Windows de son
  dernier commit s'est terminé, vert, à 12:17:02 UTC, après la fusion (voir §13).
- `main` n'exige aucune vérification avant fusion (pas de protection de branche) : réglage GitHub laissé au
  propriétaire.
- Aucune fusion ni poussée forcée de ma part.

## 12. Plan détaillé du jalon 1.1

Voir `docs/NEXT_STEPS.md`. Ordre : tests d'abord pour le registre des versions de mandat et le filtre de rédaction.

1. `traderia.config` : chargement des configurations ; lecture des enveloppes par `open_envelope` avec trousseaux par
   rôle (`config/keys/owner-*.pub`, `gate-*.pub`).
2. Registre des versions de mandat :
   - refus d'une version inférieure ou égale à la version en vigueur, d'une succession rompue, d'une enveloppe déjà
     vue ou d'un mandat expiré ;
   - délai de 24 h compté à la réception ;
   - suspension si l'écart d'horloge avec le serveur MT5 dépasse le seuil.
3. `traderia.vault` : `SecretStore` DPAPI (keyring, repli DPAPI direct ; H-VAULT-01) ; portée par service ; CLI de
   dépôt et de rotation de la clé HMAC (chevauchement ≥ 5 minutes).
4. Horloge (`Clock`) système et figée ; échantillons d'horloge.
5. `traderia.observability` : structlog JSON, filtre de rédaction (faux secret injecté absent des journaux, AC1-03).
6. Audit chaîné (`AuditEvent` et `chain_hash`), vérification de la chaîne (AC1-07 : la partie base vient en 1.2).
7. Critères visés : AC1-04, une partie d'AC1-03, d'AC1-05 et d'AC1-07.

## 13. Finalisation du jalon 1.0 (décisions du propriétaire du 2026-12-06)

**PR et CI.**

| Exécution | Déclencheur | Commit | Linux | Windows | Gitleaks |
| --- | --- | --- | --- | --- | --- |
| 47648286322 | PR n°2 | `dc79b0c` (dernier commit) | Réussie (12:16:23) | Réussie (**12:17:02**) | Réussie (12:16:19) |
| 47648336679 | Poussée sur `main` | `e8a88f7` (fusion de la PR n°2) | Réussie | Réussie | Réussie |

La PR n°2 a été fusionnée à 12:16:36 UTC, donc **26 secondes avant la fin du job Windows**. Le résultat a été vert,
mais la fusion a précédé la fin des contrôles. GitHub n'enregistre aucune demande de fusion automatique
(`autoMergeRequest` nul), et la fusion automatique est désactivée dans les réglages du dépôt. Le dépôt est public,
sans protection de branche ni ensemble de règles. Une protection est proposée, non appliquée :
`docs/runbook/protection-branche-main.md` et `ops/github/ruleset-main.json`. Elle impose :
- une PR obligatoire ;
- les trois contrôles requis et verts sur le dernier commit, avec une branche à jour ;
- ni force-push ni suppression de `main` ;
- aucun contournement, même par l'administrateur.

La finalisation est sur une nouvelle branche, `lot1/jalon-1.0-finalisation` (depuis `e8a88f7`), et passe par la
PR n°3.

**Ajouts.**

- **ADR 0030** : trois expériences de démo indépendantes (A `xm-demo-a` déterministe, B `xm-demo-b` hybride avec
  le nouveau mandat d'exemple `hybrid-demo`, C `xm-demo-c` agent). Chacune a son compte, son mandat, ses 100 USD
  virtuels et son budget de perte (exemples de 100 USD, à confirmer). Rien n'est mutualisé.
- **Budget global de perte du réel**, contrat v1 signé par une clé `owner-*` (`GlobalLossBudget`). Il couvre d'office
  tous les mandats réels, présents et futurs. Il refuse :
  - un mandat réel sans budget global ;
  - un budget de mandat ou une somme de budgets supérieurs au plafond ;
  - deux mandats réels sur un même compte.

  Sa consommation additionne celle de chaque mandat, mandats clos compris, sans compensation par les gains. Le
  verrou est obligatoire au plafond ; une baisse s'applique immédiatement, une hausse après 24 heures.
- **Vue consolidée** en brouillon v0 (`CostEntry`, `TradingExperimentResult`, `PortfolioReport`). Les coûts directs
  et partagés sont comptés une fois chacun ; la comparaison se fait après coûts directs ; aucune provenance n'est
  mélangée.
- **S1 à S3** réécrites selon les définitions du propriétaire :
  - S1 : session 0, compte de service, déconnexion RDP ; repli soumis à une analyse de sécurité ;
  - S2 : `keyring` et DPAPI sous compte de service ;
  - S3 : plusieurs processus sur un terminal.

  Les anciennes vérifications sont conservées en V1 à V3. Hypothèses ajoutées : H-MT5-01 et H-MT5-02. Rien n'est
  exécuté.
- **WSL2** : `.wslconfig` sauvegardé octet pour octet (`.wslconfig.brvm-2026-12-06`, SHA-256 `7A92C6FE…81CD`). Le
  fichier lui-même n'est pas modifié. Proposition : `ops/dev/wslconfig.proposed.ini`. Les conséquences par projet et
  les procédures d'application et de restauration sont décrites (`install-poste-dev.md` §4). `autoMemoryReclaim` se
  règle dans `[experimental]` ; sa valeur par défaut documentée est `dropCache`. Aucun redémarrage n'a été fait.
- **PostgreSQL** : port 5434 vérifié libre le 2026-12-06 (aucune écoute, aucun conteneur). Il sera revérifié avant
  le démarrage au jalon 1.2.

**Vérifications locales après finalisation** (poste Windows, réellement exécutées) :
- `uv lock --check` réussi ;
- `pytest -m "not demo"` : **320 réussis** (289 + 31), couverture 98 % (`portfolio.py` et `documents.py` 100 %,
  `control.py` 99 %) ;
- ruff, ruff format, mypy strict et lint-imports (7 contrats) propres ;
- 70 schémas à jour ;
- Gitleaks : historique et modifications indexées sans fuite ; `gitleaks dir` relève 26 signalements, tous dans
  `.venv` ; aucune exclusion ajoutée à `.gitleaks.toml`.

La CI de la PR n°3 est consignée dans le compte rendu au propriétaire et sera reportée ici au commit du gel.

**Critères.**
- AC1-01 : satisfait pour les commits fusionnés ; à reconfirmer sur le dernier commit de la PR n°3.
- AC1-02 : satisfait, sauf l'acte de gel lui-même.
- Les autres critères gardent l'état du §9.

## 14. Gel des contrats et version 0.3.0 (validation définitive du 2026-12-06)

**Condition du gel.** Le propriétaire exigeait la CI verte de la PR n°3. Les trois contrôles étaient réussis sur son
dernier commit `48574b2` (exécution 47649991899 : Gitleaks 12:34:11, Linux 12:34:23, Windows 12:34:45). La PR a
ensuite été fusionnée par le propriétaire à 13:11:59 UTC (`94c3a1b`). La CI de `main` après fusion est verte
(exécution 47653568236).

**Protection de `main`.** L'ensemble de règles `main-protegee` (identifiant 28869258) est appliqué sur autorisation
du propriétaire :
- PR obligatoire, fils résolus ;
- `quality (ubuntu-latest)`, `quality (windows-latest)` et `secrets-scan` requis, rattachés à GitHub Actions, sur
  le dernier commit d'une branche à jour ;
- ni force-push ni suppression ;
- `bypass_actors` vide (`current_user_can_bypass: never`) ;
- **aucune approbation exigée**. Le paramètre `require_extra_approval_for_unattributed_changes`, activé d'office par
  GitHub, a été désactivé.

Le propriétaire unique peut donc toujours fusionner une PR verte et à jour, et rester maître de l'ensemble de règles.

**Visibilité.** Le dépôt est public. Le passage en privé est demandé. Sur GitHub Free, les branches protégées d'un
dépôt privé relèvent de GitHub Pro : les options A à D sont présentées dans `docs/runbook/protection-branche-main.md`,
et rien n'est changé sans un choix du propriétaire.

**Application du gel.**
- Le stash `stash@{0}` (« freeze-0.3.0 », `fa9fb20`, base `dc79b0c`) ne touchait ni contrat, ni schéma, ni test :
  seulement les statuts d'ADR, la version et deux en-têtes. Il ne réintroduit donc aucune ancienne version des
  contrats.
- Il a été appliqué par `git stash apply` (non destructif) sur `lot1/jalon-1.0-gel`, depuis `94c3a1b`. Les deux
  conflits (index des ADR, maturité des contrats) ont été résolus en faveur de l'état de l'ADR 0030 (55 et 15
  modèles).
- Toutes les lignes du stash sont intégrées, sauf trois remplacées volontairement : l'introduction du CHANGELOG et
  les anciens compteurs 52 et 12.
- Le stash est supprimé seulement après le commit.

**Résultat.**
- ADR 0022 à 0030 acceptées ; version 0.3.0 (`pyproject.toml`, `traderia.__version__`, `uv.lock`).
- 55 modèles figés (`FROZEN_V1`) ; 15 brouillons **non figés** (`DRAFT_V0`).
- La version du format d'un contrat (`CONTRACT_VERSION` = 1), son état (figé ou brouillon) et la version du projet
  sont distingués dans `docs/contracts/README.md`.
- Budgets de démo A, B et C confirmés : 100 USD de capital et 100 USD de budget de perte chacun. La règle de
  comparabilité est ajoutée à l'ADR 0030 ; l'alignement des mandats d'exemple est une question ouverte.

**Vérifications locales** (poste Windows, après le gel, réellement exécutées) :
- `uv sync --locked` et `uv lock --check` réussis ; `traderia.__version__` = 0.3.0 ;
- `pytest -m "not demo"` : **320 réussis**, couverture 98 % ; branches critiques « en attente » ;
- ruff, ruff format et mypy strict propres ; lint-imports : 7 contrats respectés ;
- 70 schémas inchangés ;
- Gitleaks : historique et modifications indexées sans fuite.

La CI du dernier commit de la PR du gel est consignée dans le compte rendu au propriétaire.

**Risques résiduels.**
1. Perte de la protection si le dépôt passe en privé sur GitHub Free.
2. Fin de vie annoncée de `gitleaks-action@v2`, qui fonctionne encore au 2026-12-06 : migration vers la v3 à
   autoriser.
3. Garanties [moteur] du §3 et hypothèses XM non vérifiées, inchangées.
4. MT5 non installé ; S1 à S3 non exécutées.
5. `.wslconfig` non appliqué (reporté avant le jalon 1.2).
6. Mandats A, B et C pas encore alignés pour la comparabilité.

**Critères.**
- AC1-01 : satisfait pour `48574b2` et `94c3a1b`, à reconfirmer sur le dernier commit de la PR du gel.
- AC1-02 : satisfait par le gel.
- AC1-03 : volet historique satisfait ; volet journaux et tables au jalon 1.1.
- AC1-04 : jalon 1.1.
- AC1-09 : refus par le code ; contrôle complet au jalon 1.4.
- AC1-10, AC1-11, AC1-14 : partie contrat satisfaite ; comportement aux jalons 1.4 et 1.7.
- Les autres critères de la porte 1 restent à démontrer à leurs jalons.

