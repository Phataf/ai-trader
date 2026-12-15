# Propositions : sauvegarde du code non publié, garde contre les fusions empilées, dépôt privé

Statut : **propositions seulement** (prompt V12, P1-5, P1-6 et P2). Rien n'est exécuté, ni la CI ni la visibilité ne
changent sans accord du propriétaire.

## 1. Sauvegarde du code non publié (P1-5)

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

### Proposition : bundle git chiffré, sur un support que garde le propriétaire

Un seul fichier contient toutes les branches (taille actuelle des objets : environ 5 Mo). Rien n'est publié.

1. **Créer** (session de coordination, sur le poste) :
   `git bundle create traderia-AAAAMMJJTHHMMSSZ.bundle --branches`, puis `git bundle verify` sur le fichier.
2. **Chiffrer** : le propriétaire tape lui-même la phrase secrète, jamais dans le chat ni dans un fichier. Deux voies
   sans nouvelle installation :
   - GnuPG, fourni avec Git pour Windows (2.4.5 sur le poste) : `gpg --symmetric --cipher-algo AES256` ;
   - ou BitLocker To Go sur le support externe (Windows 10 Pro), le bundle étant écrit dedans en clair.

   Le fichier en clair est ensuite supprimé du poste, avec l'accord du propriétaire.
3. **Copier** sur un support amovible que garde le propriétaire. Une seconde copie, dans un autre lieu, est conseillée.
4. **Essai de restauration**, à chaque sauvegarde, dans un dossier temporaire neuf :
   - déchiffrer le bundle ;
   - `git clone` depuis le bundle ;
   - comparer la liste `refname SHA` à celle du poste : l'égalité est exigée ;
   - effacer le dossier temporaire.

   La date et le résultat de l'essai vont dans le compte rendu de la coordination.
5. **Rythme** proposé : à chaque fin de série de travaux, et au moins chaque semaine.

**Ce que le bundle ne contient pas** : la base PostgreSQL, le coffre, la configuration locale ignorée par git, les clés.
Ces éléments ont leurs propres procédures ; aucun secret n'entre dans le bundle, puisque le dépôt n'en contient pas
(gitleaks à chaque publication).

**Accord demandé** (catégorie 2, sécurité) : la méthode de chiffrement, le support, puis chaque exécution.

## 2. Garde contre une nouvelle fusion empilée (P1-6)

**Incident.** La PR n° 55 visait `lot1/pr-arret-urgence`. Elle y a été fusionnée au lieu de `main` (PR n° 56 de
réparation).

### Règle de processus, sans changement technique

Une PR dont la base n'est pas `main` **reste toujours en brouillon**. GitHub refuse de fusionner un brouillon. La
coordination la reclasse sur `main` après la fusion de sa dépendance, puis la sort du brouillon seulement avec 5/5 et
l'accord du propriétaire. Cette règle est déjà appliquée depuis le 2026-12-15.

### Option technique : contrôle informatif `base-is-main`

Un job supplémentaire, dans un fichier de workflow séparé, déclenché sur `pull_request`. Il échoue si
`github.base_ref` n'est pas `main` :

```yaml
name: base-is-main
on:
  pull_request:
    types: [opened, edited, synchronize, reopened, ready_for_review]
permissions: {}
jobs:
  base-is-main:
    runs-on: ubuntu-latest
    steps:
      - name: La PR vise main
        run: test "${{ github.base_ref }}" = "main"
```

- **Il n'affaiblit rien.** Les cinq contrôles requis de `main-protegee` restent requis, inchangés. Ce job ne les remplace
  pas et n'est pas ajouté aux contrôles requis : il ne bloque rien, il signale. Sur une PR empilée, il affiche une croix
  rouge visible.
- Il ne lit aucun secret et ne demande aucune permission (`permissions: {}`). L'événement `pull_request` ne donne pas accès
  aux secrets pour une PR externe.
- Limite : rien n'empêche techniquement la fusion d'une PR empilée prête. GitHub n'applique `main-protegee` qu'aux fusions
  vers `main`, et une fusion vers une autre branche n'est pas protégée. C'est pourquoi la règle du brouillon reste la vraie
  barrière.
- Coût : environ une minute Linux par événement de PR.

**Accord demandé** (catégorie 2, CI) pour l'option technique. La règle de processus ne demande rien de plus.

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
