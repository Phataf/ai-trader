# Jalon 4.3 : plan proposé

**Statut : plan à valider (2026-12-13). Aucun code.** Objet : tableau de bord global, supervision des traders A, B et C,
positions et performances.

## Compréhension

- Trois comptes de démo distincts, 100 USD virtuels chacun : A déterministe (Ultra Low Standard), B hybride (Standard),
  C trader IA (Standard). Les conditions diffèrent : A n'est pas directement comparable à B et C.
- **Comparaison contrôlée** et **recherche libre** sont deux vues séparées. La première n'affiche un classement que si
  les conditions sont équivalentes ; sinon elle dit laquelle ne l'est pas.
- Les résultats se lisent par compte **et** par mandat, coûts majorés en démo compris.
- Un dépôt, un retrait ou une remise à niveau virtuelle n'est jamais de la performance.
- Un résultat `SIMULATED` ou `EXTERNAL_HISTORICAL` n'est jamais présenté comme une mesure XM.

## Trois tranches

| Tranche | Contenu | Droits nouveaux | Dépend de |
| --- | --- | --- | --- |
| 4.3a | Une fiche par trader : soldes, marge, nombre de positions, fraîcheur ; mandat en vigueur ; budget de perte | **aucun** | réduction des droits appliquée |
| 4.3b | Registre par compte et mandat, cycles, clôtures, objectifs | deux vues expurgées | jalon 1.7 |
| 4.3c | Positions ouvertes et transactions, résultat en R, courbe d'équité | trois vues expurgées | jalons 1.5 à 1.7 |

### 4.3a : avec les dix objets

- Le mandat se lit dans `tia.document_registry_redacted`, le budget dans `tia.loss_budget_journal`.
- **Chaîne vérifiée d'abord.** Rompue, trop longue ou retenue : aucun champ du mandat ni du budget n'est affiché, et la
  fiche dit pourquoi.
- Le mandat en vigueur suit la règle du registre (prise d'effet, échéance). L'API réutilise cette règle, elle ne la
  réécrit pas.
- Deux lectures `GET` de plus : `traders` et `mandates`. Aucun corps signé, aucune signature, aucune clé dans la réponse.
- Sans mandat enregistré : « Aucun mandat enregistré ». Sans photographie : « Non déployée ». Jamais zéro.

### 4.3b et 4.3c : objets à demander

Chaque tranche aura sa migration, ses colonnes nommées et l'accord du propriétaire.

| Vue | Colonnes | Jamais |
| --- | --- | --- |
| `ledger_summary` | compte, mandat, cycle, famille d'écriture, somme, devise, nombre, dernier instant, provenance | note libre, ticket, identifiants d'écriture |
| `cycle_summary` | compte, mandat, cycle, type, début, fin, motif de fin, soldes et résultats de clôture | charge brute |
| `open_position_summary` | compte, symbole, sens, volume, prix d'entrée, stop, latent, instant | ticket, commentaire d'ordre, numéro de compte, serveur |
| `trade_summary` | compte, mandat, approche, symbole, sens, ouverture, clôture, net, résultat en R, provenance | tickets, identifiants de commande |
| `equity_points` | compte, instant, équité, solde, sur une fenêtre bornée | charge brute |

Une position sans stop serveur est un incident : la fiche le signale en premier, avant tout résultat.

## Affichage

- Les montants sont des décimaux exacts, avec leur devise. Le graphique a toujours une table équivalente.
- Performance nette des coûts majorés ; brut et coûts à côté, jamais le brut seul.
- Fenêtres en jours de trading ou en trades, jamais en « cycles » (ADR 0020).
- Peu de trades : l'écran dit que l'échantillon ne permet pas de conclure, au lieu de donner un taux de réussite nu.
- +100 % ou +200 % : scénarios favorables, jamais une cible ni une barre de progression.
- Aucun bouton d'action.

## Tests

- Unitaires : chaîne non vérifiée, mandat expiré ou futur, provenance mêlée, conditions non équivalentes, montants
  négatifs et nuls, absence de chaque source.
- PostgreSQL, sous créneau : égalité des droits et non-divulgation de chaque nouvelle vue.
- Interface : téléphone 375 px, deux thèmes, panne de l'API, absence de zéro inventé.

## Validation demandée

Commencer par la 4.3a, hors ligne, dans sa propre branche. Elle ne demande aucun droit nouveau.
