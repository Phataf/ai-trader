# Checklist opérateur : lecture unique HISTO-XM sur le compte de démo A (historique de barres EURUSD#)

Statut : **préparation**. Rien ici n'autorise une lecture. L'exécution unique de HISTO-XM demande la confirmation
écrite du propriétaire, qui cite la fiche finale, le SHA exact du code fusionné et les deux champs de l'écart du serveur
avec la ligne de `xm-facts.md` d'où ils viennent. Un refus de préparation ne consomme pas l'exécution ; une tentative
effective (dès l'appel à `initialize`) la consomme, même en échec : on ne relance jamais sans un nouvel accord. Dans
le doute, elle est tenue pour consommée (§ F).

Le propriétaire fait chaque étape lui-même, devant le poste. **Une case non cochée arrête tout.**

HISTO-XM lit une fois l'historique de barres d'`EURUSD#` que le terminal sait rendre : M15 (requise) puis M1
(facultative), 99 999 barres au plus par unité, et l'écrit hors du dépôt. Elle ne lit ni positions, ni ordres, ni
historique de transactions, et ne rapporte aucun montant du compte. Aucun ordre, aucun `order_check`, aucun accès au
coffre, aucun mot de passe.

**Jours et heures.** La lecture se fait en séance normale, à l'heure du serveur : du lundi au jeudi de 00:30 à 23:40, le
vendredi de 00:30 à 19:55, jamais les 24, 25 et 31 décembre ni le 1er janvier. En dehors, HISTO-XM refuse
(`OUTSIDE_NORMAL_SESSION`) sans rien toucher. Jour visé : le **23/12/2026** ; réserves : les **28, 29 et 30/12**. Après
le 30/12, l'historique que rend le terminal ne remonte plus assez loin.

**Moment.** Lancer **5 à 10 minutes après un quart d'heure rond**, à une heure active, par exemple de 08:00 à 16:00 UTC.
La dernière barre lue est alors complète, et sa fraîcheur se vérifie.

## A. Avant le jour du lancement

- [ ] D12 a été exécutée sur le compte A et son constat est dans `xm-facts.md` : la ligne donne l'écart du serveur, en
      secondes entières, et la date de sa mesure.
- [ ] Confirmation écrite du propriétaire, datée : fiche finale, SHA exact, écart et date de sa mesure recopiés.
- [ ] Le code de HISTO-XM est fusionné dans `main`, et le SHA du dépôt local est celui de la confirmation.
- [ ] Le nom négociable sur A est celui que déclare `config/demo/symbols.yaml` pour `xm-demo-a` : `EURUSD#`. Sinon, la
      lecture attend une PR testée qui change ce fichier. Un terminal qui rend un autre nom donne un refus
      (`SYMBOL_NAME_MISMATCH`), exécution consommée.
- [ ] L'importeur est complet dans `main` : garde de la base horaire, et fichiers compagnons des heures brutes du
      serveur selon leur décision d'architecture. Sinon, la lecture attend.

## B. Le dépôt et le dossier de sortie

- [ ] Arbre propre : `git status` ne montre rien.
- [ ] Empreintes égales à celles de la confirmation. Le code ne les recalcule pas : c'est ce contrôle qui les vérifie.

      ```powershell
      Get-FileHash ops\windows\histo-launch.ps1, src\traderia\mt5\histo_launch.py, `
          config\demo\symbols.yaml, src\traderia\config\symbols.py
      ```

- [ ] `config/demo/accounts.yaml` existe, n'est **pas** suivi par git, et ne décrit **que** `xm-demo-a`. Une autre
      entrée donne un refus (`ACCOUNTS_NOT_ONLY_A`). C'est le fichier de l'arbre où HISTO-XM s'exécute ; la
      première lecture de B ou de C a le sien, dans un autre arbre, qui décrit A et B. La page de séance donne le
      chemin exact des deux.
- [ ] Le dossier du jour, `C:\TraderIA\histo\<date UTC>`, n'existe pas. HISTO-XM le crée elle-même et n'écrase rien.

## C. Le terminal A

- [ ] **Avant tout le reste** : une seule fenêtre MetaTrader est ouverte sur le poste ; « Fichier > Ouvrir le dossier des
      données » mène à `C:\TraderIA\terminals\xm-demo-a` ; le terminal affiche le compte de démo A attendu, et la liste
      des comptes du Navigateur ne contient que lui. Un point faux, ou un doute : **arrêt**, rien n'est lancé.

Puis :

- [ ] Terminal portable de A ouvert par le propriétaire, compte A connecté, compte de type démo.
- [ ] **Algo Trading coupé** ; **« Désactiver le trading automatique via l'API Python externe » coché**, même grisé.
- [ ] Aucun EA, script ni indicateur tiers sur un graphique ; aucune fenêtre modale ; gardien MQL5 chargé nulle part.
- [ ] Ports 22345 et 22346 fermés.
- [ ] **Le nom `EURUSD#` est vu à l'écran**, visible dans l'« Observation du marché » de A, **avant la confirmation** du
      propriétaire. HISTO-XM ne l'y ajoute jamais (`symbol_select` interdit).
- [ ] « Max bars in chart » n'est **pas** modifié. Le terminal peut rendre moins de barres que demandé : c'est noté, et
      jamais relancé.
- [ ] Un graphique `EURUSD#` M15 a été ouvert et défilé jusqu'au bout à gauche, puis un graphique M1 de même : le
      terminal charge ainsi l'historique avant l'appel. Aucun réglage n'est modifié.
- [ ] La première bougie M15 est datée du **29/12/2022 ou d'avant**, et aucune semaine ne manque en défilant. Une date
      plus tardive a trois causes possibles : historique court, historique pas encore chargé, ou réglage inférieur à
      100 000. Attendre, défiler de nouveau, puis **lire** « Max bars in chart » sans le changer. Si la date reste la
      même : arrêt, et décision du propriétaire.
- [ ] Le graphique M15 va jusqu'à la bougie en cours.
- [ ] Les dernières bougies M1 d'`EURUSD` et d'`EURUSD#`, comparées côte à côte, portent les mêmes heures : l'écart du
      serveur a été mesuré par D12 sur `EURUSD`. Une différence arrête tout.
- [ ] Les graphiques sont refermés avant le lancement.

### L'horloge du poste

- [ ] L'heure du poste a été comparée à une autre horloge à l'heure (téléphone, radio) et l'écart est noté, en secondes.
      **Au-delà de 30 secondes, on ne lance pas.** Personne ne règle l'horloge pendant la séance.

## D. Rien d'autre ne tourne

- [ ] L'API locale est **arrêtée**, et aucun autre Python du projet ne tourne (`AUTRE_PROCESSUS_PYTHON`).
- [ ] Ni la boucle d'observation, ni un lanceur d'observation, ni D12. Un verrou commun interdit en plus deux lectures
      à la même seconde (`READ_LOCK_HELD`).
- [ ] La console PowerShell est ouverte **sans élévation**, sous le même compte Windows que le terminal. Une console
      d'administrateur est refusée.
- [ ] Aucune autre fenêtre PowerShell élevée n'est ouverte : sa ligne de commande serait illisible, et HISTO-XM refuse
      dans ce cas (`OBSERVATION_EN_COURS` avant le lancement, `POWERSHELL_UNREADABLE` ensuite).
- [ ] À partir du lancement, **ne rien toucher au terminal A** jusqu'au retour de la console : ni compte, ni graphique,
      ni réglage. Le compte est contrôlé juste avant les barres, pas après : un changement ne se verrait pas.
- À savoir : le contrôle des processus tourne aussi **juste après `initialize`**. Un conflit qui apparaît à ce moment
  **consomme l'exécution sans rien lire**.

## E. Lancement, une seule fois

Depuis la racine du dépôt, dans une console PowerShell ordinaire :

```powershell
powershell.exe -NoProfile -File .\ops\windows\histo-launch.ps1 -Accounts 'config\demo\accounts.yaml' `
    -Compliance 'config\compliance.yaml' -Rapport '<dossier de rapports hors du dépôt>\histo-a.json' `
    -EcartSecondes <écart en secondes> -EcartMesureLe <AAAA-MM-JJTHH:MM:SSZ>
```

- C'est la **seule forme admise**. Toute autre est refusée : « lancement non conforme », code 2, aucun fichier écrit.
- Le rapport, son issue (`.issue.json`) et sa sortie d'erreur (`.stderr.txt`) ne doivent pas exister.
- L'écart admis est un multiple de 900 secondes, de 50 400 au plus dans un sens ou dans l'autre (`OFFSET_INVALID`
  sinon).
- L'enveloppe vérifie, attend 60 s, vérifie de nouveau, puis lance le module ; elle l'interrompt au-delà de 120 s,
  sans jamais arrêter `terminal64.exe`. Elle ne relance rien.
- Débit : l'attente d'un jeton du limiteur est admise jusqu'à 1,0 s **avant** chaque appel de barres, jamais après ;
  au-delà, refus nommé (`HISTORY_RATE_EXCEEDED`), sans attente ni appel. Aucun appel n'est relancé.
- **Se fier à la phrase affichée, pas au code de sortie de l'enveloppe** :
  - 0 : le module a rendu la main, publié ou refusé. La phrase « HISTO-XM terminée, code de sortie … » donne le code
    du module : 0 publié, 1 refus ou panne. Le résultat se lit dans le rapport ;
  - 1 : interrompue après 120 s, **ou** erreur avant le lancement, par exemple « Fichier déjà présent, rien n'est
    écrasé ni lancé » ;
  - 2 : refusée, rien n'est lancé.

## F. Lire le rapport

- **Lire `result` d'abord** : « publié » ou « refus ». Un refus nomme son palier et ses motifs, et n'est jamais
  importable : le manifeste, écrit en dernier, manque.
- `mt5_called: false` : refus de préparation, l'exécution n'est pas consommée. `mt5_called: true` : tentative
  effective, consommée.
- **En cas de doute.** Le module n'écrit son rapport qu'à la toute fin : une lecture interrompue laisse un rapport
  vide, où `mt5_called` manque. Rapport absent, vide ou illisible, ou issue « interrompu » : la lecture est tenue
  pour consommée jusqu'à ce que la coordination ait lu les fichiers, et on ne relance pas. Si les fichiers prouvent
  que MT5 n'a pas été appelé, une nouvelle tentative demande quand même un nouvel accord écrit du propriétaire. S'ils
  ne prouvent rien, la lecture est consommée.
- Issue « refusé » : rien n'a été lancé, rien n'est consommé. Même alors, un nouvel essai demande un nouvel accord et
  un autre nom de rapport ; on n'efface rien.
- `characteristics` recopie 25 caractéristiques d'`EURUSD#` telles que le terminal les rend (volumes, swaps, modes,
  valeur du tick, marges par lot), avec l'heure du relevé (`characteristics_window_ms`). `null` veut dire « illisible »,
  jamais zéro. Un refus survenu après le contrôle du nom les garde aussi.
