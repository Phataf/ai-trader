# ADR 0031 — Comparaison contrôlée A/B/C et recherche libre en démo

Statut : proposée, 2026-12-06. Principes décidés par le propriétaire le 2026-12-06 ; acceptation à la fin du
jalon 1.1.

Précise l'ADR 0030.

## Contexte

Le propriétaire veut mesurer objectivement la valeur ajoutée de chaque intelligence décisionnelle : A déterministe,
B hybride, C agent IA autonome. Il veut aussi laisser les approches et le laboratoire expérimenter librement en démo,
sans que ces essais faussent la comparaison.

## Décision

1. **Comparaison contrôlée** (`ExperimentMode.CONTROLLED_COMPARISON`). La campagne réunit exactement A, B et C, un
   compte chacun. Leurs mandats sont **identiques** hors des champs de `MANDATE_FIELDS_FREE_IN_COMPARISON` (identité,
   version, compte, approche, stratégies propres, certificats). Sont donc communs :
   - le capital de 100 USD et le budget de perte de 100 USD ;
   - les limites de risque, la marge, le nombre de positions et l'exposition ;
   - l'univers éligible, la détention, les horaires (fenêtre d'annonces, week-end) et le cycle continu ;
   - les objectifs, le dimensionnement, le reporting, le gardien et la validité.

   La campagne fixe en outre le type de compte XM, la version du modèle de coûts et l'empreinte des fenêtres
   d'évaluation. `campaign_refusals` refuse une campagne dont les mandats diffèrent sur un autre champ. L'harmonisation
   n'impose ni décision, ni stratégie, ni opération communes : C garde sa liberté d'analyse, de sélection des
   instruments et de décision dans l'univers commun.
2. **Recherche libre** (`ExperimentMode.FREE_RESEARCH`). Configurations, stratégies et paramètres différents, sur des
   comptes isolés et identifiés (exemple : `xm-demo-lab`). Deux campagnes simultanées ne partagent jamais un compte.
3. **Aucun mélange.** Chaque résultat porte sa campagne et son mode. Un `PortfolioReport` porte sur une seule campagne,
   donc un seul mode.
4. **Traçabilité.** Une campagne est versionnée. Chaque participant cite le mandat exact (identifiant et version) et
   peut citer l'empreinte de sa configuration. Les fenêtres d'évaluation sont citées par empreinte. Les contrats sont
   des brouillons v0 (`ExperimentCampaign`, `CampaignParticipant`).
5. Aucun mandat réel ni budget réel n'est autorisé.

## Conséquences

- Les mandats d'exemple `m1-demo`, `hybrid-demo` et `agent-demo` sont réécrits avec les mêmes conditions. Tous trois
  sont en cycle continu, sans remise à niveau virtuelle, avec l'univers `FX_MAJOR` et `METAL` et les horizons scalp,
  intrajournalier et swing. A garde sa stratégie `xau-orb`.
- Le rapport consolidé compare les approches d'une même campagne. Les résultats de la recherche libre font l'objet de
  leurs propres rapports.

## Alternatives écartées

- **Laisser chaque approche avec son propre mandat** : les écarts de conditions masqueraient la valeur de la décision.
- **Imposer les mêmes stratégies** : la comparaison ne mesurerait plus l'intelligence décisionnelle.
