# Régions du calendrier exigées par instrument : projet à relire

Date : 2026-12-14. Statut : **table acceptée par la coordination pour les trois pilotes ; les autres lignes sont des
candidats.** Rien n'est ajouté à `config/` avant la lecture des symboles du compte A. La coordination fera l'intégration. Aucun
nom de symbole n'a été lu sur un compte.

## 1. À quoi sert cette table

Le moteur décisionnel refuse une option si le calendrier n'est pas **prouvé couvert** pour chaque région de son instrument
(`SelectionRules.calendar_regions`). Un instrument absent de la table est refusé.

La table répond à une seule question : **de quelles régions faut-il connaître les annonces ?** Elle n'évite pas les annonces
elle-même. Les fenêtres d'exclusion restent au Risk Engine, qui raisonne par devise. Elle ne lève et n'assouplit aucun de ses
refus. Exiger une région de plus ne peut que faire abstenir davantage.

## 2. Règle de construction

1. **Les régions de chaque devise** de l'instrument, d'après le tableau ci-dessous.
2. **Les États-Unis pour tous**, même sans USD : leurs annonces touchent l'ensemble des marchés. C'est un choix de prudence, pas une
   mesure.
3. Pour un indice, **le pays de l'indice**, en plus de sa devise.

| Devise | Régions exigées |
| --- | --- |
| USD | US |
| EUR | EA, DE, FR |
| GBP | GB |
| JPY | JP |
| CHF | CH |
| CAD | CA |
| XAU, XAG | Aucune : métaux sans pays, comme dans la proposition du chantier 1 |

Une devise absente de ce tableau n'a pas de région supposée : l'instrument est refusé.

## 3. Table

Le **nom de travail** n'est pas un nom de symbole XM.

### Première intégration : les trois pilotes seulement

Ce sont les instruments cités par `config/demo/collection.example.yaml`.

| Nom de travail | Phase | Régions exigées |
| --- | --- | --- |
| EURUSD | Pilote | DE, EA, FR, US |
| XAUUSD | Pilote | US |
| US500 | Pilote | US |

**Risque pour l'or, à trancher par le propriétaire.** La Chine est un grand acheteur d'or, mais la couverture de ses annonces par la
source est inconnue. Avec US seul, une annonce chinoise importante peut tomber pendant une position sur l'or sans que le moteur
l'ait vue ni signalée comme lacune. Le Risk Engine ne la verrait pas non plus : il ne regarde que les devises du symbole. Exiger
la Chine sans couverture connue ferait, à l'inverse, refuser toute option sur l'or.

### Candidats, non intégrés

| Nom de travail | Phase | Régions exigées |
| --- | --- | --- |
| GBPUSD | Candidat | GB, US |
| USDJPY | Candidat | JP, US |
| USDCHF | Candidat | CH, US |
| USDCAD | Candidat | CA, US |
| EURGBP | Candidat | DE, EA, FR, GB, US |
| EURJPY | Candidat | DE, EA, FR, JP, US |
| GBPJPY | Candidat | GB, JP, US |
| XAGUSD | Candidat | US |
| US100, US30 | Candidat | US |
| GER40 | Candidat | DE, EA, FR, US |
| UK100 | Candidat | GB, US |
| JP225 | Candidat | JP, US |

**Non proposés, donc refusés :**
- **pétrole** : les décisions de l'OPEP n'appartiennent à aucun pays du calendrier ; une couverture « prouvée » serait trompeuse ;
- **cryptomonnaies** : leurs événements propres ne sont pas dans un calendrier économique ;
- **actions** : il faudrait les dates de résultats de chaque société ;
- **AUDUSD et NZDUSD** : très liés à la Chine, dont la couverture est inconnue. Retirés de la table jusqu'à ce qu'elle soit connue ;
- devises exotiques : aucune étude faite.

## 4. Hypothèses nommées

| Code | Hypothèse | Si elle est fausse | Vérification |
| --- | --- | --- | --- |
| H-REG-01 | Chaque nom de travail correspond à un symbole du compte A. Le nom exact, son suffixe et même sa racine peuvent différer, par exemple pour l'or et les indices | Aucun risque : un nom qui ne correspond pas est refusé | Lecture des symboles du compte A par le chantier 1, puis correspondance **écrite à la main** et relue. Jamais de rapprochement automatique par préfixe |
| H-REG-02 | Les devises lues sur le symbole (`currency_base`, `currency_profit`, `currency_margin`) sont celles supposées ici | Régions manquantes pour cet instrument | Contrôle **exigé dès l'intégration**, au chargement : les régions déclarées contiennent celles de **chaque** devise du symbole ; sinon refus |
| H-REG-03 | La zone euro porte un code unique. Le contrat admet `EA` et `EU` ; la source peut utiliser l'autre | La couverture n'est jamais prouvée : abstention permanente sur l'euro | Conversion explicite dans le lecteur du calendrier, écrite et testée. Jamais une équivalence supposée |
| H-REG-04 | La source distingue les pays de la zone euro (DE, FR) et peut déclarer sa couverture pays par pays | Abstention permanente sur l'euro | Premier export de démo, après accord (H-CAL-05 du chantier 1) |
| H-REG-05 | Exiger les États-Unis pour tous ne bloque presque jamais à tort, car cette région est toujours demandée | Abstentions inutiles | Compter les abstentions `calendar-unproven` par région pendant la marche en ombre |

La coordination reporte ces codes dans `docs/runbook/xm-facts.md`.

## 5. Forme proposée pour l'intégration

```yaml
# Projet. Noms EXACTS relevés sur le compte, jamais devinés. Table vide = aucune option retenue.
calendar_regions:
  version: 1
  entries: {}        # exemple de forme : "<nom exact du symbole>": [DE, EA, FR, US]
```

Contrôles au chargement :
- codes de région à deux lettres majuscules, sans doublon ;
- au moins une région, et toujours `US` ;
- les régions déclarées contiennent celles de chaque devise lue sur le symbole ; une devise sans ligne au § 2 fait refuser (H-REG-02) ;
- un symbole inconnu du compte est refusé, pas ignoré.

La table entre dans l'empreinte des règles de chaque décision (`config_sha256`). Les régions demandées pour l'instantané doivent
être la réunion de celles des instruments examinés ; sinon la couverture manque, et l'option est refusée.

## 6. Réponses de la coordination (2026-12-14)

| N° | Question | Réponse |
| --- | --- | --- |
| T1 | États-Unis exigés pour tous les instruments ? | Oui |
| T2 | Ajouter l'Italie et l'Espagne à l'euro ? | Non au départ. Le Risk Engine voit déjà toute annonce en EUR. À revoir après mesure |
| T3 | Ajouter la Chine ? | AUDUSD et NZDUSD sortent de la table. Pour l'or : US seul, **risque soumis au propriétaire** (§ 3) |
| T4 | Pétrole, cryptomonnaies et actions | Refusés jusqu'à une étude propre |

## 7. Limites

- « Couvert » veut dire que la source déclare avoir lu la période, pas qu'aucun événement imprévu n'arrivera.
- Les annonces non programmées (interventions, guerres, faillites) ne sont dans aucun calendrier.
- Le Risk Engine ne contrôle pas encore la couverture déclarée (proposition du chantier 1, § 9 bis, non fixée). Cette table ne comble
  pas ce manque : elle n'agit que sur les options du moteur décisionnel.
