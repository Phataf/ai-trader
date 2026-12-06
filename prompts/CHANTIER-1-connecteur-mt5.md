# Chantier 1 — Fin du lot 1 : connecteur XM/MT5, collecte, contrôle, passerelle, gardien, services, recette

Prompt définitif de session Claude Code Desktop (version du 2026-12-06, après la fusion de la PR n°7 et la clôture du
jalon 1.2). Il couvre **tous les jalons restants du lot 1, de 1.3 à 1.12**. Il complète `prompts/LOT-1.md`, qui
reste la référence détaillée de chaque jalon (§4), des hypothèses XM (§5) et du compte rendu (§7).

## 0. À lire avant toute action

1. `CLAUDE.md` (règles absolues), `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, puis `docs/chantiers/etat-chantier-1.md`
   (état propre à ce chantier : il prime sur la mémoire de la conversation).
2. `docs/chantiers/COORDINATION.md` : fichiers attribués, fichiers transversaux, migrations, interfaces critiques.
3. `prompts/LOT-1.md` (§3 contraintes, §4 jalons 1.3 à 1.12, §5 hypothèses, §7 compte rendu).
4. `docs/REFERENCE.md` §4 à §9, §14, §15, §18, §19 ; ADR 0002 à 0011, 0016 à 0018, 0020, 0021, 0024 à 0028,
   0030, 0032, 0033.
5. `docs/contracts/README.md`, `src/traderia/core/contracts/`, `docs/TESTING.md`, `docs/ACCEPTANCE.md` (AC1-01 à
   AC1-35).
6. `docs/runbook/install-poste-dev.md` §1 (MT5 et MetaEditor), `docs/runbook/experiences-s1-s3.md`,
   `docs/runbook/xm-facts.md`, `docs/runbook/points-de-controle.md`, `mql5/README.md`.
7. `docs/reports/jalon-1.2.md` §12 (interfaces stabilisées du stockage).

Présente ensuite ta compréhension (dix lignes au plus), les ambiguïtés trouvées et le plan détaillé du **premier
jalon** avec ses fichiers. **Attends la validation du propriétaire avant de coder.**

## 1. Branches, worktree et intégration

- Worktree : `C:\Users\Administrateur\Downloads\tia-lot1` (préparé par la session de coordination).
- Une branche et une PR par jalon, créées depuis `origin/main` à jour : `lot1/jalon-1.3`, `lot1/jalon-1.4`, …,
  `lot1/jalon-1.12`. La première (`lot1/jalon-1.3`) est déjà créée dans le worktree.
- Rebase sur `origin/main` avant chaque PR ; CI verte sur le dernier commit : `quality` (Linux et Windows),
  `integration-pg`, `secrets-scan`. **Fusion par le propriétaire seulement**, jamais automatique.
- Un jalon peut commencer sur une nouvelle branche pendant que la PR du précédent attend, si ses fichiers ne se
  recouvrent pas ; sinon, attendre la fusion.

## 2. Ordre des jalons

L'ordre suit le chemin critique vers la porte 1 et occupe les temps d'attente du propriétaire (installation de MT5,
création des comptes de démo) :

| Ordre | Jalon | Terminal XM requis | Point d'arrêt |
| --- | --- | --- | --- |
| 1 | 1.3 Port courtier et `FakeBroker` | Non | Fin de jalon |
| 2 | 1.4 Connecteur MT5 : code, tests contre `FakeBroker` et simulateur du paquet | Non, jusqu'au point d'arrêt | **Avant la première connexion à un compte de démo** |
| 3 | 1.6 Risk Engine, Compliance Engine, cycles, commandes signées (tests d'abord) | Non | Fin de jalon ; toute règle de contrôle nouvelle passe par le propriétaire |
| 4 | 1.4 suite : connexion en démo, S1, S3, V1, hypothèses H-ACC, H-SYM, H-MT5 | Oui (démo) | Accord pour chaque expérience |
| 5 | 1.5 Collecte des données XM (`traderia.collect`) | Oui pour la preuve, non pour le code | Lancement de la collecte continue |
| 6 | 1.7 Passerelle d'exécution | Non pour le code ; oui pour V2 | **Avant le premier ordre en démo** |
| 7 | 1.8 Gardien MQL5 et arrêt d'urgence | MetaEditor pour compiler | Premier chargement de l'EA sur le terminal de démo |
| 8 | 1.9 Notifications, API minimale, CLI, chien de garde | Non | Création du robot Telegram par le propriétaire |
| 9 | 1.10 Exploitation (services Windows, sauvegardes, points de contrôle automatiques) | Non | Toute installation de service sur le poste |
| 10 | 1.11 Recette en démo (porte 1) | Oui | Lancement de la campagne, puis rapport |
| 11 | 1.12 Premier trader déterministe XAU-ORB au mandat M1 | Oui | Démarrage |

## 3. Périmètre (fichiers attribués)

Modifiables par ce chantier (détail et exceptions : `docs/chantiers/COORDINATION.md` §2) :

- `src/traderia/mt5/` : session, vérification du compte et du mode, ordonnanceur à un seul fil d'appel, découverte
  des symboles, horloge du serveur, passerelle et réconciliation, pont du gardien, `FakeBroker` ;
- `src/traderia/collect/` (créé vide, déjà intégré aux contrats `import-linter`) : collecte, qualité, rattrapage,
  rapport quotidien ;
- `src/traderia/control/` : Risk Engine, Compliance Engine, commandes signées, arrêt d'urgence, porte statistique
  (vérification du certificat seulement) ; `src/traderia/cycles/` ; `src/traderia/strategies/xau_orb*` (1.12) ;
- `src/traderia/notify/`, `src/traderia/api/ops/` (routes d'exploitation du 1.9), `src/traderia/cli/` (modules
  `mt5.py`, `collect.py`, `control.py`, `ops.py` et leur ligne d'enregistrement) ;
- `mql5/`, `ops/windows/`, `ops/vps/` ;
- `tests/` correspondants, `docs/runbook/` (sauf fichiers d'autres chantiers), `docs/runbook/xm-facts.md`,
  `docs/reports/gate-1.md`, `docs/chantiers/etat-chantier-1.md`.

Coordonné (proposition, puis accord du propriétaire par la session de coordination, voir `COORDINATION.md` §3) :
`src/traderia/core/` (ajout de `BrokerPort` et des ports de marché dans `core/ports.py` au jalon 1.3 : autorisé à ce
chantier seul, PR relue par la coordination), contrats figés (ADR), migrations Alembic (numéro réservé auprès de la
coordination), `pyproject.toml` et `uv.lock`, `.github/workflows/`, `config/compliance.yaml`, `config/control/`,
`storage/` (correctif seulement), `CLAUDE.md`, `docs/adr/`, `CHANGELOG.md`, `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`.

## 4. Exigences propres au connecteur XM

- **Windows natif**, Python 3.13 géré par `uv`, paquet `MetaTrader5` (extra `mt5`, déjà épinglé dans `uv.lock`),
  terminal XM en **mode portable**, un terminal et un compte de service par compte de démo (ADR 0002, 0003).
- **Comptes de démo XM seulement** : le propriétaire crée les comptes et saisit les mots de passe avec
  `traderia vault set` ; jamais un mot de passe dans un fichier, un test, un journal ou la conversation. Le nom du
  serveur et le numéro de compte (non secrets) vont dans une configuration de démo.
- **Vérification avant toute action** : numéro, serveur, `ACCOUNT_TRADE_MODE` = démo, devise, levier, mode de marge.
  Un compte réel est refusé (ADR 0006, 0026) ; aucun code, configuration, test ou document ne vise un compte réel.
- **Découverte dynamique** des instruments chaque jour (`symbols_get`, caractéristiques, chemins, séances) ; aucun
  nom de symbole codé en dur ; classement par classe d'actifs déduit des caractéristiques.
- **Reconnexion automatique** à attente croissante bornée (`ReconnectPolicy`, AC1-10) ; issue incertaine d'un ordre =
  `UNKNOWN` puis réconciliation, jamais de renvoi.
- **Limitation des requêtes** : `RateLimitPolicy` et sous-limites par terminal et par compte de
  `config/compliance.yaml` (ADR 0024), y compris pour la collecte (une interrogation par seconde et par symbole au
  plus, budget d'historique) ; hypothèse H-RATE-01 à vérifier.
- **Contraintes contractuelles du courtier** : uniquement les interfaces officielles (terminal et paquet Python
  MetaTrader5) ; aucune exploitation de latence, d'erreur de cotation, de vulnérabilité ; pratiques interdites
  refusées par le Compliance Engine ; règles de XM relevées et datées dans `xm-facts.md`.
- **Expériences S1 et S3** (`experiences-s1-s3.md`) puis V1 à V3, chacune sur accord, avec preuves ; S2 est suivie par
  la coordination.
- **Séparation démo / réel** : double verrou (ADR 0026), `XM_REAL` jamais écrit, mode réel inaccessible.

## 5. Interfaces critiques coordonnées (contrôle ↔ AI Trader)

Ce chantier implémente le côté contrôle ; le chantier 3 en est le client. Toute modification passe par la
coordination (`COORDINATION.md` §5) :

- entrée unique : `TradeIntent` et `ManagementIntent` (contrats figés) écrits par `tia_strategy` ou `tia_agent` et
  publiés sur `control.intents` ; aucune autre entrée vers le Risk Engine ;
- sortie : `RiskDecision`, `ComplianceDecision` (`CheckResult` motivés), `OrderCommand` signée HMAC ; les refus sont
  lisibles par l'agent en lecture seule ;
- intégrité : refus de tout nouveau risque si `IntegrityReport.allows_new_risk` est faux (ADR 0033 §6) ;
- aucun composant d'IA n'importe `traderia.control`, `traderia.mt5`, `traderia.vault` ou `traderia.collect`
  (import-linter) ; les droits PostgreSQL l'interdisent aussi (tests de moindre privilège).

## 6. Ressources du poste (16 Go)

Un terminal MT5 (0,3 à 0,5 Go) à la fois sur le poste ; conteneur PostgreSQL partagé, base jetable par session de
tests ; pas de collecte continue en même temps qu'un backtest lourd du chantier 2 et l'interface en développement.

## 7. Continuité et compte rendu

- À chaque fin de jalon, de décision ou avant une pause : mettre à jour `docs/chantiers/etat-chantier-1.md` (fait,
  en cours, anomalies, branche, PR, prochain point d'arrêt, résultats de tests réellement exécutés). La coordination
  reporte dans `docs/PROGRESS.md`, `docs/NEXT_STEPS.md` et `CHANGELOG.md`.
- Compte rendu au format de `prompts/LOT-1.md` §7.
- Définition de « terminé » : `CLAUDE.md`, plus les critères AC du jalon prouvés.
