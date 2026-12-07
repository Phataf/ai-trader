# Proposition de schéma : migration 0004, budgets de requêtes du courtier (chantier 1)

Date : 2026-12-07. Statut : **orientation acceptée par la coordination le 2026-12-07, avec les décisions de la section
« Décisions de la coordination » ci-dessous, qui priment sur le schéma d'origine**. Rien n'est encore écrit :
`down_revision = "0003"`, et la migration ne s'écrit pas avant que 0003 existe. Rien ne s'applique sur `traderia_dev`
avant 0002 puis 0003. Numéro réservé au chantier 1 le 2026-12-07.

## Objet

Le limiteur du connecteur (`traderia.mt5.rate_limit`) a deux ports en mémoire, testés dans la partie B du jalon 1.4 :

- `BudgetJournal` : journal à écriture anticipée, relu au démarrage ; seule la dette est restaurée, jamais un crédit ;
  journal illisible = une minute supposée pleine ;
- `SharedBudget.reserve(ceilings, at)` : réservation atomique, commune à tous les connecteurs du VPS, sous les plafonds
  par minute du système, du VPS, du terminal et du compte (`BudgetScope`). Refus = attente ; indisponible = aucun
  appel.

La migration 0004 leur donne une version PostgreSQL. Les compteurs locaux ne peuvent alors dépasser les limites
globales ni par un terminal de trop, ni par un processus en double, ni par un redémarrage.

## Schéma proposé

```sql
-- Réservations : ajout seul, une ligne par clé et par appel autorisé.
CREATE TABLE tia.broker_budget_reservations (
    reservation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    budget_key text NOT NULL CHECK (budget_key ~ '^(system|vps|terminal|account|symbol|session):[A-Za-z0-9:._-]{1,120}$'),
    vps_ref text NOT NULL,
    terminal_ref text NOT NULL,
    account_ref text NOT NULL,          -- référence de configuration, jamais un numéro de compte
    process_id uuid NOT NULL,           -- instance du connecteur (uuid7 tiré au démarrage)
    reserved_at timestamptz NOT NULL DEFAULT clock_timestamp(),  -- horloge de la BASE : une seule référence commune
    connector_wall_at timestamptz NOT NULL                          -- horloge du connecteur, pour le diagnostic
);
CREATE INDEX broker_budget_reservations_window ON tia.broker_budget_reservations (budget_key, reserved_at);

-- Bail d'un terminal : un seul processus de connecteur par terminal et par compte.
CREATE TABLE tia.connector_leases (
    terminal_ref text PRIMARY KEY,
    account_ref text NOT NULL UNIQUE,
    process_id uuid NOT NULL,
    acquired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    heartbeat_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
```

Réservation atomique : une fonction `tia.reserve_broker_budget(keys text[], ceilings int[], window_seconds int, …)`.

- Elle prend `pg_advisory_xact_lock(hashtextextended(key, 0))` sur chaque clé, dans l'ordre trié (aucun interblocage).
- Elle compte les réservations de la fenêtre sur l'horloge de la base. Une horloge de poste reculée ne rend donc aucun
  budget.
- Si aucun plafond n'est atteint, elle insère une ligne par clé et rend 0. Sinon, elle n'insère rien et rend l'attente
  en secondes.
- Elle s'exécute en une transaction, avec `SECURITY DEFINER` et un `search_path` figé.

Clés :

| Usage | Clé | Fenêtre |
| --- | --- | --- |
| Plafond global | `system:<catégorie>` | 60 s |
| Plafond du VPS | `vps:<vps_ref>:<catégorie>` | 60 s |
| Plafond du terminal | `terminal:<terminal_ref>:<catégorie>` | 60 s |
| Plafond du compte | `account:<account_ref>:<catégorie>` | 60 s |
| Plafond par symbole | `symbol:<account_ref>:<catégorie>:<symbole>` | 60 s |
| Tentatives de connexion | `session:<account_ref>:connect` | 600 s (`max_in_10_minutes`) |

Le journal de redémarrage (`BudgetJournal.since`) relit les réservations de son terminal et de son compte. La table est
donc une source unique, sans seconde écriture.

