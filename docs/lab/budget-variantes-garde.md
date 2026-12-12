# Garde atomique du budget de variantes (proposition, jalon 2.5)

Statut : **proposition, à revoir par la coordination avant toute écriture de migration.** Numéro provisoire `0014`
(`0011` à `0013` sont réservés). Aucune migration existante ne change. DDL **jamais exécuté**.

Demande du propriétaire (2026-12-12) : le plafond de 24 variantes par famille devient atomique, y compris sous
concurrence et pour un enregistrement manuel.

## 1. Ce que Python ne peut pas garantir

| Échappatoire | Aujourd'hui | Avec la garde |
| --- | --- | --- |
| Deux enregistrements simultanés lisent tous deux « 23 » | dépassement possible | sérialisés par le verrou de famille |
| Écriture sans la bibliothèque (`add_strategy`, SQL sous `tia_lab`) | aucun contrôle | même déclencheur |
| Expérience citant une version jamais enregistrée (`lab.experiments` n'a pas de clé étrangère vers `lab.strategies`) | comptée par Python depuis le 2026-12-12 | comptée par la base |
| Nouvelle version d'une stratégie sous une autre famille | refusée par Python seulement | refusée par la base |
| Plusieurs lignes dans un seul `INSERT` | aucun contrôle | comptées une à une |

Reste hors de portée de la base : un **clone** sous un nouvel identifiant de stratégie et une nouvelle famille. Rien ne
le distingue d'une idée nouvelle ; la règle reste une règle de recherche, visible au registre.

## 2. Règle

Une variante est un couple (`strategy_id`, version). Une famille compte l'union des versions de `lab.strategies` et des
versions citées par `lab.experiments`, tous statuts confondus. Aucune transaction ne valide une 25e variante.

Une même variante peut porter plusieurs expériences : elle compte une fois ici. Les statistiques (correction, PBO, Sharpe
dégonflé) comptent toujours **chaque** expérience ; cette garde n'y change rien.

Une stratégie garde une seule famille dans `lab.strategies`. Les **expériences** d'une stratégie peuvent ouvrir une
autre famille : la règle de la 2.4 l'exige après une confirmation. Chaque famille a alors son propre plafond.

## 3. DDL proposé

```sql
CREATE FUNCTION lab.check_family_budget() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, lab, pg_temp AS $$
DECLARE
    variant text;
    total bigint;
BEGIN
    IF TG_TABLE_NAME = 'strategies' THEN
        variant := NEW.version;
    ELSE
        variant := NEW.strategy_version;
        IF NEW.strategy_id IS NULL OR variant IS NULL THEN
            RETURN NEW;
        END IF;
    END IF;
    PERFORM lab.require_read_committed();
    IF TG_TABLE_NAME = 'strategies' THEN   -- toujours avant le verrou de famille
        PERFORM pg_advisory_xact_lock(hashtextextended('lab.lineage:' || NEW.strategy_id, 0));
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('lab.family:' || NEW.family, 0));   -- clé de la 0010
    IF TG_TABLE_NAME = 'strategies' AND EXISTS (
        SELECT 1 FROM lab.strategies AS s WHERE s.strategy_id = NEW.strategy_id AND s.family <> NEW.family
    ) THEN
        RAISE EXCEPTION 'stratégie % : toutes ses versions restent dans une seule famille', NEW.strategy_id
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT count(*) INTO total FROM (
        SELECT s.strategy_id, s.version FROM lab.strategies AS s WHERE s.family = NEW.family
        UNION
        SELECT e.strategy_id, e.strategy_version FROM lab.experiments AS e
            WHERE e.family = NEW.family AND e.strategy_id IS NOT NULL AND e.strategy_version IS NOT NULL
        UNION
        SELECT NEW.strategy_id, variant
    ) AS variants;
    IF total > 24 THEN
        RAISE EXCEPTION 'famille % : % variantes, 24 au plus', NEW.family, total
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

REVOKE EXECUTE ON FUNCTION lab.check_family_budget() FROM PUBLIC;

CREATE TRIGGER a_family_budget BEFORE INSERT ON lab.strategies
    FOR EACH ROW EXECUTE FUNCTION lab.check_family_budget();
CREATE TRIGGER a_family_budget BEFORE INSERT ON lab.experiments
    FOR EACH ROW EXECUTE FUNCTION lab.check_family_budget();
```

- **Pourquoi c'est atomique.** Le verrou consultatif de transaction est tenu jusqu'à la validation. La seconde
  transaction attend, puis compte dans une **nouvelle** instruction : sous `READ COMMITTED` (imposé), elle voit la ligne
  validée par la première. `UNION` supprime les doublons. Aucune valeur n'est nulle, donc la comparaison ne l'est jamais.
- **Fonction `VOLATILE` (défaut) et `SECURITY INVOKER`**, comme celles de la 0010. `VOLATILE` est nécessaire : c'est ce
  qui rend visibles les lignes précédentes d'un même `INSERT`. `tia_lab`, seul écrivain, lit déjà ces deux tables.
- **Ordre des déclencheurs** sur `lab.experiments` : `a_family` (0010) puis `a_family_budget` ; le verrou de famille est
  réentrant. Seul `lab.strategies` prend deux verrous, toujours dans l'ordre filiation puis famille. Une transaction qui
  écrit dans deux familles peut s'interbloquer avec une autre : PostgreSQL en annule une, donc refus, jamais dépassement.
- **Espace de noms `lab.lineage:`** à ajouter à `ADVISORY_NAMESPACES` ; il n'est le préfixe d'aucun autre.
- **24 est écrit dans la migration** : c'est la décision du propriétaire. `config/lab/variants.yaml` peut fixer moins,
  jamais plus. Un test exige l'égalité entre la migration et `OWNER_MAX_VARIANTS`.
- **Montée refusée** si une famille dépasse déjà 24 variantes ou si une stratégie a deux familles : reprise distincte,
  aucune ligne corrigée en silence. **Descente** : les deux déclencheurs, puis la fonction.
- Aucune table, aucun rôle, aucune donnée. La table reste en ajout seul : retirer une version ne libère pas de place.

## 4. Tests prévus (bases jetables, créneau strict)

1. **Course sur la dernière place.** Famille à 23. A insère la 24e et garde sa transaction ouverte ; B insère une autre
   version dans un second fil. Le test attend que `pg_stat_activity` montre B en attente d'un verrou `advisory` (aucune
   pause fixe), valide A, puis exige le refus de B et un total de 24.
