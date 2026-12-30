# Observation périodique du compte A (boucle OBS-CODE)

La boucle enchaîne, au premier plan, des passages du lanceur à paliers relu (`ops/windows/observation-launch.ps1`,
lecture D11 du compte A), un à la fois, pendant 8 heures au plus. Chaque passage est une lecture D11 complète, qui ouvre
puis ferme sa connexion au terminal. La boucle ne lance ni `uv`, ni l'API, ni le terminal : seulement `powershell.exe`
sur le lanceur.

**Aucun lancement sans la décision écrite du propriétaire.** Ce document décrit le geste ; il ne l'autorise pas. La
décision de lancement listera ses préalables, dont la fusion des corrections avant lancement (période de 30 minutes,
borne de 480 minutes, arrêt du lanceur expiré, exclusion mutuelle des lectures, console non élevée).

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
        "ligne": "\"{executable}\"  \"{racine}\\.venv\\Scripts\\traderia.exe\" api serve"}
     ],
     "forme_sha256": "9bcb2d6f70109d5fab39c770848626068c0bef9200383e5af65142c093c1f7a3"
   }
   ```

   forme_sha256 attendue : `9bcb2d6f70109d5fab39c770848626068c0bef9200383e5af65142c093c1f7a3`

   Dans l'entrée `base`, **deux** espaces suivent `\"{executable}\"` ; dans l'entrée `venv`, un seul. Ces espaces sont
   comparés un à un. Un constat écrit avec un seul espace dans l'entrée `base` est à refaire (`H_OBS_1_FORME`).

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

4. Aucune autre lecture en cours : ni D12, ni HISTO-XM (module ou enveloppe), ni autre boucle, ni lanceur lancé
   seul. La boucle, le lanceur, D12 et HISTO-XM s'excluent (§ Arrêts et refus).

5. Aucune fenêtre PowerShell élevée ni d'un autre compte ouverte sur le poste (§ Lancement).

6. Contrôle à l'écran par le propriétaire : le terminal affiche le compte de démo A, et sa liste de comptes ne contient
   aucun compte hors démo. Sinon, ne rien lancer. **Ce contrôle reste
   obligatoire** : avant le rattachement, le programme ne compare que le dernier compte écrit dans le fichier de
   réglages du terminal. Il ne voit pas un compte présent dans la liste sans être connecté.

## Lancement

Dans une console Windows PowerShell 5.1 ordinaire, non élevée, depuis la racine du dépôt telle que `Resolve-Path` la
rend (même casse : une casse différente du chemin du venv donne un refus, sens sûr), une seule commande :

```powershell
powershell.exe -NoProfile -File .\ops\windows\observation-loop.ps1 -Dossier 'D:\Observation' `
    -Accounts 'config\demo\accounts.yaml' -Compliance 'config\compliance.yaml'
