# ADR 0055 — Mémoire de l'heure du serveur, et comptes reconnus sans empreinte

**Ce que cette règle change pour le propriétaire.** Le système se souvient du début d'un doute sur l'heure, même après
un redémarrage. Un nom de compte ne sert qu'à un seul compte, et la base le vérifie sans garder d'empreinte du numéro.
Le propriétaire rattache lui-même chaque compte XM, une fois. Seul un document qu'il signe peut corriger un
rattachement, et rien n'est effacé.

Statut : **Approuvée** le 2026-12-24, décision du propriétaire du même jour. Documentation seule : le code et sa
migration viennent dans une PR à part, essais rouges d'abord. Toute base persistante demande un accord distinct.

- **Met en œuvre** l'amendement 2 de l'ADR 0046 (délais quand l'heure du serveur est en doute) : il suppose une mémoire
  qui n'existe pas encore.
- **Précise** les ADR 0003 et 0007 (un connecteur par terminal, identifiants dans le coffre), 0024 (quotas), 0034
  (provenance) et 0048 avec son amendement 1 (deux lectures du courtier).
- **Corrige une ligne** de l'ADR 0048 : le contenu de `contradiction_sha256` (voir « Correction de l'ADR 0048 »).
- **Ne change pas** les ADR 0006, 0009, 0026 et 0030, ni aucun contrat figé dans le premier lot.

## Contexte

1. **Les délais adoptés demandent une mémoire.** Quand l'heure du serveur est en doute, une position n'est pas fermée
   aussitôt. Le vendredi, si le mandat interdit de garder les positions le week-end, le délai est de 5 minutes par
   doute, et de 15 minutes au total dans la journée. Pour une position dont la durée n'est plus suivie, il est de 15
   minutes. Ces délais ne valent que si le début du doute est connu après un redémarrage.
2. **Un nom peut aujourd'hui désigner deux comptes.** Toutes les tables citent un compte par son nom interne, par
   exemple `xm-demo-a`. Si un autre compte de démo reprenait ce nom, les anciennes mesures dateraient ses heures,
   peut-être avec un mauvais écart. Ses positions et son registre se mêleraient à l'ancien.
3. **Une empreinte d'un numéro de compte se retrouve par essais.** Un numéro n'a que quelques chiffres, et la liste des
   serveurs d'un courtier est courte et publique. Calculer l'empreinte de chaque valeur possible prend quelques minutes
   ou quelques heures sur un ordinateur ordinaire (ordre de grandeur, non mesuré). Garder l'empreinte revient donc à
   garder le numéro. Une valeur au hasard rangée à côté n'y change rien.
4. **La table des lectures a déjà une colonne d'empreinte simple** (`tia.durable_readings`, migration 0015). Le rôle
   `tia_ops` peut la lire, alors que la lecture du numéro lui est retirée. Rien n'est exposé aujourd'hui : aucun
   programme n'y écrit.

## Décision A — La mémoire de l'heure

### A1. Trois tables, une seule migration

**`tia.server_clock`, qui existe déjà** (les mesures retenues), gagne trois colonnes :

| Colonne | Ce qu'elle dit | Pourquoi |
| --- | --- | --- |
| `data_origin` | compte de démo XM, ou simulation | règle absolue 8 ; obligatoire, sans valeur par défaut |
| `server_time_raw` | l'heure brute donnée par le serveur | la valeur brute est gardée ; aujourd'hui la table la perd |
| `period_seq` | le numéro de la fin de doute qui a ouvert la période de cette mesure | après un redémarrage, chaque mesure retrouve sa période sans comparer deux horloges |

**`tia.clock_doubts`, nouvelle** (ce qui est constaté), en ajout seul :

| Colonne | Ce qu'elle dit |
| --- | --- |
| `event_id` | identifiant de la ligne |
| `account_ref`, `data_origin` | le nom interne du compte, jamais son numéro ; sa provenance |
| `kind` | début d'un doute, fin d'un doute, ou durée d'une position plus suivie |
| `doubt_seq`, `prev_seq` | numéro du début ou de la fin, dans l'ordre, par compte ; le précédent est calculé par la base et interdit un trou |
| `position_identifier` | la position dont la durée n'est plus suivie ; vide pour un doute sur l'heure |
| `effective_at` | l'instant que la règle retient |
| `no_delay` | aucun délai n'est permis : la mémoire manquait au début, par exemple au tout premier démarrage |
| `noted_at`, `recorded_at` | l'heure du poste à l'écriture ; l'heure de la base, qu'aucune règle ne lit |

**`tia.closing_notices`, nouvelle** (ce que le contrôle prévoit), en ajout seul. Elle sert à l'écran :

| Colonne | Ce qu'elle dit |
| --- | --- |
| `notice_seq` | ordre des annonces |
| `account_ref`, `data_origin` | comme ci-dessus |
| `doubt_seq` ou `position_identifier` | le doute, ou la position, dont on annonce la fermeture : l'un des deux, jamais les deux |
| `symbol` | le symbole de la position, pour la reconnaître à l'écran |
| `state`, `due_at` | fermeture prévue et son heure, ou annonce terminée |
| `noted_at`, `recorded_at` | comme ci-dessus |

### A2. Règles

1. **Constat et décision sont séparés.** L'heure prévue d'une fermeture n'est calculée qu'à un seul endroit.
2. **Aucune règle de fermeture ne peut lire la table de l'écran.** Aucun rôle de service n'a le droit de la lire, pas
   même celui qui y écrit. Seule la vue de l'écran la lit.
3. **Un seul doute est ouvert à la fois**, et jamais une fin sans début : la numérotation l'impose dans la base.
4. **Redémarrer ne rend jamais un délai refusé** (`no_delay`).
5. **Une perte de suivi s'écrit une seule fois par position.** Si elle est écrite, un redémarrage ne remet pas ses 15
   minutes à zéro. L'identifiant de la position sert, et non son ticket : le courtier peut changer le ticket
   (documentation MQL5).
6. **Double contrôle de la provenance** : la base refuse une ligne XM dans une base `SIMULATION`, et une ligne simulée
   ailleurs. Le réel est refusé.
7. **Le début d'un doute s'écrit avant toute autre action.** Sa fin s'écrit dans la même transaction que les deux
   mesures qui la prouvent. Tant qu'elle n'est pas écrite, le doute continue.
