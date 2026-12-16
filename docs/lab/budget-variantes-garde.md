# Garde atomique du budget de variantes (jalon 2.5)

Statut : **conception acceptée par la coordination le 2026-12-13 (version `3652504`)**, réponses à ses questions au § 6.
Écrite le 2026-12-13 sur la branche locale `lot2/garde-0014-v2` :
`src/traderia/storage/db/migrations/versions/0013_lab_family_budget.py`. Numéro `0013` et parent `0012` fixés à
l'intégration du 2026-12-15 (rang 2, après les droits de `tia_ui`) ; `0014` et `0011` étaient provisoires. **Éprouvée sur bases jetables le 2026-12-13** : 43 échecs attendus sur 55 sans la
migration (`a8e0b9c`), 55 réussites avec elle (`9584dba`). Suite complète à jouer sur son parent définitif. Appliquée à
aucune base persistante.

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
| Expérience de stratégie sans stratégie ou sans version, écrite en SQL | refusée par le contrat seulement | refusée par la base |
| Famille mal orthographiée dans `lab.strategies` (`Fam-x `), écrite en SQL | refusée par le contrat seulement | refusée par la base |

Restent hors de portée de la base, car rien ne les distingue d'une idée nouvelle : un **clone** sous un nouvel
identifiant de stratégie et une nouvelle famille ; deux noms de famille **valides mais voisins** (`fam-x`, `fam_x`,
`fam.x`). La règle reste alors une règle de recherche, visible au registre.

## 2. Règle

Une variante est un couple (`strategy_id`, version). Une famille compte l'union des versions de `lab.strategies` et des
versions citées par `lab.experiments`, tous statuts confondus. Aucune transaction ne valide une 25e variante.

Une même variante peut porter plusieurs expériences : elle compte une fois ici. Les statistiques (correction, PBO, Sharpe
dégonflé) comptent toujours **chaque** expérience ; cette garde n'y change rien.

Une stratégie garde une seule famille dans `lab.strategies`. Les **expériences** d'une stratégie peuvent ouvrir une
autre famille : la règle de la 2.4 l'exige après une confirmation. Chaque famille a alors son propre plafond.

## 3. DDL

Le fichier de migration fait foi ; l'extrait ci-dessous en donne la conception.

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
        IF (variant IS NOT NULL AND NEW.strategy_id IS NULL)
           OR (NEW.kind IN ('STRATEGY_BACKTEST', 'STRATEGY_FORWARD') AND (NEW.strategy_id IS NULL OR variant IS NULL)) THEN
            RAISE EXCEPTION 'expérience % : référence de stratégie incomplète', NEW.experiment_id
                USING ERRCODE = 'check_violation';
        END IF;
        IF variant IS NULL THEN
            RETURN NEW;   -- aucune version citée : aucune variante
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

-- même motif que lab.experiments.family (0002) et que Slug
ALTER TABLE lab.strategies ADD CONSTRAINT strategies_family_slug
    CHECK (family ~ '^[a-z0-9][a-z0-9_.\-]+$' AND length(family) BETWEEN 2 AND 64);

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
- **Montée refusée** si une famille dépasse déjà 24 variantes, si une stratégie a deux familles, si un nom de famille est
  hors motif ou si une expérience porte une référence incomplète : reprise distincte, aucune ligne corrigée en silence.
  **Descente** : les deux déclencheurs, la fonction, puis la contrainte.
- **Contrôle des lignes existantes sans course** : les deux tables sont verrouillées en écriture avant lui.
- Aucune table, aucun rôle, aucune donnée. La table reste en ajout seul : retirer une version ne libère pas de place.

**Limite connue, côté Python.** `VariantGenerator.preregister` contrôle tout avant d'écrire, puis enregistre version par
version. Si une autre session prend des places entre les deux, la base refuse la suite : les versions déjà écrites
restent, sans expérience, et comptent. Le plafond tient ; le lot peut être incomplet, et relancer avec un total plus bas
le complète.

## 4. Tests (bases jetables, créneau strict)

Fichiers : `tests/integration/test_lab_family_budget.py` (55 tests) et `tests/unit/test_lab_family_budget.py` (hors
base).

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
12. **Un seul `INSERT ... SELECT` sur deux familles** : A à 23 variantes, B à 24 ; l'instruction ajoute une version à
    chacune. Elle est refusée en entier : A reste à 23, B à 24, et aucune des deux lignes n'existe. Joué dans les deux
    ordres (A puis B, B puis A), sur `lab.strategies` et sur `lab.experiments`.
13. **Références incomplètes**, en SQL direct : version sans stratégie refusée ; expérience de stratégie sans l'une, sans
    l'autre ou sans les deux, refusée ; les deux vides admises pour les autres natures. Un test exige l'égalité entre la
    liste de la migration et `STRATEGY_KINDS`.
14. **Orthographe de la famille**, en SQL direct dans les deux tables : `Fam-x`, `fam-x `, ` fam-x`, `fam-x` suivi d'un
    saut de ligne et `fàm-x` refusés.

## 5. Ordre proposé

1. Revue de ce DDL par la coordination et numéro confirmé.
2. Après la fusion de la `0011`, écriture sur `lot2/jalon-2.5` contre la tête réelle de `main`.
3. Créneau strict : fichier de la garde, puis suite complète.
4. Application à une base persistante par la coordination seule, après fusion.

## 6. Réponses à la revue du 2026-12-13

**1. Référence incomplète.** Aucune contrainte de la base ne l'interdit : `lab.experiments` déclare `strategy_id text,
strategy_version text`, sans plus. Seul le contrat `ExperimentSpec` la contrôle. Le déclencheur reprend donc sa règle :

| `strategy_id` | `strategy_version` | Expérience de stratégie (`STRATEGY_KINDS`) | Autre nature |
| --- | --- | --- | --- |
| présent | présent | comptée | comptée |
| absent | présent | refusée | refusée |
| présent | absent | refusée | **admise par le contrat, non comptée** |
| absent | absent | refusée | admise, non comptée |

Deux choix confirmés par la coordination le 2026-12-13 :

- *Stratégie sans version, autre nature.* La revue demande de refuser tout couple incomplet. Le contrat figé admet
  celui-ci : le refuser en base rejetterait une spécification valide en Python, donc demanderait un ADR. Il reste
  admis. Il ne nomme aucune variante, et l'interdire ne fermerait rien, puisque les deux champs vides restent admis.
- *Les deux vides, expérience de stratégie.* Refusé ici, comme par le contrat. Sans cela, un backtest écrit en SQL sans
  référence échapperait au compte.

**2. Orthographe de la famille.** `lab.experiments.family` porte déjà le motif (`CHECK` de la `0002`) : minuscules,
chiffres, `_`, `.`, `-`, sans espace. `lab.strategies.family` n'a que `NOT NULL` : `Fam-x ` y passerait en SQL direct.
D'où la contrainte `strategies_family_slug`. Les noms valides mais voisins rejoignent les limites du § 1.

Une variante d'écriture de l'identifiant ou de la version (`1.0.0`, `01.0.0`) compte comme une variante de plus : elle
consomme du budget, elle n'en cache pas.

**3. Insertion mêlant deux familles.** Test 12 ajouté.
