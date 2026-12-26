# Protection de la branche main et visibilité du dépôt

**État au 2026-12-06** :
- dépôt `Phataf/ai-trader` **public**, appartenant à un compte personnel ;
- fusion automatique désactivée (`allow_auto_merge=false`) ;
- **ensemble de règles `main-protegee` appliqué** (identifiant 28869258), sur autorisation du propriétaire ;
- `current_user_can_bypass: never` ;
- **2026-12-06, jalon 1.2** : `integration-pg` ajouté aux contrôles requis, sur autorisation du propriétaire ; toutes
  les autres règles relues après la mise à jour et inchangées (nom, cible, application, conditions, aucun
  contournement, suppression, force-push, PR, fils résolus, `strict`) ;
- **2026-12-24** : relevé par l'API, `ui` fait partie des contrôles requis, soit cinq en tout. `ops/github/ruleset-main.json`
  l'ignorait encore ; il est aligné sur le réglage réel, sans rien changer sur GitHub.

**Historique** : les PR n°1 et n°2 ont été fusionnées sans protection, la n°2 avant la fin du job Windows de son
dernier commit. La PR n°3 a été fusionnée après la réussite des trois contrôles sur son dernier commit (`48574b2`).
Depuis l'application de l'ensemble de règles, GitHub refuse toute fusion tant que les contrôles requis ne sont pas
verts sur le dernier commit.

## Mécanisme appliqué : ensemble de règles sur la branche par défaut

Fichier : `ops/github/ruleset-main.json`. Les ensembles de règles sont disponibles sans frais sur un dépôt public.

| Règle | Effet |
| --- | --- |
| `pull_request` | Toute modification de `main` passe par une PR ; les fils de discussion doivent être résolus. **Zéro approbation exigée** : GitHub n'accepte pas qu'un auteur approuve sa propre PR, et le propriétaire valide seul. `require_extra_approval_for_unattributed_changes`, activé d'office par GitHub, a été **désactivé** pour la même raison |
| `required_status_checks` (`strict`) | Le bouton de fusion reste **désactivé** tant que `quality (ubuntu-latest)`, `quality (windows-latest)`, `secrets-scan` et `integration-pg` ne sont pas terminés et verts **sur le dernier commit**, avec une branche à jour par rapport à `main` |
| `non_fast_forward` | Aucun force-push sur `main` |
| `deletion` | `main` ne peut pas être supprimée |
| `bypass_actors` vide | Même le compte administrateur ne contourne pas les règles depuis l'interface ; seule une désactivation explicite de l'ensemble de règles le permet |

Les contrôles sont rattachés à l'application GitHub Actions (`integration_id` 15368). Un contrôle portant le même nom
mais publié par une autre source ne compte donc pas.

`integration-pg` ne peut pas réussir sans base PostgreSQL :

- le job n'a ni condition `if:` ni filtre de chemin (un contrôle requis **ignoré** compterait comme réussi : ne
  jamais en ajouter) ;
- `TRADERIA_TEST_PG_REQUIRED=1` : une base absente, un test d'intégration ignoré ou aucun test d'intégration exécuté
  fait échouer la session (`tests/conftest.py`) ; les jobs `quality` appliquent la même règle ;
