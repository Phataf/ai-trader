# Checklist opérateur : lecture unique D12 sur le compte de démo A (caractéristiques d'EURUSD et heures du serveur)

Statut : **préparation**. Rien ici n'autorise une lecture. L'exécution unique de D12 demande la confirmation écrite
du propriétaire, qui porte sur la fiche finale de D12 et sur le SHA exact du code fusionné. Un refus de préparation ne
consomme pas l'exécution ; une tentative effective (dès l'appel à `initialize`) la consomme, même en échec : on ne
relance jamais sans un nouvel accord.

Le propriétaire fait chaque étape lui-même, devant le poste. **Une case non cochée arrête tout.**

D12 lit en mémoire les cotations d'EURUSD (cinq derniers ticks, trois barres D1 et trois barres H1) et n'en écrit
aucun prix : seules leurs heures sortent. Elle ne lit ni positions, ni ordres, ni historique, et ne rapporte aucun
montant. Aucun ordre, aucun `order_check`, aucun accès au coffre, aucun mot de passe.

## A. Avant le jour du lancement

- [ ] Confirmation écrite du propriétaire, datée, sur la fiche finale de D12 et le SHA exact.
- [ ] Le code de D12 est fusionné dans `main`, et le SHA du dépôt local est celui de la confirmation.
- [ ] Créneau : un jour de semaine, marché ouvert, **hors des 24, 25, 26 et 31 décembre et du 1er janvier**. Un
      lancement marché fermé ne mesure ni l'écart d'horloge ni le jour du serveur.

## B. Le dépôt, avant le lancement

- [ ] Arbre propre : `git status` ne montre rien.
- [ ] Empreintes des trois fichiers de D12 égales à celles de la fiche finale :

      ```powershell
      Get-FileHash ops\windows\d12-launch.ps1, src\traderia\mt5\d12_launch.py, src\traderia\mt5\process_lines.py
      ```

      Le code ne recalcule pas ces empreintes : c'est ce contrôle qui les vérifie.
- [ ] `config/demo/accounts.yaml` existe, n'est **pas** suivi par git, et ne décrit **que** `xm-demo-a`. Une autre
      entrée donne un refus (`ACCOUNTS_NOT_ONLY_A`).

## C. Le terminal A

Les mêmes points que pour la première lecture du compte A (`observation-compte-a-checklist.md`, parties B et C) :

- [ ] Terminal portable de A ouvert par le propriétaire, compte A connecté, compte de type démo.
- [ ] **Algo Trading coupé** ; **« Désactiver le trading automatique via l'API Python externe » coché**, même grisé.
- [ ] Aucun EA, script ni indicateur tiers sur un graphique ; aucune fenêtre modale ; gardien MQL5 chargé nulle part.
- [ ] Ports 22345 et 22346 fermés.
- [ ] **Le nom `EURUSD` est vu à l'écran**, dans l'observation du marché de A, **avant la confirmation** du
      propriétaire. Un nom différent arrête tout : la fiche change d'abord. Si le nom est inconnu du terminal au
      lancement, la tentative est consommée sans aucune mesure.
- [ ] EURUSD est **visible** dans l'observation du marché ; D12 ne l'y ajoute jamais (`symbol_select` interdit).

## D. Rien d'autre ne tourne

- [ ] L'API locale est **arrêtée**. D12 ne la tolère jamais : son enveloppe refuse tout autre processus Python du
      projet (`AUTRE_PROCESSUS_PYTHON`).
- [ ] La boucle d'observation périodique ne tourne pas, et le lanceur d'observation non plus. **Jamais D12 et la
      boucle dans la même session de poste.**
- [ ] La console PowerShell est ouverte **sans élévation**, sous le même compte Windows que la boucle et le terminal.
- [ ] Aucune console PowerShell dont la ligne de commande contient « observation-loop.ps1 » ou « observation-launch »,
      même sans rien lancer : D12 la prend pour une observation en cours et refuse (sens sûr ; le refus de
      préparation ne consomme pas l'exécution).
- À savoir : le contrôle des processus tourne aussi **juste après `initialize`**. Un PowerShell d'un autre compte qui
  apparaît à ce moment (tâche système, antivirus) n'est pas lisible : il compte comme conflit et **consomme
  l'exécution sans mesure**. L'enveloppe couvre ce cas avant le lancement ; seules quelques secondes restent exposées.

## E. Lancement, une seule fois

Depuis la racine du dépôt, dans une console PowerShell ordinaire :

```powershell
powershell.exe -NoProfile -File .\ops\windows\d12-launch.ps1 -Accounts 'config\demo\accounts.yaml' `
    -Compliance 'config\compliance.yaml' -Rapport '<dossier de rapports hors du dépôt>\d12-a.json'
```

- C'est la **seule forme admise**. Toute autre (console déjà ouverte sur le script, `-Command`, `-EncodedCommand`,
  sans `-NoProfile`, dot-source) est refusée : « lancement non conforme », code 2, aucun fichier écrit.
- Le rapport, son issue (`.issue.json`) et sa sortie d'erreur (`.stderr.txt`) ne doivent pas exister : rien n'est
  écrasé.
- L'enveloppe vérifie, attend 60 s, vérifie de nouveau, puis lance le module ; elle l'interrompt au-delà de 120 s,
  sans jamais arrêter `terminal64.exe`. Elle ne relance rien.
- Codes de sortie de l'enveloppe : 0 terminé, 1 interrompu, 2 refusé.

## F. Lire le rapport

- **Lire `result` avant `data_origin`.** `result` vaut « lu » ou « refus ». Un refus survenu après le chargement du
  paquet porte une provenance (`XM_DEMO`) sans aucune donnée lue. `data_origin` vaut `XM_DEMO` pour le seul paquet
  officiel `MetaTrader5`, `SIMULATED` pour tout autre module, `null` pour un refus antérieur au chargement du paquet.
- `mt5_called: false` : refus de préparation, l'exécution n'est pas consommée. `mt5_called: true` : tentative
  effective, consommée.
- **État du terminal et du compte vérifié à l'ouverture seulement** : ils ne sont pas relus pendant les lectures de
  marché, soit environ 6 s. Le rapport ne dit rien de leur état après le palier « compte ».
- **Écart d'horloge toujours présenté avec sa fenêtre** (`clock_offset.window_ms`). L'heure UTC retenue est celle
  d'après l'appel : l'écart est biaisé vers le négatif d'au plus la fenêtre (environ 1 s), bien en deçà de la
  tolérance de 60 s. « non mesuré, tick ancien » : le marché était fermé ou le tick n'a pas changé.
- `scope` et `notes` sont des phrases fixes, identiques dans tout rapport. Le rapport porte des faits du compte de
  démo A, d'une lecture unique : il ne qualifie ni AC1-15, ni AC1-20, ni AC1-22, ni AC1-30, et ne vaut ni pour R, ni
  pour un autre compte, ni comme mesure générale de XM.
- Le rapport ne contient aucun prix, aucun montant, aucun numéro de compte ni serveur. S'il en contenait un, arrêter
  et le signaler : c'est un défaut.

## G. Après la lecture

- Les constats vont dans `xm-facts.md` dans une PR de constats distincte, chaque ligne nommant `xm-demo-a` : H-CLK-01
  à H-CLK-03, le jour du serveur **déduit** (le code ne le calcule pas), une ligne des caractéristiques d'EURUSD,
  hypothèses pour R, B et C, jamais des faits de ces comptes.
- On ne relance jamais D12 : une nouvelle lecture demande une nouvelle fiche et un nouvel accord.
