# Décisions du propriétaire sur les textes n° 1 à 11 (2026-12-14 et 2026-12-15)

Consignées par la coordination le 2026-12-15, d'après le prompt V12 du propriétaire et sa « confirmation opérateur V11 ».
Aucun texte approuvé n'est réécrit ici. Chaque accord vaut pour l'empreinte indiquée : un texte modifié change d'empreinte,
et l'ancien accord ne s'y reporte pas. Le dossier d'arbitrage complet est `2026-12-14-dossier-arbitrage.md`, identique à
la copie remise au propriétaire le 2026-12-15 vers 04:31 UTC (SHA-256 `6ba309e8378f3fb3…`).

**Portée commune.** Toutes ces décisions autorisent le code hors ligne et ses tests, et rien d'autre. Elles n'autorisent
aucune fusion, aucune migration appliquée à une base persistante, aucune connexion XM, aucun ordre, aucun `order_check`,
aucun appel à un fournisseur d'IA, aucune clé réelle et aucune dépense. Budget d'exécution API : 0 USD. Le mode réel reste
verrouillé (ADR 0006).

## Approuvés le 2026-12-14 vers 23:38 UTC

| N° | Texte | Où (branche, commit) | SHA-256 | Précision |
| --- | --- | --- | --- | --- |
| 1 | Limites d'entrée signées | `docs/reports/2026-12-13-projet-adr-prix-limite-signe.md`, `74c28ef` ; recopié sur `lot1/prix-limite` | `3f5c73a4543da3143ce77a343f96fea9691696c72a2c70a85d0e065318858a64` | Avec 1-a et 1-b |
| 2 | Observation du compte de démo A | `docs/reports/2026-12-13-projet-mode-observation-a.md`, `698348e` (`lot1/mode-observation`, PR n° 57) | `01c67fd8b75bc194d3e07c1b9f21e8e97d16782443e3e45612f5279202298947` | Avec 2-a : la règle de la PR n° 41 reste active jusqu'à la fusion et au test du mode ; la première lecture demande un feu vert distinct |
| 3 | ADR 0039, décision de risque de gestion | `docs/adr/0039-decision-de-risque-de-gestion.md`, `ed0278e` ; recopié octet pour octet sur `lot1/gestion-0039` | `f3f4ce5514ce62cdf36dc62f9e28b612afd4136f284a9104284073b5ba73390f` | Critères de réalisation ajoutés |
| 4 | ADR 0040, option A | `docs/adr/0040-couverture-dans-un-meme-compte.md`, `ed0278e` | `8b61f0b7310150d64ed03a1bb99a0c74526a57c0d8207e95fccf799350486121` | Pas de positions opposées dans un même compte |
| 10 | Amendement de l'ADR 0024, réserve des sorties | `docs/reports/2026-12-14-projet-amendement-adr-0024.md`, `23fd047` | `7312586d63d34c35fe035b62abf80bb81c158ea1079a2c301f4f9c9c957ad201` | Partage du quota entre gardien et connecteur ; preuves PostgreSQL avant tout branchement |

Également décidé le 2026-12-14 : or exclu, à titre provisoire, pour A, B et C ; EURUSD d'abord, US500 sous conditions
de coûts, de marge, de volume et de mandat.

## Confirmation opérateur V11, transmise le 2026-12-15

| N° | Texte | Où | SHA-256 | Décision |
| --- | --- | --- | --- | --- |
| 5 | ADR 0042, clôture d'un cycle sans écriture (révisée) | `lot1/adr-drafts-1.6`, `eec1ef4` | `fee41c0ceb674c41a45d4acd11e8286b5e70ff3aa9d960fba67462817612f509` | **Approuvé**, mise en œuvre hors ligne, sous critères (ci-dessous) |
| 6 | ADR 0043, reprise signée après une limite de perte (révisée) | `lot1/adr-drafts-1.6`, `eec1ef4` | `82b7412b5fd1234b9e76aad18f91f9490352195178018e7f16e0d62f1bb999cf` | **Non approuvé** : à corriger et à soumettre de nouveau |
| 7 | ADR 0041, dépense d'IA, premier mode (révisée) | `lot3/adr-0041-premier-mode`, `d04aa8b` | `bc376f600d9a775f7dcdb207506a28519feb7f26d24667ea79ab6ca969a5c632` | **Approuvé**, premier mode seulement ; mise en œuvre des contrats autorisée, hors ligne |
| 8 | Clés retirées et révoquées (révisée) | `docs/adr/projet-cles-retirees-et-revoquees.md`, `f459bdc` | `ed9189d3790f38d214623d836de6b9dda5ea02d1f78df14f96367cbbc117e9a6` | **Approuvé** dans son principe et ses dispositions, sous critères |
| 9 | Droits signés des sources (révisée) | `lot3/droits-sources-revision`, `d7cdf93` | `20c5857368c7d6e925273fd34f90ecb8a460985781935fa378659461be8df47d` | **Approuvé** sous réserve de la validation définitive du n° 8 |

