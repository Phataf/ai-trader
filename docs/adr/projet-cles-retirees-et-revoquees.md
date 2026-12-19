# ADR (projet, sans numéro) — Clés du propriétaire retirées et clés révoquées

Statut : **projet** du 2026-12-14, coordination, révisé le même jour d'après les remarques du propriétaire. Texte seul : aucun code,
aucune clé ni aucun dossier n'en dépend avant son accord. Il précise l'ADR 0023 et `docs/runbook/cle-proprietaire.md`, § 5. Le numéro
est donné à l'acceptation. **Accepter ce texte ne demande ni rotation ni révocation de `owner-2026`.**

## Contexte

La règle actuelle retire l'ancienne clé publique de `config/keys/` après **toute** rotation, même sans fuite, une fois les
documents en vigueur signés de nouveau. Or plusieurs lecteurs revérifient d'**anciennes** signatures à chaque lecture. Sans
l'ancienne clé publique, ces signatures échouent comme si elles étaient fausses.

| Lecteur | État | Effet d'une rotation ordinaire aujourd'hui |
| --- | --- | --- |
| Journal des statuts de stratégie (ADR 0036, `core/status_journal.py`) | Sur `main` | Chaque décision `OWNER` ancienne devient une anomalie, et les suivantes avec elle : statut dégradé, **entrées bloquées** pour cette version |
| Import d'un ancien journal de documents signés (`traderia db import-chain`) | Sur `main` | Import refusé |
| Droits signés des sources | Projet, chantier 3 | Contenus anciens illisibles |
| Décision signée sur une issue d'ordre | Projet, chantier 1 | Décision ancienne non vérifiable : entrées du compte bloquées |

Pour les statuts, le défaut échoue du côté sûr : il bloque, il n'ouvre rien. Un test existant le montre déjà : une clé inconnue
dégrade le journal (`tests/unit/test_core_status_journal.py`).

Second défaut : aujourd'hui, révoquer passe par une PR. Entre le soupçon et la fusion, la clé resterait acceptée.

## Décision proposée

### 1. Trois états

| État | Clé publique | Signer un nouveau document | Relire un document déjà inscrit |
| --- | --- | --- | --- |
| En service | `config/keys/` | Accepté | Accepté |
| **Retirée** : rotation, ou perte sans fuite | `config/keys/retired/` | Refusé | Accepté, par les seuls lecteurs d'historique |
| **Révoquée** : fuite ou soupçon | Gardée comme **preuve** dans `config/keys/revoked/` ; aucun chargeur ne l'accepte | Refusé | **Refusé** |

1. Deux chargeurs distincts. Le chargeur actuel ne lit que les clés en service. Il sert à toute **inscription**, et aux documents
   qui autorisent le trading : mandat, budget de perte, réarmement. Ceux-là sont à signer de nouveau avant de retirer la clé.
   Un second chargeur ajoute les clés retirées, pour relire une décision **déjà inscrite** : statut de stratégie, droits d'une
   source, issue d'un ordre. Elle reste valable jusqu'à son échéance, même si sa clé est retirée entre-temps.
2. Chaque usage du second chargeur est nommé dans une liste fermée, relue en PR. Un oubli refuse, il n'accepte pas.
3. Les mêmes octets sous deux identifiants font refuser le chargement. Une clé à la fois retirée et révoquée est **révoquée**.
4. Mettre une clé en service ou la retirer passe par une PR relue. **Révoquer n'attend aucune PR** (§ 2).
5. Une clé retirée qui fuit ensuite devient révoquée, avec les mêmes effets.
6. Même piège avec les **versions** : les lecteurs d'historique acceptent les versions connues d'un document
   (`KNOWN_SIGNED_VERSIONS`), pas seulement la version courante. Sinon, une montée de version rendrait l'historique illisible.

### 2. Couper tout de suite, sans PR

Une commande locale, lancée par l'opérateur sur la machine concernée, révoque une clé par son identifiant **et** l'empreinte de ses
octets.

1. **Sans signature, sans réseau, sans base et sans GitHub.** Exiger une signature donnerait au voleur le même pouvoir qu'au
   propriétaire, et bloquerait celui qui a perdu sa clé. Couper reste plus facile qu'ouvrir.
