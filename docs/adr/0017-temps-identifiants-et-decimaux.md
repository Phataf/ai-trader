# ADR 0017 — Temps, identifiants et décimaux

Statut : acceptée, 2026-12-05.

## Contexte

Les erreurs d'horodatage (l'historique externe annonçait l'UTC mais était en heure serveur) et d'arrondi de volume sont des sources classiques de pertes.

## Décision

- Tout horodatage interne est en UTC avec fuseau explicite ; l'heure serveur MT5 est conservée brute et convertie avec un décalage mesuré, surveillé aux changements d'heure.
- Horloge injectée (`Clock`) dans la logique métier.
- Identifiants UUIDv7 ; forme courte de 12 caractères pour le commentaire d'ordre.
- `Decimal` pour prix, volumes et montants ; volumes arrondis vers le bas au pas ; jamais de float pour l'argent.

## Conséquences

Des contrats refusent tout horodatage non UTC ; les tests de propriétés couvrent l'arrondi.

## Alternatives écartées

Heure serveur partout (ambiguë aux changements d'heure).
