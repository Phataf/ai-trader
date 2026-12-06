# Exploitation (lot 1, jalon 1.10)

## Arborescence sur le VPS

| Chemin | Contenu | Droits |
| --- | --- | --- |
| `C:\TraderIA\app` | Code déployé (version étiquetée) | Lecture seule pour les services |
| `C:\TraderIA\terminals\<account_ref>` | Un terminal MT5 en mode portable par compte | `svc-tia-exec` |
| `D:\TraderIA\data\market` | Parquet des données de marché | Écriture `svc-tia-exec`, lecture `svc-tia-lab` et `svc-tia-agent` |
| `D:\TraderIA\logs` | Journaux | Écriture par service, lecture `svc-tia-ops` |
| `D:\TraderIA\backup` | Sauvegardes locales avant envoi hors du VPS | `svc-tia-ops` |

## Comptes de service

`svc-tia-exec`, `svc-tia-control`, `svc-tia-strategy`, `svc-tia-ops` au lot 1 ; puis `svc-tia-models`,
`svc-tia-sources`, `svc-tia-agent`, `svc-tia-lab`. Chacun a son coffre-fort DPAPI et son rôle PostgreSQL.

## Services Windows

WinSW ou NSSM, redémarrage automatique, journaux tournants. Ordre de démarrage : PostgreSQL, contrôle, connecteurs,
stratégies, notifications et API. Au démarrage, chaque connecteur réconcilie avant d'accepter une commande.

## Sauvegardes et supervision

- `pg_dump` quotidien et copie des fichiers Parquet compactés, chiffrés, envoyés hors du VPS ; restauration testée.
- Supervision externe : battement envoyé à un service de surveillance hors du VPS ; alerte au-delà de 5 minutes.
- Accès au VPS : bureau à distance par le VPN seulement ; compte du fournisseur protégé par MFA.

Les scripts d'installation (`ops/windows/*.ps1`) et le runbook sont écrits au jalon 1.10.