### N° 5 — critères de réalisation

- Une base vide ne prouve jamais, à elle seule, qu'un registre n'a jamais existé.
- Vérifier les écritures, les transactions, les positions et les ordres concernés.
- Exiger une preuve indépendante, conservée hors de PostgreSQL, et vérifier la cohérence des empreintes.
- Détecter toute restauration partielle ou perte de données.
- Garantir l'intégrité de la clôture en cas d'écritures concurrentes.
- Refuser la clôture à zéro quand les preuves sont absentes, incomplètes ou incohérentes.
- Ne créer aucune écriture comptable fictive et ne réinitialiser aucune perte.
- Ne jamais bloquer les sorties de sécurité.

La coordination définit les preuves techniques et les tests d'acceptation. Si ces exigences demandent une modification
normative du texte, la nouvelle version et son empreinte sont soumises avant le développement concerné.

### N° 6 — correction demandée

Un nouveau mandat ou une nouvelle version de mandat ne doit pas rouvrir une limite de perte dans la même période. Les
pertes sont cumulées par compte et par période, tous mandats et toutes versions confondus. Le budget global n'est jamais
réinitialisé implicitement. Restent exigées : la reprise calendaire à usage unique, l'interdiction de la reprise en cycle
continu, et la preuve calculée accompagnée d'une signature pour les blocages dus à une preuve manquante. Le prompt V12
ajoute : le changement de calendrier, le changement d'alias du même compte, la restauration d'une sauvegarde antérieure et
les consommations concurrentes.

Troisième version, relue par la coordination et **soumise au propriétaire, non approuvée** : `lot1/adr-drafts-1.6`,
commit `3e67e825e7c35b5f472da0edc2bac43a62d52b27`, `docs/adr/0043-reprise-signee-et-suspension-des-entrees.md`,
SHA-256 `5bda45e454c16a78418279df72b36bcf6b1ef48dc39915a4d825524b1a1ccd69`. Aucun code avant son approbation.

### N° 7 — à maintenir

Clé `aispend` indépendante ; plafonds bloquants du fournisseur ; rechargement automatique désactivé ; autorisations
limitées à un seul mois civil UTC ; publication quotidienne du témoin ; arrêt des appels après expiration ou incohérence
des preuves ; budgets séparés des traders, du Research Lab et des traitements communs. Le mode autonome 24 h/24 sans
intervention quotidienne reste soumis à une décision ultérieure. **Aucun appel API réel, aucune dépense, aucune création
de clé réelle, aucun test payant des plafonds.**

### N° 8 — critères de réalisation

- Un registre de révocation absent, illisible ou incohérent fait refuser les nouveaux usages qui dépendent des clés
  concernées, pour les rôles `owner`, `aispend` et `srcrights`.
- Une clé révoquée ne retrouve jamais sa validité.
- Les anciennes clés publiques sont conservées selon leur statut, sans que leurs droits soient rétablis.
- Une opération concurrente ne peut pas enregistrer un nouveau contenu ni une nouvelle autorisation sur la base d'une clé
  déjà révoquée.
- Aucune réactivation après la restauration d'une ancienne sauvegarde.
- Les sorties et les protections d'urgence restent indépendantes des clés.
- Les procédures se testent avec des clés éphémères seulement.

Une clarification qui modifie le texte est soumise, avec sa nouvelle empreinte, avant l'implémentation. **Aucune rotation
ni révocation réelle de `owner-2026`.**

