# Proposition : onzième objet de `tia_ui`, la vue expurgée des alertes

**Statut : proposition du 2026-12-13, rien n'est codé ni appliqué.** Le propriétaire a validé dix objets. Celui-ci
demande son accord séparé, puis sa propre migration. Sans accord, l'écran affiche « Non déployée » pour les alertes.

## Pourquoi

L'écran « Risques et incidents » montre déjà, avec les dix objets, l'arrêt d'urgence, les chaînes, les services muets
et les files bloquées. Il ne peut pas montrer une alerte levée par un service (stop manquant, connexion perdue, budget
d'IA à 80 %) : la table `tia.alerts` est interdite à `tia_ui`, et elle le restera.

## Colonnes

| Colonne de la vue | Règle | Utilité |
| --- | --- | --- |
| `alert_id` | identifiant technique (UUID) | clé d'affichage |
| `raised_at` | instant | ordre, ancienneté |
| `severity` | `INFO`, `WARNING`, `CRITICAL`, sinon `NULL` | gravité ; `NULL` s'affiche « Inconnue » |
| `code` | forme du contrat, sans suite de cinq chiffres, sinon `NULL` | l'interface le traduit en français |
| `account_ref` | `xm-demo-…` seulement, sinon `NULL` | rattache l'alerte au trader A, B ou C |

## Ce qui est retiré

| Retiré | Motif |
| --- | --- |
| `message` | texte libre : il peut citer un compte, un serveur, une erreur MT5 |
| `dedup_key` | texte libre de 120 caractères, construit par chaque service |
| `payload` entier, `payload_sha256` | contiennent ou identifient les champs ci-dessus |
| `channels` | inutile à l'écran |

Conséquence à accepter : l'interface donne le type de l'alerte, pas son détail. Le détail reste dans les journaux du
service et dans les notifications.

## DDL proposée

```sql
CREATE VIEW tia.alert_summary WITH (security_barrier = true) AS
SELECT a.alert_id, a.raised_at,
       CASE WHEN a.severity IN ('INFO', 'WARNING', 'CRITICAL') THEN a.severity END AS severity,
       CASE WHEN a.code ~ '^[A-Z][A-Z0-9_]{2,60}$' AND a.code !~ '[0-9]{5}' THEN a.code END AS code,
       CASE WHEN pg_input_is_valid(a.payload, 'jsonb')
            THEN substring(a.payload::jsonb ->> 'account_ref' FROM '^xm-demo-[a-z0-9-]{1,32}$') END AS account_ref
FROM tia.alerts AS a;
REVOKE ALL ON tia.alert_summary FROM PUBLIC;
GRANT SELECT ON tia.alert_summary TO tia_ui;
```

Elle s'exécute sous `tia_owner`, puis rejoue la garde de la réduction avec la liste portée à onze objets. La descente
supprime la vue et rejoue la garde à dix.

**Aucune extension implicite** : `test_pg_ui_grants.py` compare le catalogue à la liste exacte. La vue seule, sans
modification de `roles.py` relue, fait échouer ce test et le test unitaire qui fixe le nombre d'objets.

## Ce que l'écran dira

- **Vue absente** : « Non déployée », jamais « aucune alerte ».
- **Vue vide** : « Aucune alerte enregistrée ». Tant que les services du jalon 1.9 n'écrivent pas d'alerte, la mention
  « aucun service n'écrit encore d'alerte » l'accompagne. Une liste vide n'est pas un signe de bonne santé.
- **Provenance** : le contrat `Alert` n'a pas de `data_origin`. L'écran affiche celle de la base, déduite de son type.
- **Incidents** (ouverture, suivi, résolution) : aucune table n'existe. La section reste « Non déployée ».

## Tests prévus

- `SELECT` sur `tia.alerts`, sur `message` et sur `dedup_key` : refus `42501`.
- Un numéro de compte posé dans `message`, `dedup_key`, `code`, `severity` ou `account_ref` n'apparaît dans aucune
  colonne.
- Une charge illisible donne `NULL` pour cette alerte et n'en masque aucune autre.
- Montée, descente, montée : droits identiques à ceux d'avant.

## Décision demandée au propriétaire

Accepter ou refuser cette vue comme onzième objet. Elle n'est utile qu'une fois le jalon 1.9 en service : je recommande
de l'accepter dans son principe et de l'appliquer avec le 1.9, pas avant.