```

`-PeriodeMinutes` va de 15 à 240, 30 par défaut, la période du lecteur de l'interface (`period_minutes`) ; la session
dure 480 minutes au plus et compte `floor(480 / période)` passages au plus, soit 16 à 30 minutes. Toute autre forme
(script lancé depuis une console ouverte, `-Command`, `-EncodedCommand`, autre paramètre, paramètre en double,
dot-source) est refusée avant toute autre lecture (`LANCEMENT_NON_CONFORME`).

Une console non élevée lit la ligne de commande des processus du même compte : la sienne, celle du lanceur et celle
de ses enfants, ce qui suffit à la boucle et au lanceur (vérifié sous Windows PowerShell 5.1, console non élevée).
Elle ne lit pas celle d'un processus élevé ou d'un autre compte, y compris SYSTEM : une ligne illisible est un refus.
Avec une console non élevée, tout PowerShell élevé ou d'un autre utilisateur ouvert sur le poste (console
d'administration, terminal d'éditeur élevé) fait refuser la boucle (`POWERSHELL_ILLISIBLE`) et le lanceur
(`LECTURE_EN_COURS`). C'est une question de disponibilité, pas de sécurité : fermer ces fenêtres avant le lancement ;
rien n'est relancé.

Lancer seulement depuis une console Windows PowerShell 5.1 (`powershell.exe`), jamais depuis PowerShell 7 (`pwsh`)
ni depuis un outil démarré sous lui : sinon les lecteurs de processus ne se chargent pas et la boucle refuse de
démarrer (`EXCEPTION_BOUCLE`) ; aucun passage, rien n'est écrit.

La première ligne de la console dit le nombre de passages, la période, si la levée de la règle D11 pour l'API est
active (« oui » ou « non »), et la provenance attendue des rapports (« démo XM »). La console ne montre que des
codes, des motifs et des nombres : ni chemin, ni ligne de commande, ni contenu.

Pour arrêter : Ctrl+C. Le passage en cours n'est pas repris ; ses fichiers restent dans `en-cours`. Rien ne relance la
boucle : un nouveau lancement est une nouvelle décision.

## Ce que fait chaque passage

1. Avant un passage (sauf le premier, contrôlé au démarrage) : l'horloge ne recule pas, la table des processus est
   relue, l'empreinte du lanceur est revérifiée, les noms provisoires sont libres. Aucun passage ne commence s'il ne
   peut pas finir dans les 480 minutes de la session (début du passage plus 240 s) : la boucle s'arrête alors
   normalement (`BORNE_DE_DUREE`, code 0).
2. Le lanceur écrit dans `en-cours` : `obs-a-<début du passage>.json` (rapport), `.issue.json` (issue), `.stderr.txt`.
   La boucle attend sa sortie 240 s au plus (`OBSERVATION_PASS_BOUND_SECONDS`, la même constante, nom et valeur,
   que le lecteur de l'API ; un test croisé les tient d'accord).
3. Si le lanceur n'est pas sorti en 240 s, la boucle relit la table des processus une fois et ne retient que le
   lanceur qu'elle a démarré (son parent est la boucle, et il est né après le début du passage : aucun PID
   réutilisé), puis ses descendants nés après ce début. Elle les arrête, les plus profonds d'abord, le lanceur en
   dernier ; jamais `terminal64.exe` ni ce qui en descend. La boucle n'arrête jamais uv lui-même, comme le lanceur.
   uv sort de lui-même quand son enfant Python est arrêté ; l'arrêter laisserait cet enfant orphelin. Les
   descendants de uv nés après le départ sont arrêtés, puis le lanceur. Si uv est encore présent à la relecture, la
   boucle sort en `LANCEUR_NON_ARRETE` ; elle ne le tue pas. Après 10 s, une table relue : un processus retenu encore
   présent, ou un arrêt refusé, donne `LANCEUR_NON_ARRETE` ; sinon `LANCEUR_VIVANT`. Code 3 dans les deux cas, rien
   n'est publié, aucune relance.
4. Le rapport n'est publié que s'il est « observé », de la provenance attendue (démo XM), pour le compte de démo A,
   avec les contrôles de rattachement satisfaits ; sinon `PASSAGE_NON_PROUVE`.
5. Publication dans le dossier final, sous le nom `obs-a-<debut_utc de l'issue, à la seconde>` : le rapport d'abord,
   puis l'issue, qui marque la fin du passage. Un refus du lanceur est nommé d'après le début du passage. Rien n'est
   écrasé ; `.stderr.txt` reste dans `en-cours`.

Côté interface : un rapport publié sans son issue s'affiche « publication en cours », puis, après 240 s comptées
depuis l'heure du nom, « anomalie : issue absente ».

## Arrêts et refus

Code de sortie : 0 fin normale (`BORNE_DE_DUREE` : 480 minutes atteintes, ou plus assez de temps pour un passage), 2
refus de démarrer, 3 arrêt définitif. Un passage non prouvé, ou
un doute, arrête la boucle pour de bon : aucune relance, aucun fichier d'état.