### N° 9 — conditions

Le propriétaire accepte explicitement le risque de perdre définitivement l'accès aux contenus collectés sous une clé de
source révoquée par la suite. Une récupération future ne pourra être envisagée que par une nouvelle ADR, sur preuves
indépendantes suffisantes. Exigés :

- une clé `srcrights` distincte dès la première source ;
- un registre indépendant de PostgreSQL ;
- des sauvegardes chiffrées et une restauration éprouvée ;
- des preuves distinctes pour les droits de conservation, de traitement par IA et d'utilisation pour le trading ;
- la fermeture des sources après toute restauration ;
- des tests de révocation et d'insertions concurrentes.

Aucune source externe, collecte réelle, clé réelle ni migration persistante.

## Ajouts V12 (2026-12-15)

- **V12-a** : publication en brouillon d'une PR de réparation de la n° 55 vers `main`, au contenu identique. Faite : PR
  n° 56.
- **V12-b** : publication en brouillon de la PR autonome du mode observation A. Faite : PR n° 57.
- **V12-c** : les trois catégories d'autorisation sont adoptées.
  - Catégorie 1 : changements courants et non critiques ; publication groupée possible.
  - Catégorie 2 : changements sensibles (contrôle, risque, conformité, contrats figés, migrations, clés, CI, sécurité) ;
    autorisation spécifique, avec le SHA.
  - Catégorie 3 : opérations réelles ; autorisation explicite et distincte.

  Aucune catégorie n'autorise une fusion, un appel API, une connexion XM ou une migration persistante.

## Confirmation opérateur V13 (2026-12-15, 09:59 UTC), texte qui fait foi

Reproduite mot pour mot depuis le prompt V14 du propriétaire.

> **V13-a — OUI**
> J'autorise la sortie du brouillon de la PR n°56, puis de la PR n°57 après son actualisation sur main et la réussite
> des cinq contrôles CI sur sa nouvelle tête. Je réalise personnellement les fusions.
>
> **V13-b — Publications en brouillon**
> * Continuité `dcf2e59` : OUI.
> * Droits `tia_ui` `0bd254a` : OUI.
> * Passerelle Anthropic `b4b38d6` : OUI, sans connexion fournisseur, sans clé réelle et sans dépense.
> * Quatre branches du chantier 1 : accord à présenter après communication des SHA complets, des dépendances et des
>   périmètres. Une autorisation groupée pourra alors couvrir leur publication successive.
>
> Les autorisations concernent les périmètres examinés. Une modification substantielle nécessite une nouvelle
> validation. Les actualisations techniques nécessaires à l'intégration doivent être tracées et revues.
>
> **V13-c — NON**
> Je n'approuve pas le texte n°6 v3 portant l'empreinte
> `5bda45e454c16a78418279df72b36bcf6b1ef48dc39915a4d825524b1a1ccd69`.
> Je demande une quatrième version intégrant directement les corrections de la contre-expertise ChatGPT concernant les
> conditions de reprise, la preuve financière, le calcul cumulatif des pertes et le témoin indépendant.
> Les travaux indépendants peuvent continuer.
>
> **V13-d — OUI**
> J'approuve le texte n°11 portant l'empreinte `e2520b169fa13de1c25e686ae2d2269e580a4595bbf5eed1586c3a72b93bdcde` pour
> sa mise en œuvre hors ligne.
> La qualification de tous les codes de retour restants demeure nécessaire avant le premier ordre XM.
>
> **V13-e — OUI**
> Marge non lue pour l'instant, texte n°2 inchangé.
>
> **V13-f — OUI**
> J'autorise la préparation et la sauvegarde chiffrée des branches locales et de l'espace de supervision sur un support
> indépendant du poste, que je désignerai.
> Inclure les travaux non commités autorisés, sans secrets, et réaliser un essai de restauration.
> Cette sauvegarde devient une priorité P0. Aucun transfert cloud ni dépense sans accord distinct.
>
> **V13-g — OUI**
> J'autorise une PR en brouillon ajoutant le contrôle informatif base-is-main, sans affaiblir les cinq contrôles
> existants. Vérifier son actualisation lorsque la base d'une PR change.
>
> **Limites générales**
> Toutes les autorisations opérationnelles restent distinctes. Aucun ordre XM, aucune observation effective, aucune
> migration persistante, aucun appel API réel ni aucune dépense n'est autorisé par cette confirmation.
> Budget d'exécution API : 0 USD.
> Je conserve exclusivement le pouvoir de fusionner les PR.

