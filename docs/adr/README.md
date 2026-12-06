# Décisions d'architecture (ADR)

Format : contexte, décision, conséquences, alternatives écartées. Une ADR acceptée ne se modifie pas : une nouvelle ADR la remplace.

| N° | Titre | Statut |
| --- | --- | --- |
| 0001 | [Monorepo Python et frontières de modules imposées](0001-monorepo-python-et-frontieres-de-modules-imposees.md) | Acceptée |
| 0002 | [VPS Windows unique, services séparés et comptes de service distincts](0002-vps-windows-unique-services-separes-et-comptes-de-service-di.md) | Acceptée |
| 0003 | [Connecteur MT5 par terminal, seul détenteur des identifiants](0003-connecteur-mt5-par-terminal-seul-detenteur-des-identifiants.md) | Acceptée |
| 0004 | [PostgreSQL comme état et bus interne ; Parquet et DuckDB pour les données de marché](0004-postgresql-comme-etat-et-bus-interne-parquet-et-duckdb-pour.md) | Acceptée |
| 0005 | [Chaîne d'ordre, signature HMAC et sémantique « au plus une fois »](0005-chaine-d-ordre-signature-hmac-et-semantique-au-plus-une-fois.md) | Acceptée |
| 0006 | [Séparation démo/réel et déverrouillage du réel](0006-separation-demo-reel-et-deverrouillage-du-reel.md) | Acceptée |
| 0007 | [Coffre-fort de secrets par compte de service](0007-coffre-fort-de-secrets-par-compte-de-service.md) | Acceptée |
| 0008 | [Documents signés par le propriétaire (Ed25519)](0008-documents-signes-par-le-proprietaire-ed25519.md) | Acceptée |
| 0009 | [Porte statistique non contournable](0009-porte-statistique-non-contournable.md) | Acceptée |
| 0010 | [Provenance obligatoire des données et des résultats](0010-provenance-obligatoire-des-donnees-et-des-resultats.md) | Acceptée |
| 0011 | [Gardien MQL5 et protocole de fichiers](0011-gardien-mql5-et-protocole-de-fichiers.md) | Acceptée |
| 0012 | [Passerelle de modèles agnostique et registre des modèles](0012-passerelle-de-modeles-agnostique-et-registre-des-modeles.md) | Acceptée |
| 0013 | [Gestionnaire de sources par adaptateurs et quarantaine](0013-gestionnaire-de-sources-par-adaptateurs-et-quarantaine.md) | Acceptée, modifiée par 0020 (durée d'évaluation) |
| 0014 | [AI Research Lab isolé](0014-ai-research-lab-isole.md) | Acceptée |
| 0015 | [Interface web FastAPI + React, accès VPN et passkeys](0015-interface-web-fastapi-react-acces-vpn-et-passkeys.md) | Acceptée |
| 0016 | [Notifications Telegram et courriel, commandes réduites au risque](0016-notifications-telegram-et-courriel-commandes-reduites-au-ris.md) | Acceptée |
| 0017 | [Temps, identifiants et décimaux](0017-temps-identifiants-et-decimaux.md) | Acceptée |
| 0018 | [Observabilité : journaux structurés, audit chaîné, métriques](0018-observabilite-journaux-structures-audit-chaine-metriques.md) | Acceptée |
| 0019 | [Frugalité des appels d'IA et des agents](0019-frugalite-des-appels-d-ia-et-des-agents.md) | Acceptée |
| 0020 | [Cycles financiers configurables et notions de temps indépendantes](0020-cycles-financiers-configurables-et-notions-de-temps-independantes.md) | Acceptée |
| 0021 | [Gestion des bénéfices et capital de dimensionnement plafonné](0021-gestion-des-benefices-et-capital-de-dimensionnement-plafonne.md) | Acceptée |
