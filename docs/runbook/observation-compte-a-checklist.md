# Checklist opérateur : première lecture du compte de démo A (texte n° 2 et complément 2-a)

Statut : **préparation**. Rien ici n'autorise une lecture. La première exécution du lanceur demande un feu vert
distinct, écrit par le propriétaire, donné après la fusion du mode et ses tests. D'ici là, la règle de la PR n° 41 reste
en vigueur : des droits de négociation actifs arrêtent toute lecture.

Le propriétaire fait chaque étape lui-même, devant le poste. Python n'ouvre ni ne configure rien : il se rattache au
terminal ouvert, contrôle, lit, se détache. **Une case non cochée arrête tout** ; on ne la contourne pas, on ne relance
pas sans un nouvel accord.

## A. Avant d'ouvrir le terminal

- [ ] Feu vert écrit du propriétaire pour cette lecture, daté, distinct de l'accord sur le texte.
- [ ] Le mode est fusionné dans `main` et sa CI est verte sur le SHA fusionné.
- [ ] Aucun autre `terminal64.exe` n'est en marche sur le poste (Gestionnaire des tâches) : ni le terminal générique de
      `Program Files`, ni un terminal de B, C ou du laboratoire.
- [ ] Aucun serveur MCP de MetaTrader n'est lancé sur le poste, ni par un client d'IA ni par un service.
- [ ] `config/demo/accounts.yaml` existe, n'est **pas** suivi par git, et décrit `xm-demo-a` avec les valeurs lues dans
      le terminal (levier, type de compte, couverture). Vérification :

      ```powershell
      git check-ignore -v config/demo/accounts.yaml
      ```

      La commande doit citer la règle de `.gitignore`. `git status` ne doit pas montrer le fichier.

## B. Le terminal

- [ ] Terminal **portable** installé dans `C:\TraderIA\terminals\xm-demo-a`, réservé au compte A, lancé en mode
      portable (programme et données dans ce même dossier).
- [ ] Le propriétaire ouvre lui-même le compte A dans ce terminal (le mot de passe est tapé dans MetaTrader, jamais dans
      Python ni dans un fichier).
- [ ] Contrôle à l'écran par le propriétaire : le terminal affiche le compte de démo A, et sa liste de comptes ne
      contient aucun compte hors démo. Sinon, ne rien lancer. **Ce contrôle reste
      obligatoire** : avant le rattachement, le programme ne compare que le dernier compte écrit dans le fichier de
      réglages du terminal. Il ne voit pas un compte présent dans la liste sans être connecté.
- [ ] **Algo Trading coupé** (bouton de la barre d'outils, gris).
- [ ] Outils > Options > Expert Advisors : **« Désactiver le trading automatique via l'API Python externe » coché**.
- [ ] Aucun programme (EA, script, indicateur tiers) chargé sur un graphique. L'API ne le voit pas : c'est au
      propriétaire de le vérifier. Le gardien MQL5 n'est chargé nulle part.
- [ ] Aucune position ouverte, aucun ordre en attente sur le compte A.

## C. Ports des serveurs internes

- [ ] Ports 22345 et 22346 fermés. Vérification, qui ne doit rien afficher :

      ```powershell
      Get-NetTCPConnection -State Listen -LocalPort 22345,22346 -ErrorAction SilentlyContinue
      ```

      Le lanceur refait ce contrôle lui-même ; un port qui ne répond pas dans le délai vaut un refus.

## D. Ce que le lanceur fait, et ne fait pas

```powershell
uv run python -m traderia.mt5.observation_launch
```

- Sans option, compte `xm-demo-a` seulement. B et C ont leur propre script
  ([`cli-administration.md`](cli-administration.md)) ; R et le laboratoire sont refusés même configurés.
- Deux entrées du fichier des comptes qui désignent le même compte, ou le même terminal, font refuser la lecture
  (`ACCOUNT_DECLARED_TWICE`, `TERMINAL_SHARED`).
- Il ne lit **jamais** le coffre, n'appelle ni `login`, ni `order_check`, ni `order_send`, ni `symbol_select`.
- Il ne connaît que **douze fonctions** du paquet :
  - session : `initialize` (chemin du terminal et mode portable, sans identifiant), `shutdown`, `last_error` ;
  - état : `account_info`, `terminal_info`, `positions_get`, `orders_get`, `history_orders_get`,
    `history_deals_get` ;
  - marché : `symbols_get`, `symbol_info`, `symbol_info_tick` (connues, **non appelées** par ce lanceur : le relevé
    des symboles demande un second feu vert).
- Il n'écrit ni en base ni dans un fichier. Le rapport JSON va sur la sortie standard, les journaux sur la sortie
  d'erreur. Aucun numéro de compte, serveur, nom, solde ni équité n'y figure.
- Le terminal reste ouvert après la lecture : le propriétaire le ferme.
- Il relève l'identité du terminal (PID et heure de démarrage du processus) juste avant `initialize`, puis la compare à
  chaque contrôle. Si le terminal s'est fermé juste avant l'appel, `initialize` en relance un au même chemin : le
  lanceur s'arrête sur `UNEXPECTED_LAUNCH` et se détache, sans fermer ce terminal. Deux instances au même chemin :
  `TERMINAL_NOT_UNIQUE`, avant tout appel.
- Juste avant `initialize`, il compare le dernier compte écrit dans `Config\common.ini` du terminal désigné à l'entrée de
  `accounts.yaml`. Autre compte : `LAST_ACCOUNT_MISMATCH` ; fichier qui ne permet pas de le dire :
  `LAST_ACCOUNT_UNREADABLE`. Aucun appel n'est alors fait, et le motif ne cite aucune valeur. Il n'ouvre aucun autre
  fichier de terminal, ne liste aucun dossier et n'écrit rien. Un terminal lancé sans `/portable` écrit ses réglages
  ailleurs : ce fichier est alors ancien, et le refus ne vient qu'après le rattachement
  (`TERMINAL_NOT_PORTABLE`). Le contrôle à l'écran par le propriétaire reste dû.

## E. Après la lecture

- [ ] Le rapport dit `"result": "observé"` et `"data_origin": "XM_DEMO"`. Toute autre valeur est un arrêt.
- [ ] Le rapport ne contient aucun identifiant. Sinon : arrêt, et signalement à la coordination sans recopier la valeur.
- [ ] Le propriétaire ferme le terminal.
- [ ] Le rapport (sans identifiant) va à la coordination. La réponse aux hypothèses (portable, `tradeapi_disabled` relu,
      `positions_get` vide plutôt que rien) va dans `docs/runbook/xm-facts.md`, par la coordination.

## Critères d'arrêt

Tout refus (`"result": "refus"`, code de sortie 1) ; un identifiant dans une sortie ; une deuxième tentative de
rattachement nécessaire ; un doute du propriétaire. Après un arrêt, aucune nouvelle lecture sans son accord écrit.

`UNEXPECTED_LAUNCH` : un terminal a été lancé par l'appel lui-même. Le propriétaire le ferme à la main, sans y toucher
autrement, et le signale à la coordination. Le lanceur ne l'empêche pas, il le constate : la fenêtre entre le dernier
contrôle et `initialize` est réduite (aucune attente entre les deux), pas supprimée.

## Ce que cette lecture ne prouve pas

- Que le terminal refuserait vraiment un ordre : aucun envoi n'est fait, aucun n'est demandé.
- Quoi que ce soit sur les symboles, les volumes, les frais ou l'écart : ils ne sont pas lus.
- Quoi que ce soit sur un compte réel.