2. **Course, A annulée** : même scénario avec `ROLLBACK` ; B réussit et le total est 24. La place n'est pas perdue.
3. **Course croisée** : A enregistre une version, B une expérience citant une autre version non enregistrée.
4. **Rafale** : 8 connexions enregistrent chacune 5 versions distinctes dans une famille vide ; exactement 24 réussissent,
   16 échouent avec `check_violation`, et la base contient 24 variantes.
5. **Course de filiation** : deux versions d'une même stratégie sous deux familles ; une seule réussit.
6. **Enregistrement manuel** : `INSERT` direct sous `tia_lab`, sans Python ; et un `INSERT ... SELECT` de 25 lignes,
   refusé en entier.
7. **Même variante** : une seconde expérience sur une variante déjà comptée passe à 24.
8. **Familles distinctes** : deux enregistrements simultanés ne s'attendent pas.
9. **Alignement Python et SQL** : mêmes jeux de versions et d'expériences, même verdict des deux côtés ; constante 24
   identique.
10. **Isolation** : `REPEATABLE READ` refusé. **Droits** : aucun `EXECUTE` pour `PUBLIC`.
11. **Migration** : montée, descente, montée avec cibles explicites ; montée refusée sur une famille à 25 variantes et
    sur une stratégie à deux familles.

## 5. Ordre proposé

1. Revue de ce DDL par la coordination et numéro confirmé.
2. Après la fusion de la `0010`, écriture sur `lot2/jalon-2.5` contre la tête réelle de `main`.
3. Créneau strict : fichier de la garde, puis suite complète.
4. Application à une base persistante par la coordination seule, après fusion.
