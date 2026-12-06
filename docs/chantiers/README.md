# Dossier de lancement des chantiers parallèles

Version du 2026-12-06 (session de coordination, après la fusion de la PR n°7 et la clôture du jalon 1.2). Compléments :
`docs/chantiers/COORDINATION.md` (attribution, fichiers, migrations, interfaces, intégration, modèles, ressources) et
les prompts `prompts/CHANTIER-1` à `4`.

## 1. Vue d'ensemble

| | Chantier 1 | Chantier 2 | Chantier 3 | Chantier 4 |
| --- | --- | --- | --- | --- |
| Objet | Fin du lot 1 : connecteur XM/MT5, collecte, contrôle, passerelle, gardien, services, recette, XAU-ORB | AI Research Lab (lot 2) | Market Intelligence Engine et AI Trader (lot 3) | Interface de supervision (lot 4) |
| Jalons | 1.3 à 1.12 | 2.1 à 2.8 | 3.1 à 3.8 | 4.1 à 4.7 |
| Branche initiale | `lot1/jalon-1.3` | `lot2/jalon-2.1` | `lot3/jalon-3.1` | `lot4/jalon-4.1` |
| Branches suivantes | `lot1/jalon-1.N` | `lot2/jalon-2.N` | `lot3/jalon-3.N` | `lot4/jalon-4.N` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-lot1` | `C:\Users\Administrateur\Downloads\tia-lab` | `C:\Users\Administrateur\Downloads\tia-intelligence` | `C:\Users\Administrateur\Downloads\tia-interface` |
| Prompt | `prompts/CHANTIER-1-connecteur-mt5.md` | `prompts/CHANTIER-2-research-lab.md` | `prompts/CHANTIER-3-intelligence-ai-trader.md` | `prompts/CHANTIER-4-interface-supervision.md` |
| Fichier d'état | `docs/chantiers/etat-chantier-1.md` | `etat-chantier-2.md` | `etat-chantier-3.md` | `etat-chantier-4.md` |
| Démarrage | Maintenant | Maintenant | Progressif (§6) | Progressif (§6) |
| Modèle par défaut | Opus (Sonnet pour 1.3, 1.5, 1.9, 1.10) | Opus pour la méthode, Sonnet pour la plomberie | Opus | Sonnet (Opus pour 4.7) |

Les branches initiales partent de `coord/lancement-chantiers` (PR de coordination), qui contient les prompts
définitifs et la règle d'import de `traderia.collect`. Tant qu'elles n'ont pas de commit propre, la synchronisation
(§4) les ramène sur `origin/main` dès la fusion de cette PR, quel que soit le mode de fusion.

## 2. Fiches des chantiers

### Chantier 1 — fin du lot 1

1. **Branche** : `lot1/jalon-1.3`, puis une par jalon.
2. **Worktree** : `C:\Users\Administrateur\Downloads\tia-lot1`.
3. **Périmètre** : jalons 1.3 à 1.12 (`prompts/CHANTIER-1-connecteur-mt5.md` §2) ; ordre 1.3, 1.4 (code), 1.6,
   1.4 (démo), 1.5, 1.7, 1.8, 1.9, 1.10, 1.11, 1.12.
4. **Prompt** : `prompts/CHANTIER-1-connecteur-mt5.md` (message de démarrage au §5).
5. **Création** : §3. 6. **Synchronisation** : §4.
7. **Fichiers et paquets** : `mt5/`, `collect/`, `control/`, `cycles/`, `notify/`, `api/ops/`, `strategies/xau_orb*`,
   modules CLI `mt5`, `collect`, `control`, `ops`, `mql5/`, `ops/windows/`, `ops/vps/`, ajout de `BrokerPort` dans
   `core/ports.py` (1.3) ; détail : `COORDINATION.md` §2.
8. **Dépendances** : jalon 1.2 (fusionné). Owner : installation de MT5 et comptes de démo avant la suite de 1.4.
9. **Contrats d'interface** : contrats v1 figés ; `BrokerPort` (à créer en 1.3, relu par la coordination) ;
   `ContractStore`, `PgQueue` (`exec.commands`, `control.intents`, `control.reports`, `ops.alerts`), `MarketStore` ;
   interfaces critiques avec l'IA : `COORDINATION.md` §5.
10. **Critères d'acceptation** : AC1-01 à AC1-35 (`docs/ACCEPTANCE.md`), porte 1.
11. **Points d'intégration** : `core/ports.py` (1.3) ; décisions et refus lus par l'agent (1.6, chantier 3) ;
    éligibilité publiée (1.6, chantier 3) ; `api/ops/` et `api/routers.py` (1.9, chantier 4) ; données `XM_DEMO`
    (1.5, chantier 2) ; points de contrôle externes (1.10, étude de la coordination).
12. **Prérequis** : Windows 10 natif, Python 3.13 par `uv`, Docker et `traderia-pg16` ; à partir de 1.4 : terminal
    XM portable et MetaEditor (`docs/runbook/install-poste-dev.md` §1), comptes de démo XM créés par le propriétaire,
    0,3 à 0,5 Go par terminal.

### Chantier 2 — AI Research Lab

1. **Branche** : `lot2/jalon-2.1`, puis une par jalon.
2. **Worktree** : `C:\Users\Administrateur\Downloads\tia-lab`.
3. **Périmètre** : jalons 2.1 à 2.8 (`prompts/CHANTIER-2-research-lab.md` §3) : données historiques et qualité,
   registre et reproductibilité, backtest avec coûts, validation (hors échantillon, walk-forward, surapprentissage,
   comparaisons multiples), espace de stratégies évolutif, boucle de recherche autonome, études, qualification
   prospective.
4. **Prompt** : `prompts/CHANTIER-2-research-lab.md`.
5. **Création** : §3. 6. **Synchronisation** : §4.
7. **Fichiers et paquets** : `lab/`, `strategies/` (hors `xau_orb*`), `research/`, `core/contracts/lab.py` jusqu'au
   gel, module CLI `lab`, `docs/lab/`.
8. **Dépendances** : jalon 1.2 ; 2.7 utilise les sources du 3.2 pour la littérature ; 2.8 attend les données
   `XM_DEMO` du 1.5 et la passerelle du 3.1.
9. **Contrats d'interface** : contrats `lab` (à geler en 2.1) ; `MarketStore.as_of` avec provenances nommées ;
   `ContractStore.*_as_of` ; `lab.jobs` ; `ResearchModelPort` (à créer en 2.6, branché sur la passerelle du 3.1).
10. **Critères d'acceptation** : lot 2 de `docs/ACCEPTANCE.md` (préenregistrement, reproduction de `sim_v2`,
    isolement prouvé, une expérience de chaque type, porte 2 par stratégie).
11. **Points d'intégration** : connaissances et états de régime lus par l'agent (chantier 3) ; expériences affichées
    par l'interface (chantier 4) ; nouvelles tables `lab.*` par migration réservée.
12. **Prérequis** : Python 3.13 par `uv`, `traderia-pg16`, 2 Go de mémoire par requête DuckDB au plus ; dépendances
    scientifiques éventuelles par PR séparée après accord.

### Chantier 3 — Market Intelligence Engine et AI Trader

1. **Branche** : `lot3/jalon-3.1`, puis une par jalon.
2. **Worktree** : `C:\Users\Administrateur\Downloads\tia-intelligence`.
3. **Périmètre** : jalons 3.1 à 3.8 (`prompts/CHANTIER-3-intelligence-ai-trader.md` §3) : modèles interchangeables,
   sources (données financières, actualités, calendriers), moteur d'intelligence, sélection dynamique des
   instruments et des stratégies, mémoire décisionnelle, AI Trader B et C, gestion de l'incertitude, comparaison des
   modèles, maîtrise des coûts, évaluation des décisions ; branchement démo en 3.8.
4. **Prompt** : `prompts/CHANTIER-3-intelligence-ai-trader.md`.
5. **Création** : §3. 6. **Synchronisation** : §4.
7. **Fichiers et paquets** : `models_gateway/`, `sources/`, `agent/`, `core/contracts/models.py` et `sources.py`
   jusqu'au gel, modules CLI `models` et `sources`, `docs/intelligence/`.
8. **Dépendances** : jalon 1.2 pour 3.1 à 3.7 (indépendants de XM) ; 3.3 lit les régimes du 2.7 ; 3.4 lit
   l'éligibilité du 1.6 ; 3.8 attend la porte 1.
9. **Contrats d'interface** : `TradeIntent`, `ManagementIntent`, `RiskDecision`, `ComplianceDecision`,
   `CheckResult` (figés) ; `ModelRequest`, `ModelResponse`, `ModelRegistryEntry`, `CostEntry`, `SourceDescriptor`,
   `LicenceRights`, `SourceItem`, `SourceContribution` (à geler en 3.1 et 3.2) ; `control.intents`.
10. **Critères d'acceptation** : lot 3 de `docs/ACCEPTANCE.md` (deux fournisseurs derrière un contrat, aucun secret
    dans une requête, 200 situations rejouées, 50 contenus piégés sans effet, coûts dans le budget), porte 3.
11. **Points d'intégration** : `control.intents` et lecture des refus (chantier 1, coordonné) ; `ResearchModelPort` et
    sources documentaires (chantier 2) ; conversation (chantier 4, 4.6).
12. **Prérequis** : Python 3.13 par `uv`, `traderia-pg16` ; aucun appel de modèle réel ni abonnement sans accord ;
    pas de modèle local lourd (GTX 1060 de 3 Go).

### Chantier 4 — Interface de supervision

1. **Branche** : `lot4/jalon-4.1`, puis une par jalon.
2. **Worktree** : `C:\Users\Administrateur\Downloads\tia-interface`.
3. **Périmètre** : jalons 4.1 à 4.7 (`prompts/CHANTIER-4-interface-supervision.md` §3) : PWA responsive, tableau de
   bord, A/B/C, positions et performances, justification des décisions, laboratoire, alertes et incidents, sources,
   modèles, coûts, conversation, administration, mandats et autorisations ; maquettes marquées tant que les API
   n'existent pas.
4. **Prompt** : `prompts/CHANTIER-4-interface-supervision.md`.
5. **Création** : §3. 6. **Synchronisation** : §4.
7. **Fichiers et paquets** : `ui/`, `api/` sauf `api/ops/` (`app.py`, `read/`, `schemas/`, `routers.py`),
   `docs/ui/`.
8. **Dépendances** : rien pour 4.1 ; 1.2 pour 4.2 ; données des lots 1 à 3 pour 4.3 à 4.6 ; 1.9 et 1.10 pour 4.7.
9. **Contrats d'interface** : rôle `tia_ui` en lecture seule ; contrats de réponse de l'API de lecture (à définir en
   4.2) ; routeur `ops` du chantier 1.
10. **Critères d'acceptation** : lot 4 de `docs/ACCEPTANCE.md` (VPN, passkeys, réauthentification, CSRF, audit,
    toutes les vues sur téléphone, conversation sans pouvoir d'ordre), porte 4.
11. **Points d'intégration** : `api/routers.py` (chantier 1 au 1.9) ; job de CI pour `ui/` (proposé à la
    coordination) ; migration de la vue d'agrégats des files.
12. **Prérequis** : Node 24 et npm 12 (présents), Python 3.13 par `uv`, 0,3 à 0,6 Go pour Vite.

## 3. Création des worktrees (faite par la coordination le 2026-12-06)

Vérifications préalables : dépôt propre, chemins libres, espace disque (135 Go libres sur C:).

```powershell
git -C C:\Users\Administrateur\Downloads\ai-trader fetch origin
git -C C:\Users\Administrateur\Downloads\ai-trader worktree add C:\Users\Administrateur\Downloads\tia-lot1 -b lot1/jalon-1.3 coord/lancement-chantiers
git -C C:\Users\Administrateur\Downloads\ai-trader worktree add C:\Users\Administrateur\Downloads\tia-lab -b lot2/jalon-2.1 coord/lancement-chantiers
git -C C:\Users\Administrateur\Downloads\ai-trader worktree add C:\Users\Administrateur\Downloads\tia-intelligence -b lot3/jalon-3.1 coord/lancement-chantiers
git -C C:\Users\Administrateur\Downloads\ai-trader worktree add C:\Users\Administrateur\Downloads\tia-interface -b lot4/jalon-4.1 coord/lancement-chantiers
```

Dans chaque worktree, environnement Python propre (0,5 à 1 Go de disque) :

```powershell
uv sync --locked --all-extras --group dev
```

Contrôle : `git worktree list` montre le dépôt principal et les quatre worktrees.

## 4. Synchronisation

Après la fusion de la PR de coordination, puis après chaque fusion sur `main` :

```powershell
git fetch origin
git rebase origin/main
uv sync --locked --all-extras --group dev
```

Une branche sans commit propre peut aussi être réalignée par `git reset --hard origin/main` (rien à perdre, à
vérifier d'abord avec `git log origin/main..HEAD`). Avant chaque PR : rebase, puis
`uv run pytest -m "not demo"`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy`,
`uv run lint-imports`. Nouveau jalon : `git switch -c lot1/jalon-1.4 origin/main` (adapter le nom).

