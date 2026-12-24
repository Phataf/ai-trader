# Preuves d'une admission, jugées par la base (ADR 0036, amendement 1)

Migration `0022_admission_evidence.py`, numéro provisoire : elle prendra celui qui suit la tête de `main` à son
intégration. Aucune table, aucune colonne, aucun rôle. Elle n'a tourné sur aucune base au moment où ce texte est écrit.

## 1. Pourquoi une seconde écriture des règles

`PgLabRegistry.record_owner_status` juge les preuves avant d'écrire. Une écriture directe de `tia_ops`, même signée,
passerait à côté. La base applique donc les mêmes règles, et un essai compare les deux verdicts sur chaque cas.

La base rend **un** motif, Python les rend tous. Le verdict est le même.

## 2. À l'écriture

`y_admission_evidence` est un déclencheur de contrainte différé sur `lab.strategy_status_changes`, pour les seules
lignes `DEMO_ADMITTED` et `OFFENSIVE_QUALIFIED`. À la validation de la transaction :

1. `links_complete` (0002) vérifie les liaisons ;
2. chaque expérience en cause est verrouillée (`lab.experiment:`), dans l'ordre des identifiants ;
3. une instruction séparée lit les résultats et juge. Un résultat concurrent attend, ou est vu.

Un refus annule la transaction : rien n'est écrit. `SUSPENDED`, `RETIRED`, `DRAFT` et `LAB_CANDIDATE` ne changent pas.

## 3. À la lecture

`lab.entry_block(change_id)` rend le motif du blocage des entrées à cette ligne du journal, un texte vide s'il n'y en a
pas, jamais `NULL`. Aujourd'hui, `PgLabRegistry.verified_status` fait ce calcul en Python et remplit
`VerifiedStatus.entry_block` ; le Risk Engine refuse alors toute nouvelle entrée, jamais une sortie.

## 4. Points d'attention

- **`NULL` vaut refus** : une clé absente donne `NULL`. Toute condition finit par `IS TRUE` ou `IS NOT TRUE`.
- **Nombres** : une conversion suit toujours un contrôle de forme.
- **Arrondi** : `lab.half_even` arrondit à huit décimales, demi vers le pair, comme le journal des trades. Le
  `round(numeric)` de PostgreSQL éloigne la demie de zéro.
- **Fuseau** : les jours de la région et ses bornes en texte se calculent en UTC, quel que soit le fuseau de la session.
- **Droits** : fonctions `SECURITY INVOKER`, `EXECUTE` retiré à `PUBLIC` et accordé à `tia_ops` seul.
- **Montée** : refusée si une admission déjà enregistrée viole une règle (« reprise distincte requise »).

## 5. Ce qui manque

- **Le service de contrôle ne peut pas encore lire un statut** : `tia_control` n'a aucun droit sur le schéma `lab`, déjà
  avant cette migration. Il lui faut une fonction bornée. Sans elle, le statut est illisible et l'entrée refusée.
- Un ordre d'entrée déjà en attente chez le courtier n'est pas annulé quand une preuve tombe.
- La commande qui montre au propriétaire les résultats invalidés avant sa signature reste à écrire ; le refus donne
  déjà le nombre exact.