8. **Un seul juge du doute.** Le même appel fait commencer le doute et ferme la période de mesure.
9. **Tout ce qui est conservé porte sa provenance**, et une mesure relue d'une autre provenance est refusée. Le contrat
   figé `ServerClockSample`, qui circule entre deux programmes, ne change pas.

**Une conséquence.** L'instant d'une perte de suivi ne bouge plus. Si l'heure d'une position revient, puis se perd de
nouveau plus de 15 minutes après la première perte, la position est fermée aussitôt, après une dernière relecture. C'est
rare : dès qu'un relevé complet a gardé l'heure d'ouverture, c'est cette heure qui sert.

### A3. Panne de la base pendant un doute, puis redémarrage

L'amendement 2 de l'ADR 0046 demande de fermer aussitôt quand la base revient pendant un doute. **Un service resté en
marche le fait. Un service redémarré entre-temps applique la règle des redémarrages** : le délai continue depuis le vrai
début du doute, temps d'arrêt compris. Il ne peut pas savoir avec certitude qu'il y a eu une panne.

- *Exemple, un vendredi.* Doute à 10:00. La base tombe à 10:01 et le service s'arrête. Tout revient à 10:03, l'heure
  n'est pas confirmée. La fermeture part à 10:05, au lieu de 10:03.
- Si l'heure n'est pas confirmée, la fermeture part au plus tard à la fin du délai d'origine, ou au redémarrage s'il
  vient après.
- Si l'heure est confirmée avant la fin du délai, il n'y a pas de fermeture.

Principe accepté par le propriétaire le 2026-12-23 : le début du doute est connu, donc la limite prévue tient.

### A4. Écran

- Un bloc à part montre une ligne par doute et par position non suivie : compte, symbole, jour et heure prévus, puis
  « due depuis » une fois l'heure passée.
- **« Aucun doute » n'est affiché que si le service de contrôle répond.** Sinon, l'écran dit « inconnu ».
- Un doute en cours est toujours montré, même sans fermeture prévue. L'historique ne l'est jamais.
- Service arrêté ou en difficulté : une alerte connue reste affichée, avec « non confirmée depuis HH:MM ».
- La vue n'existe que sur une base `SIMULATION`, comme celles de la migration 0019. L'écran de la base d'exploitation ne
  change pas.

## Décision B — Un nom, un seul compte

### B1. La règle

**Un nom ne sert qu'à un seul compte, et un compte ne porte qu'un seul nom.** Un compte de démo expiré et remplacé prend
un nom neuf : une entrée de plus dans le fichier des comptes et dans le coffre, et un mandat à signer.

### B2. Comment la base reconnaît un compte

Au premier rattachement, la base tire un identifiant **au hasard**. Il ne vient pas du numéro : il n'y a rien à
retrouver par essais.

- `tia.account_names` : le nom, l'identifiant au hasard, la provenance. Ni numéro, ni serveur.
- `tia.account_identities`, **table réservée** : le lien entre l'identifiant, le numéro et le serveur. Aucun rôle de
  service ne la lit. La base compare elle-même et répond oui ou non, avec un motif sans aucune valeur.
- Les deux tables sont en ajout seul, y compris contre `TRUNCATE`.
- `tia.durable_readings.identity_sha256` est remplacée par cet identifiant, dans la même migration.

### B3. Le terminal suit le compte

La base lie pour toujours un nom de terminal à un seul compte (migration 0007). **Le nom du terminal, dans la base, est
donc le nom du compte**, comme en simulation. Le propriétaire garde le même MetaTrader 5 et n'a rien à renommer.

- Ce qui se perd : la base ne signale plus deux comptes sur un même terminal. Elle ne le pouvait que si ce nom était
  bien rempli.
- **Ce qui le remplace : un programme de trading réserve le MetaTrader 5 lui-même, reconnu à son dossier réel, pendant
  toute sa durée.** Un second programme sur le même MetaTrader 5, même pour un autre compte, est refusé avant tout
  appel. Cette exclusion appartient au lot qui branche les comptes XM.
- Le quota « par terminal » de `config/compliance.yaml` devient un quota par compte : il repart de zéro au remplacement
  d'un compte. Les plafonds du poste et du système restent communs.
- Sans plafond écrit pour un nom neuf, chaque demande est refusée. La commande du premier rattachement écrit donc aussi
  ses plafonds.

### B4. Le premier rattachement : un geste du propriétaire

- **Compte XM** : le service ne rattache jamais. Le propriétaire lance une commande, une fois par compte, après avoir
  comparé son fichier et le terminal. Un nom jamais rattaché est refusé au démarrage, avec cette raison.
- **Session simulée** : le rattachement est automatique, car le numéro fictif vient du nom (ADR 0054).

### B5. À chaque démarrage

- Même nom et même compte : le service démarre. Sinon, la base refuse. La raison est dite, sans numéro ni serveur : nom
  inconnu, autre numéro, serveur différent, compte déjà connu sous un autre nom, nom retiré.
- Le contrôle se place après tous les autres refus de démarrage et **juste avant la prise du bail**. Un démarrage refusé
  n'écrit alors rien.

## Décision C — La correction contrôlée

**Un numéro ne se corrige jamais.** Un autre numéro, c'est un autre compte, donc un autre nom. Il reste deux opérations.

| | « Serveur renommé » | « Nom retiré » |
| --- | --- | --- |
| Quand | XM renomme son serveur | un nom est rattaché au mauvais compte |
| Effet | même nom, même numéro, nouveau serveur | ni le nom ni le compte ne resservent ; le bon compte prend un nom neuf |
| Qui la demande | le propriétaire seul, après un refus au démarrage | le propriétaire seul |
| Preuves exigées | 1. l'annonce de XM, lue par lui ; 2. le même numéro dans la base, son fichier et le terminal ; 3. les transactions déjà enregistrées se retrouvent à l'identique dans le terminal, et inversement : au moins une, et aucune différence sur la période relue | 1. deux lectures complètes du compte enregistré sous ce nom, sans position ni ordre en attente ; 2. en base, aucune commande non terminée |
| Si une preuve manque | refus. Sans aucune transaction enregistrée, le compte prend un nom neuf | refus. Le nom n'est plus employé et reste pris |
| Signature | un document signé par une clé `owner-*`, valable 24 heures et une seule fois | la même |
| Qui l'applique | une commande lancée par le propriétaire, service arrêté ; aucun service n'en a le droit | la même |

