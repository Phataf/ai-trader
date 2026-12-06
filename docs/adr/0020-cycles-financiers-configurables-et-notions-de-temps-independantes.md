# ADR 0020 — Cycles financiers configurables et notions de temps indépendantes

Statut : acceptée, 2026-12-06. Modifie l'ADR 0013 sur un point : l'apport d'une source se mesure sur 40 jours de
marché, et non plus sur « huit cycles ».

## Contexte

Le cadrage reposait sur un cycle hebdomadaire obligatoire de 100 USD. Le propriétaire a précisé que +100 %, +200 % ou
davantage sont des scénarios favorables, atteignables en une semaine comme en un mois ou plus, et non des obligations ;
qu'aucune échéance ne doit pousser l'agent à multiplier les opérations, à augmenter son exposition ou à fermer une
position pertinente ; et que les durées de qualification ne doivent pas changer quand la durée du cycle change.

Les simulations `research/sim_v3` montrent, sur l'historique externe, qu'un horizon de 3 mois permet de viser +100 %
avec un risque de 5 % par trade plutôt que 33 %, si un avantage existe, et qu'un risque élevé dégrade les horizons longs.

## Décision

- Six notions distinctes, sans lien rigide : cycle financier (`FinancialCycle`), période de reporting
  (`ReportingSchedule`), horizon d'une stratégie (`StrategyHorizon`), durée de détention (`HoldingRules`), fenêtres
  d'évaluation (`EvaluationWindows`) et budget de perte (`LossBudget`).
- Cycle financier : `WEEKLY`, `MONTHLY`, `CUSTOM` (durée en jours calendaires) ou `CONTINUOUS` (par défaut), avec fin
  anticipée optionnelle à un objectif de gain ou à une limite de perte. La fin d'un cycle suspend au plus les nouvelles
  entrées et produit une proposition ; elle ne ferme aucune position et ne déplace aucun fonds.
- Politique de capital en fin de cycle : capital fixe, capitalisation ou sécurisation. En réel, aucune remise à niveau
  automatique (refusée par le contrat `Mandate`) ; en démo, le registre virtuel peut repartir de la référence si le
  mandat signé le prévoit, pour la mesure.
- Fenêtres d'évaluation exprimées en jours de trading, en trades ou en heures, dans
  `config/control/evaluation_windows.yaml`, avec des planchers imposés par le contrat : porte technique 20 jours de
  marché, canari 50 trades réels, porte statistique 150 trades, comparaison d'approches 150 trades, futilité 100
  trades, apport d'une source 40 jours de marché, revue 20 jours de marché, hausse de risque après 24 heures. Aucun
  champ ne s'exprime en cycles.
- Les objectifs de rendement (`ProfitTargets`) sont des seuils configurables de mesure et de proposition. Le Risk Engine
  ignore la distance à un objectif et le temps restant avant une échéance : ni le risque, ni la fréquence, ni
  l'exposition n'en dépendent.
- Le budget total de perte est obligatoire avant tout mandat réel ; il ne se réinitialise pas à chaque cycle.
- Les rapports sont quotidiens, hebdomadaires et mensuels, quel que soit le cycle.

## Conséquences

Le gestionnaire de cycles entre au lot 1 (jalon 1.6) avec ses tests de propriétés ; les cycles et politiques se
comparent en ombre au lot 5. Les contrats `Mandate`, `MandateLedgerState`, `ShadowMandateResult`, `StrategyRef`,
`SourceContribution`, `StrategySpec` et le rôle de modèle de revue changent avant le gel du jalon 1.0 ; les schémas
JSON sont régénérés.

## Alternatives écartées

Cycle hebdomadaire unique (crée une échéance artificielle et des clôtures forcées) ; fenêtres exprimées en cycles
(s'allongeraient avec un cycle mensuel) ; remise à niveau automatique (mouvement de capital non décidé par le
propriétaire).