Effets constatés (état GitHub du 2026-12-15) : PR n°56 fusionnée à 09:42 UTC (`d321fcc`), PR n°57 actualisée
(`3883dbb`, même patch-id que `beb88c3`, 5/5) puis fusionnée à 09:54 UTC ; `main` = `8c1ae7b`, CI du push 5/5.

Règle d'application du changement de SHA (préambule V14) : une fusion de `main` sans autre changement est tracée
(ancien et nouveau SHA, même `git patch-id` ou diff limité à `main`) et revue par Principal avant la sortie du
brouillon ; tout autre changement est soumis de nouveau.

**Lignes V14-a (confidentialité des cinq tables, code hors ligne) et V14-b (quatrième compte de démo dédié à la
recette) : non remplies par le propriétaire, donc non autorisées.**

## Référence historique du n° 8 (rectification)

L'ancienne version du n° 8 remise au propriétaire (`8-cles.md`) a pour SHA-256
`70fb2236d90df698be19824adc5f5dea7946d1cfb5d02a51584b70f21f9834e7`. Une version intermédiaire `48d59773…dd13c` l'a
suivie. L'empreinte `57b1306919ce80986e725aca312c819cc171d15751e9ba0f040cc78b2a7bd30c` est celle de l'ancien n° 7 (ADR
0041, commit `e169a40`), pas du n° 8. Dans le dépôt, le dossier d'arbitrage attribue déjà chaque empreinte au bon texte ;
aucun texte approuvé n'est modifié par cette rectification.

## Confirmation V17 (2026-12-15 15:12 UTC) et confirmation de sa lecture (15:46 UTC)

Textes reproduits mot pour mot depuis le prompt V18-r2 du propriétaire.

> **Confirmation opérateur V17 — reçue du propriétaire le 15/12 à 15:12 UTC (texte qui fait foi)**
> Réponse du propriétaire, mot pour mot (conversation du projet, 15/12 15:12:52 UTC) :
>
> Oui

La question à laquelle il répondait recommandait « oui » aux lignes V17-a à V17-l. La lecture ligne par ligne retenue
par le propriétaire :

| Ligne | Objet | Effet de la réponse « Oui » |
| --- | --- | --- |
| V17-a | Publier en brouillon, base `main`, l'identité du terminal `lot1/observation-identite-terminal` `a934d8d6e589531caa8e98fdbbc7d84fbe1d682f` | Accordée |
| V17-b | PR n°59 : pousser `lot4/droits-tia-ui-pr` jusqu'à `f1dd79bff3c4876d72feaf3382bfbd20a88f1342` | Accordée |
| V17-c | PR n°58 : pousser jusqu'à `2d817e5279ac6e22988cd4ca8e573bf00dcb6623`, et accepter qu'une clé lue reste en mémoire jusqu'à l'arrêt du service | Accordée, y compris la clé gardée en mémoire jusqu'à l'arrêt du service |
| V17-d | Références `refs/conservation/2026-12-15/<sha>` pour les 110 sommets de l'annexe de l'incident et `git config gc.auto 0` jusqu'à l'essai de restauration réussi | Accordée |
| V17-e | Support de la sauvegarde (V13-f, déjà accordée) | Non exécutable : support et date non désignés (V13-f reste accordée) |
| V17-f | Publications successives en brouillon, une à la fois : n°11 `8fa8568852255e5898927da400c7d873c81f3d51` ; `lot1/pr-registre` `5a9029b153b41e180364e8ccb6f76e5270ed84fc`, `lot1/pr-preparation-envoi` `48c5f21db920d27842590ba3dc911f0b9393893c`, `lot1/pr-contextes` `affb7867895a28678e18fce577187fa971850cc2`, `lot1/pr-service-parcours` `098d690d4cc3e476aeea58ee0a79a4c950b9340b` ; audit `caa0d931c2de44928a5472820daccd3f6aa5641b` ; indépendance `a0aee7765846a06760d88c0642f27a2946ac1764` | Accordée |
| V17-g | Confidentialité des cinq tables : code hors ligne, rang 3, sans changer aucun contrat signé | Accordée |
| V17-h | Mesure de l'horloge de Windows en lecture seule, référence NTP en lecture | Accordée en principe, non exécutable : aucune heure donnée |
| V17-i | Phase de démo : budget de pertes brutes réalisées, non recrédité par les gains (§ 3.7 du n°6 v5) ; aucun montant fixé | Accordée |
| V17-j | Principe d'un quatrième compte de démo dédié à la recette (O-4), créé par le propriétaire | Accordée |
| V17-k | Registre des dépenses d'IA : rôle d'écriture dédié (option B) avec l'interface de fonctions (option C) ; code hors ligne seulement | Accordée |
| V17-l | Catégorie 1 : publier la continuité de Principal `coord/continuite-v16` `94f62c1543f2ddd92dd119d298bbed5f6eda1d18` et ses commits suivants de documentation seule | Accordée |