2. Elle écrit une ligne dans un **registre des révocations** : fichier local chaîné, en ajout seul, hors du dépôt et hors de PostgreSQL.
   Chaque ligne porte l'identifiant, l'empreinte, l'instant et le motif. La commande refuse de retirer ou de modifier une ligne.
3. **Les deux chargeurs lisent ce registre avant chaque vérification**, sans garder un résultat précédent. Un service déjà démarré
   cesse donc d'accepter la clé à la vérification suivante, et les autorisations qu'il tient d'elle tombent.
4. Trois sources sont réunies : registre local, dossier `config/keys/revoked/`, et copie sur un support indépendant quand il est
   branché. **Une révocation connue d'une seule suffit.** Aucune source ne peut en annuler une autre.
5. Registre absent, illisible ou à la chaîne rompue : toutes les clés `owner-*` sont refusées, donc aucune entrée. Le créer la première
   fois est une commande d'administration explicite ; une absence n'est jamais prise pour un premier démarrage.
6. Une PR enregistre ensuite la révocation dans le dépôt, pour les autres installations. Elle constate, elle ne coupe pas.

Un intrus sur la machine pourrait révoquer à tort. Il arrêterait les entrées, il n'en ouvrirait aucune.

**Plusieurs machines.** La commande agit sur une machine. La révocation est donc à lancer sur **chacune** ; le runbook en tient la liste.

### 3. Irréversible, même après une restauration

- Aucune commande, aucun document et aucune clé n'annule une révocation.
- Le registre est hors de PostgreSQL : restaurer la base ne le fait pas reculer. Il n'est jamais restauré à la place d'un registre plus
  long.
- Une copie est publiée sur un support indépendant à chaque révocation.
- **Après toute restauration de la machine ou de son disque**, les entrées restent fermées jusqu'à la comparaison avec cette copie. Un
  registre plus court que la copie est complété par elle, jamais l'inverse.
- **Limite.** Si la machine entière revient en arrière et que personne ne fait cette comparaison, rien ne le montre sur place. C'est pour
  cela qu'elle est obligatoire, et que la PR du § 2 suit toujours : le dépôt est la troisième trace.

### 4. Garder la preuve

La clé publique révoquée, les documents qu'elle a signés et les journaux sont conservés. Un examen peut ainsi dire quels documents elle a
signés. **Cela ne prouve pas qui les a signés**, et n'en rend aucun de nouveau valable.

### 5. Repartir

Le réarmement est un document signé par une clé **nouvelle**, en service :
1. le propriétaire crée la clé sur un appareil qu'il estime sain, et note son empreinte sur papier ;
2. la clé publique arrive par une PR relue ; il compare l'empreinte au papier, sur la machine elle-même ;
3. il signe de nouveau les documents en vigueur, puis le réarmement.

Une clé révoquée ou retirée ne signe aucun réarmement. Aucun démarrage, aucune restauration et aucune mise à jour ne réarme.

### 6. Les autres clés signataires

Les trois états, la révocation immédiate et son registre valent pour **toute** clé qui signe un document : `owner-*`, et les clés
réservées que d'autres textes proposent, `aispend-*` (dépense d'IA, n° 7) et `srcrights-*` (droits des sources, n° 9). Une révocation
n'arrête que ce que la clé autorisait :

| Clé révoquée | Ce qui s'arrête | Ce qui continue |
| --- | --- | --- |
| `owner-*` | Entrées, jusqu'aux nouveaux mandats signés | Sorties |
| `aispend-*` | IA payante | Trading de A, entrées sans modèle payant, sorties |
| `srcrights-*` | Les sources ouvertes par elle : plus de collecte ni de lecture | Entrées qui n'utilisent aucune source externe, sorties |

Une clé retirée saine reste conservée pour relire l'historique, quel que soit son rôle.

## Étapes d'une révocation

1. arrêt d'urgence, puis commande de révocation (§ 2), sur chaque machine ;
2. copie du registre sur le support indépendant ;
3. restriction de **chaque** source ouverte par cette clé, sans signature, dès que ce mécanisme existe. La base ne connaît pas l'état des
   clés : sans cette étape, elle accepterait encore des lignes fondées sur une ancienne décision ;
