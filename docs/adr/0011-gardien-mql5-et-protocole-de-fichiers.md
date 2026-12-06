# ADR 0011 — Gardien MQL5 et protocole de fichiers

Statut : acceptée, 2026-12-05.

## Contexte

Il faut une protection qui agisse même si les services Python sont arrêtés, et un accès au calendrier économique de MetaTrader, disponible en MQL5.

## Décision

- Un Expert Advisor « gardien » par terminal : lit le battement de cœur du connecteur, applique le fichier de verrou (fermeture de toutes les positions et de toute nouvelle position tant que le verrou est actif), surveille marge et positions sans stop, écrit son état chaque seconde, exporte le calendrier.
- Communication par fichiers JSON atomiques dans le dossier commun du terminal (contrats `Heartbeat`, `LockFile`, `GuardianStatus`, `CalendarEvent`).
- Le gardien peut fermer ou réduire, jamais ouvrir.

## Conséquences

Une protection subsiste si Python tombe ; elle se teste à la main et dans le testeur de stratégies, moins facilement que du Python.

## Alternatives écartées

Gardien en Python seulement (aucune protection si le processus tombe).
