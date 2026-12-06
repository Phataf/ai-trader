# Expériences S1 à S3 sur MetaTrader 5 (démo) : procédures et critères de validation

**Statut : aucune expérience exécutée.** Le terminal MT5 et MetaEditor ne sont pas installés (état au 2026-12-06).
Tant qu'une expérience n'est pas réalisée et consignée ici avec sa preuve, elle reste **non exécutée** ; aucun
résultat ne doit être supposé, ni sur le poste ni sur le VPS.

**Définition reconstituée, à confirmer par le propriétaire.** Le texte d'origine de S1 à S3 n'a pas été transmis lors
de la reprise. Les trois expériences ci-dessous regroupent les vérifications de la section 5 du prompt du lot 1 et les
hypothèses nommées de `xm-facts.md`, par ordre de risque croissant. Chacune est faite d'abord sur le poste de
développement, puis refaite à l'identique sur le VPS avant la recette (ADR 0029).

## Règles communes

- Compte de **démo** XM uniquement (`xm-demo-*`) ; aucun compte réel, aucune configuration réelle (règle absolue 7) ;
  `REAL_TRADING_AVAILABLE = False` reste en place.
- Le propriétaire saisit lui-même les identifiants dans le terminal ; aucun identifiant dans un script, un fichier,
  un journal ou la conversation.
- Connexion au compte, premier ordre et toute campagne d'ordres : **arrêt et accord du propriétaire avant chaque
  étape** (`CLAUDE.md`, « Manière de travailler »).
- Les scripts d'expérience vivent dans `traderia.mt5` (seul paquet qui importe `MetaTrader5`) ou dans des tests
  marqués `demo` (`--demo-account xm-demo-...`), jamais en CI.
- Chaque réponse va dans `docs/runbook/xm-facts.md` (date, compte de démo, build du terminal, preuve) ; chaque écart
  devient un scénario du `FakeBroker`.

## S1 — Session et lecture seule (aucun ordre)

**But** : vérifier ce que le connecteur lira, sans rien envoyer au courtier. Jalon associé : 1.4 (et 1.5 pour les
données).

| Étape | Vérification | Hypothèse ou contrat |
| --- | --- | --- |
| 1 | `initialize` sur le terminal portable, `account_info()` | `AccountSnapshot` |
| 2 | `ACCOUNT_TRADE_MODE` = démo, `ACCOUNT_MARGIN_MODE` = couverture, devise du compte | H-ACC-01, H-ACC-02 |
| 3 | `terminal_info().trade_allowed`, `account_info().trade_expert` : valeurs et codes de blocage | C5 |
| 4 | `symbols_get` : noms, suffixes, chemins, visibilité ; pour 5 symboles de l'univers : volumes, pas, distance minimale des stops, gel, modes d'exécution, de remplissage et d'expiration, mode de calcul, triple swap | C4, H-SYM-02 |
| 5 | Séances de cotation et de négociation (script MQL5 minimal, `SymbolInfoSessionQuote`/`Trade`) | H-SYM-01 |
| 6 | Heure serveur : décalage, comparaison à l'horloge du poste | `ServerClockSample`, ADR 0023 |
| 7 | Niveaux d'appel de marge et de stop-out | `xm-facts.md` |

**Critères de réussite** : toutes les valeurs construisent un `AccountSnapshot` et des `SymbolSpec` valides ;
`blocking_reasons` vide pour le compte de démo (trading algorithmique autorisé) ; chaque valeur consignée.
**Critère d'arrêt** : compte en compensation, mode réel ou CONTEST rapporté ; devise différente de l'USD.

## S2 — Cycle de vie des ordres au volume minimal (sur accord explicite)

**But** : vérifier la chaîne d'exécution sur de vrais ordres de démo, au volume minimal, sur un symbole liquide.
Jalon associé : 1.7. Premier ordre et chaque série d'ordres : accord du propriétaire.

| Étape | Vérification |
| --- | --- |
| 1 | `order_check` puis ordre au marché avec stop serveur ; commentaire `tia:<12>` relu sur l'ordre, la transaction et la position (longueur conservée) |
| 2 | Rapprochement du stop (`ManagementCommand` MOVE_STOP) ; refus côté contrôle d'un stop élargi (aucun envoi) |
| 3 | Fermeture partielle puis totale ; transactions `DEAL_ENTRY_OUT`, commissions, swaps, frais relus dans l'historique |
| 4 | Ordre limite avec expiration serveur (`ORDER_TIME_SPECIFIED`) si le symbole l'accepte, sinon annulation par le système |
| 5 | Mode de remplissage refusé : code de retour ; trading algorithmique désactivé dans le terminal : code de retour |
| 6 | Délais de réponse d'`order_send` (au moins 20 mesures) |
| 7 | Réconciliation : retrouver ordres et transactions par commentaire et numéro magique, sans renvoi |

**Critères de réussite** : aucune position sans stop, à aucun instant ; chaque transaction produit un `DealRecord`
valide et la position un `TradeRecord` cohérent (net = brut + commission + swap + frais) ; tous les codes de retour
consignés.

## S3 — Robustesse : coupures, redémarrages, concurrence (sur accord explicite)

**But** : vérifier le comportement « au plus une fois » et le gardien. Jalons associés : 1.7 et 1.8.

| Étape | Vérification |
| --- | --- |
| 1 | Coupure réseau pendant `order_send` (ordre au volume minimal) : la commande passe en UNKNOWN, la réconciliation retrouve l'état réel, aucun renvoi |
| 2 | Redémarrage du terminal avec une position ouverte : le stop serveur reste en place ; le connecteur réconcilie avant d'accepter une commande |
| 3 | Deux processus Python connectés au même terminal : comportement observé (ADR 0003) |
| 4 | Gardien MQL5 : battement périmé, verrou `CLOSE_ALL_AND_LOCK`, position sans stop fermée au délai du mandat, redémarrage du gardien, empreinte de configuration publiée (ADR 0027) |
| 5 | Gestionnaire d'identification Windows sous un compte de service (H-VAULT-01) |

**Critères de réussite** : aucun doublon d'ordre ; aucune action du gardien qui ouvre ou élargisse ; chaque incident
journalisé et réconcilié ; état final identique entre le terminal, le journal et le registre.

## Suivi

| Expérience | Poste de développement | VPS | Preuve |
| --- | --- | --- | --- |
| S1 | Non exécutée | Non exécutée | — |
| S2 | Non exécutée | Non exécutée | — |
| S3 | Non exécutée | Non exécutée | — |
