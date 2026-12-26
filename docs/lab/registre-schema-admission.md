# Preuves d'une admission, jugées par la base (ADR 0036, amendement 1)

Migration `0021_admission_evidence.py`, après la `0020` (issue d'une intention d'entrée). Aucune table, aucune colonne,
aucun rôle. Elle n'a tourné sur aucune base au moment où ce texte est écrit.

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

`tia.read_status_journal(strategy, version)` sert le service de contrôle, qui ne lit aucune table de `lab`. Elle rend
une ligne par changement de statut : la ligne du journal, l'empreinte de la spécification, l'horizon enregistré et le
blocage. Une seule requête `STABLE`, donc une seule image de la base. Une version inconnue ne rend aucune ligne ; une
erreur dans le calcul du blocage fait échouer tout l'appel. La base ne vérifie aucune signature : c'est au lecteur de
le faire.

## 4. Points d'attention

- **`NULL` vaut refus** : une clé absente donne `NULL`. Toute condition finit par `IS TRUE` ou `IS NOT TRUE`.
- **Nombres** : une conversion suit toujours un contrôle de forme.
- **Arrondi** : `lab.half_even` arrondit à huit décimales, demi vers le pair, comme le journal des trades. Le
  `round(numeric)` de PostgreSQL éloigne la demie de zéro.
- **Fuseau** : les jours de la région et ses bornes en texte se calculent en UTC, quel que soit le fuseau de la session.
- **Droits** : les fonctions de `lab` sont `SECURITY INVOKER`, `EXECUTE` retiré à `PUBLIC` et accordé à `tia_ops` seul.
  `tia.read_status_journal` est `SECURITY DEFINER`, exécutable par `tia_control` seul, qui ne reçoit aucun droit sur
  `lab`.
- **Durée** : une limite posée dans une fonction ne borne pas l'appel en cours. Le lecteur la pose avant l'appel.
- **Motif du blocage** : un résultat enregistré depuis l'admission se juge en premier. Le motif nomme alors l'expérience
  et le résultat en cause ; sinon, invalider une preuve donnerait seulement « le motif signé doit porter la ligne… ».
  La base rend un seul motif, même quand plusieurs résultats sont en cause.
- **Montée** : refusée si une admission déjà enregistrée viole une règle (« reprise distincte requise »). Le journal est
  verrouillé avant le compte : une admission en cours d'écriture est attendue, puis comptée.
- **Remontée après une descente** : le compte lit **toutes** les lignes du journal, comme le veut l'ADR. Une ancienne
  admission bloquée suffit donc à refuser, même si une bonne admission l'a remplacée depuis.

## 5. Ce qui manque

- **Le service de contrôle ne lit pas encore ce statut** : la fonction existe, son adaptateur reste à écrire. Elle rend
  tout le journal de la version, décisions signées comprises, et non le seul statut proposé par l'ADR : le lecteur
  vérifie lui-même chaque signature.
- **Aucune alerte critique n'est encore émise** quand une preuve tombe (ADR 0036, amendement 1, § 4). Elle viendra avec
  cet adaptateur et reprendra le motif de la base.
- Un ordre d'entrée déjà en attente chez le courtier n'est pas annulé quand une preuve tombe.
- La commande qui montre au propriétaire les résultats invalidés avant sa signature reste à écrire ; le refus donne
  déjà le nombre exact.
