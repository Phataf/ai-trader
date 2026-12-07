# Faits XM : hypothèses et vérifications

Chaque information inconnue sur XM ou sur le terminal MT5 est une **hypothèse nommée** dans le code, liée à un test
en démo. La réponse vérifiée est consignée ici, avec la date, le compte de démo (référence `xm-demo-*`, jamais un
numéro de compte ni un identifiant), la version du terminal et la preuve (sortie de test, capture d'écran de
l'interface, journal). Un écart devient un scénario du `FakeBroker`.

État au 2026-12-07 : terminal MT5 installé et compte de démo A connecté dans le terminal par le propriétaire ;
**aucune connexion Python n'a encore eu lieu**. Les constats ci-dessous viennent du journal du terminal et des
fichiers d'installation, lus sans connexion (numéros de compte masqués). Les hypothèses du code restent « à vérifier »
tant que le test de démo ne les a pas confirmées.

## Constats du 2026-12-07 (poste du propriétaire, sans connexion Python)

| Constat | Valeur | Preuve |
| --- | --- | --- |
| Terminal installé | Installateur générique MetaQuotes, `C:\Program Files\MetaTrader 5\terminal64.exe`, build 6380 (fichier 5.0.0.6380) ; MetaEditor et `metatester64.exe` présents | Version du fichier ; journal « build 6380 started for MetaQuotes Ltd. » |
| Signature | `Valid`, signataire `CN=MetaQuotes Ltd., O=MetaQuotes Ltd., S=Lemesos, C=CY` (terminal, MetaEditor, désinstalleur) | `Get-AuthenticodeSignature` |
| Écart à la procédure | Pas en mode portable : données dans `%APPDATA%\MetaQuotes\Terminal\D0E8…` ; `C:\TraderIA\terminals\xm-demo-a` pas encore créé. Le propriétaire conserve cette installation jusqu'à la validation de l'instance portable dédiée | Ligne de commande du processus, `origin.txt` |
| Paquet Python | `MetaTrader5` 5.0.6231 (`uv.lock`) ; compatibilité avec le build 6380 à confirmer au premier `initialize` | `MetaTrader5.__version__` |
| Serveur du compte A | `XMGlobal-MT5 9`, courtier « XM Global Limited » ; synchronisé : 0 position, 0 ordre, 1651 symboles | Journal : « authorized on XMGlobal-MT5 9 », « terminal synchronized » |
| Mode du compte A | « demo account - hedging mode » | Journal du terminal |
| Premier compte de démo (abandonné) | Affiché en compensation (Netting), levier 1:1000 ; le serveur saisi était `my.xm.com` (site web de XM, pas un serveur MT5) : connexion jamais établie | Journal : « connection to my.xm.com lost » ; constat du propriétaire |
| Serveurs internes MCP | Le terminal ouvre un serveur MCP sur `127.0.0.1:22346` (gestion d'ordres et données du compte selon l'aide MetaQuotes) et MetaEditor sur `127.0.0.1:22345` : chemin d'ordres hors de la chaîne `TradeIntent` → Risk → Compliance. À désactiver par le propriétaire : « Outils > Options > MCP », décocher « Enable internal server » dans le terminal et dans MetaEditor ; onglet « AI Assistant » : « Trading » désactivé | Journal (« MCP started on 127.0.0.1:22346 »), `config\assistant.ini`, aide officielle MetaTrader 5 « MCP and AI → Configuration » |
| Comptes de démo | A : MT5 Ultra Low Standard, 100 USD ; B et C : MT5 Standard, 100 USD chacun. Levier affiché 1:100 dans l'espace XM ; à vérifier compte par compte par `account_info` | Déclaration du propriétaire |


## Hypothèses nommées dans le code

| Code | Hypothèse | Où | Conséquence si elle est fausse | Vérification prévue | État |
| --- | --- | --- | --- | --- | --- |
| H-ACC-01 | Les comptes MT5 de XM sont en couverture (`ACCOUNT_MARGIN_MODE = 2`) | `core/contracts/account.py` (`ALLOWED_MARGIN_MODES`) | Compte en compensation refusé (`MARGIN_MODE_NOT_ALLOWED`) ; la passerelle raisonne par ticket de position | Jalon 1.4, photographie du compte en démo | **Contredite pour un premier compte** (Netting, abandonné) : XM propose les deux modes. Compte A : couverture selon le journal du terminal (2026-12-07) ; B et C à vérifier. Le contrat n'accepte toujours que la couverture (décision du propriétaire : ne rien modifier pour accepter Netting) |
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
| H-MT5-04 | Les codes `last_error()` d'échec de liaison (`RES_E_FAIL`, `RES_E_NO_MEMORY`, `RES_E_INTERNAL_FAIL*`) sont temporaires ; identifiants, paramètres, version, fonction non prise en charge et tout code inconnu sont permanents | `traderia.mt5.errors` (`classify_error`) | Code mal classé : soit des tentatives inutiles (bornées à cinq en dix minutes), soit un arrêt à lever par `resume()` ; classement revu | Jalon 1.4, première connexion en démo, puis pannes provoquées (terminal fermé, réseau coupé) | À vérifier |
| H-MT5-05 | `copy_ticks_range`, `copy_rates_range`, `history_orders_get` et `history_deals_get` reçoivent et rendent des valeurs brutes de la même échelle que `symbol_info_tick` (UTC selon la documentation, H-CLK-01) ; les bornes passent en entiers, jamais en `datetime` naïf (lu dans le fuseau local du poste) ; la borne de fin de `copy_rates_range` est incluse | `traderia.mt5.adapter`, `traderia.mt5.timestamps` (`to_raw`) | Échelle différente entre fonctions : normalisation par fonction, revue par ADR ; l'adaptateur filtre déjà [début, fin) après coup | Jalon 1.4 en démo (`tests/demo/test_mt5_timestamps.py`, contrôles croisés), jalon 1.5 | À vérifier |
| H-MT5-06 | Une réponse vide d'`order_send` (`None`) ne permet jamais de savoir si la demande est partie : issue inconnue dans tous les cas. Seul un constat AVANT l'appel (session fermée, `terminal_info` vide ou sans liaison) garantit l'absence de transmission | `traderia.mt5.adapter` (`send`, `_ensure_link_before_send`) | Aucun : choix prudent ; une réconciliation de plus au pire | Jalon 1.7, recette (pannes provoquées) | Choix de conception |
| H-ACC-03 | Les comptes de démo XM expriment le stop-out en pourcentage (`ACCOUNT_MARGIN_SO_MODE = 0`) | `traderia.mt5.adapter` (`_verify`) | Compte refusé (`STOPOUT_MODE_NOT_PERCENT`) ; conversion à décider par ADR | Jalon 1.4, première connexion en démo | À vérifier |
| H-CLK-01 | Les heures rendues par le paquet Python (ticks, barres, historiques) sont en UTC, sans décalage, comme l'indique la documentation officielle : aucune conversion n'est appliquée (pas de double conversion) | `traderia.mt5.timestamps` (`DOCUMENTED_CONVENTION`) | Une mesure sur tick vivant qui la contredit BLOQUE la normalisation (`ClockError`) ; la convention `SERVER_LOCAL` n'est retenue que par décision du propriétaire | Jalon 1.4 en démo, marché ouvert (`tests/demo/test_mt5_timestamps.py`), puis de part et d'autre de chaque changement d'heure | À vérifier |
| H-CLK-02 | Un écart ne se mesure que sur un tick VIVANT (apparu entre deux relevés à moins de 5 s d'intervalle) ; un tick ancien (marché fermé, symbole inactif) ne donne aucune mesure. Sous `SERVER_LOCAL`, un changement d'écart n'est retenu qu'après deux mesures concordantes et s'applique aux heures postérieures | `traderia.mt5.timestamps` (`LiveTickProbe`, `measure_offset`, `TimestampNormalizer`) | Fenêtre ou tolérance revues ; valeurs brutes toujours conservées, donc historique reconvertible | Jalon 1.4 en démo, puis mesures autour du 14 et du 28 mars 2027, du 31 octobre et du 7 novembre 2027 | À vérifier |
| H-CLK-03 | Les horaires de séance (`TradingSession`) sont en heure murale du serveur, grandeur distincte des horodatages ; le fuseau du serveur se lit à une source explicite (gardien MQL5 : `TimeTradeServer() - TimeGMT()`), jamais d'une cotation | À venir (gardien, jalon 1.9 ; collecte des séances, jalon 1.5) | Horaires de séance décalés d'une heure autour des changements d'heure : relecture par le gardien | Jalon 1.9, puis autour des changements d'heure de 2027 | À vérifier |
| H-SYM-03 | La classe d'actif se déduit des devises, du chemin du symbole (`path`) et du mode de calcul ; dans le doute : `OTHER` | `traderia.mt5.discovery` (`classify_asset`) | Table de correspondance revue d'après le catalogue réel | Jalon 1.4 en démo (catalogue), jalon 1.5 | À vérifier |
| H-MT5-07 | Les serveurs MCP internes du terminal (`127.0.0.1:22346`) et de MetaEditor (`127.0.0.1:22345`) sont désactivés sur tout terminal utilisé par le système ; sinon un processus local pourrait passer des ordres hors de la chaîne de contrôle | `tests/demo/conftest.py` (garde : un test de démo échoue si l'un de ces ports accepte une connexion), jalon 1.5 | Test de démo refusé ; désactivation par le propriétaire (« Enable internal server ») | Avant le premier test de démo, puis après chaque mise à jour du terminal | À vérifier |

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
