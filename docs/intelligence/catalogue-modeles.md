# Catalogue des modèles d'IA et estimation des coûts

Date : 2026-12-13. Statut : **préparation. Budget payant à 0 ; aucun appel, aucune clé, aucune dépense.** Les quantités
sont des hypothèses de calcul, pas des mesures.

## 1. Ce que ce document ne change pas

- `config/models/authorization.yaml` reste à 0. En phase 1, toute autorisation positive est refusée par le code.
- **Des crédits Claude ne valent pas autorisation.** Un appel payé par crédits reste un appel payant : même plafond,
  même refus. Rien n'indique non plus ici que des crédits d'abonnement couvrent l'API : à lire sur le compte.
- Relever le budget suppose l'ADR 0041 acceptée, une autorisation signée par le propriétaire et des droits de
  transmission à une IA établis pour chaque source.

## 2. Modèles Claude

Prix en USD par million de jetons, API Anthropic en direct. Relus le 2026-12-14 sur la page officielle publique
(`https://platform.claude.com/docs/en/about-claude/pricing`) : inchangés depuis le relevé du 2026-11-03. Fichier de référence :
`config/models/tariffs.anthropic.yaml`. **À confirmer par le propriétaire avant activation** (H-MODELS-06).

| Modèle | Identifiant | Entrée | Sortie | Lecture du cache | Contexte | Sortie max. |
| --- | --- | --- | --- | --- | --- | --- |
| Haiku 5.5, requête jusqu'à 100 000 jetons | `claude-haiku-5-5` | 0,10 | 0,50 | 0,01 | 1 M | 128 000 |
| Haiku 5.5, requête plus longue | `claude-haiku-5-5` | 0,50 | 2,50 | 0,05 | 1 M | 128 000 |
| Sonnet 5.5 | `claude-sonnet-5-5` | 2,00 | 10,00 | 0,10 | 1 M | 128 000 |
| Opus 5.5 | `claude-opus-5-5` | 4,00 | 20,00 | 0,20 | 1 M | 128 000 |

- Écriture en cache : 1,25 fois le prix d'entrée pour 5 minutes, 2 fois pour 1 heure.
- Traitement par lots : moitié prix, réponse différée. Utile au laboratoire et à l'évaluation, pas au direct.
- La **réflexion est active par défaut** sur ces trois modèles et facturée comme de la sortie.
- Date de connaissance : juin 2026 pour les trois (page officielle des modèles, 2026-12-14).

Autres fournisseurs : la passerelle sait parler aux API compatibles OpenAI, à Google et à un modèle local. Aucun
identifiant ni prix n'est relevé ici ; un modèle distant sans prix est refusé au démarrage. Un modèle local ne coûte
aucun jeton, mais le poste (16 Go, GTX 1060 de 3 Go) limite fortement la taille possible et tout essai demande l'accord
du propriétaire.

## 3. Estimation par rôle

Hypothèses H-COST-01, à remplacer par des mesures : 22 jours de trading par mois, aucun cache, aucun échec, réflexion
comprise dans la sortie.

| Rôle | Appels par jour | Entrée | Sortie | Haiku, par jour | Sonnet, par jour | Opus, par jour |
| --- | --- | --- | --- | --- | --- | --- |
| Tri des dépêches | 24 | 8 000 | 2 000 | 0,04 $ | 0,86 $ | 1,73 $ |
| Balayage du marché | 24 | 12 000 | 2 000 | 0,05 $ | 1,06 $ | 2,11 $ |
| Décision de trading | 12 | 25 000 | 5 000 | 0,06 $ | 1,20 $ | 2,40 $ |
| Suivi des positions | 24 | 10 000 | 2 000 | 0,05 $ | 0,96 $ | 1,92 $ |
| Revue périodique | 1 | 40 000 | 8 000 | 0,01 $ | 0,16 $ | 0,32 $ |
| Recherche (laboratoire) | 5 | 40 000 | 10 000 | 0,05 $ | 0,90 $ | 1,80 $ |

Scénarios, tri et balayage toujours sous Haiku :

| Modèle de décision | Un trader, par mois | Deux traders (B et C), par mois | Avec laboratoire sous Sonnet, par mois |
| --- | --- | --- | --- |
| Haiku | 4,7 $ | 7,2 $ | 27 $ |
| **Sonnet** | **53 $** | **104 $** | **124 $** |
| Opus | 104 $ | 206 $ | 226 $ |

Une campagne d'évaluation de 250 situations **de la taille d'une décision** : 1,25 $ sous Haiku, 25 $ sous Sonnet, 50 $ sous
Opus. Les 250 scénarios construits sont bien plus courts : voir les coûts calculés dans `anthropic-preparation.md`, § 5.

Lecture : pour un capital de référence de 100 USD par expérience, Sonnet coûterait chaque mois environ la moitié du
capital d'un trader. Un tel montant ne se justifie que par une amélioration mesurée. Une marge de 3 est prudente tant
que rien n'est mesuré : deux traders et le laboratoire sous Sonnet pourraient atteindre 370 $ par mois.

## 4. Recommandation

1. **Tri et balayage : Haiku 5.5.** Coût faible, volume élevé.
2. **Décision : comparer Haiku et Sonnet sur les mêmes situations** avant de choisir, en commençant par la campagne de
   250 situations (environ 26 $, ou 13 $ par lots). Sonnet n'est retenu que s'il décide mesurablement mieux après coûts
   (ADR 0019).
3. **Opus : pas au départ.** Il reste un candidat d'évaluation.
4. Réduire le nombre d'appels avant de changer de modèle : un contrôle déterministe décide s'il y a quelque chose à
   analyser. C'est le premier levier.

Depuis le 2026-12-14, `config/models/registry.example.yaml` suit cette recommandation : Haiku pour le tri, Sonnet pour
l'analyse, Opus candidat seulement.

## 5. Écarts de la passerelle

Corrigés le 2026-12-14 : effort, taille de requête, prix daté par palier (`anthropic-preparation.md`, § 1). Restent :

| Écart | Effet | Proposition |
| --- | --- | --- |
| Les blocs de réflexion ne sont pas conservés entre deux tours d'outils | Le fournisseur demande de les renvoyer tels quels | À traiter avant l'agent à outils (3.6), avec un test |
| La réservation compte un jeton par octet | Elle dépasse le coût réel | Garder ce majorant ; fixer les plafonds en le sachant |
| Cache et lots absents | Aucune économie sur les consignes répétées | Après les premières mesures (H-MODELS-04) |

## 6. Décisions qui reviennent au propriétaire

- Vérifier les prix et les conditions d'usage du fournisseur pour une aide à la décision financière.
- Accepter ou non l'ADR 0041, puis fixer un montant journalier. Rien n'est demandé aujourd'hui.
- Choisir le modèle de décision après la comparaison du point 4.