Non couvert (aucune décision) : toute la partie B de la V17, soit le complément du n°11 v2, le protocole 1.11 v3 et ses
options O-1 à O-3, la note du témoin v3, le n°6 v5, le projet de blocage durable v2, la configuration de la politique
de débits v2 et le feu vert de la première observation du compte A (catégorie 3).

> **Confirmation du propriétaire — 15/12 à 15:46 UTC (texte qui fait foi, mot pour mot)**
>
> Je confirme que l'interprétation de mon « Oui » aux lignes V17-a à V17-l, telle qu'elle figure dans la V18,
> correspond à mon intention.
>
> Applique ces autorisations sans me les redemander. Le support de sauvegarde et l'heure de mesure seront précisés
> séparément.
>
> Intègre les corrections ciblées de la quatrième contre-expertise ChatGPT sans retarder les publications déjà
> autorisées.
>
> Les décisions de la partie B et les autorisations opérationnelles restent distinctes. Je conserve personnellement le
> pouvoir de fusion.

Rappel : aucune de ces lignes n'autorise une fusion, un ordre, une connexion XM, l'ouverture d'un terminal, un appel à
un fournisseur d'IA, une migration persistante ni une dépense. Budget d'exécution API : 0 USD.

## Confirmation opérateur V19 — 2026-12-15 à 17:32:01 UTC (texte qui fait foi, mot pour mot)

> Confirmation opérateur — V19
>
> * D1 : OUI, j'autorise le push en avance rapide du correctif 67dfbe2c570d9822452b9dc586c702c5159c94c0 sur la PR #59,
>   sous les conditions de revue et de CI.
> * D4 : OUI, selon la configuration et les conditions indiquées dans la V19.
> * D5 : OUI, mise en œuvre hors ligne du complément n°11 v2.
> * D6 : OUI, développement hors ligne du blocage durable v2.1, hors levée d'EVIDENCE_MISSING.
> * D7 : OUI, conception et code hors ligne du témoin v3.
> * D8 : OUI, protocole 1.11 v3 avec toutes les conditions prévues. Aucun ordre autorisé.
> * D9 : attendre l'addendum ciblé demandé par ChatGPT.
> * D10 : non nécessaire actuellement.
> * D11 : à présenter après la fusion de la PR #63.
>
> Je préciserai séparément le support de sauvegarde D2 et le créneau de mesure D3.
> Intègre ces décisions dans les prochains prompts consolidés sans me les redemander.
> Budget d'exécution API : 0 USD. Réel verrouillé. Je conserve personnellement le pouvoir de fusionner et d'autoriser
> les opérations effectives.

Lecture appliquée (superviseur, reprise par la coordination) :