1. **Contenu du document** : le nom du compte, son identifiant au hasard, l'opération, le numéro de la version corrigée
   et le motif. Jamais le numéro du compte, ni le nom du serveur, ni une empreinte de l'un d'eux. Un document pour un
   autre compte, une autre base ou une version dépassée est refusé.
2. **Les preuves sont refaites à l'application**, sur le terminal connecté. La commande montre l'ancien et le nouveau
   nom de serveur à l'écran, puis demande une confirmation.
3. **Les deux lectures** suivent les règles de l'amendement 1 de l'ADR 0048 : complètes, attestées par le connecteur,
   distinctes, de la même session, à 10 secondes au moins, avec une marge utilisée nulle. Elles portent sur le compte
   enregistré sous ce nom, pas sur celui du fichier. Les ordres en attente sont à ajouter à la lecture attestée.
4. **La correction ajoute une ligne** ; la ligne d'avant reste, et la base interdit de la modifier ou de l'effacer. Le
   journal d'audit note le nom, l'opération, la version et le document.
5. **Rien n'est réécrit.** Les transactions et les ordres déjà enregistrés gardent l'ancien nom du serveur. Le registre
   apprend que les deux noms désignent le même compte.
6. **La correction ne lève aucun blocage.** Une perte comptée, un verrou ou un ordre à l'issue inconnue restent tels
   quels. Un compte retiré ne revient sous aucun autre nom : ce ne peut pas être un moyen d'échapper à une limite. Avant
   la signature, la commande dit ce qui reste sous ce nom. Dans un mandat qui couvre plusieurs comptes, les pertes d'un
   nom retiré restent comptées.
7. **Chaque rattachement et chaque correction rend une ligne à garder** (nom, opération, version, date). Restaurer une
   sauvegarde efface les corrections faites depuis : après une restauration, cette liste se compare à la base avant tout
   démarrage.
8. Ces preuves demandent une lecture MT5 : elle attend la confirmation du jour du propriétaire, comme les autres.

**Serveur renommé alors qu'une position est ouverte**

1. La position garde son stop chez XM. Le service arrêté ne la ferme plus, ni à la fin de sa durée, ni le vendredi.
2. Le propriétaire décide d'abord pour elle, dans MetaTrader 5 : la fermer, ou la laisser à son stop.
3. Il vérifie auprès de XM que c'est bien un nouveau nom de serveur, et pas un autre compte.
4. Il met à jour le nom du serveur dans son fichier, puis demande la correction.
5. Le gardien, s'il est chargé, tourne encore sous l'ancien nom et protège jusque-là. Il s'arrête juste avant la
   relance.
6. Le service repart sous le même nom de compte. Avec un nom neuf, il ne retrouverait ni l'ordre ni l'historique de la
   position.

## Mise en œuvre

1. Fusion des deux branches préalables : l'heure du serveur par compte, et les sorties quand l'heure est refusée.
2. **Premier lot** : essais rouges, puis code et une migration. Il couvre la décision A et la décision B, sans
   l'exclusion par dossier du terminal, qui vient avec les comptes XM. Essai sur les bases jetables de la CI seulement.
3. **Second lot, avant le premier ordre XM** : la décision C. Elle demande un document signé nouveau
   (`AccountIdentityCorrection`, nom proposé) et une version de plus de `SignedEnvelope`, à grouper avec les ADR 0043 et
   0048. « Serveur renommé » attend en plus que les transactions d'un compte XM soient enregistrées : avant, sa preuve
   n° 3 est impossible.

**Toute base persistante, DEV-SIM comprise, demande un accord distinct du propriétaire.** Chaque essai existant touché
lui est soumis par son diff avant le commit. Entre les deux lots, un serveur renommé arrête simplement le service.

## Conséquences

- Aucun secret de plus, et aucune panne nouvelle liée à une clé perdue.
- **Le numéro et le serveur restent en clair dans la base**, dans une table de plus. Cinq tables les portent déjà, car
  chaque transaction et chaque ordre signé les cite. Qui obtient toute la base, ou une copie, y lit le numéro : une
  copie de la base d'exploitation n'entre donc pas dans les sauvegardes ordinaires.
- Une transaction exécutée pendant que le service est arrêté reste sans date sûre : aucune mesure n'existe à cette
  heure-là.
- `tia.server_clock` devrait être vide, car aucun code n'y écrit. Sinon, la migration échoue sans rien changer.
- La session simulée a toujours un écart nul : aucun doute n'y naît. Seuls les essais montrent ces règles.

## Limites

- **Panne de la base au début d'un doute, puis arrêt avant de l'écrire.** Au retour, le délai repart du redémarrage. Le
  vendredi, la limite tombe quand même au plus tard 20 minutes après la dernière mesure écrite, ou au redémarrage s'il
  vient après.
- **Doute né et fini pendant une panne, si le service s'arrête avant le retour de la base** : il est oublié dans le
  total du vendredi. Le service simulé s'arrête à la première coupure totale : chez lui, c'est le cas normal.
- Une perte de suivi dont l'annonce n'a pas pu être écrite n'apparaît pas à l'écran. Le journal la dit, et l'écran
  montre le contrôle « dégradé ».
- **Changement d'heure du serveur dans l'heure qui suit la dernière mesure.** Pendant un doute, un recul d'une heure est
  tenu pour possible, et les heures alors ambiguës sont refusées. Un autre recul n'est reconnu qu'une fois mesuré. « Une
  heure » est une hypothèse, à nommer dans `docs/runbook/xm-facts.md`.
- Deux positions du même symbole sur un compte ne se distinguent pas à l'écran. Leur ticket est dans le journal.
- Il n'y a qu'un battement de contrôle par base : l'affichage vaut tant qu'un seul compte tourne par base. À revoir
  avant tout écran XM.
- « Un compte, un seul nom » est tenu par la fonction et son verrou, avec un index comme filet. La signature est
  vérifiée par la commande, pas par la base.
- Les valeurs passent en paramètres liés. PostgreSQL les journaliserait si quelqu'un activait `log_statement` ou
  `log_min_duration_statement` : c'est déjà vrai pour `tia.deals`.

## Alternatives écartées

