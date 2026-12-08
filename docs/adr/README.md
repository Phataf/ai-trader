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
| 0024 | [Limites hiérarchiques des requêtes au courtier](0024-limites-hierarchiques-des-requetes.md) | Acceptée |
| 0025 | [Registre comptable en ajout seul ; cycles comme vues](0025-registre-comptable-en-ajout-seul.md) | Acceptée |
| 0026 | [Double verrou du mode réel](0026-double-verrou-du-mode-reel.md) | Acceptée |
| 0027 | [Gardien MQL5 rattaché au mandat signé](0027-gardien-mql5-rattache-au-mandat-signe.md) | Acceptée |
| 0028 | [Comportement à l'objectif atteint et aux limites de perte](0028-objectifs-atteints-et-limites-de-perte.md) | Acceptée |
| 0029 | [Environnement de développement local](0029-environnement-de-developpement-local.md) | Acceptée |
| 0030 | [Expériences indépendantes, budget global de perte du réel et vue consolidée](0030-experiences-independantes-budget-global-du-reel-et-vue-consolidee.md) | Acceptée |
| 0031 | [Comparaison contrôlée A/B/C et recherche libre en démo](0031-comparaison-controlee-et-recherche-libre-en-demo.md) | Acceptée |
| 0032 | [Activation des mandats : démo immédiate, réel différé](0032-activation-des-mandats-demo-et-reel.md) | Acceptée |
| 0033 | [Journaux chaînés : garanties, limites et source de vérité par catégorie](0033-journaux-chaines-garanties-et-sources-de-verite.md) | Acceptée (2026-12-06) |
| 0034 | [Provenance stricte : étiquetage honnête et cloisonnement des données simulées](0034-provenance-stricte-et-cloisonnement-des-donnees-simulees.md) | Acceptée (2026-12-06), précisée le 2026-12-07 (§ 4 : exécution simulée d'un backtest) |
| 0035 | [Gel des contrats du laboratoire (v1)](0035-gel-des-contrats-du-laboratoire.md) | Acceptée (2026-12-06), amendée le 2026-12-07 (protection entre flux de prix) |
| 0036 | [Décisions de statut des stratégies signées par le propriétaire](0036-decisions-de-statut-signees-par-le-proprietaire.md) | Acceptée (2026-12-07) |
| 0037 | [Gel des contrats de la passerelle de modèles et des coûts d'IA (v1)](0037-gel-des-contrats-des-modeles.md) | Acceptée (2026-12-07), gel à la fusion du jalon 3.1 |
| 0038 | [Gel des contrats du gestionnaire de sources (v1)](0038-gel-des-contrats-des-sources.md) | Proposée (2026-12-07), gel validé par le propriétaire après revue de la coordination |

Les numéros 0026 à 0029 ont été reconstitués lors de la reprise sur le poste local : le texte d'origine d'une ADR 0026
mentionnée par l'audit en ligne n'a jamais été transmis (`docs/reports/2026-12-06-audit-claude-code-online.md`).