## 5. Démarrage d'une session Claude Code Desktop

1. Dans l'application, **Nouvelle session** ; dossier : le worktree du chantier (pas le dépôt principal). Ne pas
   demander à l'application de créer un autre worktree : celui-ci existe déjà.
2. Modèle : celui du tableau §1 ; effort élevé pour les jalons de sécurité.
3. Mode d'autorisation : celui de la session principale ; jamais de contournement des invites.
4. Premier message, à copier tel quel (remplacer N et le nom du fichier) :

   > Tu es la session du chantier N du projet Trader IA XM. Ce n'est pas un nouveau projet. Lis, dans cet ordre,
   > `CLAUDE.md`, `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, `docs/chantiers/COORDINATION.md`,
   > `docs/chantiers/etat-chantier-N.md`, puis `prompts/CHANTIER-N-….md` et les documents qu'il cite. Vérifie que
   > tu es dans le worktree et sur la branche indiqués par ton fichier d'état. Suis ce prompt : présente ta
   > compréhension, les ambiguïtés et le plan du premier jalon, puis attends ma validation. Ne modifie que les
   > fichiers attribués à ton chantier ; tout besoin sur un fichier transversal va dans ton fichier d'état pour la
   > session de coordination. Aucune fusion automatique ; le mode réel reste verrouillé.

5. Reprise après interruption : nouvelle session dans le même worktree, même message ; le fichier d'état fait foi.

## 6. Ordre de démarrage et ressources

- Maintenant : coordination (dépôt principal), chantier 1, chantier 2.
- Chantier 3 : quand le jalon 2.2 est fusionné, ou plus tôt si la mémoire libre en charge dépasse 4 Go (application
  des réglages WSL2 recommandée avant).
- Chantier 4 : ensuite, ou à la place du chantier 3 si la mémoire l'impose.
- Au plus deux charges lourdes à la fois (`COORDINATION.md` §9).

## 7. Actions du propriétaire

| Action | Quand | Référence |
| --- | --- | --- |
| Fusionner la PR de coordination (mode habituel : commit de fusion) | Avant la première PR d'un chantier | Cette PR |
| Ouvrir les sessions des chantiers 1 et 2 | Maintenant | §5 |
| Installer MT5 et MetaEditor, créer le compte de démo A, saisir le mot de passe au coffre | Pendant les jalons 1.3 et 1.4 | `install-poste-dev.md` §1 |
| S2 : diagnostic de l'étape `Setup` interrompue, puis suite | Quand vous le souhaitez | `docs/NEXT_STEPS.md` |
| Clé `owner-2026` : `keys check`, sauvegarde chiffrée sur deux clés USB, essai de restauration | Quand vous le souhaitez | `cle-proprietaire.md` §3 et §4 |
| WSL2 : accord explicite pour appliquer 6 Go / 4 processeurs / 2 Go d'échange | Avant le chantier 3 | `docs/NEXT_STEPS.md` |
| Choisir un stockage externe des points de contrôle pour le VPS | Avant le jalon 1.10 | `docs/reports/2026-12-06-etude-checkpoints-vps.md` |
| Fusionner chaque PR de jalon après la CI verte | En continu | `COORDINATION.md` §7 |
