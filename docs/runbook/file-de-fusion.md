# File de fusion des PR

La file met à jour et fusionne, dans l'ordre, les PR d'une liste que le propriétaire a approuvée. Programme :
`scripts/merge_queue`, lancé par `.github/workflows/merge-queue.yml`. Aucune IA n'y décide quoi que ce soit.

**État au 2026-12-25 : écrite et testée, jamais ouverte.** Elle ne peut rien fusionner tant que les réglages ci-dessous
n'existent pas. Fusionner n'autorise ni une séance, ni la montée d'une base, ni un ordre XM.

## Une soirée type

1. **Le soir**, le propriétaire donne les numéros des PR dans l'ordre, celles qui peuvent sortir du brouillon, celles
   dont il adopte les textes, et les heures de gel. Une session prépare la liste en lecture seule (commande plus bas).
2. Il la relit et la colle dans le secret `LISTE_FUSIONS`. Ce geste est son accord ; un téléphone suffit.
3. **La nuit**, pour chaque PR : « Update branch », attente des cinq contrôles, « Ready for review » si la liste
   l'autorise, fusion au commit jugé, puis la suivante. Une PR en erreur est suspendue, il reçoit une notification, et
   les PR qui n'en dépendent pas continuent.
4. **Le matin**, le ticket dit ce qui est fusionné et ce qui est suspendu, avec la raison. Quand plus rien n'avance
   sans le propriétaire, un bilan le dit une fois.

Compter environ 45 minutes de CI par PR, à la suite : une dizaine de PR par nuit. La liste vaut 7 jours au plus, donc le
reste continue le lendemain. Aucune session ne pousse sur une PR de la liste : un commit de plus suspend la PR.

## Ce qui reste au propriétaire

- Approuver chaque liste, avec ses gels, et la remplacer quand une PR suspendue a changé.
- Fusionner lui-même les limites, les règles de travail, les contrôles et la file elle-même.
- Décider pour une PR suspendue : conflit, vrai échec d'un contrôle, commit ajouté, refus de GitHub. Le chantier
  corrige, puis le nouveau commit demande un nouvel accord.
- Relancer si `main` est vraiment rouge ou si une protection manque : la file s'arrête alors entièrement.
- Les accords qui ne sont pas des fusions : séances, bases, ordres XM, dépenses. Une fusion n'en donne aucun.

## Ce qu'elle fait à chaque passe

Une passe part à la fin de chaque CI, et environ toutes les 10 minutes en secours.

1. Elle s'arrête si une protection de `main` manque par rapport à `ops/github/ruleset-main.json`, si le dernier
   résultat connu de `main` est rouge (hors panne de préparation, voir le tableau), ou si l'état de `main` est
   inconnu : contrôles jamais lancés depuis une heure, ou aucun résultat complet sur les 10 derniers commits.
2. Elle juge chaque PR de la liste.
3. Elle agit sur la première PR possible : mise à jour de la branche, sortie du brouillon autorisée, ou fusion si tout
   est vert. Après une fusion, elle passe tout de suite à la suivante. Une seule PR est en CI à la fois, puisque `main`
   exige une branche à jour.

| Constat | Suite |
| --- | --- |
| Brouillon, sans `brouillon=sortir` dans la liste | Bloquée |
| Brouillon, avec `brouillon=sortir` | Sortie quand tout est vert, une seule fois ; remise en brouillon, elle est bloquée |
| PR fermée ou introuvable, PR qui ne vise pas `main` depuis ce dépôt | Bloquée |
| Commit ajouté, conflit résolu ou branche réécrite depuis l'approbation | Bloquée, nouvel accord nécessaire |
| Conflit avec `main` | Bloquée ; jamais résolu par la file |
| Contrôle exigé rouge, annulé ou ignoré | Bloquée ; jamais relancé par la file |
| Contrôle rouge avant tout code du projet (image PostgreSQL refusée par le registre, par exemple) | Relancé, 3 tentatives en tout ; il doit ensuite être vert |
| Contrôle sans résultat après 3 heures | Suspendue ; reprise si le résultat arrive |
| Contient une autre PR ouverte non déclarée, ou en brouillon | Bloquée |
| Contient une ancienne version d'une autre PR ouverte | Bloquée, sauf si cette autre PR est fusionnée avant (`apres`) |
| Touche un dossier que la liste ne nomme pas | Bloquée |
| Dépend d'une PR pas encore fusionnée | Attend ; les autres continuent |
| Refus de GitHub (revue exigée, conversation non résolue…) | Raison au journal, nouvel essai à la passe suivante, puis PR écartée jusqu'à une nouvelle liste |
| Fichier réservé (voir plus bas) | Mise à jour en dernier, sortie du brouillon autorisée, puis fusion par le propriétaire |

