# ADR 0024 — Limites hiérarchiques des requêtes au courtier

Statut : proposée, 2026-12-06. Principe validé par le propriétaire le 2026-12-06 ; acceptation au point d'arrêt du jalon 1.0
(gel des contrats).

## Contexte

Les limites de requêtes étaient définies par compte seulement. Avec plusieurs terminaux par VPS et plusieurs VPS,
la somme des limites locales pouvait dépasser ce que le système doit s'interdire globalement ; un redémarrage ou une
reconnexion pouvait aussi rouvrir des seaux pleins et produire une rafale.

## Décision

- `RateLimitPolicy` (`config/compliance.yaml`) définit un seau à jetons (`TokenBucket` : débit par seconde, rafale,
  plafond par minute au plus 60 fois le débit) par catégorie (`TRADE`, `ORDER_CHECK`, `PRICE_POLL`, `HISTORY`,
  `INFO`) à chaque niveau : système, VPS, terminal, compte, symbole.
- Partage statique : chaque niveau enfant, multiplié par le nombre maximal d'enfants (`max_vps`,
  `max_terminals_per_vps`, un compte par terminal), tient dans le niveau parent ; le contrat le vérifie au chargement
  (`TokenBucket.fits_within`). Le plafond global est ainsi garanti sans coordination entre processus.
- Une requête consomme un jeton à tous les niveaux qui la concernent ; elle attend ou est reportée si un seul est
  vide (`ComplianceDecision` à report).
- Redémarrage : les seaux repartent vides (`buckets_start_empty_after_restart`) ; reconnexion : délai exponentiel
  borné (`ReconnectPolicy`) ; augmentation du nombre de terminaux : nouvelle configuration revue, puisque le partage
  statique repose sur le maximum déclaré.
- Interdictions explicites (`forbidden_practices`, ensemble minimal imposé par le contrat) et refus de positions
  opposées entre comptes en réel.
- Valeurs initiales prudentes, à confirmer en démo : hypothèse H-RATE-01 (`docs/runbook/xm-facts.md`).

## Conséquences

Le limiteur (jalon 1.6) applique la configuration validée ; le partage statique gaspille la capacité des terminaux
inactifs, ce qui est accepté au volume visé. Un partage dynamique ne sera étudié que si la mesure en démo montre une
contrainte réelle.

## Alternatives écartées

Limiteur central partagé (point unique de défaillance, dépendance réseau entre VPS) ; limites par compte seulement
(plafond global non garanti).