| Motif | Sens |
| --- | --- |
| `LANCEMENT_NON_CONFORME` | ligne de commande hors de la forme ci-dessus, ou dot-source |
| `EMPREINTE_LANCEUR` | lanceur différent de la version relue, verrouillé ou disparu (au démarrage, avant un passage) |
| `H_OBS_1_ABSENT`, `_ILLISIBLE`, `_NON_VERIFIEE`, `_FORME`, `_EMPREINTE` | constat H-OBS-1 absent ou non conforme |
| `REGLAGE_INVALIDE` | réglage de levée présent mais différent de la forme exacte |
| `PARAMETRE_INVALIDE` | période hors de 15 à 240, chemin vide ou avec guillemet, provenance attendue inconnue |
| `DOSSIER_INVALIDE`, `DOSSIER_LIEN`, `DOSSIER_PLEIN` | dossier absent, dans le dépôt, lien, ou trop rempli |
| `D12_EN_COURS` | une lecture D12 tourne (module ou enveloppe) |
| `HISTO_EN_COURS` | une lecture HISTO-XM tourne (module ou enveloppe) |
| `OBSERVATION_EN_COURS` | une autre observation tourne : lanceur lancé seul, ou seconde boucle |
| `POWERSHELL_ILLISIBLE`, `LANCEUR_ENFANT_ILLISIBLE` | ligne d'un PowerShell (powershell, pwsh, ISE) illisible |
| `PROCESSUS_ILLISIBLE`, `AUTRE_PROCESSUS_PYTHON` | processus Python du projet illisible ou autre que l'API |
| `LEVEE_ABSENTE` | l'API tourne et la levée n'est pas active |
| `API_NON_CONFORME`, `API_EN_SURNOMBRE` | l'API tourne sous une autre forme, ou en plus d'un exemplaire |
| `HORLOGE_RECULE`, `FIN_RECULE` | l'horloge du poste, ou le début d'un passage, recule |
| `NOM_PROVISOIRE_PRIS`, `NOM_FINAL_PRIS` | un fichier porte déjà le nom ; rien n'est écrasé |
| `LANCEUR_VIVANT` | le lanceur n'est pas sorti en 240 s ; ses processus retenus sont arrêtés ; rien n'est publié |
| `LANCEUR_NON_ARRETE` | idem, mais un processus retenu reste présent ou un arrêt a échoué |
| `ISSUE_ABSENTE`, `ISSUE_ILLISIBLE`, `RAPPORT_ILLISIBLE` | issue ou rapport absent, mal formé ou mal encodé |
| `CODE_INCOHERENT` | code de sortie du lanceur et issue en désaccord |
| `MONTANT_DANS_LE_RAPPORT` | le rapport porte un montant : il n'est jamais publié |
| `PASSAGE_REFUSE`, `PASSAGE_INTERROMPU`, `PASSAGE_NON_PROUVE` | passage refusé, interrompu, ou non prouvé (§ 4) |
| `DEPLACEMENT_ECHOUE`, `EXCEPTION_BOUCLE` | publication impossible, erreur imprévue |

Course connue : le contrôle préalable de la boucle passe, puis le lanceur trouve un processus et refuse ; l'issue
« refusé » porte `AUTRE_PROCESSUS_PYTHON` (autre Python du projet) ou `LECTURE_EN_COURS` (PowerShell, autre que lui
et que la boucle, qui nomme une autre lecture, ou illisible), et la boucle s'arrête (`PASSAGE_REFUSE`). Lancé seul, le
lanceur applique les mêmes refus ; son parent n'est toléré que s'il est la boucle ou une console qui ne nomme aucune
lecture.

Verrou des lectures MT5 : le processus Python du lanceur (`traderia.mt5.observation_launch`) prend le verrou exclusif
nommé `Local\TraderIA-MT5-Read` juste après l'analyse de ses arguments, avant la configuration, la table des processus
et le paquet ; il le rend en dernier, après `shutdown`, dans tous les cas. La lecture D12 prend le même verrou, et
HISTO-XM le prendra. Dans une même session Windows, deux démarrages à la même seconde ne lisent donc jamais ensemble.
Portée : le verrou est limité à une session Windows (espace `Local\`). Deux sessions distinctes (autre utilisateur,
bureau à distance) ne sont pas exclues, et rien ne le détecte : ne lancez les lectures MT5 que depuis une seule session.

Un démarrage refusé par le verrou rend un rapport « refus », palier `null`, avec le motif `READ_LOCK_HELD` (verrou tenu)
ou `READ_LOCK_UNAVAILABLE` (verrou inutilisable : session 0, nom pris par un autre objet, hors Windows) ; il sort en
code 1 sans rien lire, et la boucle classe ce passage `PASSAGE_NON_PROUVE` et s'arrête. Un détenteur mort laisse le
verrou libre ; repris abandonné, il donne une ligne WARNING `read_lock_abandoned`, qui ne constate rien sur le
détenteur.

Le service XM tiendra ce verrou toute sa vie, et réservera en plus son terminal. Tant qu'il tourne, aucune lecture ne
démarre, et une boucle d'observation déjà lancée s'arrête à son passage suivant.

Encodage : le lanceur et la boucle sont enregistrés en UTF-8 avec BOM et CRLF. Un lanceur sans BOM serait lu en ANSI
par PowerShell 5.1 et écrirait une issue abîmée (« terminÃ© ») : la boucle la refuse (`ISSUE_ILLISIBLE`). C'est aussi
pourquoi toute modification du lanceur change son empreinte et refuse le démarrage.

## Ce qui reste ouvert

- H-OBS-1 n'est pas vérifiée (`xm-facts.md`) : sans constat, la boucle refuse de démarrer.
- La boucle ne lit que le compte A. Pour B et C, seul existe le script d'une première lecture unique,
  `ops/windows/account-observation-launch.ps1` ([`cli-administration.md`](cli-administration.md)). La boucle, D12,
  HISTO-XM et le lanceur de A le tiennent pour une autre lecture, dès son attente de 60 secondes, s'il est lancé sous
  la forme `powershell.exe -NoProfile -File` de sa notice. Deux terminaux en marche ensemble n'ont jamais été essayés.
