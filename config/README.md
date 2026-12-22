# Configuration

Aucun secret dans ce dossier. Les mots de passe, clés d'API et jetons sont dans le coffre-fort du compte de service
qui les utilise, saisis au clavier avec `traderia vault set <nom>` (lot 1).

| Fichier | Contenu | Signé |
| --- | --- | --- |
| `demo/accounts.example.yaml` | Comptes de démo : numéro, serveur, chemin du terminal, devise et levier attendus | Non (revue de code) |
| `demo/symbols.yaml` | Nom MT5 exact d'un instrument, déclaré par compte de démo avec la date et la nature du constat ; un compte ou un instrument absent n'a pas de nom, et la lecture est refusée | Non (revue de code) |
| `demo/collection.example.yaml` | Univers et rythme de collecte | Non |
| `compliance.yaml` | Limites du Compliance Engine (débits, reconnexions, pratiques interdites) | Non, modifiable seulement par ADR |
| `demo/notify.example.yaml` | Canaux de notification ; références de secrets seulement | Non |
| `demo/mandates/*.example.yaml` | Mandats rédigés par le propriétaire (risque, cycle, objectifs, dimensionnement, détention, reporting, budget de perte), convertis et signés hors du VPS | Oui, Ed25519 |
| `demo/shadow.example.yaml` | Risques, cycles et politiques de bénéfices recalculés en ombre en démo (lot 5) | Non |
| `control/evaluation_windows.yaml` | Fenêtres des portes et des évaluations, en jours de trading ou en trades, jamais en cycles (ADR 0020) | Non, modifiable seulement par ADR ; planchers imposés par le contrat |
| `models/registry.example.yaml` | Registre des modèles d'IA : rôles, classes de données autorisées, date de connaissance, prix, repli ; références de secrets seulement (ADR 0037) | Non (revue de code) |
| `models/budget.example.yaml` | Budgets d'IA par requête, jour, rôle, expérience et ombre ; coûts de fonctionnement, jamais imputés au capital | Non |
| `models/authorization.yaml` | Autorisation de dépense d'IA payante décidée par le propriétaire, livrée à `0` (aucun appel payant). Chaque plafond écrit en base vaut le minimum de la politique et de cette autorisation | Non ; ne monte que par une PR fusionnée par le propriétaire |
| `lab/variants.yaml` | Budget de variantes par famille de stratégies du laboratoire (24 au plus, décision du propriétaire du 2026-12-08) et graine de l'ordre d'exploration, en versions en ajout seul, empreintes épinglées dans `traderia.lab.library.budget` | Non ; tout changement est une nouvelle version, dans une PR qui montre l'ancienne et la nouvelle valeur |
| `lab/validation.yaml` | Seuils préenregistrés de la validation statistique du laboratoire (regards séquentiels, bootstrap, PBO, Sharpe dégonflé, témoin aléatoire, walk-forward), en versions en ajout seul, empreintes épinglées dans `traderia.lab.validation.config` | Non ; tout changement de seuil est une nouvelle version, dans une PR qui montre l'ancienne et la nouvelle valeur |
| `ui/freshness.yaml` | Seuil de fraîcheur de la photographie du compte affichée par l'interface (hypothèse `H-UI-SNAPSHOT-STALE`, 300 s, bornes 30 à 3600 s) | Non (revue de code) |
| `ops/heartbeat.yaml` | Seuils de l'état des services lus par l'API d'exploitation (jalon 1.9) : battement dégradé après 30 s, arrêté après 60 s (bornes 10 à 3600 s) ; horloge `UNQUALIFIED` tant que D3 n'a pas qualifié les horloges de l'hôte et de la base | Non (revue de code) |
| `ops/simulation-control.yaml`, `ops/simulation-loop.yaml` | Service de contrôle **simulé** seulement : faits de contrôle (intégrité, calendrier, coûts) et réglages de la boucle (délais, âge d'une cotation, intentions par passage) ; valeurs provisoires (`docs/runbook/faits-simules.md`, `docs/runbook/boucle-simulee.md`) | Non (revue de code) |
| `calendar/importance-eurusd.yaml` | Table d'importance v1 du calendrier officiel intérimaire EURUSD (ADR 0046, § 5). La liste `calendar/eurusd-official.yaml` n'est pas livrée : le propriétaire la saisit depuis les calendriers des producteurs (`docs/runbook/calendrier.md`) ; sans elle, aucune capture et les entrées sont refusées | Non ; engagée chaque jour par la vérification signée (`CalendarVerification`) qui vise sa version et son empreinte |
| `keys/*.pub` | Clés publiques : propriétaire, porte statistique | Clés publiques seulement |
| `real/` | Vide. Le mode réel exige un document de déverrouillage signé (ADR 0006), jamais créé par le code | Oui |

Copier un fichier `.example.yaml` sans le suffixe `.example` pour l'utiliser ; les copies locales restent hors du
dépôt si elles contiennent des informations propres au compte.
