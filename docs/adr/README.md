# Décisions d'architecture (ADR)

Format : contexte, décision, conséquences, alternatives écartées. Une ADR acceptée ne se modifie pas : une nouvelle ADR la remplace.

| N° | Titre | Statut |
| --- | --- | --- |
| 0001 | [Monorepo Python et frontières de modules imposées](0001-monorepo-python-et-frontieres-de-modules-imposees.md) | Acceptée |
| 0002 | [VPS Windows unique, services séparés et comptes de service distincts](0002-vps-windows-unique-services-separes-et-comptes-de-service-di.md) | Acceptée |
| 0003 | [Connecteur MT5 par terminal, seul détenteur des identifiants](0003-connecteur-mt5-par-terminal-seul-detenteur-des-identifiants.md) | Acceptée |
| 0004 | [PostgreSQL comme état et bus interne ; Parquet et DuckDB pour les données de marché](0004-postgresql-comme-etat-et-bus-interne-parquet-et-duckdb-pour.md) | Acceptée |
| 0005 | [Chaîne d'ordre, signature HMAC et sémantique « au plus une fois »](0005-chaine-d-ordre-signature-hmac-et-semantique-au-plus-une-fois.md) | Acceptée, complétée par 0023 (forme canonique, rotation des clés) |
| 0006 | [Séparation démo/réel et déverrouillage du réel](0006-separation-demo-reel-et-deverrouillage-du-reel.md) | Acceptée, complétée par 0026 (double verrou) |
| 0007 | [Coffre-fort de secrets par compte de service](0007-coffre-fort-de-secrets-par-compte-de-service.md) | Acceptée |
| 0008 | [Documents signés par le propriétaire (Ed25519)](0008-documents-signes-par-le-proprietaire-ed25519.md) | Acceptée, complétée par 0023 (enveloppe, anti-rejeu) |
| 0009 | [Porte statistique non contournable](0009-porte-statistique-non-contournable.md) | Acceptée |
| 0010 | [Provenance obligatoire des données et des résultats](0010-provenance-obligatoire-des-donnees-et-des-resultats.md) | Acceptée |
| 0011 | [Gardien MQL5 et protocole de fichiers](0011-gardien-mql5-et-protocole-de-fichiers.md) | Acceptée, complétée par 0027 (configuration tirée du mandat) |
| 0012 | [Passerelle de modèles agnostique et registre des modèles](0012-passerelle-de-modeles-agnostique-et-registre-des-modeles.md) | Acceptée |
| 0013 | [Gestionnaire de sources par adaptateurs et quarantaine](0013-gestionnaire-de-sources-par-adaptateurs-et-quarantaine.md) | Acceptée, modifiée par 0020 (durée d'évaluation) |
| 0014 | [AI Research Lab isolé](0014-ai-research-lab-isole.md) | Acceptée |
| 0015 | [Interface web FastAPI + React, accès VPN et passkeys](0015-interface-web-fastapi-react-acces-vpn-et-passkeys.md) | Acceptée |
| 0016 | [Notifications Telegram et courriel, commandes réduites au risque](0016-notifications-telegram-et-courriel-commandes-reduites-au-ris.md) | Acceptée |
| 0017 | [Temps, identifiants et décimaux](0017-temps-identifiants-et-decimaux.md) | Acceptée |
| 0018 | [Observabilité : journaux structurés, audit chaîné, métriques](0018-observabilite-journaux-structures-audit-chaine-metriques.md) | Acceptée |
| 0019 | [Frugalité des appels d'IA et des agents](0019-frugalite-des-appels-d-ia-et-des-agents.md) | Acceptée |
| 0020 | [Cycles financiers configurables et notions de temps indépendantes](0020-cycles-financiers-configurables-et-notions-de-temps-independantes.md) | Acceptée, précisée par 0025 et 0028 |
| 0021 | [Gestion des bénéfices et capital de dimensionnement plafonné](0021-gestion-des-benefices-et-capital-de-dimensionnement-plafonne.md) | Acceptée, précisée par 0025 et 0028 |
| 0022 | [Évolution des contrats avant le gel (C1 à C8)](0022-evolution-des-contrats-avant-le-gel.md) | Acceptée |
| 0023 | [Forme canonique, signatures, anti-rejeu et rotation des clés](0023-canonicalisation-signatures-anti-rejeu-et-rotation-des-cles.md) | Acceptée, précisée par 0032 (activation en démo) |
| 0024 | [Limites hiérarchiques des requêtes au courtier](0024-limites-hierarchiques-des-requetes.md) | Acceptée ; **amendement** (réserve des sorties, partage du quota gardien/connecteur) approuvé le 2026-12-14, SHA-256 `7312586d…ad201`, texte pas encore sur `main` |
| 0025 | [Registre comptable en ajout seul ; cycles comme vues](0025-registre-comptable-en-ajout-seul.md) | Acceptée |
| 0026 | [Double verrou du mode réel](0026-double-verrou-du-mode-reel.md) | Acceptée |
| 0027 | [Gardien MQL5 rattaché au mandat signé](0027-gardien-mql5-rattache-au-mandat-signe.md) | Acceptée |
| 0028 | [Comportement à l'objectif atteint et aux limites de perte](0028-objectifs-atteints-et-limites-de-perte.md) | Acceptée |
| 0029 | [Environnement de développement local](0029-environnement-de-developpement-local.md) | Acceptée |
| 0030 | [Expériences indépendantes, budget global de perte du réel et vue consolidée](0030-experiences-independantes-budget-global-du-reel-et-vue-consolidee.md) | Acceptée |
| 0031 | [Comparaison contrôlée A/B/C et recherche libre en démo](0031-comparaison-controlee-et-recherche-libre-en-demo.md) | Acceptée |
| 0032 | [Activation des mandats : démo immédiate, réel différé](0032-activation-des-mandats-demo-et-reel.md) | Acceptée, complétée par 0054 (comptes de session simulée) |
| 0033 | [Journaux chaînés : garanties, limites et source de vérité par catégorie](0033-journaux-chaines-garanties-et-sources-de-verite.md) | Acceptée (2026-12-06) |
| 0034 | [Provenance stricte : étiquetage honnête et cloisonnement des données simulées](0034-provenance-stricte-et-cloisonnement-des-donnees-simulees.md) | Acceptée (2026-12-06), précisée le 2026-12-07 (§ 4 : exécution simulée d'un backtest) |
| 0035 | [Gel des contrats du laboratoire (v1)](0035-gel-des-contrats-du-laboratoire.md) | Acceptée (2026-12-06), amendée le 2026-12-07 (protection entre flux de prix) |
| 0036 | [Décisions de statut des stratégies signées par le propriétaire](0036-decisions-de-statut-signees-par-le-proprietaire.md) | Acceptée (2026-12-07) |
| 0037 | [Gel des contrats de la passerelle de modèles et des coûts d'IA (v1)](0037-gel-des-contrats-des-modeles.md) | Acceptée (2026-12-07), gel à la fusion du jalon 3.1 |
| 0038 | [Gel des contrats du gestionnaire de sources (v1)](0038-gel-des-contrats-des-sources.md) | Proposée (2026-12-07), gel validé par le propriétaire après revue de la coordination |
| 0039 | [Décision de risque pour la gestion des positions](0039-decision-de-risque-de-gestion.md) | **Approuvée** le 2026-12-14, critères de réalisation ajoutés ; texte approuvé déposé octet pour octet, SHA-256 `f3f4ce55…3390f` : le statut écrit dans le fichier reste celui du texte soumis (« proposée ») ; § 6, dernier point, corrigé le 2026-12-24 par décision du propriétaire ; le code (`lot1/gestion-0039`) n'est pas sur `main` |
| 0040 | [Couverture dans un même compte, option A](0040-couverture-dans-un-meme-compte.md) | **Approuvée** le 2026-12-14 (texte n°4, option A), SHA-256 `8b61f0b7…86121` ; texte sur `main` depuis `0b17765`, sans changement (la mention « proposée » de son en-tête date d'avant l'approbation) ; mise en œuvre par la n°93 (tâche 4.1) |
| 0041 | [Autorisation de dépense d'IA signée](0041-autorisation-de-depense-ia-signee.md) | Version de `main` : proposée. Version révisée (`lot3/adr-0041-premier-mode`, `d04aa8b`, SHA-256 `bc376f60…c632`) **approuvée le 2026-12-15 pour le premier mode seulement** ; elle remplacera ce fichier à sa fusion |
| 0042 | Clôture d'un cycle sans écriture (`lot1/adr-drafts-1.6`, `eec1ef4`, pas encore sur `main`) | Version révisée approuvée le 2026-12-15 sous critères, SHA-256 `fee41c0c…f509` |
| 0043 | Reprise signée après une limite de perte (pas encore sur `main`) | Version 5.1, avec son addendum 1 et l'erratum 1 (SHA-256 `30dc779a…13c5`), **approuvée le 2026-12-15 pour le développement hors ligne** ; les versions antérieures ne sont pas approuvées |
| 0044 | [Racine de composition `traderia.runtime`](0044-racine-de-composition-runtime.md) | Acceptée (2026-12-17), décision du propriétaire « ADR-R OUI » ; texte approuvé SHA-256 `60afad1d…ea16b` ; [amendement 1](0044-amendement-1-racine-strategy-runtime.md), seconde racine `traderia.strategy_runtime` : **Approuvée** le 2026-12-21 (`texte-proprietaire-1135.txt`), texte approuvé SHA-256 `9d4b36db…9944` |
| 0045 | [Exécutions partielles et reliquats (C9)](0045-partiels-reliquats.md) | **Acceptée** le 2026-12-18, à la fusion de la n°115 par le propriétaire ; principe approuvé le 2026-12-17 (C9 OUI) ; le statut écrit dans le fichier reste celui du texte adopté |
| 0046 | [Calendrier officiel intérimaire EURUSD](0046-calendrier-officiel-interimaire-eurusd.md) | **Acceptée** le 2026-12-18, à la fusion de la n°107 par le propriétaire ; principe approuvé le 2026-12-17 (CAL-ADR OUI) ; le statut écrit dans le fichier reste celui du texte adopté ; amendement 2 (durée de détention et fermeture du vendredi quand l'heure du serveur est en doute) : **approuvé** le 2026-12-23, décision du propriétaire du même jour ; son code suit, essais rouges d'abord |
| 0047 | [Déclaration structurée du témoin aléatoire dans `ExperimentSpec` (critère R7)](0047-declaration-structuree-du-temoin.md) | **Acceptée** le 2026-12-18, à la fusion de la n°114 par le propriétaire ; demandée par le propriétaire (texte du 2026-12-17 à 23:51, R7), accord du 2026-12-18 à 07:10 (« OUI après les vérifications prévues ») ; modifie le contrat figé `ExperimentSpec` ; le statut écrit dans le fichier reste celui du texte adopté |
| 0048 | [Constat et examen signés par le propriétaire : une déclaration, jamais une preuve du courtier](0048-constat-et-examen-signes.md) | **Acceptée** le 2026-12-19, à la fusion de la n°137 par le propriétaire (version 1.3, documentation seule : la fusion valait adoption) ; le code suit, tests d'abord ; son statut écrit dans le fichier est mis à jour ; [amendement 1](0048-amendement-1-deplacement-de-stop.md), déplacement de stop sans issue, position disparue : **approuvé** le 2026-12-22 ; [amendement 2](0048-amendement-2-reconnaitre-une-position.md), reconnaître une position par ses deux numéros, et lever une fermeture sans issue prouvée fermée : **approuvé** le 2026-12-24, la seconde partie en simulation d'abord, désactivée sur XM jusqu'à une preuve en démo ; il complète l'ADR 0056, § 4 ; documentation seule : le code suit, essais rouges d'abord |
| 0049 | [Plan de phase de recette signé : plafonds de demandes et budget de perte par phase](0049-plan-de-phase-de-recette-signe.md) | **Approuvée** le 2026-12-21 (`texte-proprietaire-1135.txt`), texte approuvé SHA-256 `3031e83e…afd2` ; les trois propositions sont retenues ; le code suit, tests d'abord. [Amendement 1](0049-amendement-1-plan-de-phase.md) **approuvé par le propriétaire le 2026-12-23**, texte approuvé SHA-256 `adef1e38…d00b` |
| 0050 | [Pire prix signé : bornes d'entrée en v3 de `RiskDecision` et `OrderCommand`](0050-pire-prix-signe-bornes-d-entree.md) | **Approuvée** le 2026-12-21 (`texte-proprietaire-1135.txt`), texte approuvé SHA-256 `246e64ae…02fa` ; les trois propositions sont retenues ; 20 points et 0,1 % restent provisoires, à mesurer en démo ; le code suit, tests d'abord |
| 0051 | [Protocole 2 entre le connecteur et le gardien](0051-protocole-2-connecteur-gardien.md) | **Approuvée** le 2026-12-21 (`texte-proprietaire-1135.txt`), texte approuvé SHA-256 `37ffacbf…3c76` ; T4 en refus d'entrée ; le code suit, tests d'abord |
| 0052 | [Fermetures signées par Python sous l'arrêt d'urgence, en seconde voie du gardien](0052-fermetures-python-arret-d-urgence.md) | **Approuvée** le 2026-12-21 (`texte-proprietaire-1135.txt`), texte approuvé SHA-256 `f87e0eba…9839` ; complète l'ADR 0027 ; le code suit, tests d'abord |
| 0053 | [Fichiers compagnons d'un jeu de données (`companion_files`)](0053-fichiers-compagnons-d-un-jeu-de-donnees.md) | **Approuvée** le 2026-12-21 (`texte-proprietaire-1135.txt`), texte approuvé SHA-256 `396b3e0e…688a` ; option B retenue ; amende l'ADR 0035 ; le code suit, tests d'abord |
| 0054 | [Service de contrôle simulé : compte, statut, mandat et clé réservés à la simulation](0054-service-de-controle-simule.md) | **Approuvée** le 2026-12-22, décisions du propriétaire du 2026-12-22 ; amende l'ADR 0032 et fait exception à l'ADR 0043, pour les comptes `sim-sNN` d'une base `SIMULATION` seulement ; le code est dans la même PR |
| 0055 | [Mémoire de l'heure du serveur, et comptes reconnus sans empreinte](0055-comptes-et-memoire-de-l-heure.md) | **Approuvée** le 2026-12-24, décision du propriétaire du même jour ; met en œuvre l'amendement 2 de l'ADR 0046, précise les ADR 0003, 0007, 0024 et 0034, et corrige une ligne de l'ADR 0048, § 3 ; documentation seule : le code et sa migration suivent, essais rouges d'abord |
| 0056 | [Un seul compte de démo XM ouvre à la fois, et la base le garantit](0056-un-seul-compte-de-demo-ouvre-a-la-fois.md) | **Approuvée** le 2026-12-24, décision du propriétaire du même jour ; précise les ADR 0003 et 0030 ; documentation seule : le code et sa migration suivent, tests d'abord ; la règle des comptes bloqués, un texte à part, est due avant le premier ordre XM : c'est l'ADR 0057 ; erratum 1 porté au texte le 2026-12-24, décision du propriétaire ; [amendement 1](0056-amendement-1-ouverture-simultanee.md), plusieurs comptes ouvrent pendant la même période : **approuvé** le 2026-12-24, sans effet avant un document signé par le propriétaire |
| 0057 | [Un compte de démo bloqué : le relancer, le retirer, ou le mettre en quarantaine](0057-compte-de-demo-bloque.md) | **Approuvée** le 2026-12-24, décision du propriétaire du même jour, la quarantaine en démo seulement ; change les invariants 5 et 6 de l'ADR 0056 pour une quarantaine seulement ; documentation seule : le code suit, avant le premier ordre XM |

Les décisions du 2026-12-14 et du 2026-12-15, avec les empreintes complètes et les critères de réalisation, sont dans
`docs/reports/2026-12-15-decisions-du-proprietaire.md`. Les projets de texte sur les clés retirées et révoquées
([`projet-cles-retirees-et-revoquees.md`](projet-cles-retirees-et-revoquees.md), approuvé dans son principe sous critères)
et sur les droits signés des sources (approuvé sous réserve du n° 8) recevront un numéro à leur adoption définitive.

Les numéros 0026 à 0029 ont été reconstitués lors de la reprise sur le poste local : le texte d'origine d'une ADR 0026
mentionnée par l'audit en ligne n'a jamais été transmis (`docs/reports/2026-12-06-audit-claude-code-online.md`).
