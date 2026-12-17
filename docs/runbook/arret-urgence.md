# Arrêt d'urgence : arrêter, lire l'état, réarmer

Statut : outillage hors ligne du jalon 1.8.2. **Le gardien MQL5 n'est pas encore écrit** : aujourd'hui, `close-all`
pose le verrou, mais aucun programme ne ferme de position. Jusqu'à la recette en démo (AC1-19, AC1-25), une fermeture
réelle se fait à la main dans le terminal.

Dans les commandes, `$commun` est le dossier commun des terminaux, à définir d'abord dans la session PowerShell. Son emplacement est l'hypothèse `H-GUARD-01`, à
relever en démo : la commande n'a donc pas de valeur par défaut. Les comptes viennent de `config/demo/accounts.yaml`
(local, ignoré par git). Aucune commande n'affiche de numéro de compte ni ne demande de secret.

Codes de sortie : `0` tout est en place ; `1` refus, rien n'a changé ; `2` arrêt posé mais incomplet, ou état
indisponible.

## 1. Arrêter

Plus aucune entrée, positions conservées et gérées :

```powershell
uv run traderia kill-switch engage --level pause --common $commun --reason "motif"
```

Tout fermer et verrouiller :

```powershell
uv run traderia kill-switch engage --level close-all --common $commun --reason "motif"
```

Aucune confirmation n'est demandée. `--account xm-demo-a`, répétable, limite l'arrêt à un compte. En sortie `2`,
l'arrêt vaut pour ce qui a pu être écrit : lisez la ligne « Incomplet », vérifiez l'état, puis relancez `sync`. Si le
verrou lui-même n'a pas pu être écrit, fermez à la main dans le terminal.

## 2. Lire l'état

```powershell
uv run traderia kill-switch status --common $commun
```

`INDISPONIBLE` n'est pas « aucun arrêt » : les entrées sont refusées jusqu'à ce que la cause soit traitée.

## 3. Réarmer

Un document lève **un seul** arrêt. Deux arrêts actifs demandent deux documents.

1. Comprendre et traiter la cause de chaque arrêt listé par `status`.
2. Préparer un brouillon par arrêt :

   ```powershell
   uv run traderia kill-switch draft --common $commun --out-dir rearmement
   ```

3. Porter les brouillons sur le poste du propriétaire, les relire, remplir `reason`, puis signer chacun
   (`cli-administration.md`, « Documents signés ») avec `--type RearmDocument`. La validité est de 24 heures au plus.
4. Rapporter l'enveloppe signée et lever l'arrêt :

   ```powershell
   uv run traderia kill-switch rearm --in rearmement.signed.json --common $commun
   ```

5. Relire `status`. Le gardien peut tenir son verrou une dizaine de secondes de plus, le temps de deux battements de
   cœur ; les entrées restent refusées jusque-là.

Un réarmement ne lève jamais le verrou du budget global de perte, qui exige un nouveau mandat signé (ADR 0025 et 0028).

## 4. Premier démarrage ou fichiers perdus

Sans journal, l'état est `INDISPONIBLE`. Le service ne crée jamais le journal lui-même : il ne sait pas distinguer un
premier démarrage d'une perte.

- **Premier démarrage du poste** :

  ```powershell
  uv run traderia kill-switch init
  ```

- **Journal perdu ou illisible** : c'est un incident. Conservez ce qui reste (journal, `.head`, dossier commun),
  cherchez la cause, vérifiez les positions dans le terminal et comparez au dernier point de contrôle extérieur s'il
  existe (`points-de-controle.md`). N'initialisez qu'après décision du propriétaire. Un verrou encore présent reste en
  vigueur et redevient un arrêt à lever ; un arrêt dont il ne reste ni journal ni verrou est perdu : reposez-le.

Une restauration cohérente d'anciens fichiers (journal, ancre et verrous ensemble) n'est pas détectée ici. C'est le
rôle des points de contrôle extérieurs du jalon 1.10.

## 5. Verrou illisible ou fichier tenu

`sync` et `status` nomment le compte concerné. Un fichier tenu un instant (antivirus) se débloque au `sync` suivant :

```powershell
uv run traderia kill-switch sync --common $commun
```

N'effacez jamais un verrou à la main : il serait reposé. Un verrou au contenu abîmé bloque les entrées ; posez
`close-all`, qui passe par-dessus, puis réarmez normalement.

## 6. Notifications du chien de garde

`uv run traderia ops watch` lit le niveau de l'arrêt (niveau et instant seulement, jamais le motif) et notifie dans le
journal. Telegram reste désactivé ; son activation réelle est soumise à une autorisation séparée du propriétaire.

- **Au démarrage**, un arrêt déjà actif déclenche une alerte critique (« ALERTE – … actif au démarrage du chien de
  garde ») ; une pause active est notifiée, sans ce mot ; aucun arrêt : rien n'est envoyé.
- **Ensuite**, chaque passage à la pause ou à l'arrêt est notifié une fois, avec la mention « origine non lue ». La clé
  de déduplication porte l'instant du niveau : le même événement n'est jamais renvoyé, et un nouvel arrêt n'est jamais
  avalé par la fenêtre de 900 s.
- **Échec d'envoi** : l'envoi est retenté à chaque relevé, et chaque échec est journalisé (`watchdog.delivery_failed`).
  Avec plusieurs destinataires, une nouvelle tentative ne vise que ceux qui n'ont pas reçu le message. À l'arrêt de la
  commande, la ligne « Envois en attente : n ; abandonnés : m. » rend compte des envois non livrés.
- **Bornes, non signées** (hypothèses nommées, paramètres de conception dans `traderia.notify.delivery`) :
  `H-NOTIFY-MAX-ATTEMPTS` = 5 tentatives et `H-NOTIFY-MAX-AGE-SECONDS` = 3600 s par notification. Au-delà, l'abandon est
  journalisé en erreur (`watchdog.delivery_abandoned`). L'alerte d'un arrêt ne se périme jamais tant que l'arrêt reste
  actif : elle est retentée à chaque relevé et chaque échec est journalisé en erreur.
- **Limite** : la mémoire des envois vit dans le processus. Après un redémarrage du chien de garde, l'alerte de
  démarrage repart, ce qui est voulu ; une déduplication persistante demanderait une migration (tâche à part).
