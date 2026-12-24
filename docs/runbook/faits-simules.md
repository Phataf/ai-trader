# Faits de contrôle simulés

Pour le service de contrôle en **simulation** seulement : base de type `SIMULATION` et courtier factice. Rien ici n'est
mesuré chez XM. Code : `traderia.runtime.simulated_facts` et `traderia.config.simulation_control`.

Trois faits sont nécessaires avant toute entrée : l'intégrité de la base, le calendrier, les coûts. Quand l'un manque,
il vaut `None` et le contrôle refuse l'entrée. Les sorties ne lisent aucun des trois.

## Intégrité

Vérification complète au démarrage, puis à la période `integrity_check_period_seconds` de
`config/ops/simulation-control.yaml`. L'heure retenue est celle du **début** de la vérification.

| Résultat | Quand |
| --- | --- |
| nouveau risque permis | la vérification a abouti, sans problème |
| nouveau risque interdit | la vérification a trouvé un problème (`runtime.integrity_broken`, critique) |
| inconnu, donc entrée refusée | jamais faite, en échec, ou une table est cachée au rôle (`runtime.integrity_unknown`) |

Vérifié :

- l'empreinte de chaque contrat enregistré dans le schéma `tia` et lisible par `tia_control` ;
- les chaînes des registres de documents, du budget de perte, de l'audit et des points de contrôle ;
- la chaîne de chaque registre virtuel ;
- les preuves des migrations de journaux ;
- que le rôle voit entièrement chaque table de contrats, sauf celles déclarées ci-dessous.

**Non vérifié** :

- `tia.model_calls` : les appels de modèles, que `tia_control` ne lit pas et qui n'agissent sur aucun ordre ;
- le schéma `lab`, que `tia_control` ne lit pas non plus ;
- les journaux des commandes et des sorties, dont chaque lecture contrôle déjà la suite ;
- la fraîcheur et l'accord avec un dépôt extérieur de points de contrôle : la base de simulation n'en a pas. Une base
  remplacée tout entière par une copie plus ancienne et cohérente n'est donc pas détectée ;
- l'hôte, le nom de la base et la révision du schéma : c'est le rôle de la garde de démarrage, pas de ce contrôle ;
- l'empreinte du jeu de prix simulé : c'est le lecteur du jeu qui la vérifie.

## Calendrier

La déclaration est un fichier court, écrit pour une session. Modèle : `config/ops/simulation-calendar.example.yaml`.
La personne qui lance le service l'écrit, comme une étape du démarrage : jamais le service, ni un script qui prendrait
l'heure du moment.

1. Copier le modèle dans `state/simulation/calendar.yaml`, à la racine de la copie d'où le service se lance. Git
   ignore ce dossier.
2. Écrire la date de la déclaration (`declared_at`), puis la période couverte : sept jours au plus. Elle doit dépasser
   la session de quatre heures de chaque côté (`calendar_coverage_margin_minutes`).
3. Laisser `events: []`. Un événement est refusé : le contrat des événements n'admet que la source MQL5 (ADR 0046).

Une déclaration vaut **24 heures** : c'est la règle d'âge du contrôle, inchangée. Au-delà, les entrées sont refusées
jusqu'à une nouvelle déclaration, relue sans redémarrage. Un fichier absent, illisible ou incomplet refuse les entrées.

La fenêtre d'annonces n'est donc **pas éprouvée** en simulation. Elle reste prouvée par les tests du Risk Engine.

## Coûts et spread de référence

- La commission par lot est écrite dans `config/ops/simulation-control.yaml`, même nulle. Le courtier factice et le
  contrôle doivent avoir la même, sinon le service refuse de démarrer. Le contrôle la compte deux fois : à l'ouverture
  et à la clôture.
- Le spread de référence est la médiane des spreads des dernières barres closes du jeu simulé. En dessous de
  `spread_min_bars` barres, il est inconnu.
- La mesure est datée de la clôture de la dernière barre lue.
- Le swap n'est pas compté.
- Une barre qui n'est pas `SIMULATED` arrête la lecture.
