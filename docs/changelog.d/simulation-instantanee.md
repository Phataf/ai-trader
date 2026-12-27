## [Non publié] — 2026-12-25, simulation en exécution instantanée

- Le courtier simulé sait refuser un prix qui s'est trop éloigné du prix demandé, comme un symbole en exécution
  instantanée. Une entrée refusée n'est jamais refaite ; une fermeture refusée est redemandée, et le stop ne bouge pas.
- La configuration livrée du service simulé passe dans ce mode (`execution_mode: INSTANT`). La simulation n'exerce donc
  plus l'exécution « au marché », et ne prouve rien sur le mode ni sur les prix de XM. Un symbole sans mode déclaré
  reste « au marché ».
- ADR 0050, erratum : `RiskDecision` et `OrderCommand` sont en version 1 dans `main`, et passeront directement à la
  version 3. Aucune règle ne change.