- **Empreinte avec clé (HMAC)** : une clé de plus à créer, garder et remplacer ; chaque connecteur devrait lire la même,
  alors qu'il ne lit que les entrées de son compte (ADR 0007). Perdue, elle arrêterait tous les comptes ensemble. Elle
  ne protégerait qu'une colonne, alors que cinq tables portent le numéro en clair.
- **Rien de neuf en base** : le connecteur compare déjà le terminal et le fichier. Un nom qui n'a servi qu'à mesurer
  l'heure, puis donné à un autre compte, ne laisserait rien à comparer. C'est pourtant ce risque qui a fait naître la
  règle. Il n'y aurait pas non plus de réponse si XM renomme son serveur.
- **Identifiant au hasard écrit dans le fichier du propriétaire** : si le numéro change et que l'identifiant est oublié,
  personne ne le voit.
- **Rattacher un compte XM tout seul au premier démarrage** : une faute dans le fichier deviendrait définitive.
- **Fermer à chaque redémarrage pendant un doute** : un simple redémarrage fermerait des positions pour rien.
- **Fermer au redémarrage si le dernier battement ne dit pas « arrêt propre »** : trois cas le trompent, dont un arrêt
  propre entre la panne et le redémarrage suivant.
- **Écrire l'annonce de fermeture dans la table des doutes** : une règle pourrait alors lire ce qui n'est fait que pour
  l'écran.

## Correction de l'ADR 0048, décidée le 2026-12-24

**L'ADR 0048 prévoit deux documents qui portent une empreinte couvrant le numéro et le serveur** : `reading_sha256` et
`contradiction_sha256`. La seconde côtoie, dans le même document, la plupart des autres valeurs de la ligne : le numéro
s'y retrouverait par essais, comme au point 3 du contexte. Aucun code n'existe.

**Décision du propriétaire, le 2026-12-24 : le même identifiant au hasard sert dans ce document.** La correction à
porter dans l'ADR 0048, § 3, tient en une ligne du tableau :

| Champ | Texte actuel | Texte corrigé |
| --- | --- | --- |
| `contradiction_sha256` | empreinte de la ligne vue par le propriétaire, login et serveur compris | empreinte de la ligne vue par le propriétaire, où l'identifiant au hasard du compte (ADR 0055) remplace le login et le serveur |

- `reading_sha256` suit la colonne remplacée au B2, sans rien de plus.
- Rien d'autre ne change dans l'ADR 0048 : ni ce que l'examen fait, ni ce qui reste bloqué.

## Annexe technique

```sql
ALTER TABLE tia.server_clock
    ADD COLUMN data_origin text NOT NULL CHECK (data_origin IN ('XM_DEMO', 'SIMULATED')),
    ADD COLUMN server_time_raw bigint NOT NULL CHECK (server_time_raw > 0),
    ADD COLUMN period_seq integer NOT NULL CHECK (period_seq % 2 = 0),
    -- à poser après la création de la table suivante
    ADD FOREIGN KEY (account_ref, period_seq) REFERENCES tia.clock_doubts (account_ref, doubt_seq);

CREATE TABLE tia.clock_doubts (
    event_id uuid PRIMARY KEY,
    account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
    data_origin text NOT NULL CHECK (data_origin IN ('XM_DEMO', 'SIMULATED')),
    kind text NOT NULL CHECK (kind IN ('DOUBT_BEGAN', 'DOUBT_ENDED', 'HOLDING_UNTRACKED')),
    doubt_seq integer CHECK (doubt_seq >= 1),
    prev_seq integer GENERATED ALWAYS AS (NULLIF(doubt_seq, 1) - 1) STORED,
    position_identifier bigint CHECK (position_identifier > 0),
    effective_at timestamptz NOT NULL,
    no_delay boolean NOT NULL,
    noted_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (account_ref, doubt_seq),
    UNIQUE (account_ref, position_identifier),
    FOREIGN KEY (account_ref, prev_seq) REFERENCES tia.clock_doubts (account_ref, doubt_seq),
    CHECK ((position_identifier IS NOT NULL) = (kind = 'HOLDING_UNTRACKED')),
    CHECK ((doubt_seq IS NULL) = (kind = 'HOLDING_UNTRACKED')),
    CHECK (kind = 'HOLDING_UNTRACKED' OR (doubt_seq % 2 = 1) = (kind = 'DOUBT_BEGAN')),
    CHECK (NOT no_delay OR kind <> 'DOUBT_ENDED')
);

CREATE TABLE tia.closing_notices (
    notice_seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
    data_origin text NOT NULL CHECK (data_origin IN ('XM_DEMO', 'SIMULATED')),
    doubt_seq integer CHECK (doubt_seq % 2 = 1),
    position_identifier bigint,
    symbol text CHECK (symbol ~ '^[A-Za-z0-9][A-Za-z0-9._#-]{0,31}$'),
    state text NOT NULL CHECK (state IN ('PLANNED', 'ENDED')),
    due_at timestamptz,
    noted_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (account_ref, doubt_seq) REFERENCES tia.clock_doubts (account_ref, doubt_seq),
    FOREIGN KEY (account_ref, position_identifier) REFERENCES tia.clock_doubts (account_ref, position_identifier),
    CHECK ((doubt_seq IS NULL) <> (position_identifier IS NULL)),
    CHECK ((symbol IS NULL) = (position_identifier IS NULL)),
    CHECK ((due_at IS NULL) = (state = 'ENDED'))
);

-- Décision B : le nom et l'identifiant au hasard. Ni numéro, ni serveur.
CREATE TABLE tia.account_names (
    account_ref text PRIMARY KEY CHECK (length(account_ref) BETWEEN 1 AND 40),
    account_uid uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    data_origin text NOT NULL CHECK (data_origin IN ('XM_DEMO', 'SIMULATED')),
    first_bound_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (account_ref, account_uid)  -- cible de la clé étrangère de tia.durable_readings
);

-- Table réservée : aucun rôle de service n'y a de droit. La ligne au plus grand numéro de version fait foi.
CREATE TABLE tia.account_identities (
    account_uid uuid NOT NULL REFERENCES tia.account_names (account_uid),
    revision integer NOT NULL CHECK (revision >= 1),
    prev_revision integer GENERATED ALWAYS AS (NULLIF(revision, 1) - 1) STORED,
    operation text NOT NULL CHECK (operation IN ('BOUND', 'SERVER_RENAMED', 'RETIRED')),
    login bigint NOT NULL CHECK (login > 0),
    server text NOT NULL CHECK (length(server) BETWEEN 1 AND 64),
    document_id uuid UNIQUE,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (account_uid, revision),
    UNIQUE (account_uid, revision, login),
    FOREIGN KEY (account_uid, prev_revision, login) REFERENCES tia.account_identities (account_uid, revision, login),
    CHECK ((revision = 1) = (operation = 'BOUND')),
    CHECK ((document_id IS NULL) = (operation = 'BOUND'))
);
CREATE UNIQUE INDEX account_identities_first_binding ON tia.account_identities (login, server) WHERE revision = 1;
ALTER TABLE tia.server_clock ADD FOREIGN KEY (account_ref) REFERENCES tia.account_names (account_ref);
ALTER TABLE tia.clock_doubts ADD FOREIGN KEY (account_ref) REFERENCES tia.account_names (account_ref);
```

