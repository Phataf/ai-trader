# Propositions : sauvegarde du code non publié, garde contre les fusions empilées, dépôt privé

Statut : propositions du prompt V12 (P1-5, P1-6 et P2), **corrigées le 2026-12-15 selon V13 et V14**.

- § 1 : la sauvegarde est passée en **P0**, autorisée par V13-f, avec **deux archives**. Le support est désigné par le
  propriétaire.
- § 2 : le contrôle `base-is-main` est autorisé en PR brouillon par V13-g, selon la spécification du prompt V14 (P1-5).
- § 3 : le passage en privé reste une étude.

## 1. Sauvegarde du code non publié (P0 depuis V13-f)

### Constat, 2026-12-15

**Les branches locales ne sont pas sauvegardées hors du poste.**

- Le dépôt du poste compte 132 branches locales, dont 65 sans branche distante. Les autres peuvent aussi porter des commits
  non poussés.
- Les quatre chantiers le confirment pour leurs branches. Exemples : chantier 2, toutes les branches `lot2/*` ; chantier 3,
  `lot3/passerelle-anthropic`, `lot3/integration-b-c`, `lot3/adr-0041-premier-mode`, `lot3/droits-sources-revision` ;
  coordination, `coord/suivi-2026-12-13` et `coord/continuite-v12`.
- `D:` est un disque de la même machine. Il ne protège ni contre une panne du poste, ni contre un vol, ni contre un
  rançongiciel.
- Aucun essai de restauration n'a jamais été fait.

### Méthode retenue : deux archives chiffrées, sur un support que garde le propriétaire

Un `git bundle` ne contient ni les fichiers non commités ni l'espace de supervision. **Ce n'est pas le témoin du n°6.**

1. **Inventaire** (fait le 2026-12-15, en lecture seule) : branches de tous les worktrees, avec leur SHA complet et leur
   présence ou non sur origin ; worktrees et noms des fichiers non commités ; stashes ; espace de supervision. Les
   fichiers qui peuvent contenir un secret (configuration de comptes, coffre, `.env`) sont listés par leur nom
   seulement, et exclus de toute archive.
2. **Archive n°1, références et objets Git** : `git bundle create … --all`, puis `git bundle verify`, puis chiffrement.
   Un inventaire des références est pris à la même minute.
3. **Archive n°2, fichiers** : les fichiers non commités que le propriétaire a retenus sur l'inventaire, et l'espace de
   supervision ; une archive tar, puis chiffrement.
4. **Chiffrement** : GnuPG 2.4.5, fourni avec Git pour Windows, en mode symétrique AES-256
   (`gpg --symmetric --cipher-algo AES256`). Aucune installation. Le propriétaire saisit lui-même la phrase de passe dans
   l'invite de GnuPG ; elle n'est écrite nulle part. Autre voie possible : BitLocker To Go sur le support.
5. **Support** : indépendant du poste, désigné et gardé par le propriétaire. Le disque `D:` est interne au poste et ne
   convient pas. Aucun transfert cloud, aucune dépense.
6. **Essai de restauration**, qui qualifie la sauvegarde. Dans un dossier jetable :
   - déchiffrer ;
   - cloner depuis le bundle et comparer le SHA de chaque branche avec l'inventaire des références : égalité exigée ;
   - extraire l'archive n°2 et comparer les empreintes SHA-256 des fichiers avec l'inventaire.
   Le rapport, daté, va dans `06-Recettes-Operationnelles`.
7. **Rythme proposé** : à chaque fin de série de travaux, et au moins chaque semaine.

**Ce que ces archives ne contiennent pas** : la base PostgreSQL, le coffre, la configuration locale ignorée par git, les
clés. Ces éléments ont leurs propres procédures. Aucun secret n'entre dans les archives.

## 2. Garde contre une nouvelle fusion empilée (autorisée par V13-g)

**Incident.** La PR n° 55 visait `lot1/pr-arret-urgence`. Elle y a été fusionnée au lieu de `main` (PR n° 56 de
réparation).

### Règle de processus, sans changement technique

Une PR dont la base n'est pas `main` **reste toujours en brouillon**. GitHub refuse de fusionner un brouillon. La
coordination la reclasse sur `main` après la fusion de sa dépendance, puis la sort du brouillon seulement avec 5/5 et
l'accord du propriétaire. Cette règle est déjà appliquée depuis le 2026-12-15.

### Contrôle informatif `base-is-main` (spécification V14, P1-5)

Un job supplémentaire, dans un fichier de workflow séparé (`.github/workflows/base-is-main.yml`), avec
`permissions: {}` :

