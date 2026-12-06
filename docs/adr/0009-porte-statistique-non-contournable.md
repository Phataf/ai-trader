# ADR 0009 — Porte statistique non contournable

Statut : acceptée, 2026-12-05.

## Contexte

Le propriétaire a exigé que la porte statistique du mandat offensif ne puisse pas être contournée par une simple signature.

## Décision

- En mode REAL, un mandat dont le risque par trade dépasse le mandat de mesure (2 %) exige au moins un `QualificationCertificate` ; le contrat `Mandate` refuse sinon, quelle que soit la signature.
- Le certificat est émis par l'évaluateur de la porte (service de contrôle, sans IA), à partir du journal des trades XM prospectifs écrit par la passerelle, que ni l'agent ni le laboratoire ne peuvent modifier ; il est signé par la clé de la porte (coffre-fort du service de contrôle).
- Règles : test unilatéral au seuil de 5 %, correction de Holm sur les candidats évalués ensemble, au moins 150 trades, regards intermédiaires selon Haybittle-Peto, provenance XM uniquement, meilleur que le témoin ; empreinte des données jointe.
- Le Risk Engine vérifie signature, validité, version de stratégie et provenance avant chaque décision. Modifier ces règles exige une ADR et un changement de code revu ; aucun paramètre de configuration ne les désactive.

## Conséquences

Le mandat offensif réel peut ne jamais être atteint si aucun avantage n'est démontré : c'est le comportement voulu.

## Alternatives écartées

Certificat signé par le propriétaire (contournable par définition) ; seuil fixé en configuration (désactivable).