- L'heure de la dernière cotation d'`EURUSD#` est dans `manifest.json`, pas dans le rapport : `quote_time_server`, en
  secondes, à l'heure du serveur, et `quote_window_ms`, l'heure UTC du poste avant et après l'appel. `null` veut dire
  « illisible » : la lecture est publiée quand même. Après un refus, il n'y a pas de manifeste, donc pas d'heure de
  cotation.
- `files` donne, par unité, le nombre demandé (`requested`), le nombre rendu (`returned`), la première et la dernière
  barre. HISTO-XM ne juge pas la profondeur : le parcours du laboratoire le fait.
- `not_read` nomme M1 si le terminal n'en a rien rendu. M15 absente refuse tout.
- Les heures sont celles **du serveur**, brutes. Rien n'est converti en UTC avant l'import.
- Le rapport ne contient aucun prix, aucun montant du compte, aucun numéro de compte ni serveur. S'il en contenait un,
  arrêter et le signaler : c'est un défaut.

## G. Après la lecture

- Le dossier ne contient que `manifest.json` et les fichiers listés. Il reste hors du dépôt, tel quel : ni retouche, ni
  copie dans git.
- **L'import passe les contrôles C1 à C7** (adaptateur 1.3.0 au moins), dont la fraîcheur de la dernière barre et
  l'heure de cotation : en cas de refus, rien n'entre au catalogue et les fichiers restent sur le disque. Ne pas ouvrir
  les CSV dans un tableur : un enregistrement change leur empreinte, et l'import les refuse.
