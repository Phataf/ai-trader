# Roadmap consolidée

Les durées sont des efforts de travail du propriétaire avec Claude Code ; le calendrier dépend des heures
disponibles. Aucune porte ne se franchit par une date. Un test échoué remet le compteur de sa porte à zéro. Les
fenêtres des portes se comptent en jours de marché ou en trades (`config/control/evaluation_windows.yaml`), jamais en
cycles financiers : allonger le cycle ne les allonge pas.

## Vue d'ensemble

```mermaid
flowchart TD
  L10["Lot 1 · jalons 1.0 à 1.2<br/>contrats figés, dépôt, stockage"] --> L1["Lot 1 · socle d'exécution et collecte en démo"]
  L10 --> L2["Lot 2 · AI Research Lab"]
  L10 --> L3["Lot 3 · Intelligence : modèles, sources, AI Trader"]
  L10 --> L4["Lot 4 · Interface et conversation"]
  L1 -. "API minimale (jalon 1.9)" .-> L4
  L1 --> P1{{"Porte 1 · recette technique"}}
  P1 --> L5["Lot 5 · Démo représentative à 100 USD"]
  L2 --> P2{{"Porte 2 · admission en démo, par stratégie"}}
  P2 --> L5
  L3 --> P3{{"Porte 3 · intelligence sûre et mesurée"}}
  P3 --> L5
  L4 --> P4{{"Porte 4 · interface sûre"}}
  P4 --> L5
  L5 --> PT{{"Porte technique · 20 jours de marché sans incident"}}
  PT --> L6["Lot 6 · Réel canari, taille minimale"]
  L6 --> PS{{"Porte statistique · certificat non contournable"}}
  L5 --> PS
  PS --> L7["Lot 7 · Mandat offensif réel"]
  L5 --> L8["Lot 8 · Amélioration continue"]
```

## Lots

| Lot | Contenu | Effort indicatif | Dépend de | Porte de sortie |
| --- | --- | --- | --- | --- |
| 1. Socle d'exécution et collecte | Contrats figés, dépôt et CI, configuration signée, coffre-fort, stockage, connecteur MT5, collecte de données réelles, Risk et Compliance Engine v1, passerelle au plus une fois, gardien MQL5, arrêt d'urgence, gestionnaire de cycles v1, notifications, API minimale, exploitation, recette ; puis XAU-ORB au mandat M1 | 50 à 80 h | — | Porte 1 (AC1-01 à AC1-34) |
| 2. AI Research Lab | Registre d'expériences, bibliothèque de stratégies, mémoire des connaissances, moteur de backtest sur données XM, études d'événements, régimes, dérive, opportunités manquées, autopsies, évaluation des sources et des modèles, recherche documentaire, planification autonome | 40 à 80 h | Jalons 1.0 à 1.2 ; données XM du lot 1 | Porte 2 par stratégie |
| 3. Intelligence | Passerelle de modèles multi-fournisseurs et registre, gestionnaire de sources et quarantaine, Market Intelligence Engine, AI Trader (approches hybride et agent), calibration, budgets | 50 à 90 h | Jalons 1.0 à 1.2 ; porte 1 pour le branchement en démo | Porte 3 |
| 4. Interface et conversation | Application web responsive (PWA), passkeys, toutes les vues de supervision et d'administration, conversation avec l'agent, administration des modèles, sources et abonnements | 40 à 70 h | Jalons 1.0 à 1.2 pour commencer ; API minimale du jalon 1.9 pour se brancher | Porte 4 |
| 5. Démo représentative à 100 USD | Trois approches sur trois comptes, comparaison de modèles en ombre, cycles et politiques de bénéfices comparés en ombre, mandats en ombre, témoins, rapports périodiques | 10 à 20 h, puis 2 à 4 h par semaine | Porte 1 ; portes 2 à 4 pour les ajouts | Porte technique |
| 6. Réel canari | Compte réel, taille minimale, une stratégie admise, mesure des coûts réels | 5 à 10 h | Porte technique ; conditions non techniques ; accord du propriétaire | 50 trades réels sans incident |
| 7. Mandat offensif réel | Mandat signé, cycle et politique de bénéfices choisis, budget total de perte, certificat | Paramétrage | Porte statistique | — |
| 8. Amélioration continue | Laboratoire permanent ; nouvelles stratégies, sources et modèles par les portes | Continu | Lot 5 | Portes 2 et statistique |

Le MVP opérationnel complet (lots 1 à 4 et mise en place du lot 5) représente environ 190 à 340 heures. L'écart avec
l'estimation précédente (90 à 155 heures) vient de l'extension du périmètre : laboratoire autonome, passerelle
multi-fournisseurs, gestionnaire de sources évolutif, interface complète et conversation.

## Chemin le plus court vers un trader autonome en démo

1. Lot 1 jusqu'à la porte 1, puis XAU-ORB au mandat M1 (approche déterministe) : premier trader autonome en démo,
   collecte de données XM dès le jalon 1.5.
2. Lots 2, 3 et 4 en parallèle après les jalons 1.0 à 1.2 (contrats figés, configuration, stockage) ; ils se
   branchent sur la démo à leur porte, sans l'arrêter ; le lot 4 se branche sur l'API minimale du jalon 1.9.
3. Vingt jours de marché consécutifs sans incident critique (porte technique) : réel canari possible, sur accord du
   propriétaire. Cette durée ne dépend pas du cycle financier choisi.
4. Preuve statistique sur données XM prospectives : mandat offensif possible.

## Ce qui est long, ce qui se fait en parallèle

- **La preuve statistique** est le délai principal : il faut au moins 150 trades, et davantage si l'avantage est
  faible (223 trades pour +0,2 R avec une dispersion de 1,2 R ; 1 212 avec une dispersion de 2,8 R). Les approches qui
  utilisent l'IA ne se prouvent qu'en temps réel.
- **La mesure des coûts réels** demande au moins 50 trades au canari.
- **L'apport d'une source** se mesure sur 40 jours de marché, quel que soit le cycle financier.
- **En parallèle** : lots 2, 3 et 4 après les jalons 1.0 à 1.2 ; dans le lot 1, après les jalons 1.0 à 1.2, quatre chantiers
  indépendants (connecteur et collecte, contrôle, gardien MQL5, notifications, API et exploitation) ; en démo, trois
  approches, mandats en ombre, témoins et comparaisons de modèles tournent en même temps.

## Organisation du travail avec Claude Code

- Un worktree git et une session Claude Code par chantier : `git worktree add ../tia-<chantier> -b <chantier>`.
- Les contrats du noyau sont figés au jalon 1.0 ; un chantier qui a besoin d'un changement de contrat le propose par
  ADR, le propriétaire arbitre, puis tous les chantiers se rebasent.
- Intégration sur la branche principale par pull request, CI verte, revue du propriétaire.
- Un prompt par chantier dans `prompts/CHANTIER-*.md` (2026-12-06) : chantier 1 pour les jalons 1.3 à 1.12, chantiers
  2 à 4 pour les lots 2 à 4 (jalons 2.1 à 2.8, 3.1 à 3.8, 4.1 à 4.7). Attribution, fichiers et intégration :
  `docs/chantiers/COORDINATION.md` ; lancement : `docs/chantiers/README.md`.
