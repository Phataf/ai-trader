# Checklist opérateur : lecture unique HISTO-XM sur le compte de démo A (historique de barres EURUSD)

Statut : **préparation**. Rien ici n'autorise une lecture. L'exécution unique de HISTO-XM demande la confirmation
écrite du propriétaire, qui cite la fiche finale, le SHA exact du code fusionné et les deux champs de l'écart du serveur
avec la ligne de `xm-facts.md` d'où ils viennent. Un refus de préparation ne consomme pas l'exécution ; une tentative
effective (dès l'appel à `initialize`) la consomme, même en échec : on ne relance jamais sans un nouvel accord.

Le propriétaire fait chaque étape lui-même, devant le poste. **Une case non cochée arrête tout.**

HISTO-XM lit une fois l'historique de barres d'EURUSD que le terminal sait rendre : M15 (requise) puis M1 (facultative),
99 999 barres au plus par unité, et l'écrit hors du dépôt. Elle ne lit ni positions, ni ordres, ni historique de
transactions, et ne rapporte aucun montant du compte. Aucun ordre, aucun `order_check`, aucun accès au coffre, aucun mot
de passe.

## A. Avant le jour du lancement

- [ ] D12 a été exécutée sur le compte A et son constat est dans `xm-facts.md` : la ligne donne l'écart du serveur, en
      secondes entières, et la date de sa mesure.
- [ ] Confirmation écrite du propriétaire, datée : fiche finale, SHA exact, écart et date de sa mesure recopiés.
- [ ] Le code de HISTO-XM est fusionné dans `main`, et le SHA du dépôt local est celui de la confirmation.
- [ ] Le nom du symbole négociable sur A est connu et c'est celui que lit le code (`SYMBOL`). Sinon, la lecture
      attend une PR testée qui le change.
- [ ] L'importeur est complet dans `main` : garde de la base horaire, et fichiers compagnons des heures brutes du
      serveur selon leur décision d'architecture. Sinon, la lecture attend.

## B. Le dépôt et le dossier de sortie

- [ ] Arbre propre : `git status` ne montre rien.
- [ ] Empreintes égales à celles de la confirmation. Le code ne les recalcule pas : c'est ce contrôle qui les vérifie.

      ```powershell
      Get-FileHash ops\windows\histo-launch.ps1, src\traderia\mt5\histo_launch.py
      ```

- [ ] `config/demo/accounts.yaml` existe, n'est **pas** suivi par git, et ne décrit **que** `xm-demo-a`. Une autre
      entrée donne un refus (`ACCOUNTS_NOT_ONLY_A`). C'est le fichier de l'arbre où HISTO-XM s'exécute ; la
      première lecture de B ou de C a le sien, dans un autre arbre, qui décrit A et B. La page de séance donne le
      chemin exact des deux.
- [ ] Le dossier du jour, `C:\TraderIA\histo\<date UTC>`, n'existe pas. HISTO-XM le crée elle-même et n'écrase rien.

## C. Le terminal A

Les mêmes points que pour D12 (`d12-lecture-unique.md`, partie C). En plus :

- [ ] « Max bars in chart » n'est **pas** modifié. Le terminal peut rendre moins de barres que demandé : c'est noté, et
      jamais relancé.
- [ ] Un graphique EURUSD M15 a été ouvert et défilé jusqu'à fin 2022, puis un graphique M1 de même : le terminal
      charge ainsi l'historique avant l'appel. Aucun réglage n'est modifié ; les graphiques sont refermés avant
      le lancement.

## D. Rien d'autre ne tourne

- [ ] L'API locale est **arrêtée**, et aucun autre Python du projet ne tourne (`AUTRE_PROCESSUS_PYTHON`).
- [ ] Ni la boucle d'observation, ni un lanceur d'observation, ni D12. Un verrou commun interdit en plus deux lectures
      à la même seconde (`READ_LOCK_HELD`).
- [ ] La console PowerShell est ouverte **sans élévation**, sous le même compte Windows que le terminal. Une console
      d'administrateur est refusée.
- [ ] Aucune autre fenêtre PowerShell élevée n'est ouverte : sa ligne de commande serait illisible, et HISTO-XM refuse
      dans ce cas (`OBSERVATION_EN_COURS` avant le lancement, `POWERSHELL_UNREADABLE` ensuite).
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
- L'enveloppe vérifie, attend 60 s, vérifie de nouveau, puis lance le module ; elle l'interrompt au-delà de 120 s,
  sans jamais arrêter `terminal64.exe`. Elle ne relance rien.
- Débit : l'attente d'un jeton du limiteur est admise jusqu'à 1,0 s **avant** chaque appel de barres, jamais après ;
  au-delà, refus nommé (`HISTORY_RATE_EXCEEDED`), sans attente ni appel. Aucun appel n'est relancé.
- Codes de sortie de l'enveloppe : 0 terminé, 1 interrompu, 2 refusé. **Un code 0 dit seulement que le module a rendu
  la main** : le résultat se lit dans le rapport.

## F. Lire le rapport

- **Lire `result` d'abord** : « publié » ou « refus ». Un refus nomme son palier et ses motifs, et n'est jamais
  importable : le manifeste, écrit en dernier, manque.
- `mt5_called: false` : refus de préparation, l'exécution n'est pas consommée. `mt5_called: true` : tentative
  effective, consommée.
- `files` donne, par unité, le nombre demandé (`requested`), le nombre rendu (`returned`), la première et la dernière
  barre. HISTO-XM ne juge pas la profondeur : le parcours du laboratoire le fait.
- `not_read` nomme M1 si le terminal n'en a rien rendu. M15 absente refuse tout.
- Les heures sont celles **du serveur**, brutes. Rien n'est converti en UTC avant l'import.
- Le rapport ne contient aucun prix, aucun montant, aucun numéro de compte ni serveur. S'il en contenait un, arrêter et
  le signaler : c'est un défaut.

## G. Après la lecture

- Le dossier ne contient que `manifest.json` et les fichiers listés. Il reste hors du dépôt, tel quel : ni retouche, ni
  copie dans git.
- L'import (`import_histo_xm`) convertit les heures et refuse si la base horaire n'est pas prouvée.
- La colonne `spread` des barres n'est pas une mesure de spread : aucune statistique de coût ne s'en déduit.
- Un dossier sans manifeste (interruption, disque plein) reste en place et n'est jamais complété à la main.
- On ne relance jamais HISTO-XM : une nouvelle lecture demande une nouvelle fiche et un nouvel accord.
