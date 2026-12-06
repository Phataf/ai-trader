# ADR 0025 — Registre comptable en ajout seul ; cycles comme vues

Statut : proposée, 2026-12-06. Principe validé par le propriétaire le 2026-12-06 ; acceptation au point d'arrêt du jalon 1.0
(gel des contrats).

Précise les ADR 0020 et 0021. Précisée par l'ADR 0030 (expériences indépendantes, budget global du réel).

## Contexte

L'état du mandat était un instantané recalculé. Il ne permettait ni de prouver l'absence de double comptage entre
cycles, ni de distinguer les flux manuels de la performance, ni de garantir que le budget global de perte ne se
remet jamais à zéro, ni de conserver les pertes antérieures à une remise à niveau virtuelle en démo.

## Décision

- **Registre** : suite d'écritures `LedgerEntry` en ajout seul, chaînées par empreinte (`chain_hash` : SHA-256 de
  l'empreinte précédente et de la forme canonique de l'écriture ; genèse fixe, numéro de séquence), jamais modifiées ;
  une écriture constate un fait passé (`effective_at <= recorded_at`). Une erreur se corrige par une écriture
  `CORRECTION` qui cite l'écriture corrigée et reprend sa famille (`corrected_kind`) : corriger un résultat modifie la
  performance et le budget de perte, corriger un flux ne les modifie pas ; le capital d'ouverture ne se corrige pas. La
  première écriture est le capital d'ouverture. Trois familles : performance (trades, commissions, swaps, frais, liées
  à un ticket de transaction), flux (dépôts et retraits manuels, remise à niveau virtuelle en démo seulement),
  réserve.
- **Cycles** : un cycle est une vue reconstructible du registre. `CycleClosure` valorise les positions ouvertes au
  marché à la borne (`PositionValuation`), reporte ce latent au cycle suivant et calcule
  `résultat de trading = performance réalisée + latent de fin − latent reporté` : le latent n'est compté qu'une fois.
  Une clôture n'émet aucun ordre, ne ferme aucune position, ne déplace aucun fonds.
- **Définitions** : performance nette du mandat P (réalisé, frais inclus, flux exclus) ; latent U ; perte nette cumulée
  `max(0, −P)` ; budget consommé `max(0, −(P + min(0, U)))` (un latent négatif consomme le budget, un latent positif
  ne le reconstitue pas) ; drawdown mesuré sur l'équité de performance depuis son plus haut ; risque restant sur
  positions ouvertes = perte au stop.
- **Portée du budget** : un registre par couple (mandat, compte) ; le budget de perte du mandat s'applique à ce
  registre. Un mandat réel ne vise qu'un seul compte (contrat), pour que le budget accepté ne soit jamais démultiplié
  par le nombre de comptes. Un nouvel identifiant de mandat ouvre un nouveau registre : c'est une décision signée du
  propriétaire, jamais un effet automatique ; en réel, le budget global signé (ADR 0030) borne la somme des budgets
  de tous les mandats, présents et futurs.
- **Changements de cycle et opérations en cours** : la clôture d'un cycle attend la réconciliation des commandes à
  l'issue incertaine ; une transaction constatée après une clôture est écrite dans le cycle ouvert, avec sa date
  effective, et n'en rouvre jamais un cycle clos (implémentation et preuve au jalon 1.6).
- **Budget global** : jamais remis à zéro par une clôture de cycle, une remise à niveau virtuelle ou un dépôt. Une
  fois atteint, l'instant est verrouillé (`loss_budget_exhausted_at`) et les entrées sont bloquées jusqu'à un nouveau
  mandat signé (ADR 0028).
- **Flux manuels** : dépôts et retraits ne sont jamais de la performance ; en réel, ils exigent le ticket MT5
  correspondant. Les remises à niveau virtuelles (démo seulement) sont cumulées et n'effacent aucune perte historique.
- **Présentation** : solde, équité, réalisé, latent, commissions, swaps, frais, flux, disponible, réserve et capital de
  dimensionnement sont toujours distingués ; un gain latent n'est jamais présenté comme acquis ni retirable
  (`TargetEvent.withdrawable_at_most` s'appuie sur le solde seul).

## Conséquences

Le calcul (Risk Engine, gestionnaire de cycles) arrive aux jalons 1.6 et suivants ; les invariants sont imposés et
testés par les contrats dès le jalon 1.0 (`tests/contract/test_ledger.py`).

## Alternatives écartées

État recalculé sans historique (aucune preuve) ; remise à zéro du budget à chaque cycle (contraire à la décision du
propriétaire) ; comptabiliser le latent en fin de cycle comme réalisé (double comptage au cycle suivant).