- un échec reproduit : la base est remplacée par un port fermé, le job échoue (essai local du 2026-12-06, et premier
  passage de la PR n°7 en échec quand l'outil `pg_dump` manquait).

Compléments possibles, au choix du propriétaire :

- la fusion automatique est déjà désactivée dans les réglages du dépôt (`allow_auto_merge=false`, constaté le
  2026-12-06) : la garder ainsi ;
- garder la fusion en un seul commit ou par commit de fusion selon sa préférence ;
- ajouter plus tard une approbation obligatoire, si un second relecteur rejoint le projet.

## Absence de blocage définitif pour le propriétaire unique

- Aucune approbation n'est requise. Le propriétaire fusionne lui-même, ou par la file de fusion (dernière section), dès que
  les cinq contrôles sont verts sur le dernier commit et que la branche est à jour (bouton « Update branch » si `main` a
  avancé).
- Les cinq contrôles tournent sur toute PR, sans filtre de chemin (`.github/workflows/ci.yml`) : un contrôle requis
  ne peut pas rester indéfiniment en attente faute d'être lancé.
- Si un nom de job change, ou si un contrôle est durablement indisponible (par exemple une action devenue
  inutilisable), la fusion reste bloquée jusqu'à la correction de l'ensemble de règles. Le propriétaire, administrateur
  du dépôt, peut toujours le modifier ou le désactiver (« Settings → Rules → Rulesets », ou commandes ci-dessous). Ce
  n'est jamais un blocage définitif ; chaque modification reste une décision du propriétaire.

Commandes (depuis la racine du dépôt) :

```powershell
& "C:\Program Files\GitHub CLI\gh.exe" api repos/Phataf/ai-trader/rulesets/28869258
```

```powershell
& "C:\Program Files\GitHub CLI\gh.exe" api -X PUT repos/Phataf/ai-trader/rulesets/28869258 --input ops/github/ruleset-main.json
```

Désactivation temporaire, en dernier recours : passer `"enforcement": "disabled"` dans une copie du fichier, puis
appliquer cette copie avec la commande `PUT` ci-dessus.

## Passage du dépôt en privé (procédure présentée, non appliquée)

Commande, à lancer par le propriétaire ou sur son autorisation explicite :

```powershell
& "C:\Program Files\GitHub CLI\gh.exe" repo edit Phataf/ai-trader --visibility private --accept-visibility-change-consequences
```

Équivalent dans l'interface : « Settings → General → Danger Zone → Change repository visibility ».

**Conséquences listées par la documentation GitHub** (lue le 2026-12-06) :
- étoiles et abonnés effacés ;
- forks existants restés publics et détachés ;
- GitHub Pages dépublié sur un compte gratuit ;
- analyse de code indisponible sans Code Security ;
- les fonctions de sécurité avancées cessent pour un dépôt personnel.

Le dépôt n'a ni Pages ni fork connu. Gitleaks, lui, continue : l'action ne demande pas de licence pour un compte
personnel.

**GitHub Actions** : gratuit sur un dépôt public. Sur un dépôt privé, la consommation est imputée sur le crédit
mensuel inclus de l'offre : 12 USD par mois pour GitHub Free, soit environ 2 000 minutes Linux ou 1 200 minutes
Windows. Les tarifs à la minute sont de 0,006 USD sous Linux et 0,010 USD sous Windows. Une exécution de la CI
actuelle dure environ 1 minute sous Linux, 1 minute sous Windows et quelques secondes pour Gitleaks. Mesuré sur les
exécutions du 2026-12-06 et arrondi à la minute facturée par job, cela fait environ 0,02 à 0,03 USD par exécution :
plusieurs centaines d'exécutions par mois restent dans le crédit. Sans moyen de paiement enregistré, la CI s'arrête
une fois le crédit épuisé, ce qui bloquerait la fusion.

**Protection de branche** : l'offre du compte n'est pas lisible avec le jeton actuel (`plan` nul, portée `user`
absente). D'après la page des offres GitHub, les branches protégées sur dépôt **privé** figurent dans les
fonctionnalités de **GitHub Pro**, pas de GitHub Free. Sur GitHub Free, passer le dépôt en privé ferait donc perdre
l'application de l'ensemble de règles. Le texte ne dit pas explicitement si la règle est conservée sans être
appliquée ou supprimée. C'est à vérifier juste après le changement avec
`gh api repos/Phataf/ai-trader/rules/branches/main`.

**Alternatives à présenter avant tout changement de configuration**, au choix du propriétaire :

| Option | Effet | Coût |
| --- | --- | --- |
| A. Passer à GitHub Pro, puis rendre le dépôt privé | Protection conservée, dépôt privé | Abonnement Pro |
| B. Garder le dépôt public | Protection complète et Actions gratuites ; code visible de tous. Aucun secret dans le dépôt (Gitleaks) | Aucun |
| C. Privé sur GitHub Free sans protection serveur | Seule la règle de travail protège : le propriétaire ne fusionne qu'après la CI verte du dernier commit. Une erreur de clic redevient possible | Aucun |
| D. Privé dans une organisation GitHub Team | Protection et rôles d'équipe | Abonnement Team |

Recommandation : **A** si la confidentialité est prioritaire, sinon **B** tant qu'aucun élément sensible n'est
versionné. Aucune configuration différente n'est appliquée sans votre choix.

## Règle de travail, indépendante du mécanisme

Claude Code ne fusionne jamais une PR et n'active pas la fusion automatique de GitHub (`allow_auto_merge` reste à
`false`). Le propriétaire fusionne lui-même, après avoir consulté la CI du dernier commit et le rapport correspondant.

Seule exception, ouverte et fermée par le propriétaire : la file de fusion (`file-de-fusion.md`). Elle fusionne les PR
d'une liste qu'il a approuvée, au commit approuvé, sans modifier ces protections. Elle n'en sort une du brouillon, et n'y
fait entrer un ADR, un contrat ou une migration, que si la liste le dit pour cette PR. Les limites, les règles de travail
et les contrôles restent fusionnés par lui seul.

Les sessions agissent sous l'identité GitHub du propriétaire : seule cette règle les retient. Aucune ne touche à la liste,
à `GEL`, à `FILE_DE_FUSION`, à l'environnement `fusions`, à l'application GitHub ni à sa clé.