- il est **informatif** et non requis ;
- il se déclenche à l'ouverture, à la réouverture, à chaque push, au changement de base (`edited`) et à la sortie du
  brouillon (`ready_for_review`), et aussi au passage en brouillon ;
- il **échoue** si une PR hors brouillon a une base autre que `main` ;
- une PR brouillon empilée reste permise : il passe, avec un **avertissement visible** (annotation et résumé du job) ;
- les cinq contrôles requis et l'ensemble de règles `main-protegee` restent inchangés.

Limite : rien n'empêche techniquement la fusion d'une PR empilée prête, car GitHub n'applique `main-protegee` qu'aux
fusions vers `main`. La règle du brouillon reste la vraie barrière ; le contrôle la rend visible. Coût : quelques
secondes Linux par événement de PR.

## 3. Passage du dépôt en privé (P2)

### Coût de la CI

Mesure du superviseur : environ 94 exécutions du 8 au 15 décembre, chacune d'environ 13 min Linux et 12 min Windows.

Tarifs officiels relus le 2026-12-15 :

- **Tarifs par minute** (dépôt privé) : Linux 2 cœurs **0,006 USD**, Windows 2 cœurs **0,010 USD**. Chaque job est
  arrondi à la minute supérieure.
  - Sources : <https://docs.github.com/en/billing/reference/actions-runner-pricing>,
    <https://docs.github.com/en/billing/concepts/product-billing/github-actions>.
- **Quota inclus avec GitHub Pro** : **18 USD par mois** de calcul, soit 3 000 min Linux ou 1 800 min Windows. Ce n'est
  pas un nombre de minutes, et Windows n'a pas de multiplicateur : il est simplement plus cher à la minute.

| Calcul (dérivé, à 30 jours) | Linux | Windows | Total |
| --- | --- | --- | --- |
| Minutes par semaine | 94 × 13 = 1 222 | 94 × 12 = 1 128 | |
| Minutes par mois (× 30/7) | ≈ 5 237 | ≈ 4 834 | |
| Coût brut par mois | ≈ 31,4 USD | ≈ 48,3 USD | ≈ **79,7 USD** |
| Après le quota Pro de 18 USD | | | ≈ **62 USD par mois** de dépassement, plus l'abonnement Pro |

Remarques sur ce chiffrage :

- Le **prix de l'abonnement Pro** ne figure pas sur la page de tarifs relue (seuls Free, Team et Enterprise y sont). Il est
  à vérifier au moment de la souscription.
- Sans plafond de dépense, le dépassement est facturé. GitHub permet de fixer un budget de dépense : à **0 USD**, les
  jobs s'arrêtent une fois le quota épuisé.

**Leviers**, chacun sur accord (catégorie 2, CI) :

- lancer `quality (windows-latest)` seulement quand la PR sort du brouillon et sur `main`, et pas à chaque poussée d'un
  brouillon ;
- annuler l'exécution précédente d'une même PR (`concurrency`, `cancel-in-progress`) ;
- filtres de chemins pour les changements de documentation seule. Attention : un contrôle requis qui ne se lance pas
  bloque la fusion, il faut donc un job de remplacement qui réussit.

Avec Windows réservé aux PR prêtes, une estimation grossière ramènerait le total sous les 40 USD par mois. Ce chiffre
n'est pas mesuré.

### Protection de `main`

D'après <https://github.com/pricing>, les règles de dépôt (« Repository rules ») d'un dépôt **privé** ne sont pas
incluses dans l'offre Free : seulement pour les dépôts publics. La page ne mentionne pas Pro. **Avant tout passage en
privé, il faut vérifier que l'ensemble `main-protegee` reste appliqué intégralement** :

- cinq contrôles requis ;
- PR obligatoire ;
- branche à jour ;
- fils de revue résolus ;
- ni force-push ni suppression ;
- aucun contournement.

Sinon, le passage en privé affaiblirait la protection de `main`. C'est le point bloquant.

### Accès et nettoyage

- **Accès** : les sessions travaillent sur le poste avec le `gh` du propriétaire ; rien ne change pour elles. Le
  superviseur, s'il lit le dépôt depuis un autre compte, devra y être invité comme collaborateur en lecture : décision du
  propriétaire.
- **Nettoyage des rapports** : relire les documents publiés qui décrivent le poste (chemins, noms de conteneurs, ports
  locaux, matériel). Un passage en privé ne retire rien de l'historique déjà public ni des copies qui en existent : il
  faut considérer ce qui a été publié comme connu. Aucun secret n'y a été trouvé (gitleaks à chaque PR).

**Accord demandé** (catégorie 2) : abonnement, plafond de dépense, puis changement de visibilité. Ce changement n'a lieu
qu'après la vérification de `main-protegee`.