| Ligne | Objet | Effet |
| --- | --- | --- |
| D1 | Push en avance rapide de `67dfbe2c570d9822452b9dc586c702c5159c94c0` sur la PR n°59 | Accordée ; fait à 18:03 UTC |
| D4 | Configuration des débits `b8d4d3356d610e9bcba646f7298bdb42fae76b5e` : 9 et 9 requêtes de trading par minute, 6 réservées aux sorties, 199 lectures dont 81 pour les sorties, lectures du gardien à 0 sous l'hypothèse H-XM-GUARDIAN-READS, une seule montée de version ; publication en brouillon dans la file, après l'indépendance `a0aee77` | Accordée |
| D5 | Complément du n°11 v2 (`33d30e3a…`) | Accordée, code hors ligne |
| D6 | Blocage durable v2.1 (`2a422f1e…`) | Accordée, code hors ligne, sans levée d'EVIDENCE_MISSING |
| D7 | Témoin v3 (`2d2829b0…`) | Accordée, conception et code hors ligne |
| D8 | Protocole 1.11 v3 (`4f31258c…`) : O-1 non, O-2 oui dans un mandat signé, O-3 en phase séparée, compte R seul | Accordée ; aucun ordre |
| D9 | n°6 v5.1 | Non accordée : addendum ciblé attendu |
| D10 | `maintenance.auto false` | Fermée : non nécessaire |
| D11 | Feu vert de la première observation du compte A | À décider par le propriétaire ; demande présentée après la fusion de la n°63 |
| D2, D3 | Support de sauvegarde ; créneau de la mesure de l'horloge | À préciser par le propriétaire |

« Hors ligne » : code et tests sur une branche locale ; toute publication sur GitHub reste soumise à un accord distinct,
sauf ce que V17-f et D4 prévoient déjà. Rien de cela n'autorise une fusion, une observation, un ordre, une migration
persistante, un appel API réel ni une dépense. Budget d'exécution API : 0 USD.

## Confirmation du propriétaire — 2026-12-15 à 20:40 UTC (extraits qui font foi, mot pour mot)

Le texte intégral (contre-expertise et confirmation, quatorze points) est consigné hors du dépôt, dans l'espace de
supervision (`03-Arbitrages\2026-12-15\0-decisions-consignees-v3.md`). Les décisions qu'il contient sont reproduites
ci-dessous mot pour mot.

> D11 : OUI — OPTION A. J'autorise une première observation supervisée de mon compte de démo A selon la demande v2
> portant le SHA-256 : 47938d7f1cd204c2366950c50942d0db1290dfe7649c591ae91e1b3618ae3c44 Code autorisé :
> ec998c4ef9e6361658de233df245fa9fccdd8a54 Je souhaite conserver mon accès principal XM. Je ne souhaite pas créer ni
> utiliser un nouvel accès investisseur. J'accepte explicitement, pour cette observation ponctuelle, que les droits de
> négociation du compte soient présents et rapportés, conformément à l'option A. Cela ne constitue en aucun cas une
> autorisation de trading. Le connecteur doit rester limité à la lecture.

> D12 : OUI. J'autorise l'intégration du complément de preuve c17806b194eae512bda043aa7a70626d6aaa8db0. Puisque la PR
> #59 est déjà fusionnée, vérifier d'abord si ce complément figure dans main. Dans le cas contraire, préparer une PR
> indépendante et ciblée.

> D13 et D13-b : OUI. J'autorise la conservation additive des quatre commits identifiés, exclusivement en local. Le
> nombre attendu est de 114 références de conservation, sous réserve de l'inventaire actualisé. Maintenir gc.auto 0 et
> le moratoire sur les suppressions jusqu'à la sauvegarde indépendante et à la restauration éprouvée. Ne pousser aucune
> référence de conservation sur GitHub.

> D14 : OUI. J'autorise la création, l'utilisation, l'arrêt et la suppression du seul conteneur jetable
> tia-pg-structure, sur le port local 5445.

> [D9] Je suis favorable à la v5.1 et à son addendum 1 portant le SHA-256 :
> 589c21a7acb14b575f93d486c400f1140acb2545c674ba90fc4d7ec9bed5750f Avant l'approbation normative définitive du code
> concerné, préparer uniquement un erratum ciblé […]

> Budget API : 0 USD. Le réel reste verrouillé. Aucun ordre XM n'est autorisé par cette confirmation. Je conserve
> exclusivement le pouvoir de décision, d'autorisation et de fusion.

