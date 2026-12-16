# Jalon 3.3 — Cadrage : Market Intelligence Engine

Date : 2026-12-13. Statut : **Q1 à Q6 validées comme orientations par le propriétaire le 2026-12-13.** Aucun contrat
figé, aucune migration et aucune règle de contrôle ne change dans ce document.

## 1. Compréhension

- Le moteur répond à une question : **que savait-on à l'instant `t`, avec quelle preuve, et que manque-t-il ?** Il
  produit un `IntelligenceSnapshot` : des faits, leurs sources, les lacunes déclarées.
- Il ne décide rien, ne calcule aucune taille et n'émet aucune intention. La sélection relève du 3.4, l'agent du 3.6.
- Il est **déterministe** : mêmes entrées et même `t`, même résultat. Aucun modèle d'IA n'est nécessaire au 3.3. Une
  synthèse rédigée par un modèle viendrait après, avec son budget et ses droits, sans remplacer les faits.
- Tout se développe hors ligne, avec des données `SIMULATED`, sans connexion à XM ni appel réseau.

## 2. Entrées

| Entrée | Port | Garde |
| --- | --- | --- |
| Contenus externes | `SourceReadPort`, usages `ALGORITHMIC_USE` et `TRADING_DECISION` | Droits à la collecte et actuels ; source `ACTIVE` ; sinon contenu retenu, seul son identifiant sort |
| Enregistrements normalisés | `Normalizer`, droit `TRANSFORMATION` | Données non fiables, provenance recopiée |
| Régimes et connaissances du laboratoire | `LabReadPort` | Visibles et utilisables à `t` |
| Marché XM | Lecture arrêtée à `t` | Provenance conservée ; jamais mélangée à une source externe |
| Calendrier économique | Proposition du chantier 1 (MT5 par le gardien), non fixée | Voir section 5 |

Un contenu dont un droit n'est pas établi **n'entre pas dans l'instantané**. Le nombre de contenus retenus devient une
lacune déclarée, sans citer le contenu.

## 3. Traitement

1. Fixer `t` une seule fois, et l'enregistrer.
2. Lire chaque port à ce même `t`. Un port indisponible donne une lacune, jamais une liste vide silencieuse.
3. Retenir la dernière version connue de chaque observation (`agent/intelligence/observations.py`).
4. Évaluer la fraîcheur sur la **période décrite**, pas sur la date de collecte.
5. Comparer les séries déclarées équivalentes. FRED et DBnomics relaient souvent le même producteur : une seule preuve.
6. Regrouper les dépêches. Deux chiffres contraires ne sont pas réunis.
7. Produire les faits : `OBSERVED`, `ESTIMATED`, `MISSING`, `STALE` ou `CONFLICTING`.
8. Assembler l'instantané, avec les lacunes et la provenance la plus faible.

## 4. Règles de sécurité

- **Pas d'anticipation.** Un fait est utilisable si `available_at <= t < valid_until`. Le rejeu au même `t` donne le
  même contenu.
- **Désaccord visible.** Un conflit cite toutes les valeurs. Le 3.3 ne choisit pas une valeur « probable » : il baisse
  la fiabilité et laisse le décideur s'abstenir.
- **Texte externe inerte.** Un titre ou un corps n'est jamais une consigne. Les faits chiffrés ne reprennent pas de
  texte libre ; un résumé externe reste `untrusted`.
- **Provenance.** Une seule entrée `SIMULATED` rend l'instantané `SIMULATED`.
- **Aucune dépendance** vers `mt5`, `vault`, `control` ou `collect`.

## 5. Absence d'information

**L'absence d'événement ne signifie jamais qu'il n'y a pas de danger.** Trois cas restent distincts :

| Cas | Sens | Fait produit |
| --- | --- | --- |
| Calendrier lu, couverture prouvée, aucun événement | Rien d'annoncé sur la période couverte | `OBSERVED`, avec la période et les pays couverts |
| Calendrier lu, couverture partielle | On ne sait pas pour le reste | `MISSING` pour la partie non couverte |
| Calendrier absent, ancien ou illisible | On ne sait rien | `MISSING` ou `STALE` |

Le refus d'entrée sans calendrier fiable reste au Risk Engine ; le 3.3 ne peut ni le lever ni l'assouplir.

## 6. Livraison proposée

| Étape | Contenu | Preuve |
| --- | --- | --- |
| A | Observations normalisées : versions, fraîcheur, désaccords | Écrite avec ce cadrage, testée hors ligne |
| B | Faits macroéconomiques, positionnement et fondamentaux à partir des observations | Tests d'anticipation, de droits et de provenance |
| C | Faits d'actualité et d'événement, lacunes de couverture | Trois cas de la section 5 |
| D | Faits techniques et de liquidité depuis des barres simulées | Barre connue à sa clôture seulement |
| E | Assemblage de l'instantané, rejeu | Même `t`, même contenu ; port indisponible = lacune |

Emplacement proposé : `src/traderia/agent/intelligence/`, dans le périmètre du chantier 3.

## 7. Points ouverts

| Point | Proposition | Décide |
| --- | --- | --- |
| Q1. Fiabilité d'une source | Non renseignée tant qu'elle n'est pas mesurée (40 jours de trading) ; jamais un chiffre inventé | Propriétaire |
| Q2. Âges maximaux (H-FRESH-01) | Valeurs par défaut conservatrices, à mesurer source par source | Propriétaire |
| Q3. Équivalences de séries | Fichier versionné, relu en PR ; aucune équivalence devinée | Propriétaire |
| Q4. Identifiant des faits | `uuid7` change à chaque calcul : comparer deux rejeux par contenu, ou dériver l'identifiant des entrées | Coordination |
| Q5. Régimes du laboratoire | Lacune déclarée tant que le 2.7 n'est pas livré | Coordination |
| Q6. Dépêches de sens contraire sans chiffre | Limite connue du regroupement ; ne jamais compter une grappe comme confirmation unique d'une thèse | Propriétaire |

Recommandations, effet d'un refus et suite du moteur décisionnel : `docs/intelligence/moteur-decisionnel-plan.md`.

## 8. Critères d'acceptation proposés

- Aucun fait postérieur à `t`, prouvé par des tests aux bornes.
- Aucun contenu sans droit établi dans l'instantané, pour chaque usage.
- Absence, péremption et conflit toujours motivés ; aucune liste vide silencieuse.
- Aucun appel réseau, aucune dépense, aucune donnée XM simulée présentée comme une mesure.
- Suite hors ligne verte ; partie PostgreSQL seulement dans un créneau accordé.