Texte jamais exécuté. Aucun fichier de migration n'est créé : il ferait bouger la tête attendue par les essais.

**Écriture**

- `tia.clock_doubts` : un seul rôle d'écriture, `tia_exec`. La perte de suivi est un constat du contrôle, car elle
  dépend aussi de l'ordre cherché en base ; il l'écrit sous ce rôle, que le même processus tient déjà (ADR 0044,
  amendement 1).
- `no_delay` n'a pas de valeur par défaut : l'écrivain la dit toujours. Elle vaut pour cette ligne seulement.
  - Pour un doute : vraie si aucune trace n'existait.
  - Pour une perte de suivi : l'absence de ligne est normale et donne les 15 minutes.
  - Dans les deux cas : vraie si la base n'a pu être ni lue ni écrite à cet instant, ou si la suite était incohérente.
- Un doute né et fini pendant une panne de la base : ses deux lignes et ses mesures s'écrivent au retour, sinon le total
  du vendredi l'oublierait.
- `tia.closing_notices` : un seul écrivain, `tia_control`, toujours après le fait qu'elle cite. Une heure prévue qui
  change donne une ligne `PLANNED` de plus. **Aucune règle de fermeture ne lit cette table** : elle ne sert qu'à
  montrer. **Aucun rôle de service n'y a `SELECT`**, `tia_exec` compris, car le même processus tient les deux rôles.
  `roles.select_roles`, qui donne la lecture à presque tous, ne s'applique pas ici. L'écriture se fait donc en SQL écrit
  à la main, sans `RETURNING` ni `ON CONFLICT` : SQLAlchemy ajouterait le premier.
- **Annonces dans la boucle** : une étape à part, après les sorties et avant le battement.
  - Elle répète `PLANNED` toutes les 5 minutes tant qu'une durée n'est pas suivie. Le premier passage écrit d'un coup
    toutes les annonces dues.
  - En échec, elle ne retient ni ne retarde aucune fermeture, mais le battement devient `DEGRADED`.
  - Au démarrage, si une position citée comme non suivie manque à la première lecture, aucun battement « en ordre »
    avant une seconde lecture complète, à 10 s au moins : la première liste peut être vide (`H-XM-POSITIONS-SYNC`). Sans
    perte de suivi inscrite, rien ne change. Une perte ancienne, sur une position fermée depuis longtemps, coûte 10 s à
    chaque démarrage. C'est sans danger.
  - Un `ENDED` impossible à écrire se retente à chaque passage ; le battement reste `DEGRADED` d'ici là.
- `tia.closing_notices` est en ajout seul par `tia.forbid_change`, y compris contre `TRUNCATE`.
- Le début d'un doute s'écrit avant toute autre action. `effective_at` est le premier de ces instants : le démarrage ;
  la première mesure discordante ; 15 minutes après la dernière mesure retenue, comptées depuis son tick ou sa
  réception, le plus tôt des deux.
- **Un seul juge du doute.** Aujourd'hui, le normaliseur compte ses 15 minutes à l'heure du tick, et le service les
  compterait à l'horloge du poste ; l'écart entre les deux peut atteindre 120 s. Un seul appel fait donc les deux choses
  à la fois : le doute commence et la période se ferme. Si une mesure tombe hors de la période sans doute ouvert, le
  doute commence à la limite des 15 minutes, ou à la réception de cette mesure si elle vient avant ; elle compte comme
  première de la nouvelle paire.
- **Pendant un doute, l'ancien écart moins une heure est tenu pour possible** (`_rivals` du normaliseur). Une heure
  brute que les deux écarts expliquent est refusée : c'est la dernière heure avant la dernière mesure. Une colonne avec
  l'écart discordant ne suffirait pas : quand le doute vient du démarrage ou d'un silence, sa ligne est déjà écrite
  avant la mesure discordante. « Une heure » est une hypothèse, à nommer dans `xm-facts.md`.
- **Piste écartée (A3)** : fermer au redémarrage si le dernier battement de `tia_control` ne dit pas `stopped`. Trois
  cas la trompent : une erreur du service avec le verrou encore tenu, car `close()` écrit alors `stopped` ; un arrêt
  propre entre la panne et le redémarrage suivant ; une panne avant le premier battement, quand la ligne dit encore
  `stopped` de l'arrêt d'avant.
- La première mesure d'une paire doit être gardée par l'écrivain : `sample()` ne rend rien pour elle.
- La fin est datée de la réception de la seconde mesure, à l'horloge du poste : le doute compte un peu plus long, jamais
  plus court. Elle s'écrit **dans la même transaction** que les deux mesures qui lèvent le doute. Tant qu'elle n'est pas
  écrite, le doute continue.
