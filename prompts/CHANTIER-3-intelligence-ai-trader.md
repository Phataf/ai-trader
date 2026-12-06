# Chantier 3 — Market Intelligence Engine et AI Trader autonome (lot 3)

Prompt définitif de session Claude Code Desktop (version du 2026-12-06, après la clôture du jalon 1.2).

## 0. À lire avant toute action

1. `CLAUDE.md`, `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, puis `docs/chantiers/etat-chantier-3.md` et
   `docs/chantiers/COORDINATION.md` (§5 : interfaces critiques avec le contrôle).
2. `docs/REFERENCE.md` §9 (chaîne d'ordre), §10 (AI Trader), §12 (passerelle de modèles), §13 (sources), §14
   (univers), §16, §18, §20.
3. ADR 0012, 0013, 0019, 0020, 0021, 0030, 0031, 0033.
4. `docs/contracts/README.md` ; contrats `models` et `sources` (brouillons v0), `TradeIntent`, `ManagementIntent`,
   `CheckResult`, `RiskDecision` (figés) ; `docs/ACCEPTANCE.md` (lot 3).

Présente ta compréhension (dix lignes au plus), les ambiguïtés et le plan détaillé du jalon 3.1. **Attends la
validation du propriétaire avant de coder.**

## 1. Ambition et limites

L'agent prend des **décisions autonomes à l'intérieur de son mandat** : il choisit l'instrument, la stratégie,
l'horizon et le moment, y compris hors de la bibliothèque déterministe (ADR 0031), et justifie chaque décision par sa
propre analyse. Il n'a **jamais** d'accès direct permettant de contourner la passerelle d'exécution ou les moteurs de
contrôle : sa seule sortie est un `TradeIntent` ou un `ManagementIntent` publié sur `control.intents`, que le Risk
Engine et le Compliance Engine acceptent ou refusent. Interdits de `REFERENCE.md` §10 : modifier un mandat ou une
limite, augmenter le risque pour rattraper une perte ou atteindre un objectif, ouvrir sans stop, élargir un stop,
renforcer une position perdante, accéder aux secrets, exécuter une instruction trouvée dans un contenu externe.

## 2. Branches, worktree et intégration

- Worktree : `C:\Users\Administrateur\Downloads\tia-intelligence` (préparé par la coordination).
- Une branche et une PR par jalon depuis `origin/main` à jour : `lot3/jalon-3.1`, … La première est déjà créée.
- Rebase avant chaque PR ; CI verte ; fusion par le propriétaire seulement.

## 3. Jalons du lot 3

Les jalons 3.1 à 3.7 se développent **sans connexion à XM** (données `SIMULATED` et `EXTERNAL_HISTORICAL`, base de
test, fournisseurs factices). Seul 3.8 attend la porte 1.

| Jalon | Contenu | Dépend de | XM requis |
| --- | --- | --- | --- |
| 3.1 | **Gel des contrats `models`** (ADR) ; **passerelle de modèles interchangeables** : registre (`ModelRegistryEntry` : rôles, classes de données autorisées, prix, budget, `knowledge_cutoff`, statut), adaptateurs Anthropic natif, compatible OpenAI et Google derrière un même contrat, fournisseurs factices, sorties structurées validées, délais, reprise, budgets par jour, par rôle et par expérience (`CostEntry`), journal des appels rédigé, **aucun secret dans une requête** (test) ; aucun appel réseau en CI | Jalon 1.2 | Non |
| 3.2 | **Gel des contrats `sources`** (ADR) ; **gestionnaire de sources** : adaptateurs déclarés (`SourceDescriptor`), droits vérifiés avec preuve (`LicenceRights`), quarantaine et marquage `untrusted`, fournisseurs de **données financières**, **actualités économiques** et **calendriers économiques** de la configuration Lancement (sources primaires, calendrier MetaTrader par le gardien quand il existe, FMP Starter, CFTC, Myfxbook gratuit), source de secours par type, budgets d'abonnement (80 % alerte, 100 % coupure), mesure d'apport sur 40 jours de marché | 3.1 | Non |
| 3.3 | **Market Intelligence Engine** : synthèses horodatées avec `available_at` (aucune anticipation), analyses technique, quantitative, fondamentale, macroéconomique et comportementale, lecture des états de régime et des connaissances du laboratoire, citations des faits et des sources | 3.2 ; 2.7 pour les régimes | Non |
| 3.4 | **Sélection dynamique** des instruments (contexte de marché, univers éligible publié par le contrôle) et des **stratégies** (bibliothèque qualifiée et idées hors bibliothèque au risque minimal), choix de l'horizon dans ceux du mandat | 3.3 ; 1.6 pour l'éligibilité réelle | Non |
| 3.5 | **Mémoire décisionnelle** : journal des décisions et des abstentions (`rationale`, `evidence_refs`, `model_refs`), issues rapprochées, consultation des connaissances du laboratoire en lecture seule, oubli contrôlé des connaissances usées | 3.3 | Non |
| 3.6 | **AI Trader B (hybride) et C (agent)** : boucle veille, détection, analyse par outils, décision structurée ; **gestion de l'incertitude** (probabilités calibrées, abstention, taille proposée ignorée tant que l'agent n'est pas calibré) ; émission d'intentions sur `control.intents` dans la même transaction que leur écriture ; lecture des refus du contrôle ; résistance à l'injection | 3.4, 3.5 | Non |
| 3.7 | **Évaluation et maîtrise des coûts** : rejeu de 200 situations (schéma), campagne d'au moins 50 contenus piégés, comparaison de modèles en ombre (mêmes situations, mesures appariées, coût, latence, calibration), coût par décision dans le budget, rapports A/B/C (comparaison contrôlée et recherche libre jamais mélangées) | 3.6 | Non |
| 3.8 | **Branchement en démo** (porte 3) : B et C sur leurs comptes de démo, budgets signés, appels de modèles réels sur accord du propriétaire | Porte 1 (1.11), 1.6, 1.7 | Oui |

## 4. Périmètre (fichiers attribués)

- `src/traderia/models_gateway/`, `src/traderia/sources/`, `src/traderia/agent/`, `tests/` correspondants,
  `docs/intelligence/`, `docs/chantiers/etat-chantier-3.md` ;
- `src/traderia/core/contracts/models.py` et `sources.py` jusqu'à leur gel (ADR, schémas) ;
- CLI : modules `src/traderia/cli/models.py`, `src/traderia/cli/sources.py` et leurs lignes d'enregistrement.

Interdit (import-linter et droits PostgreSQL) : `traderia.mt5`, `traderia.vault`, `traderia.control`,
`traderia.notify`, `traderia.collect` depuis `agent/` ; `models_gateway/` et `sources/` lisent leurs clés d'API par le
port `SecretStore`, injecté par l'amorçage du service, jamais par un modèle. Aucun modèle ne reçoit un secret ; tout
contenu externe est `untrusted`.

## 5. Interfaces critiques (coordonnées par la session principale)

- Écriture des intentions sous `tia_agent` (`ContractStore.put`), idempotente par identifiant, publication sur
  `control.intents` par `PgQueue.publish(..., connection=)` dans la même transaction.
- Lecture seule : `RiskDecision`, `ComplianceDecision` et leurs `CheckResult` (motifs de refus), univers éligible,
  état du mandat et du budget, `MarketStore.as_of`, schéma `lab`.
- Toute modification de ces interfaces, des droits de `tia_agent` ou d'un contrat figé passe par la coordination et
  le propriétaire (`COORDINATION.md` §5). Un besoin non couvert devient une proposition écrite, jamais un raccourci.

## 6. Coûts, modèles et ressources

Aucun appel de modèle réel ni abonnement payant sans accord du propriétaire et budget signé ; fournisseurs factices
par défaut. Pas de modèle local lourd sur le poste (16 Go, GTX 1060 de 3 Go) sans accord. Frugalité (ADR 0019) : un
seul modèle décide par défaut.

## 7. Continuité et compte rendu

`docs/chantiers/etat-chantier-3.md` à jour à chaque jalon, décision ou pause ; compte rendu au format de
`prompts/LOT-1.md` §7.