4. relecture de **tout** ce que la clé a signé, et non depuis la seule date supposée de la fuite. Les anciens réarmements en font partie :
   l'arrêt d'urgence vérifie leur signature quand il les reçoit, pas à chaque lecture ;
5. PR qui range la clé publique dans `config/keys/revoked/` ;
6. nouvelle clé et nouvelles signatures (§ 5) ;
7. réarmement, décidé par le propriétaire.

## Rotation ordinaire

**`owner-2026.pub` reste dans `config/keys/`** tant que le second chargeur n'est pas fusionné et que la procédure n'a pas été répétée avec
des clés éphémères. Aucune rotation n'est prévue.

## Conséquences d'une révocation, à approuver en les voyant

Après une fuite, rien ne distingue une décision du propriétaire d'une décision du voleur : la date de signature est déclarée par
le signataire. Tout ce que la clé a signé cesse donc de compter.

- Les documents en vigueur sont à signer de nouveau avec la nouvelle clé. D'ici là, aucune entrée.
- Une version de stratégie dont le journal contient une décision signée par cette clé reste dégradée. Son journal étant en ajout
  seul, il faut enregistrer une **nouvelle version**.
- Les contenus de sources collectés sous cette clé deviennent illisibles, si l'ADR des droits de source est acceptée.
- Les ordres, les positions, les stops et les données de marché XM ne sont pas touchés. **Aucune sortie ne dépend de l'état des clés
  `owner-*`.**

`owner-2026` signe tous ces documents : sa fuite les atteindrait tous à la fois.

## Runbook, § 5 : texte proposé après la fusion du code

> **Clé perdue, sans fuite.** Créez la nouvelle clé, publiez sa clé publique, signez de nouveau les documents en vigueur, puis déplacez
> l'ancienne clé publique dans `config/keys/retired/` par une PR. Ne la supprimez pas.
>
> **Fuite ou soupçon.** N'attendez pas d'en être sûr. Arrêt d'urgence, puis commande de révocation sur chaque machine. Ensuite seulement :
> copie du registre, relecture, PR, nouvelle clé, réarmement.

## Tests exigés

Avec des clés éphémères seulement, jamais celle du propriétaire :
- le défaut actuel reproduit d'abord : rotation sans fuite, puis journal de statuts relu ;
- clé retirée : décision inscrite acceptée, y compris en vigueur ; mandat, réarmement et nouvelle inscription refusés ;
- clé révoquée : historique refusé, y compris si ses octets reviennent sous un autre identifiant ;
- révocation sans réseau, sans base et sans dépôt à jour ; service déjà démarré : refus à la vérification suivante ;
- révocation connue d'une seule des trois sources : refus, pour chacune ;
- registre absent, illisible, raccourci ou à la chaîne rompue : aucune entrée ; deux révocations au même instant : les deux restent ;
- arrêt brutal pendant l'écriture du registre ;
- base restaurée à un état antérieur : la révocation tient ; registre plus court que la copie : entrées fermées, puis registre complété ;
- réarmement signé par une clé révoquée, puis retirée : refusé ; par une clé nouvelle : accepté une seule fois ;
- dossiers `retired/` et `revoked/` : fichier illisible ou rôle inconnu, refus explicite ; le chargeur actuel ne les lit jamais comme des
  clés valables ;
- **clé révoquée, registre absent ou dossier vide : fermeture, réduction, stop resserré et sortie d'urgence partent quand même.**

## Alternatives écartées

- **Garder toutes les clés dans `config/keys/`** : une clé retirée pourrait encore signer un mandat.
- **Révoquer par une PR seulement** : la clé resterait acceptée jusqu'à la fusion et au déploiement.
- **Révocation signée seulement** : impossible pour qui a perdu sa clé.
- **Supprimer la clé publique révoquée** : on ne pourrait plus examiner ce qu'elle a signé.
- **Signer de nouveau l'historique** : les journaux sont en ajout seul.
- **Croire la date de signature** : elle est déclarée par le signataire, donc par le voleur aussi.
- **Une clé par usage** : réduit l'étendue d'une fuite, mais multiplie les clés à garder. Étudié pour les droits des sources, dans leur
  propre projet.