Droits :

- `tia_exec` : `EXECUTE` sur la fonction, `SELECT` sur la table ; ni `INSERT` direct, ni `UPDATE`, ni `DELETE`.
- `tia_ops` : purge des lignes de plus de 24 h, par une fonction dédiée.
- Bail : prise et battement par `tia_exec`, au moyen d'une fonction. Un bail dont le battement a plus de 30 s peut être
  repris. Un second processus sur un terminal déjà tenu refuse de démarrer.

## Questions à trancher

1. **Réduction du risque si la base est indisponible.** Aujourd'hui, budget indisponible = aucun appel, ce qui inclut
   la fermeture d'une position. Le propriétaire demande qu'une anomalie n'empêche pas une réduction sûre du risque.
   Je propose une réserve locale de secours, réservée aux commandes `RISK_REDUCING`, dans la part statique du terminal.
   Cette part tient dans le plafond du VPS par construction, et le bail exclut un doublon. Elle serait consignée dans
   un fichier local, puis rapprochée de la table au retour de la base. À valider (règle de contrôle).
2. **Rétention** : 24 h suffisent-elles, ou faut-il garder ces lignes pour la recette AC1-29 (« dans les débits ») ?
3. **Bail** : `connector_leases` est-il le bon moyen, ou préférez-vous un verrou consultatif de session ?

## Décisions de la coordination (2026-12-07)

1. **Bail avec jeton de fencing.**
   - `connector_leases` porte un `generation bigint`, incrémenté à chaque reprise.
   - Le connecteur reçoit `(process_id, generation)` à la prise du bail.
   - `reserve_broker_budget` refuse toute réservation dont le couple n'est pas celui du bail courant, ou dont le
     battement n'est pas frais. Un processus figé plus de 30 s puis réveillé après une reprise ne réserve plus rien, donc
     n'appelle plus MT5.
   - Test exigé : A figé, B reprend le bail, A réveillé reçoit un refus.
   - Pas de verrou consultatif de session seul : il ne garantit pas ce refus et casse avec un pool de connexions.
2. **Plafonds hors de l'appelant.**
   - Table `tia.broker_budget_ceilings` : clé de portée, catégorie, plafond, fenêtre. Elle est écrite par `tia_ops`
     depuis `config/compliance.yaml` au déploiement et lue par la fonction.
   - L'appelant ne passe que les clés : un connecteur bogué ne peut pas relever un plafond.
   - Le port `SharedBudget.reserve` prendra donc des clés, et non plus des plafonds, dans sa version persistante.
3. **Rétention.**
   - Configurable, 14 jours calendaires par défaut ; refusée en dessous de 24 h.
   - Le rapport gate-1 (AC1-29, « dans les débits ») calcule les maxima par clé et par fenêtre avant toute purge.
4. **Purge.** Exception explicite à l'ajout seul : une fonction `SECURITY DEFINER`, au `search_path` figé, ne supprime
   que les lignes plus vieilles que la rétention. Aucun `DELETE` direct, pour aucun rôle.
5. **Réserve locale de secours pour `RISK_REDUCING` : non implémentée au jalon 1.4.**
   - C'est une règle de contrôle, présentée au propriétaire par la coordination.
   - Elle suppose que toute la chaîne (intention, Risk, Compliance, commande signée, journal) fonctionne sans base :
     un mode dégradé qui relève des jalons 1.6 et 1.7, pas du limiteur.
   - D'ici là, « budget indisponible = aucun appel ». Une position ouverte reste protégée par son stop serveur et par
     le gardien MQL5.

## Ce qui est déjà testé, en mémoire

`tests/unit/test_mt5_rate_limit.py` :

- six fils concurrents sur un limiteur ne dépassent jamais le plafond du terminal, et aucune requête n'est perdue ;
- quatre terminaux sur un VPS prévu pour trois ne dépassent pas le plafond du VPS ;
- deux processus pour un même terminal partagent son budget et celui du compte ;
- un budget partagé indisponible empêche l'appel, sans rien consommer ni journaliser.

`tests/unit/test_mt5_session.py` : les tentatives de reconnexion journalisées survivent au redémarrage.
