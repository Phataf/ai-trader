# Journal des modifications

## 0.2.0 — cycles configurables et horizons multiples (2026-12-06)

- Six notions de temps indépendantes (ADR 0020) : cycle financier configurable (hebdomadaire, mensuel, personnalisé,
  continu ; fin à un objectif ou à une limite de perte), période de reporting, horizon de stratégie, détention,
  fenêtres d'évaluation (`config/control/evaluation_windows.yaml`, en jours de trading ou en trades), budget de perte.
- Objectifs de rendement non contraignants, `TargetEvent`, options proposées au propriétaire, capital de
  dimensionnement plafonné (ADR 0021).
- Contrats : `FinancialCycle`, `ProfitTargets`, `SizingRules`, `HoldingRules`, `ReportingSchedule`, `LossBudget`,
  `EvaluationWindows`, `TargetEvent` ; `Mandate`, `MandateLedgerState`, `ShadowMandateResult`, `StrategyRef`,
  `StrategySpec`, `SourceContribution` modifiés ; `CycleRules` supprimé ; schémas régénérés.
- Critères AC1-31 à AC1-34 (porte 1) ; l'ancien AC1-31 devient AC1-35.
- Comptabilité du projet en neuf postes (`docs/REFERENCE.md` §20.1), exigée dans les rapports du lot 5.
- Simulations multi-horizons `research/sim_v3` (1 semaine à 3 mois, bootstrap par blocs, politiques de bénéfices,
  économie sur un an) ; `research/sim_v2` inchangé.

## 0.1.0 — kit de lancement (2026-12-05)

- Contrats d'interface v1 (ordres, compte, marché, contrôle, gardien, audit) et brouillons v0 (modèles, sources,
  laboratoire), avec tests et schémas JSON.
- Identifiants UUIDv7, signatures HMAC et Ed25519, ports d'horloge et de coffre-fort.
- Structure des paquets et frontières de modules (import-linter).
- Document de référence, 19 ADR, règles, stratégie de tests, critères d'acceptation, roadmap, prompt du lot 1.
- Simulations du cadrage reproductibles (`research/sim_v2`).
