# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06.

## Point d'arrêt en cours : fusion du gel 0.3.0 (fin du jalon 1.0)

Gel validé par le propriétaire le 2026-12-06, sous réserve de la CI de la PR n°3. Cette condition est remplie : les
trois contrôles étaient verts sur `48574b2`, et la PR a été fusionnée par le propriétaire à 13:11:59 UTC.

Fait :
- ADR 0022 à 0030 acceptées ;
- version 0.3.0 ;
- protection de `main` appliquée ;
- budgets A, B et C confirmés.

Ces changements sont sur la branche `lot1/jalon-1.0-gel`, PR n°4.

1. À faire par le propriétaire : fusionner lui-même la PR n°4 une fois les trois contrôles verts sur son dernier
   commit (la protection de `main` l'impose désormais), puis poser l'étiquette `v0.3.0` s'il le souhaite.
2. Ensuite seulement : jalon 1.1.

## Questions en attente pour le propriétaire

- **Visibilité du dépôt.** Le passage en privé fait perdre la protection de `main` sur GitHub Free (fonctionnalité de
  GitHub Pro). Options A à D : `docs/runbook/protection-branche-main.md`. Quelle option retenez-vous ?
- **Comparabilité A, B, C.** Les mandats d'exemple diffèrent encore sur le cycle (continu ou mensuel), la remise à
  niveau virtuelle, l'univers et le nombre de positions. Faut-il les aligner avant la signature des mandats de démo
  (ADR 0030) ?
- **Gitleaks.** Le README de l'action annonce la fin de `gitleaks-action@v2` (moteur Node 20) au profit de la v3
  (Node 24, avec `actions/checkout@v6`). La v2.3.9 fonctionne encore au 2026-12-06. La migration modifie la CI et
  touche une dépendance de sécurité : accord à donner avant de la faire.
- **WSL2.** À appliquer avant le jalon 1.2, au moment choisi par le propriétaire, après vérification de ses autres
  projets (`install-poste-dev.md` §4).
- **MT5.** Installation du terminal de démo XM et de MetaEditor, et création du compte Windows dédié : nécessaires à
  S2 (jalon 1.1, sur accord), puis à S1 et S3 (jalon 1.4).

## Plan proposé du jalon 1.1 (configuration, coffre-fort, horloge, journaux, audit)

Ne commence qu'après le gel. Tests d'abord pour tout le code de sécurité.

| Étape | Contenu | Tests et critères |
| --- | --- | --- |
| 1. Horloge | `Clock` système et horloge figée (`FrozenClock`) ; aucune lecture directe de l'heure dans la logique | Test d'absence de `datetime.now()` hors de l'horloge système |
| 2. Journaux | `traderia.observability` : structlog JSON, filtre de rédaction (secrets, jetons, requêtes MT5 complètes, contenu d'abonnement) | Tests d'abord : faux secrets injectés jamais présents dans la sortie (AC1-03, volet journaux) |
| 3. Coffre-fort | `traderia.vault` : `SecretStore` sur `keyring`, repli DPAPI direct (H-VAULT-01) ; `traderia vault set` à saisie masquée ; dépôt de la clé HMAC dans les coffres du contrôle et de la passerelle, rotation par `key_id` avec chevauchement | Tests unitaires avec coffre factice ; essai réel = **S2** sur le poste (sur accord, compte Windows dédié), puis sur le VPS |
| 4. Configuration | `traderia.config` : chargement des YAML ; documents signés ouverts par `open_envelope` (rôle de clé, charge canonique) ; trousseau des clés publiques `config/keys/` | Mandat non signé, altéré, signé par la mauvaise clé ou non canonique : démarrage refusé (AC1-04) |
| 5. Registres anti-rejeu | Registre des versions de mandat **et** de budget global de perte : version strictement croissante, version remplacée, même version au contenu différent refusée, enveloppe déjà vue refusée ; délai de 24 h compté à l'enregistrement par le VPS | Tests d'abord, avec horloge figée ; resserrement immédiat, hausse après 24 h |
| 6. Budget global | Vérification `real_loss_budget_refusals` à l'acceptation de tout mandat réel (sans effet tant que le réel est verrouillé) | Tests : mandat réel sans budget global, somme dépassée, deux mandats sur un compte |
| 7. Audit | Journal d'audit chaîné (`AuditEvent`, `chain_hash`), vérification de chaîne, détection d'une altération | Tests : écriture modifiée, supprimée ou réordonnée détectée |
| 8. CLI | `traderia mandate sign` (sur le poste du propriétaire seulement : sa clé ne va jamais sur le VPS), `traderia mandate verify`, `traderia vault set`, `traderia audit verify` | Tests de bout en bout sur fichiers temporaires |

Plan validé par le propriétaire le 2026-12-06. Exigences transversales, à tester explicitement :

- **redémarrage et persistance** : registres anti-rejeu, verrous et consommation du budget global relus à
  l'identique après un arrêt brutal ou un redémarrage. Aucune remise à zéro implicite : un état absent ou illisible
  bloque les entrées, il ne les autorise jamais ;
- **rotation des clés** : HMAC et Ed25519 par `key_id`, chevauchement, refus d'une clé retirée ;
- **expiration** : mandats, réarmements et budgets hors de leur fenêtre refusés, horloge figée ;
- **réutilisation d'anciens mandats** : version inférieure ou égale, enveloppe déjà vue, même version au contenu
  différent : refus ;
- **concurrence entre processus** : deux processus qui enregistrent ou consomment en même temps n'obtiennent jamais
  un état incohérent (verrou de fichier ou transaction, testé par processus réels) ;
- **indépendance de l'IA** : aucune protection n'appelle un service d'IA ni n'en dépend ; tests sans réseau
  (pytest-socket) ;
- **réel verrouillé** : `REAL_TRADING_AVAILABLE = False` intact ; tests de refus conservés.

Hors périmètre du 1.1 : PostgreSQL (1.2), connecteur MT5 (1.4), S1 et S3 (1.4). Le jalon 1.1 ne commence qu'après la
fusion du gel 0.3.0.

## Ensuite

Jalon 1.2 (stockage PostgreSQL 16, migrations Alembic, Parquet et DuckDB), puis proposition des quatre chantiers
parallèles (prompt du lot 1, section 6).
