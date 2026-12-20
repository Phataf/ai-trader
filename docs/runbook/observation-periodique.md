# Observation périodique du compte A (boucle OBS-CODE)

La boucle enchaîne, au premier plan, des passages du lanceur à paliers relu (`ops/windows/observation-launch.ps1`,
lecture D11 du compte A), un à la fois, pendant 8 heures au plus. Chaque passage est une lecture D11 complète, qui ouvre
puis ferme sa connexion au terminal. La boucle ne lance ni `uv`, ni l'API, ni le terminal : seulement `powershell.exe`
sur le lanceur.

**Aucun lancement sans la décision écrite du propriétaire.** Ce document décrit le geste ; il ne l'autorise pas. La
décision de lancement listera ses préalables, dont le correctif de la borne de 240 s côté API (chantier 4).

## Ce qu'il faut avant le lancement

1. Le constat H-OBS-1, `config/ops/h-obs-1.local.json`, écrit par le propriétaire après le relevé des processus de
   `traderia api serve`, hors MT5 (geste préparé par la coordination). Il est exigé dans tous les modes, même sans
   levée. La boucle ne l'écrit jamais. Format exact, sans aucun chemin personnel :

   ```json
   {
     "hypothese": "H-OBS-1",
     "statut": "vérifiée",
     "forme": [
       {"role": "venv", "image": "python.exe", "executable": "{racine}\\.venv\\Scripts\\python.exe", "parent": "",
        "ligne": "\"{executable}\" \"{racine}\\.venv\\Scripts\\traderia.exe\" api serve"},
       {"role": "base", "image": "python.exe", "executable": "{hors-racine}", "parent": "venv",
        "ligne": "\"{executable}\" \"{racine}\\.venv\\Scripts\\traderia.exe\" api serve"}
     ],
     "forme_sha256": "b869d2c5e89c2e13b93ca6c04ec572d66ce2ec6bef9733d2a226831fe43870db"
   }
   ```

   forme_sha256 attendue : `b869d2c5e89c2e13b93ca6c04ec572d66ce2ec6bef9733d2a226831fe43870db`

   Calcul à la main : une ligne par entrée de `forme`, dans l'ordre ; dans chaque ligne, les champs `role`, `image`,
   `executable`, `parent`, `ligne`, dans cet ordre, séparés par une tabulation ; les lignes jointes par un seul saut de
   ligne `\n`, sans saut final ; texte en UTF-8 sans BOM ; SHA-256 en hexadécimal minuscule. Le parent vide de
   l'entrée `venv` laisse deux tabulations de suite. Gabarits : `{racine}` (racine du dépôt, sans barre finale),
   `{executable}` (chemin de l'exécutable lu), `{hors-racine}` (exécutable lisible hors de la racine). Aucun nom
   d'utilisateur ni chemin sous le profil n'entre dans le constat : un constat qui recopie un chemin réel est refusé
   (`H_OBS_1_FORME`).

   Si le relevé contredit la forme : le constat ne doit pas être écrit « vérifiée ». Corriger la forme donne une
   nouvelle version du lanceur, une nouvelle empreinte et une nouvelle relecture.

2. Facultatif : la levée de la règle D11 pour l'API, `config/ops/observation-loop.local.json`, exactement
   `{"lever_regle_d11_pour_api": true}`. Absent : aucune levée, et tout processus Python du projet refuse le passage,
   comme pour D11. Présent mais différent (vide, `false`, autre clé, clé en double, autre type) : refus de démarrer.
   La boucle ne l'écrit jamais. Les deux fichiers sont ignorés par git.

3. Un dossier d'observation hors du dépôt, sans lien symbolique ni jonction, avec son sous-dossier `en-cours`, par
   exemple `D:\Observation\en-cours`. Le dossier final doit garder assez de place sous la limite de 5 000 entrées du
   lecteur : entrées présentes + 2 par passage possible. Sinon, archiver d'abord avec l'outil du chantier 5 (dossier
   `archives`) ; la boucle n'archive, ne supprime et ne déplace rien d'autre que ses propres publications.

4. Aucune lecture D12 en cours (module ou enveloppe) : la boucle et D12 s'excluent.

## Lancement

Dans une console PowerShell élevée, depuis la racine du dépôt telle que `Resolve-Path` la rend (même casse : une
casse différente du chemin du venv donne un refus, sens sûr), une seule commande :

```powershell
powershell.exe -NoProfile -File .\ops\windows\observation-loop.ps1 -Dossier 'D:\Observation' `
    -Accounts 'config\demo\accounts.yaml' -Compliance 'config\compliance.yaml' -PeriodeMinutes 60
```

`-PeriodeMinutes` va de 15 à 240 (60 par défaut) ; la session compte `floor(480 / période)` passages au plus. La
console élevée permet de lire la ligne de commande de chaque processus : une ligne illisible est un refus. Toute autre
forme (script lancé depuis une console ouverte, `-Command`, `-EncodedCommand`, autre paramètre, paramètre en double,
dot-source) est refusée avant toute autre lecture (`LANCEMENT_NON_CONFORME`).

Lancer seulement depuis une console Windows PowerShell 5.1 (`powershell.exe`), jamais depuis PowerShell 7 (`pwsh`)
ni depuis un outil démarré sous lui : sinon les lecteurs de processus ne se chargent pas et la boucle refuse de
démarrer (`EXCEPTION_BOUCLE`) ; aucun passage, rien n'est écrit.

La première ligne de la console dit le nombre de passages, la période, et si la levée de la règle D11 pour l'API est
active (« oui » ou « non »). La console ne montre que des codes, des motifs et des nombres : ni chemin, ni ligne de
commande, ni contenu.

Pour arrêter : Ctrl+C. Le passage en cours n'est pas repris ; ses fichiers restent dans `en-cours`. Rien ne relance la
boucle : un nouveau lancement est une nouvelle décision.

## Ce que fait chaque passage

1. Avant un passage (sauf le premier, contrôlé au démarrage) : l'horloge ne recule pas, la table des processus est
   relue, l'empreinte du lanceur est revérifiée, les noms provisoires sont libres.
2. Le lanceur écrit dans `en-cours` : `obs-a-<début du passage>.json` (rapport), `.issue.json` (issue), `.stderr.txt`.
   La boucle attend sa sortie 240 s au plus (`OBSERVATION_PASS_BOUND_SECONDS`).
3. Publication dans le dossier final, sous le nom `obs-a-<debut_utc de l'issue, à la seconde>` : le rapport d'abord,
   puis l'issue, qui marque la fin du passage. Un refus du lanceur est nommé d'après le début du passage. Rien n'est
   écrasé ; `.stderr.txt` reste dans `en-cours`.

Côté interface : un rapport publié sans son issue s'affiche « publication en cours », puis, après 240 s comptées
depuis l'heure du nom, « anomalie : issue absente ».

## Arrêts et refus

Code de sortie : 0 fin normale (`BORNE_DE_DUREE`), 2 refus de démarrer, 3 arrêt définitif. Un passage non prouvé, ou
un doute, arrête la boucle pour de bon : aucune relance, aucun fichier d'état.

| Motif | Sens |
| --- | --- |
| `LANCEMENT_NON_CONFORME` | ligne de commande hors de la forme ci-dessus, ou dot-source |
| `EMPREINTE_LANCEUR` | lanceur différent de la version relue (au démarrage ou avant un passage) |
| `H_OBS_1_ABSENT`, `_ILLISIBLE`, `_NON_VERIFIEE`, `_FORME`, `_EMPREINTE` | constat H-OBS-1 absent ou non conforme |
| `REGLAGE_INVALIDE` | réglage de levée présent mais différent de la forme exacte |
| `PARAMETRE_INVALIDE` | période hors de 15 à 240, chemin vide ou avec guillemet |
| `DOSSIER_INVALIDE`, `DOSSIER_LIEN`, `DOSSIER_PLEIN` | dossier absent, dans le dépôt, lien, ou trop rempli |
| `D12_EN_COURS` | une lecture D12 tourne (module ou enveloppe) |
| `POWERSHELL_ILLISIBLE`, `LANCEUR_ENFANT_ILLISIBLE` | ligne d'un PowerShell illisible |
| `PROCESSUS_ILLISIBLE`, `AUTRE_PROCESSUS_PYTHON` | processus Python du projet illisible ou autre que l'API |
| `LEVEE_ABSENTE` | l'API tourne et la levée n'est pas active |
| `API_NON_CONFORME`, `API_EN_SURNOMBRE` | l'API tourne sous une autre forme, ou en plus d'un exemplaire |
| `HORLOGE_RECULE`, `FIN_RECULE` | l'horloge du poste, ou le début d'un passage, recule |
| `NOM_PROVISOIRE_PRIS`, `NOM_FINAL_PRIS` | un fichier porte déjà le nom ; rien n'est écrasé |
| `LANCEUR_VIVANT` | le lanceur n'est pas sorti en 240 s ; rien n'est publié |
| `ISSUE_ABSENTE`, `ISSUE_ILLISIBLE`, `RAPPORT_ILLISIBLE` | issue ou rapport absent, mal formé ou mal encodé |
| `CODE_INCOHERENT` | code de sortie du lanceur et issue en désaccord |
| `MONTANT_DANS_LE_RAPPORT` | le rapport porte un montant : il n'est jamais publié |
| `PASSAGE_REFUSE`, `PASSAGE_INTERROMPU`, `PASSAGE_NON_PROUVE` | passage refusé, interrompu, ou non « observé » |
| `DEPLACEMENT_ECHOUE`, `EXCEPTION_BOUCLE` | publication impossible, erreur imprévue |

Course connue : le contrôle préalable de la boucle passe, puis le lanceur trouve un processus et refuse ; l'issue
« refusé » porte `AUTRE_PROCESSUS_PYTHON`, et la boucle s'arrête (`PASSAGE_REFUSE`).

Encodage : le lanceur et la boucle sont enregistrés en UTF-8 avec BOM et CRLF. Un lanceur sans BOM serait lu en ANSI
par PowerShell 5.1 et écrirait une issue abîmée (« terminÃ© ») : la boucle la refuse (`ISSUE_ILLISIBLE`). C'est aussi
pourquoi toute modification du lanceur change son empreinte et refuse le démarrage.

## Ce qui reste ouvert

- H-OBS-1 n'est pas vérifiée (`xm-facts.md`) : sans constat, la boucle refuse de démarrer.
- La borne d'attente d'un passage est de 240 s ici ; le lecteur de l'API la reprendra par le même nom de constante,
  avec un test croisé (chantier 4).
- Extension aux comptes B et C : chantier 5, après la fusion de la boucle.