| Ligne | Effet |
| --- | --- |
| D11 | Accordée, option A : une exécution supervisée, lancée par le propriétaire, au code `ec998c4`, 5 minutes au plus ; pas une autorisation de trading ; ne vaut ni pour B et C, ni pour la collecte continue, ni pour le trading automatique |
| D12 | Accordée ; `c17806b` absent de `main` : PR ciblée (tests seuls) |
| D13, D13-b | Accordées ; 114 références locales de conservation, posées le 2026-12-15 à 21:15 UTC ; aucune poussée |
| D14 | Accordée : conteneur jetable `tia-pg-structure`, port 5445, données synthétiques, PGDATA en mémoire |
| D9 | Avis favorable ; erratum ciblé (cinq points) à présenter ; aucun code normatif avant son acceptation |
| D2, D3 | Ouvertes |

## Confirmation du propriétaire — 2026-12-15 à 22:56 UTC (extraits qui font foi, mot pour mot)

Le texte intégral (septième contre-expertise et confirmation, quinze points) est consigné hors du dépôt, dans l'espace
de supervision (`03-Arbitrages\2026-12-15\0-decisions-consignees-v4.md`).

> D11 option A a été accordée le 15 décembre à 20:40 UTC, selon la demande v2 et au SHA :
> ec998c4ef9e6361658de233df245fa9fccdd8a54 Toutefois, son exécution reste suspendue jusqu'à la qualification des
> protections.

> E1 : OUI. J'approuve pour le développement hors ligne l'ADR 0043 v5.1, son addendum 1 et l'erratum 1 portant le
> SHA-256 : 30dc779a45a8d3f28cc56c6bf16b4b884d8f1a6e04829c4475eb14a38f9113c5

> E2 : OUI. J'autorise la publication à son rang du journal 1.7.3 et D6, branche de référence :
> f50fe018972a212a21bfb922a35ecafab08eae65

> E3 : OUI, voie A. J'approuve le développement hors ligne de l'amendement du texte n°2 selon la note de référence :
> 95682d126d264a7934854e6eb4579f999f292ed0948b816f4c90d0a1a1026114 EURUSD exclusivement.

> E4 : OUI pour les corrections hors ligne P1 et P2 du gardien.

> E5a : OUI Confidentialité V17-g, 57754cb, à son rang.
> E5b : OUI H-MODELS, fac4389 et 0ab2ee0.
> E5c : OUI Import snapshot_xm_demo, 633adfd.
> E5d : OUI Pile n°7, 81db590, 3af69bd et ae736f4, à son rang.

> Je souhaite également conserver, après vérification, la référence locale additive du commit :
> 9af7a7151abc95faa08482855fed527892a7ba53 Sa conservation n'autorise ni son intégration ni sa publication.

> Budget d'exécution API : 0 USD. Le réel reste verrouillé. Aucun ordre XM, aucun lancement de connecteur et aucune
> migration persistante non autorisés. Je conserve exclusivement le pouvoir de décision, d'autorisation et de fusion.

| Ligne | Effet |
| --- | --- |
| D11 | Accordée (option A), **exécution suspendue** ; protection Python à qualifier ; diagnostic `terminal_info()` seulement sur accord distinct |
| E1 | D9 en code, hors ligne ; cas « même exposition comptée deux fois » ajouté ; seuil de deux lectures en échec = alerte complémentaire |
| E2 | Journal à son rang ; `durable_readings` exempté seulement avec sa garde de provenance ; refus prouvés avec les vrais rôles ; intégrité après sauvegarde et restauration |
| E3 | Amendement n°2, EURUSD seul, hors ligne ; aucune collecte effective sans autorisation |
| E4 | Corrections P1 et P2 hors ligne ; protocole `14eead0` en revue ; aucun chargement du gardien |
| E5a à E5d | Publications à leur rang, avec les quatre éléments, résultats PostgreSQL au SHA final et CI |
| `9af7a71` | Référence locale additive posée à 23:13 UTC ; jamais poussée |
| Réponse du support XM | Preuve écrite du propriétaire, consignée hors dépôt ; ni dérogation aux conditions générales, ni approbation des quotas, ni droit sur les données |
| D2, D3 | Ouvertes |
