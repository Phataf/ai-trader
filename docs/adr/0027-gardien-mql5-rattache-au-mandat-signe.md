# ADR 0027 — Gardien MQL5 rattaché au mandat signé

Statut : proposée, 2026-12-06. Principe validé par le propriétaire le 2026-12-06 ; acceptation au point d'arrêt du jalon 1.0
(gel des contrats).

Numérotation reconstituée : le texte d'origine d'une ADR 0026 évoquée dans l'audit en ligne n'a jamais été transmis ;
cette ADR ne prétend pas le reproduire (voir `docs/reports/2026-12-06-audit-claude-code-online.md`, C.3).

Complète l'ADR 0011.

## Contexte

Le gardien MQL5 doit protéger le compte quand Python ou PostgreSQL est indisponible. Ses paramètres ne peuvent donc
pas dépendre de la base, et un gardien mal configuré (seuils plus lâches que le mandat) donnerait une fausse
assurance.

## Décision

- Les règles du gardien (`GuardianRules` : âge maximal du battement, conduite en cas de battement périmé, délai avant
  fermeture d'une position sans stop, niveau de marge d'urgence) font partie du mandat signé.
- Le connecteur écrit `traderia_<login>_config.json` (`GuardianConfig`) : règles, identifiant et version du mandat,
  empreinte de l'enveloppe signée, numéros magiques gérés. Le gardien publie dans `GuardianStatus.config_sha256`
  l'empreinte de la configuration qu'il applique.
- Le connecteur compare cette empreinte et les paramètres effectifs au mandat en vigueur ; un écart significatif
  (empreinte différente, configuration absente, gardien silencieux) bloque toute nouvelle prise de risque et alerte le
  propriétaire. Les fermetures et la gestion réduisant le risque restent permises.
- **Voie d'exception du gardien** : il peut fermer une position, annuler un ordre en attente ou poser un verrou ; il
  n'ouvre jamais de position, n'élargit jamais un stop, ne relève jamais un verrou. Ses actions sont journalisées
  (`DealRecord.origin = GUARDIAN`, sans `command_id`) et réconciliées par le connecteur ; elles ne passent pas par
  `ManagementCommand`, car elles doivent fonctionner sans Python.
- Des essais réels en démo couvrent le fonctionnement, le redémarrage du terminal et la déconnexion (jalon du gardien
  et sur le VPS).

## Conséquences

Le gardien reste indépendant de Python et de PostgreSQL tout en appliquant les seuils signés. Toute dérive de sa
configuration se voit dans l'état publié et bloque les entrées.

## Alternatives écartées

Paramètres saisis dans le terminal (non vérifiables) ; gardien lisant la base (dépendance qu'il doit justement
couvrir) ; gardien autorisé à rouvrir des positions (hors de sa fonction de protection).