Une mise à jour depuis `main` ne retire pas l'accord : la file refait elle-même cette fusion et exige un contenu
identique. L'empreinte jugée est aussi transmise à GitHub, qui refuse la fusion si la branche a bougé.

## Fichiers réservés au propriétaire

La file ne fusionne jamais une PR qui touche à l'un d'eux. La liste exacte est dans `scripts/merge_queue/policy.py`.

- ADR, contrats et schémas, migrations, sauf si la liste les adopte par leur nom (`adopte`) : le propriétaire a alors lu
  ces textes avant d'approuver la liste, et le journal le dit. Fusionner une migration ne monte aucune base.
- Limites : `config/compliance.yaml`, `config/control/`, `config/keys/`, `config/real/`.
- Règles de travail : `CLAUDE.md` et `.claude/` où qu'ils soient, `DEV_RULES`, `ACCEPTANCE`, `COORDINATION`, `prompts/`.
- Contrôles : `.github/`, `ops/github/`, les fichiers à la racine du dépôt ou de `ui/` (sauf README, CHANGELOG, verrous
  et `index.html`), tout `conftest.py` et tout réglage de pytest, ruff, mypy ou gitleaks, même nouveau, où qu'il soit.
- La file elle-même et ce guide.

## La liste

```
LISTE-FUSIONS v1
alea 0123456789abcdef0123456789abcdef
valable 2030-01-07T06:00Z a 2030-01-08T06:00Z
gel 2030-01-07T20:00Z a 2030-01-07T21:00Z
221 tete=<40 caractères> inclut=219
211 tete=<40 caractères> sensible=control
216 tete=<40 caractères> sensible=config,mt5 apres=211 brouillon=sortir
233 tete=<40 caractères> adopte=adr brouillon=sortir
```

- Exemple fictif. Heures en UTC. Durée de validité : 7 jours au plus. Une ligne douteuse fait refuser toute la liste, de
  même qu'un gel entièrement hors de la période de validité.
- `alea` : valeur au hasard, écrite par la commande ci-dessous. L'empreinte de la liste est publique ; sans cette
  valeur, on pourrait y retrouver les horaires en essayant toutes les heures.
- `inclut` : PR contenues dans celle-ci, fusionnées avec elle.
- `apres` : PR de la liste à fusionner avant.
- `brouillon=sortir` : la file peut cliquer à sa place sur « Ready for review ». Une PR contenue dans une autre se met
  sur sa propre ligne, avant.
- `adopte` : `adr`, `contrats` ou `migrations`, si la PR en contient. Rien d'autre ne s'adopte par la liste.
- `sensible` : tout ce que la PR touche. C'est le nom du paquet pour `src/traderia/` (`core`, `control`, `lab`…), celui
  du dossier ailleurs (`config`, `ui`, `mql5`…), `dependances` pour les verrous, `essais` pour un essai existant modifié
  ou supprimé. Seuls la documentation et les essais neufs passent sans être nommés.

La liste se prépare en lecture seule, sans recopier une empreinte à la main :

```bash
uv run python -m scripts.merge_queue propose 221 211 216 233 --ready 216 233 --adopt 233 \
  --start 2030-01-07T06:00Z --end 2030-01-08T06:00Z --freeze 2030-01-07T20:00Z 2030-01-07T21:00Z
```

Les lignes qui commencent par `#` sont à lire : PR encore en brouillon, contrôle rouge et sa nature, conflit attendu
avec une PR placée avant, texte adopté par la liste, fichier par fichier. Elle relit la liste comme le fera la file, et
affiche chaque gel avec son jour en toutes lettres. Une faute de jour à l'intérieur de la période de validité ne peut
pas être devinée : c'est cette ligne qu'il faut relire.

## Démonstration, sans aucun droit

Avant tout réglage, la file se montre depuis un poste, sans application, sans jeton et donc sans pouvoir écrire :

```powershell
$env:GITHUB_REPOSITORY = "Phataf/ai-trader"
$env:LISTE_FUSIONS = Get-Content -Raw liste.txt
uv run python -m scripts.merge_queue pass
```

Elle dit ce qu'elle ferait de chaque PR de la liste. Sans jeton, GitHub accorde 60 lectures par heure : de quoi
préparer et montrer une liste d'une dizaine de PR, une fois par heure. Créer l'application lui donne un droit
d'écriture sur le dépôt, même gelée : c'est un accord distinct, après cette démonstration. Mettre `GEL=non` en est un
autre.

## Réglages, par le propriétaire

Rien de tout cela ne touche aux protections de `main`.