- **Décisions B et C, trois fonctions** `SECURITY DEFINER`, propriétaire `tia_owner`, `search_path` figé. Toutes
  prennent d'abord le même verrou, comparent, puis écrivent. Ce verrou est `SHARE ROW EXCLUSIVE`, jamais `EXCLUSIVE` :
  celui-ci bloquerait l'écriture des mesures des autres comptes. Pourquoi comparer d'abord : une violation d'unicité ou
  de clé étrangère citerait le numéro ou le serveur dans son détail, donc dans le journal de PostgreSQL.
  - `tia.require_account(nom, numéro, serveur, provenance)` rend l'identifiant, ou refuse. Exécutable par `tia_exec`
    seul, appelée au démarrage, avant toute mesure. Sur une base `SIMULATION`, elle rattache un nom neuf ; sur une base
    `OPERATIONAL`, jamais.
  - **Sa place** : après tous les refus de démarrage et **juste avant la prise du bail**. Un démarrage refusé n'écrit
    alors rien. Sur XM, elle reçoit le compte déclaré ; le terminal lui est comparé ensuite. La commande `constate` ne
    l'appelle jamais.
  - `tia.bind_account(…)` : premier rattachement d'un compte XM. Aucun rôle de service.
  - `tia.correct_account(…)` : second lot. Aucun rôle de service. Refuse si la version citée n'est pas la dernière, ou
    si elle est `RETIRED`.
  - Motifs, sans aucune valeur : nom inconnu ; autre numéro ; serveur différent ; compte déjà connu sous un autre nom ;
    nom retiré. La comparaison « autre nom » porte sur **toutes** les versions : un ancien couple numéro et serveur ne
    redevient jamais libre.
  - `require_account` donne des motifs distincts : `tia_exec` pourrait donc vérifier un numéro par essais. Il lit déjà
    ce numéro ailleurs, donc rien de neuf. **Ne jamais accorder cette fonction à un autre rôle.**
- **Terminal = nom du compte : ce qui se perd, et ce qui le remplace.**
  - Un ancien et un nouveau compte auraient deux baux, donc deux services possibles sur un même terminal. Il faut une
    exclusion du poste par **dossier réel** du terminal, tenue toute la vie du service. Elle appartient au lot qui
    branche les comptes XM. La passerelle refuse déjà un ordre si le terminal est passé à un autre compte
    (`mt5/command_checks.py`).
  - Le quota « par terminal » de `config/compliance.yaml` devient un quota par compte : il repart de zéro au
    remplacement. Les plafonds du poste et du système restent communs.
  - Les plafonds de demandes portent ce nom (`terminal:<nom>`, `account:<nom>`). **Sans plafond écrit pour un nom neuf,
    chaque demande est refusée**. Le premier rattachement est donc suivi de l'écriture de ses plafonds ; proposition :
    la même commande les écrit.
  - Un compte simulé neuf exige déjà un numéro absent de `tia.deals` ; la règle l'étend à une session finie sans
    transaction.
- **Preuves de `correct_account`, refaites à l'application.**
  - « Nom retiré » : les deux lectures suivent les règles de l'amendement 1 de l'ADR 0048. Complètes, attestées par le
    connecteur, distinctes, à 10 s au moins, même session, marge utilisée nulle. La base compare le compte attesté à
    celui enregistré sous ce nom. Les commandes non terminées se lisent en base, sur tous les états sans fin : en
    attente, envoyée, partielle, inconnue. Le terminal seul ne les dit pas. **À ajouter à la lecture attestée :** les
    ordres en attente. Elle lit les positions et la marge, et un ordre en attente peut ne prendre aucune marge.
  - « Serveur renommé » : comparaison dans les deux sens, sur tous les champs fixes : ticket, ordre, position, heure
    brute, symbole, sens, volume, prix, profit, commission, swap, programme et commentaire. Un ticket seul ne suffit
    pas. Une ligne de solde (dépôt, crédit) présente au terminal et absente en base est comparée à part et montrée,
    jamais ignorée en silence : la correction s'arrête tant que le propriétaire ne l'a pas reconnue à l'écran.
- Le numéro ne peut pas changer d'une version à l'autre : la clé étrangère à trois colonnes l'interdit dans la base
  elle-même. Les deux tables sont en ajout seul par `tia.forbid_change`, y compris contre `TRUNCATE`. Les clés
  étrangères de `server_clock` et `clock_doubts` refusent un nom jamais rattaché.
- **Filet dans la base** : un index unique partiel sur `(login, server)`, pour `revision = 1`, arrête deux premiers
  rattachements du même compte, même écrits par `tia_owner`. La fonction garde le reste : les anciens couples après un
  changement de serveur. Elle compare avant d'écrire, donc l'index n'expose aucune valeur en temps normal.
- **Limites.** Au-delà de cet index, « un compte, un seul nom » est tenu par la fonction et son verrou. La signature est
  vérifiée par la commande, pas par la base. Un écrivain qui sauterait `require_account`, sous un nom déjà rattaché, ne
  serait pas arrêté.
- **Journal de PostgreSQL.** Les valeurs passent en paramètres liés, jamais dans le texte de la requête. Avec les
  réglages par défaut, elles ne sont pas journalisées. Elles le seraient si quelqu'un activait `log_statement` ou
  `log_min_duration_statement` : c'est déjà vrai pour `tia.deals`.
- Écriture retentée : la même ligne déjà présente vaut réussite ; le même numéro avec un autre contenu est refusé et
  nommé.

**Lecture**

- Dernier numéro impair : un doute est ouvert, depuis son `effective_at`. Aucune ligne : aucune trace, donc aucun délai.
- Dernier numéro pair : aucun doute **écrit**. Au démarrage, un doute commence pourtant toujours : au premier de ces
  deux instants, le démarrage ou la dernière mesure retenue plus 15 minutes. Le service l'écrit avant toute autre
  action. Sans aucune mesure en base, la suite est incohérente.
- Total du vendredi : un doute commencé le jeudi et encore ouvert à 00:00 UTC compte en entier, depuis son vrai début ;
  un doute fini le jeudi ne compte pas.
- La base ne juge pas l'ordre des heures, car l'amendement tolère un recul de 2 secondes. C'est le lecteur qui refuse
  une suite incohérente : aucun délai alors. Il juge les doutes qui touchent le vendredi en cours, et le dernier. Sinon,
  la table étant en ajout seul, une seule erreur d'horloge supprimerait tout délai pour toujours.
- **Périodes relues par `period_seq`**, sans comparer aucune heure. Une période d'une seule mesure, de deux écarts
  différents, ou avec un intervalle trop long, est refusée et nommée. La fin de doute s'écrit avant ses mesures, dans la
  même transaction.
- Bornes d'une période relue : `server_time_raw − offset_seconds`, l'instant du tick, comme en mémoire. Aucune marge.

**Pièges vus à la lecture**

