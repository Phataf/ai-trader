# Faits XM : hypothèses et vérifications

Chaque information inconnue sur XM ou sur le terminal MT5 est une **hypothèse nommée** dans le code, liée à un test
en démo. La réponse vérifiée est consignée ici, avec la date, le compte de démo (référence `xm-demo-*`, jamais un
numéro de compte ni un identifiant), la version du terminal et la preuve (sortie de test, capture d'écran de
l'interface, journal). Un écart devient un scénario du `FakeBroker`.

Aucune ligne de ce document n'a encore été vérifiée : le terminal MT5 n'est pas installé sur le poste de
développement (état au 2026-12-06).

## Hypothèses nommées dans le code

| Code | Hypothèse | Où | Conséquence si elle est fausse | Vérification prévue | État |
| --- | --- | --- | --- | --- | --- |
| H-ACC-01 | Les comptes MT5 de XM sont en couverture (`ACCOUNT_MARGIN_MODE = 2`) | `core/contracts/account.py` (`ALLOWED_MARGIN_MODES`) | Compte en compensation refusé (`MARGIN_MODE_NOT_ALLOWED`) ; la passerelle raisonne par ticket de position | Jalon 1.4, photographie du compte en démo | À vérifier |
| H-ACC-02 | La devise des comptes de démo XM utilisés est l'USD : le registre est tenu dans la devise du compte et le budget de perte est exprimé en USD (`LossBudget.total_usd`) | `core/contracts/cycles.py`, `ledger.py` | Compte dans une autre devise refusé au démarrage, ou conversion explicite à décider par ADR | V1, étape 2 | À vérifier |
| H-SYM-01 | Les séances de cotation et de négociation ne sont pas exposées par le paquet Python MetaTrader5 ; le gardien les exporte (`SymbolInfoSessionQuote`, `SymbolInfoSessionTrade`) | `core/contracts/market.py` (`sessions_source`) | Si le paquet les expose, le connecteur les lit directement ; le contrat ne change pas | Jalons 1.5 et 1.8 | À vérifier |
| H-SYM-02 | La politique de remplissage RETURN n'a pas de drapeau dans `SYMBOL_FILLING_MODE` ; son usage se décide d'après le mode d'exécution et `order_check` | `core/contracts/market.py` (`FILLING_FLAGS`) | Choix du remplissage revu ; code de retour du refus consigné | Jalon 1.7, `order_check` par symbole | À vérifier |
| H-RATE-01 | Les sous-limites par terminal et par compte de `config/compliance.yaml` sont assez prudentes pour XM | `config/compliance.yaml` | Limites resserrées par une nouvelle configuration revue | Jalon 1.5 (collecte) et recette | À vérifier |
| H-VAULT-01 | Le Gestionnaire d'identification Windows (keyring) fonctionne sous un compte de service sans session interactive ; sinon repli DPAPI direct | `traderia.vault` (jalon 1.1) | Repli DPAPI direct seul | S2, sur le poste puis sur le VPS | Partiellement vérifiée (2026-12-06, poste, compte interactif) ; compte de service à vérifier |
| H-MT5-01 | Le terminal MT5 et `initialize` fonctionnent en session 0 sous un compte de service Windows et restent connectés après la déconnexion RDP | `traderia.mt5` (jalon 1.4), ADR 0002 | Repli : compte d'exécution dédié et tâche planifiée dans une session utilisateur, après analyse de sécurité validée | S1, sur le poste puis sur le VPS | À vérifier |
| H-MT5-02 | Un seul processus se connecte à un terminal donné ; un second processus se rattacherait au même terminal et pourrait le perturber (`shutdown`) | `traderia.mt5` (jalon 1.4), ADR 0003 | Verrou d'exclusivité par terminal, ou lecture partagée autorisée et documentée | S3, sur le poste puis sur le VPS | À vérifier |
| H-MT5-03 | Les codes de retour de `REFUSED_RETCODES` (`core/ports.py`) signifient un refus certain, sans exécution ; `TRADE_RETCODE_TIMEOUT`, `ERROR`, `CONNECTION` et tout code non listé laissent l'issue inconnue | `traderia.core.ports` (`classify_retcode`) | Un code tenu pour un refus alors qu'il a pu exécuter : risque de double ordre. Par prudence, la liste des refus est fermée et tout le reste est réconcilié | Jalon 1.4 (`order_check`) puis 1.7 et recette (V2) | À vérifier |
| H-FAKE-01 | Le serveur conserve au moins 31 caractères du commentaire d'ordre (le commentaire `tia:<12>` en compte 16) | `traderia.mt5.fake_broker` (`comment_max_length`) | Réconciliation par commentaire impossible si le commentaire est tronqué sous 16 caractères : identifiant raccourci, par ADR | Jalon 1.4, premier `order_check` puis V2 | À vérifier |
| H-FAKE-02 | Une exécution partielle (IOC ou RETURN) annule le reste ; sous FOK, la demande est refusée entière | `traderia.mt5.fake_broker` (`PartialFill`) | Reste laissé en ordre actif au marché (RETURN) : la passerelle doit le retrouver et l'annuler | Jalon 1.7, recette | À vérifier |
| H-FAKE-03 | Le refus d'un mode de remplissage non permis répond `TRADE_RETCODE_INVALID_FILL` (10030) ; le trading algorithmique désactivé dans le terminal répond `TRADE_RETCODE_CLIENT_DISABLES_AT` (10027) | `traderia.mt5.fake_broker` (`_check_filling`, `_validate`) | Codes remplacés dans le faux terminal et la table de décision de la passerelle | Jalon 1.4 (`order_check` en démo) | À vérifier |
| H-FAKE-04 | Les swaps sont imputés à chaque minuit du serveur suivant un jour du lundi au vendredi, triplés au jour `SYMBOL_SWAP_ROLLOVER3DAYS`, et portés par la transaction de sortie | `traderia.mt5.fake_broker` (`_apply_rollovers`) | Calendrier des swaps du faux terminal corrigé ; registre virtuel inchangé (il lit les transactions) | Jalon 1.5 (caractéristiques), positions conservées en démo | À vérifier |
| H-FAKE-05 | La marge d'un ordre en attente n'est contrôlée qu'à son déclenchement ; un déclenchement sans marge rejette l'ordre | `traderia.mt5.fake_broker` (`_trigger_pending`) | Refus dès le placement : scénario ajouté, contrôle de marge du Risk Engine inchangé | Jalon 1.7, recette | À vérifier |

## Questions du prompt du lot 1 (section 5)

| Question | Réponse | Date | Compte | Preuve |
| --- | --- | --- | --- | --- |
| Noms des symboles selon le type de compte (suffixes), symboles visibles et chemins | — | | | |
| Volume minimal, pas, distance minimale des stops, niveau de gel par symbole | — | | | |
| Modes de remplissage acceptés par symbole ; code de retour d'un mode refusé | — | | | |
| Longueur maximale du commentaire d'ordre conservée par le serveur | — | | | |
| Code de retour quand le trading algorithmique est désactivé dans le terminal | — | | | |
| Niveaux d'appel de marge et de stop-out du compte | — | | | |
| Décalage horaire du serveur et dates des changements d'heure | — | | | |
| Horaires par symbole, jours fériés, swaps (jour du triple swap), positions pendant le week-end | — | | | |
| Délais de réponse d'`order_send` ; comportement pendant une déconnexion | — | | | |
| Plusieurs processus connectés au même terminal (ADR 0003, H-MT5-02, S3) | — | | | |
| Gestionnaire d'identification Windows sous un compte de service (H-VAULT-01, S2) | Compte interactif du propriétaire : `WinVaultKeyring` retenu, écriture, relecture et effacement corrects ; DPAPI direct correct. Compte de service sans session : non vérifié | 2026-12-06 | Aucun (essai local, sans courtier) | `docs/reports/experiences/2026-12-06-S2-poste-proprietaire.md` |
| `initialize` en session 0 sous un compte de service, après déconnexion RDP (H-MT5-01, S1) | — | | | |
| Mode de compte rapporté (`ACCOUNT_TRADE_MODE`) pour un compte de démo XM | — | | | |
| Expiration serveur des ordres en attente (`SYMBOL_EXPIRATION_MODE`) par symbole | — | | | |

Les expériences S1 à S3 (définitions du propriétaire) et les vérifications complémentaires V1 à V3
(`experiences-s1-s3.md`, non exécutées) seront faites sur le poste puis refaites sur le VPS avant la recette. Aucune
n'est réussie sans preuve d'exécution réelle.
