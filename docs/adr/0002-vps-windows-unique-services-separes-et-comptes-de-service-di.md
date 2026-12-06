# ADR 0002 — VPS Windows unique, services séparés et comptes de service distincts

Statut : acceptée, 2026-12-05.

## Contexte

MetaTrader 5 et son paquet Python n'existent que sous Windows. Le budget et la simplicité imposent un seul serveur ; la sécurité impose que l'agent ne puisse ni lire un secret d'exécution ni parler au terminal.

## Décision

- Un VPS Windows Server ; chaque service est un service Windows (WinSW ou NSSM) avec redémarrage automatique.
- Un compte Windows par famille de services (`svc-tia-exec`, `svc-tia-control`, `svc-tia-strategy`, `svc-tia-ops`, puis `svc-tia-models`, `svc-tia-sources`, `svc-tia-agent`, `svc-tia-lab`), droits NTFS au moindre privilège, rôles PostgreSQL correspondants.
- Le laboratoire tourne en priorité basse avec un plafond de mémoire ; le connecteur en priorité haute.
- Arborescence : `C:\TraderIA\app` (code, lecture seule pour les services), `C:\TraderIA\terminals\<account_ref>`, `D:\TraderIA\data` (marché, journaux), `D:\TraderIA\backup`.

## Conséquences

Le même code tourne en démo et en réel. Une seconde machine Linux pourra accueillir collecte, IA, laboratoire et interface sans changement de code (les services communiquent par la base).

## Alternatives écartées

Deux serveurs dès le départ (coût et exploitation doublés sans bénéfice prouvé) ; conteneurs Docker sous Windows (complexité inutile pour MT5).
