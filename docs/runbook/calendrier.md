# Calendrier officiel intérimaire EURUSD (ADR 0046, piste 2)

Ce calendrier ne sert qu'à **refuser des entrées** autour des publications programmées. Il ne bloque jamais une
sortie. Sa provenance est externe (`EXTERNAL_HISTORICAL`, `untrusted`). Ce n'est jamais une mesure XM. AC1-23 reste
« intérimaire, piste 2 » : seule la piste 1 (calendrier MQL5) pourra le qualifier.

Aucune récupération par le réseau : le code ne lit aucune page et ne télécharge rien. Le propriétaire lit lui-même
les calendriers des producteurs.

## Fichiers

| Fichier | Contenu | Livré |
| --- | --- | --- |
| `config/calendar/importance-eurusd.yaml` | Table d'importance v1 (une importance par catégorie programmée) | Oui |
| `config/calendar/eurusd-official.yaml` | Liste des publications (`ScheduledReleaseList`) | **Non** : saisie par le propriétaire |
| Dossier des vérifications signées | Enveloppes `CalendarVerification` (`*.json`), une par jour de trading | Hors du dépôt |

Sans liste, sans vérification signée valable du jour ou hors de la validité de la liste, le producteur ne publie
**aucune capture** : le Risk Engine n'a pas de calendrier et refuse les entrées.

## Saisir une version de la liste (une fois par trimestre au plus)

1. Lire les calendriers de publication de chaque producteur couvert. Pour chaque source, noter :
   - le titre du document ;
   - sa date de publication et la date de lecture ;
   - le fuseau IANA de l'éditeur ;
   - la mention des droits.

   Une source privée (ISM, S&P Global, Ifo, ZEW) n'entre que si ses conditions d'utilisation le permettent, avec
   `source_kind: PUBLISHER_SCHEDULE`. Sinon, sa catégorie reste `RESIDUAL_RISK`.
2. Écrire `eurusd-official.yaml` :
   - `list_id`, un `uuid7` ;
   - `version`, de la forme `1.0.0` ;
   - `valid_from` et `valid_until`, en UTC, 93 jours au plus ;
   - `currencies: [EUR, USD]` ;
   - la version et l'empreinte SHA-256 de la table d'importance ;
   - `sources` ;
   - `coverage`, chaque catégorie une fois, avec `COVERED` ou `RESIDUAL_RISK` ; `UNSCHEDULED_STATEMENTS` est
     toujours `RESIDUAL_RISK` ;
   - `releases`.
3. Pour chaque publication, recopier la date et les heures **telles que publiées**, dans le fuseau de l'éditeur :
   - `EXACT` : une heure ;
   - `RANGE` : une plage, par exemple une conférence de presse ;
   - `DAY` : une date sans heure. La fenêtre couvre alors le jour civil entier dans le fuseau de l'éditeur, jamais
     celui du VPS.

   Indiquer aussi la fenêtre UTC correspondante. Le producteur recalcule chaque fenêtre avec `tzdata` et refuse toute
   discordance. Il refuse aussi une heure locale inexistante ou ambiguë au changement d'heure.
4. Mettre les heures entre guillemets (`"08:30"`) : sans guillemets, YAML lit `08:30` comme un nombre.
5. Toute correction, par exemple un report de publication, crée une **nouvelle version** de la liste, puis une
   nouvelle vérification signée.

Contrôles du producteur, dont chacun peut entraîner l'absence de capture :
- schémas et cohérence des catégories ;
- importance égale à celle de la table ;
- conversion UTC ;
- couverture : seules les catégories de Destatis, les indices privés et les déclarations non programmées peuvent rester
  en `RESIDUAL_RISK` (ADR 0046, amendement 1). Toute autre catégorie non couverte refuse la liste entière ;
- sources : chaque catégorie `COVERED` a la page de son producteur dans `sources` ;
- vraisemblance : chaque mois civil entièrement couvert contient au moins un emploi américain, un CPI et un IPCH
  rapide, quand ces catégories sont couvertes ;
- validité ;
- vérification signée.

## Vérification quotidienne signée (chaque jour de trading)

1. Comparer la liste aux calendriers des producteurs, en cherchant reports, annulations et ajouts.
2. Écrire le document YAML `CalendarVerification`, avec :
   - `verification_id` ;
   - `verified_at`, en UTC, jamais dans l'avenir ;
   - `list_id`, `list_version`, `list_sha256` : empreinte du fichier de la liste, octet pour octet ;
   - `importance_table_version`, `importance_table_sha256` ;
   - `producers_checked` : les producteurs des sources de la liste, triés ;
   - `statement` : le texte fixe de l'ADR 0046.
3. Signer sur le poste du propriétaire, jamais sur le VPS :

   ```powershell
   uv run traderia doc sign --type CalendarVerification --in verification.yaml --out verification.json --key <owner-key>.key.pem
   ```

   La signature refuse une vérification datée de l'avenir ou de plus de 24 heures.
4. Déposer `verification.json` dans le dossier des vérifications. La plus récente gouverne : si elle vise une autre
   version de la liste ou de la table, aucune capture n'est publiée. Une enveloppe illisible ou mal signée dans le
   dossier suffit à refuser.

La signature engage la version de la liste, celle de la table d'importance et les risques résiduels que la liste
déclare. `CalendarReading.captured_at` prend `verified_at` : au-delà de 24 heures, les entrées sont refusées.

## Motifs d'absence de capture

`FILE_MISSING`, `FILE_UNREADABLE`, `SCHEMA_INVALID`, `TABLE_SHA_MISMATCH`, `IMPORTANCE_MISMATCH`, `TIMEZONE_UNKNOWN`,
`UTC_MISMATCH`, `COVERAGE_INSUFFICIENT`, `SOURCE_MISSING`, `IMPLAUSIBLE`, `OUT_OF_VALIDITY`, `VERIFICATION_MISSING`,
`VERIFICATION_INVALID`, `VERIFICATION_MISMATCH`, `LIST_SHA_MISMATCH`, `VERIFICATION_FUTURE`, `VERIFICATION_STALE`.

`FILE_UNREADABLE` veut dire que Windows refuse la lecture : copie en cours, antivirus, fichier ouvert ailleurs. Le refus
cesse dès que le fichier se lit. Pour l'éviter, copier le fichier dans le dossier sous un nom qui ne finit pas par
`.json`, puis le renommer.

Ils sont journalisés sous `calendar.official.no_capture`, sans aucun contenu saisi.

## Reste à faire hors de ce paquet

- La lecture par `control.risk` relève du chantier 1. Une fonction pure produit `CalendarReading` à partir des
  fenêtres, et `check_calendar` applique la règle des fenêtres `RANGE` et `DAY`.
- Le raccordement par la racine de composition (ADR 0044).
- Le test de flux de la recette : calendrier absent, périmé, invalide ou non vérifié, entrée refusée ; sortie
  acceptée.