1. `roles.ENVIRONMENT_GUARDED`, `roles.UI_COLUMN_GRANTS` et `roles.UI_SIMULATION_VIEW_COLUMNS` sont lus par
   d'**anciennes** migrations (0003, 0012, 0019). Y ajouter ces objets casserait la création d'une base neuve. Il faut
   des constantes à part.
2. La fonction de garde de la 0003 lit `NEW.payload`, que ces tables n'ont pas (quatre avec `account_names` ;
   `account_identities` n'a pas de provenance propre, elle la tient de `account_names`). Il faut une garde propre à
   chacune, sur le modèle de `command_transitions_environment` (0018), qui refuse aussi une base sans type.
3. `roles.ENVIRONMENT_EXEMPT` doit nommer ces mêmes tables, avec leur motif : `test_pg_environment.py` l'exige.
4. Écran : une vue ouverte sur une base `SIMULATION` seulement, comme les sept vues de la 0019. Elle ne rend que le
   courant :
   - chaque doute **ouvert** de `tia.clock_doubts`, avec sa dernière annonce si elle est `PLANNED`, sinon `due_at` et
     `state` vides ;
   - chaque position dont la dernière annonce est `PLANNED`, quel que soit son âge, avec `confirmed` : vrai si
     `recorded_at` date de 10 minutes au plus, à l'horloge de la base.

   L'écran retire une annonce non confirmée seulement si le battement de `tia_control` est en ordre (`control_beat`).
   Une position fermée pendant un arrêt ne laisse donc pas une alerte sans fin, et `ENDED` n'a pas à être réécrit au
   démarrage. Les annonces confirmées sont rendues d'abord. **Limite :** il n'y a qu'un battement par rôle, donc par
   base. La règle vaut tant qu'un seul compte tourne par base ; à revoir avant tout écran XM. Sur DEV-SIM, une session
   neuve retire donc les annonces non confirmées de la précédente, ce qui est acceptable. À l'inverse, un doute resté
   ouvert sur un compte abandonné reste affiché. Si la limite de lignes est atteinte, l'écran dit « liste tronquée ».
   Tant que l'heure d'une position est refusée, les relevés échouent et le battement reste `DEGRADED` : l'alerte d'une
   autre position, déjà fermée, peut rester « non confirmée » pendant ce temps. C'est sans danger. Colonnes :
   `account_ref`, `data_origin`, `doubt_seq`, `symbol`, `state`, `due_at`, `confirmed`, `noted_at`, `effective_at`.
   Jamais `position_identifier`. Le contrôle des droits (`api/startup_rights.py`) doit attendre cette vue en plus. Pas
   de `trade_id` : une position dont la durée n'est plus suivie n'a, par définition, aucune transaction d'ouverture
   lisible en base.
5. `ReadPosition` ne garde que le ticket. Elle recevra l'identifiant, le symbole et le commentaire. Le courtier factice
   donne toujours un identifiant égal au ticket : les essais « ticket changé » enveloppent sa lecture des positions,
   sans le modifier.

**Descente** : refusée dès qu'une ligne existe dans l'une de ces cinq tables ou dans `durable_readings`, comme pour la
0018.

**Essais exigés, en échec d'abord**, en plus de ceux de l'amendement 2 de l'ADR 0046

1. **Séparation de l'écran.** Chaque rôle de service, `tia_control` et `tia_exec` compris, est refusé à la lecture de
   `tia.closing_notices`, colonne par colonne. Une annonce impossible à écrire : la fermeture part au même instant, et
   le battement est `DEGRADED`. Une annonce fausse, écrite à la main : aucun effet. Dans `src`, seuls l'écrivain et la
   vue nomment la table.
2. Deux doutes ouverts, une fin sans début, un trou, une seconde perte de suivi pour la même position : refusés par la
   base.
3. Vue : doute ouvert sans annonce, montré ; doute levé et annonce `ENDED`, absents ; suivi revenu, absent ; annonce de
   9 minutes, confirmée ; de 11 minutes, rendue non confirmée. Écran : la seconde est montrée si le contrôle est arrêté
   ou dégradé, retirée s'il est en ordre. Service tué, dernier battement `running` mais ancien : l'alerte reste montrée.
4. Service arrêté plus de 15 minutes après la dernière mesure : le début du doute est écrit au retour, daté de la
   limite.
5. `no_delay` : premier démarrage sans trace, puis redémarrage 30 secondes après : toujours aucun délai. Même essai avec
   une base en panne au début du doute, et avec une perte de suivi écrite en retard. Le doute suivant, lui, retrouve son
   délai. **Première perte de suivi, base saine : fermeture à 15 minutes, pas à 14 min 59 s.**
6. Incohérence ancienne, hors du vendredi en cours et suivie d'une suite saine : le délai s'applique. Total du
   vendredi : doute venu du jeudi compté en entier ; doute fini le jeudi, non compté.
7. Serveur en avance, puis en retard, de 100 s, avec une mesure à la limite des 15 minutes, puis relecture : mêmes
   périodes et même doute qu'en mémoire. Silence de 30 minutes, puis une mesure traitée avant tout autre contrôle : le
   doute est daté de la limite, pas de cette mesure.
8. Doute né d'un silence ou d'un démarrage, sans mesure discordante : une heure brute de la dernière heure est refusée,
   une plus ancienne est convertie. Même résultat après un second redémarrage. **Condition bloquante avant de brancher
   un compte XM.**
9. Doute né et fini pendant une panne de la base : ses deux lignes sont écrites au retour, et il compte dans le total du
   vendredi.
10. Les deux premières limites ci-dessus. Décision A3 : base en panne pendant un doute écrit, puis redémarrage,
    fermeture à la fin du délai d'origine ; heure confirmée après le redémarrage et avant la fin du délai, aucune
    fermeture ; même panne avec un service resté en marche, fermeture au retour de la base.
11. Décision B : même nom et autre numéro, même nom et autre serveur, même compte et autre nom, nom jamais rattaché :
    refusés, chacun avec son motif. Deux démarrages simultanés sous le même nom, avec deux comptes : un seul gagne. Sur
    une base `OPERATIONAL`, `require_account` ne rattache jamais.
12. Aucun message, ni du programme ni de la base, ne contient le numéro, le serveur ou une empreinte du compte : essai
    sur chaque refus, avec des valeurs inventées. Chaque rôle de service est refusé à la lecture de
    `tia.account_identities`, colonne par colonne.
