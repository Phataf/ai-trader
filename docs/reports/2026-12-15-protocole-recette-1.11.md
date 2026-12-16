# Protocole de la recette technique en démo (jalon 1.11)

Statut : **protocole écrit seulement** (prompt V12, P1-3). Il n'autorise aucun ordre, aucune connexion et aucun
`order_check`. Chaque phase demande un accord explicite et distinct du propriétaire (catégorie 3). Aucune exception
financière n'est codée sans texte approuvé.

## 1. Rompre la qualification circulaire

Un premier ordre demande des protections prouvées, et certaines ne se prouvent qu'avec des ordres. Pour sortir de ce cercle
sans affaiblir aucune règle :

- **Mandat de recette signé, distinct**, limité à la démo. Il porte son propre budget de perte, minimal, et ne sert à rien
  d'autre. Il ne remplace aucun mandat existant et n'en modifie aucun.
- **De préférence un compte de démo dédié à la recette**, différent de A, B et C. Le registre de A n'est pas pollué : les
  ordres de recette n'entrent jamais dans ses statistiques, ses fenêtres d'évaluation ni sa porte statistique (ADR 0009).
- Tout résultat porte `data_origin = XM_DEMO` et la marque de recette. Il n'est jamais présenté comme une performance.
- Le gardien MQL5 reste non chargé tant que le partage du quota (n° 10) et les preuves AC1-25 manquent. Si la recette doit
  l'inclure, c'est une phase à part.

## 2. Prérequis, tous prouvés hors ligne et en CI avant la phase 1 (P1-2)

| Prérequis | Preuve attendue |
| --- | --- |
| Journal durable 1.7.3 | Commande écrite en base avant l'envoi ; reprise après un arrêt à chaque étape ; tests de panne |
| Réconciliation d'une réponse perdue | Exécution comparée au prix signé ; issue inconnue = blocage, jamais un renvoi |
| Exécutions partielles et issues inconnues | `UNKNOWN`, puis réconciliation par lecture |
| Partage du quota et exclusivité gardien/connecteur (n° 10) | Parts fixes, jamais plus de 19 requêtes par minute et par compte au total |
| Recalcul des coûts dans les décisions de gestion (n° 3) | La borne de recalcul inclut les coûts (aujourd'hui non réestimés : limite connue) |
| Redémarrages et opérations concurrentes | Tests de panne et de concurrence sur base jetable, en CI |
| `REFUSED_RETCODES` (`core/ports.py`), hypothèse H-MT5-03 | Constat écrit du chantier 1. Un « refus certain » ne masque jamais une exécution (CANCEL, ORDER_CHANGED, POSITION_CLOSED en priorité). `BrokerDisconnectedError` seulement avant `order_send` |
| Horloge de la base qualifiée | Critère de `2026-12-15-etude-horloge-postgresql.md` |

## 3. Phase 1 : ordres ciblés

**Ordres** : quelques dizaines, **un par propriété à démontrer**, chacun fixé d'avance dans une liste signée avec le mandat
de recette :

- symbole EURUSD ;
- sens, type et taille **minimale** ;
- **stop serveur** obligatoire ;
- heure prévue et résultat attendu.

Aucun ordre hors de la liste.

| Propriété | Ordre ou situation |
| --- | --- |
| H-XM-LIMIT-FILL | Ordre à cours limité, jamais exécuté au-delà de la limite signée |
| Mode d'exécution | Lu dans le terminal et comparé à celui du contrat |
| Refus | Ordre volontairement hors bornes : refus du courtier, rien d'exécuté |
| Réponse perdue (simulée) | Coupure côté client après l'envoi : `UNKNOWN`, réconciliation, aucun renvoi |
| Exécution partielle | Si le courtier la produit : reliquat suivi ; sinon « non observée », jamais supposée |
| Stop | Stop serveur posé et relu ; jamais élargi |
| Fermeture | Fermeture totale et partielle ; sortie jamais bloquée |
| Quota | Cadence tenue sous la part du connecteur ; le refus local précède le refus du courtier |

**Arrêt** : à la première anomalie, rapport, puis aucun nouvel ordre sans un nouvel accord.

## 4. Phase 2 : la campagne d'AC1-29

- **Au moins 300 ordres, sur au moins cinq jours de marché**, à la taille minimale, avec stop serveur, selon un plan fixé
  d'avance.
- **Justification statistique** : 0 défaut sur 300 ordres donne une borne haute du taux de défaut, à 95 %, d'environ 1 %
  (règle de trois : 3/300). Réduire ce nombre modifie un critère d'acceptation et demande l'accord du propriétaire.
- Un défaut est toute divergence entre l'issue attendue et l'issue constatée : exécution non réconciliée, stop absent,
  quota dépassé, issue inconnue non résolue.

## 5. Rapport de recette

Le rapport va dans `docs/reports/` et dans l'espace de supervision (`06-Recettes-Operationnelles`), **sans aucun
identifiant** : ni login, ni numéro de compte, ni serveur, ni solde, ni équité. Il donne pour chaque propriété :

- l'ordre prévu et l'issue constatée ;
- la preuve ;
- ce qui n'a pas été observé.

## 6. Accords à demander, dans l'ordre

1. Texte du mandat de recette et choix du compte (catégorie 2).
2. Création éventuelle d'un compte de démo dédié : par le propriétaire lui-même.
3. Liste des ordres de la phase 1 (catégorie 3).
4. Plan de la phase 2 (catégorie 3).