1. **Ticket** : créer un ticket « Journal des fusions » dans le dépôt et noter son numéro.
2. **Application** : photo de profil → Settings → Developer settings → GitHub Apps → New GitHub App.
   - Webhook : décocher « Active ». Installation : « Only on this account ».
   - Droits du dépôt : Checks en lecture ; Actions, Contents, Issues et Pull requests en écriture. Rien d'autre, en
     particulier ni Workflows ni Administration. Actions ne sert qu'à relancer une CI interrompue par une panne.
   - Noter le « Client ID », puis « Generate a private key » : un fichier `.pem` est téléchargé.
   - Install App → « Only select repositories » → `ai-trader`.
3. **Environnement** : dans le dépôt, Settings → Environments → New environment, nom `fusions`.
   - « Deployment branches and tags » → « Selected branches and tags » → ajouter `main` seulement.
   - Secrets : `APP_PRIVATE_KEY` (contenu du fichier `.pem`) et `LISTE_FUSIONS` (la liste).
   - Variables : `APP_CLIENT_ID`, `JOURNAL` (numéro du ticket) et `GEL` avec la valeur `oui`.
   - Supprimer ensuite le fichier `.pem` téléchargé. Une clé perdue se remplace depuis l'application.
4. **Activation** : Settings → Secrets and variables → Actions → Variables → `FILE_DE_FUSION` avec la valeur `active`.

Avec `GEL=oui`, chaque passe est une lecture seule, dont le détail se lit dans l'onglet Actions, workflow `merge-queue`.
La file ne s'ouvre qu'avec `GEL=non`, écrit exactement ainsi. Actions n'affiche alors plus que « Passe terminée. » : ces
journaux sont publics et datés, ils ne doivent pas dire quand un gel commence. Le ticket donne les faits.

Ne jamais ajouter l'application à la liste de contournement (« Bypass list ») de `main-protegee` : la file ne le verrait
pas, et GitHub ne refuserait plus rien.

La clé ne se colle jamais dans une conversation, une PR ou un ticket. La liste, elle, porte les horaires des séances :
elle est rangée comme un secret pour ne pas paraître dans les journaux publics d'Actions.

## Arrêter

- **Séance prévue** : une ligne `gel` dans la liste. La file cesse d'agir 5 minutes avant. C'est le seul moyen discret :
  la valeur de `GEL` peut paraître dans les journaux publics.
- **Urgence** : `GEL` à `oui`. Une passe déjà partie peut encore finir l'action en cours, en quelques minutes au
  plus. Onglet Actions → la passe → « Cancel workflow » l'interrompt.
- **Définitivement** : supprimer l'application, ou la variable `FILE_DE_FUSION`.

## Journal

Chaque fait est écrit une fois par liste : liste reçue, PR sortie du brouillon ou fusionnée, contrôles relancés, PR
bloquée avec sa raison, arrêt de la file, bilan quand plus rien n'avance sans lui, liste terminée ou expirée. Un blocage
et le bilan mentionnent le propriétaire : GitHub le prévient selon ses réglages de notification. Le dépôt est public :
le journal ne donne ni horaire de séance ni détail au-delà des numéros de PR.

## Limites

- **Même identité.** Les sessions publient avec l'identité GitHub du propriétaire. Une session qui en aurait les droits
  pourrait fusionner sans la file, ou changer la liste. La file n'ajoute pas ce risque et ne le retire pas ; l'empreinte
  de la liste au journal rend un changement visible. Les sessions ne touchent jamais à la liste, à `GEL`, à
  `FILE_DE_FUSION`, à l'environnement, à l'application ni à sa clé.
- **PR fermée sans fusion.** Si une PR reprend les commits d'une PR fermée, la file ne le signale pas : elle ne compare
  qu'aux PR ouvertes.
- **Gel deviné.** Une PR verte de la liste qui n'est pas fusionnée laisse supposer un gel. Le journal public donne les
  numéros de la liste ; il ne donne ni le début ni la fin du gel.
- **Une CI par PR.** La file supprime les attentes et les gestes, pas la durée de la CI.
- **Changement de `.github` dans `main`.** L'application n'a pas le droit de toucher aux workflows. GitHub peut donc
  refuser la première mise à jour d'une branche antérieure à ce changement : la file le signale, et le propriétaire
  clique une fois sur « Update branch ». À vérifier pendant l'essai.
- **À vérifier aussi pendant l'essai** : la mise à jour faite par l'application lance bien les cinq contrôles, la fin de
  cette CI relance bien la file, l'application peut sortir une PR du brouillon et relancer une CI, et l'environnement
  refuse bien une autre branche que `main` avec `deployment: false`. Un droit manquant se voit au journal : la PR est
  suspendue, rien n'est contourné.
- **Droit Actions en écriture.** GitHub ne le découpe pas : il permettrait aussi de lancer ou de couper un workflow. Le
  programme n'emploie que la relance des tâches en échec.
- La file lit le dépôt sans jeton : s'il devenait privé, chaque passe s'arrêterait en erreur, sans rien fusionner.
- GitHub suspend les réveils programmés d'un dépôt public après 60 jours sans activité.
