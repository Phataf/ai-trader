# ADR 0013 — Gestionnaire de sources par adaptateurs et quarantaine

Statut : acceptée, 2026-12-05.

## Contexte

Le propriétaire paiera des abonnements professionnels et veut ajouter des fournisseurs sans refonte, en mesurant l'impact de chacun.

## Décision

- Un adaptateur par fournisseur, déclaré par un `SourceDescriptor` (accès, quotas, coûts, droits de licence, secours).
- Collecte seulement par les interfaces autorisées et dans leurs limites ; contenu stocké en quarantaine (`SourceItem`), lu comme donnée.
- Mesure d'apport par le laboratoire ; proposition de résiliation après huit cycles sans apport.

## Conséquences

Ajouter une source = écrire un adaptateur et ses tests, sans toucher à l'agent.

## Alternatives écartées

Intégrations directes dans l'agent (couplage fort, droits non vérifiés).