13. Deux bases neuves, même nom et même compte : deux identifiants différents. Aucune colonne lisible par un service ne
    contient une valeur calculée à partir du numéro.
14. Second lot. Correction : sans signature, signature d'une autre clé, document périmé, rejoué, d'un autre compte ou
    d'une version dépassée : refusés. Une transaction enregistrée absente du terminal, ou l'inverse, ou différente par
    un seul champ : refusée. Une ligne de solde connue du terminal seul : montrée à part, et correction arrêtée sans la
    reconnaissance du propriétaire. Preuves recueillies avant la signature puis devenues fausses : refusées à
    l'application. Après une correction, l'ancienne ligne est lisible et identique, les anciennes transactions sont
    comptées une seule fois, et tout blocage présent avant l'est encore après.
15. Second lot. Nom retiré : refusé avec une position, un ordre en attente, une commande non terminée en base, une seule
    lecture, deux lectures à moins de 10 s, une marge utilisée non nulle, ou un terminal sur un autre compte que celui
    enregistré. Ensuite, ni le nom ni le compte ne repartent. Mandat sur plusieurs comptes : les pertes du nom retiré y
    restent comptées.
16. Création d'une base neuve et montée depuis la 0019 : mêmes droits, mêmes objets.
17. Deux premiers rattachements du même compte écrits directement par `tia_owner` : le second est refusé par l'index.
18. Base restaurée d'avant une correction : la comparaison avec la liste gardée nomme l'écart.
19. Compte remplacé sur le même MetaTrader 5, avec un nom neuf : le bail est accordé. Avec l'ancien nom de terminal, il
    serait refusé.
20. Démarrage simulé refusé, et `constate` : aucune ligne écrite dans `account_names`. Rattachement en cours : une
    mesure d'un autre compte s'écrit sans attendre.
21. `publish_durable_reading` après la migration : refusée à tout rôle autre que `tia_exec` ; un identifiant d'un autre
    nom est refusé par la base.
22. Second service sur le même dossier de terminal, avec un autre compte : refusé avant tout appel au terminal. Essai du
    lot qui branche les comptes XM.
23. Compte rattaché sous un nom neuf : ses plafonds existent, et une première demande passe.

**Fichiers et contrats touchés par les décisions B et C**

| | Premier lot, avec la mémoire de l'heure | Second lot, correction signée |
| --- | --- | --- |
| Migration | la même : deux tables, deux fonctions, colonne de `durable_readings` | une fonction, dans une migration à part |
| Contrats figés | **aucun** | un document neuf, `AccountIdentityCorrection` (nom proposé), et une version de plus de `SignedEnvelope`, à grouper avec les ADR 0043 et 0048 ; schémas exportés |
| Code | `storage/db/roles.py` (constantes à part), un module neuf de `storage/db`, l'appel au démarrage, une commande de `cli/` | `core/contracts/documents.py`, une commande de `cli/`, `cycles/deals.py` et `control_service/` (deux noms de serveur pour un même compte) |
| Fichier des comptes du propriétaire | **inchangé** | seul le nom du serveur, par le propriétaire |

- `durable_readings` : la colonne `identity_sha256` devient `account_uid`. **La base tient la règle seule**, par une clé
  étrangère `(account_ref, account_uid)` vers `account_names`. Un paramètre de `publish_durable_reading` change de nom,
  ce que `CREATE OR REPLACE` refuse : il faut la supprimer, la recréer, retirer le droit à `PUBLIC`, puis le donner à
  `tia_exec`. Un essai lit ces droits. `ReadingIdentity` compare encore le serveur en mémoire : à traiter au
  branchement. Les types des paramètres ne changent pas (`text`), pour que `roles.READINGS_FUNCTION_GRANTS`, lue par la
  0015, reste vraie. La migration échoue si la table a une ligne.
- **Après un serveur renommé, deux endroits refusent les anciennes transactions** : `_check_deal` (« transaction d'un
  autre compte ») et `_distinct`, si la même transaction est relue sous le nouveau nom. La clé unique de `tia.deals`
  contient aussi le serveur : la relecture créerait une seconde ligne. Le second lot règle les trois, et `records.py`,
  qui répète la même clé.
  - Corriger la fonction `_check_deal` suffit pour tous ceux qui s'en servent. Elle refuse aujourd'hui toute transaction
    non simulée : l'enregistrement des transactions XM la rouvrira de toute façon.
  - La réconciliation ne change pas : elle ne compare jamais le serveur.
  - Un ordre signé avant le changement et pas encore envoyé est refusé (`COMMAND_SERVER_MISMATCH`). C'est sûr, à
    garder : une fermeture se signe de nouveau sous le nouveau nom, une fois l'ancienne finie ou échue.
  - L'enregistrement des transactions XM peut prendre `(account_ref, deal_ticket)` pour clé, puisqu'un nom ne sert qu'à
    un compte. Le second lot n'aurait alors plus de clé à changer. À décider dans ce travail-là.
- **Gardien MQL5, rien à changer.** Il nomme une variable du terminal avec 24 caractères d'une empreinte du compte. Elle
  reste dans le terminal, qui affiche déjà le numéro, et n'est jamais écrite dans un journal.

**Essais existants touchés, d'après la lecture** (chaque diff est soumis au propriétaire avant le commit)

- La tête de migration, écrite en dur : `test_pg_backup.py`, `test_pg_identity_confidentiality.py`, `test_pg_schema.py`
  (deux lignes).
- `test_pg_ui_simulation_views.py` et `test_pg_durable_readings_backup.py`. Le premier et les trois fichiers de la tête
  changent déjà avec la preuve d'audit des entrées, prévue pour la migration 0020 : les diffs se calculent après elle.
- L'ancienne empreinte : `test_pg_durable_readings.py` (la valeur publiée, et l'essai qui exige 64 caractères) et
  `test_pg_environment.py` (une insertion).
- La liste exacte des tables exemptées : `test_pg_environment.py`, `test_model_budgets.py`,
  `test_models_db_constants.py`.
- À rejouer, sans changement attendu : `test_control_service_loop.py` et `test_simulated_service_end_to_end.py`.
- Avec l'écran : `test_pg_ui_grants.py`, `test_pg_environment.py` (les vues), `test_api_simulation_chain.py`,
  `mvp-simulation.test.tsx` et `mvp-simulation-views.test.tsx`.