- L'import (`import_histo_xm`) convertit les heures et refuse si la base horaire déclarée (New York + 7 h ou Europe de
  l'Est, règle H1 2.0.0) n'est pas prouvée par les ouvertures, les clôtures et l'activité, ou si le symbole n'est pas
  exactement celui déclaré pour le compte. Le contrôle à blanc du vrai jeu demande un accord distinct du propriétaire.
- Une période peut rester hors du laboratoire : `--before` (voir `cli-administration.md`). Le dossier ne change pas ;
  il contient toujours ces barres, et aucun autre importeur ne doit le lire.
- **Coupure à employer pour le vrai jeu** : `--before 2026-06-24T00:00:00Z`, début de la période scellée, au contrôle à
  blanc comme à l'import réel. Le contrôle à blanc doit montrer : « Barres tenues à l'écart : N. » avec N supérieur à
  zéro, cette date de coupure exacte dans les notes, et une période qui finit au plus tard le 2026-06-24 à 00:00 UTC.
  L'import réel redonne les mêmes nombres. Un seul écart arrête l'opération : ne pas importer, ou ne pas employer le
  jeu, et le signaler.
- La colonne `spread` des barres n'est pas une mesure de spread : aucune statistique de coût ne s'en déduit.
- Un dossier sans manifeste (interruption, disque plein) reste en place et n'est jamais complété à la main.
- On ne relance jamais HISTO-XM : une nouvelle lecture demande une nouvelle fiche et un nouvel accord.
