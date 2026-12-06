# ADR 0005 — Chaîne d'ordre, signature HMAC et sémantique « au plus une fois »

Statut : acceptée, 2026-12-05.

## Contexte

Un ordre en double ou envoyé sans contrôle est la défaillance la plus coûteuse. Une coupure entre l'envoi et la réponse rend l'issue incertaine.

## Décision

- Chaîne obligatoire : `TradeIntent` -> `RiskDecision` -> `ComplianceDecision` -> `OrderCommand` signée (HMAC-SHA256, clé du service de contrôle) -> `ExecutionReport`.
- La passerelle vérifie signature, échéance, compte, serveur et mode avant tout envoi.
- Journal d'intention : la commande passe à `SENDING` (validée en base) avant l'appel au terminal ; `order_check` précède `order_send`.
- Idempotence : `command_id` (UUIDv7) ; commentaire d'ordre `tia:<12 caractères base32>` et numéro magique par approche.
- Issue incertaine : `UNKNOWN`, recherche de l'ordre par commentaire et numéro magique ; s'il est introuvable à l'échéance, `FAILED`. Jamais de renvoi automatique : l'auteur peut émettre une nouvelle intention.
- Stop serveur obligatoire ; toute position sans stop est fermée et signalée.

## Conséquences

Un ordre peut être perdu, jamais doublé. Les tests de propriétés injectent des arrêts à chaque étape de la machine à états.

## Alternatives écartées

Sémantique « au moins une fois » avec dédoublonnage côté courtier (non garanti par MT5).
