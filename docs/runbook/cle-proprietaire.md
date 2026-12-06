# Clé Ed25519 du propriétaire : génération, sauvegarde, restauration

Clé `owner-2026` : elle signe les mandats, les budgets globaux et les réarmements (ADR 0008 et 0023). La clé
**privée** :
- ne va jamais dans un dépôt git, sur le VPS, dans un journal ou un rapport ;
- n'est jamais transmise à Claude ni à aucun modèle d'IA ;
- n'est jamais accessible aux comptes de service du trader.

Seule la clé **publique** entre dans `config/keys/`, par une PR.

## 1. Espace sécurisé (préparé le 2026-12-06)

`C:\TraderIA-Secure` :
- se trouve hors du dossier de profil et hors de tout dépôt git (le dépôt git du profil est neutralisé, §6) ;
- porte une liste de contrôle d'accès **protégée** (sans héritage) avec une seule entrée : le compte `Administrateur`,
  contrôle total ;
- n'est ouvert ni à `Système`, ni au groupe `Administrateurs`, ni aux futurs comptes de service.

Vérification à tout moment :

```powershell
uv run python -c "from pathlib import Path; from traderia.vault import acl; print(acl.is_reserved_to_current_user(Path('C:/TraderIA-Secure')))"
git -C C:\TraderIA-Secure rev-parse --is-inside-work-tree
```

Résultat attendu : `True`, puis `fatal: not a git repository`.

Limite : un administrateur local peut prendre possession du dossier. C'est le chiffrement de la clé par la phrase de
passe qui la protège alors.

## 2. Génération (par le propriétaire lui-même)

Depuis le dépôt `ai-trader`, dans une console ouverte sous votre compte :

```powershell
uv run traderia keys generate --key-id owner-2026 --private-dir C:\TraderIA-Secure --public-dir config\keys
```

- Vous saisissez **vous-même** la phrase de passe (12 caractères au moins, deux fois, saisie masquée). Ne la tapez
  jamais dans une conversation ni dans un fichier.
- Résultat :
  - `C:\TraderIA-Secure\owner-2026.key.pem` : PKCS#8 chiffré, droits réservés au compte ;
  - `config\keys\owner-2026.pub` : base64 de 32 octets ;
  - l'**empreinte SHA-256** de la clé publique, affichée : notez-la sur papier.
- Publication de la clé publique : branche, commit de `config/keys/owner-2026.pub` seul, PR, CI verte, fusion par
  vous.

## 3. Sauvegarde chiffrée hors ligne

Le fichier `.key.pem` est déjà chiffré par la phrase de passe. Ajoutez une seconde couche et deux supports :

1. Deux clés USB dédiées, chiffrées par **BitLocker To Go** (Windows 10 Pro), avec un mot de passe différent de la
   phrase de passe de la clé.
2. Copiez `owner-2026.key.pem` sur chacune. Rangez-les en deux lieux distincts, et débranchez-les en dehors des
   sauvegardes.
3. Sur papier, rangé séparément des clés USB : l'empreinte SHA-256, la date, l'emplacement des supports. **Jamais**
   la phrase de passe à côté de la clé.
4. Contrôle annuel, et après chaque rotation : restauration à blanc (§4) depuis chacun des supports.

## 4. Restauration

1. Copiez la sauvegarde dans `C:\TraderIA-Secure` (droits déjà restreints).
2. Contrôlez la correspondance avec la clé publique publiée :

   ```powershell
   uv run traderia keys check --key C:\TraderIA-Secure\owner-2026.key.pem --public config\keys\owner-2026.pub
   ```

   La commande affiche « Correspondance vérifiée » et l'empreinte, que vous comparez au papier. Elle n'affiche
   jamais la clé.
3. Option : signez puis vérifiez un document de démo (`traderia doc sign`, puis `traderia doc verify`).

## 5. Perte ou soupçon de compromission

- Clé **perdue** (sans fuite) : générez `owner-2027` et publiez sa clé publique. Re-signez les documents en vigueur,
  puis retirez `owner-2026.pub` par PR.
- Clé **compromise** : arrêt d'urgence d'abord, puis les mêmes étapes de rotation. Retirez l'ancienne clé publique
  **immédiatement**, et vérifiez le registre des documents enregistrés depuis la date de compromission.

## 6. Dépôt git du dossier de profil (constat, puis neutralisation le 2026-12-06)

Aucun fichier n'a été lu, modifié ni supprimé dans ce dépôt ; aucune adresse avec identifiants n'est reproduite ici.

- **Origine probable** :
  - `git init` dans `C:\Users\Administrateur` le 2026-09-03 ;
  - dépôt distant `origin` ajouté le 2026-11-04, qui pointe vers le dépôt GitHub du projet Epicure, sans identifiants
    dans l'adresse ;
  - 14 branches distantes récupérées ; dernière récupération le 2026-12-06 à 13:26 (heure locale), par un outil non
    identifié.
- **Contenu suivi** : aucun. La branche `main` n'a aucun commit, l'index est vide et il n'y a pas de `.gitignore`.
- **Fichiers sensibles présents dans le profil**, donc exposés à un ajout global : `.ssh`, `.aws`, `.azure`,
  `.docker`, `.gitconfig`, `.claude`, `.config`, `AppData` (profils de navigateurs, jetons d'applications), ainsi que
  `Documents`, `Desktop`, `Downloads` et `OneDrive`.
- **Risque** : un `git add -A` (ou `git add .`) suivi d'un `commit` et d'un `push` lancé depuis n'importe quel dossier
  du profil qui n'est pas lui-même un dépôt validerait tout cela. Le `push` l'enverrait vers le dépôt Epicure, où
  `main` serait créée. Les outils qui détectent un dépôt (éditeurs, assistants, indexeurs) voient aussi le profil
  entier comme un espace de travail. Les projets qui ont leur propre `.git`, comme `ai-trader`, ne sont pas touchés.
- **Recommandations**, à votre décision, rien n'est fait sans votre accord :
  - si ce dépôt est une erreur, renommez `C:\Users\Administrateur\.git` en `.git.epicure-sauvegarde` (réversible) ;
    Epicure garde son propre clone ailleurs ;
  - à défaut, ajoutez un `.gitignore` contenant `*` à la racine du profil ;
  - ne conservez jamais de clé ni de secret dans le profil hors de `AppData` et des coffres prévus.

### Neutralisation (2026-12-06, accord du propriétaire)

- **Vérifié avant** : aucun fichier suivi, aucun index, aucune branche locale (seules les branches distantes et deux
  étiquettes récupérées), aucun stash, aucun objet orphelin (`git fsck --dangling`), `main` distante identique à
  GitHub ; le vrai dépôt Epicure, `C:\Users\Administrateur\Downloads\Epicure`, a son propre `.git`, sans
  `alternates` ni `core.worktree` vers le profil.
- **Fait** : le seul dossier `C:\Users\Administrateur\.git` est déplacé (renommage sur le même volume) vers
  `C:\Archives-Git\profil-epicure-2026-12-06.git`. `C:\Archives-Git` est hors de tout dépôt git, héritage coupé,
  droits réservés au compte `Administrateur` et à `SYSTEM` (le dossier déplacé garde aussi son entrée explicite
  `Administrateurs`). Aucun autre fichier n'est touché ni supprimé.
- **Preuves** : 111 fichiers, empreintes SHA-256 identiques avant et après
  (`C:\Archives-Git\profil-epicure-2026-12-06.sha256.txt`) ; `git fsck` de l'archive sans erreur ; le profil
  n'est plus un dépôt (`git rev-parse` : « not a git repository ») ; Epicure : même `HEAD`, même état.
- **Restauration** (`C:\Archives-Git\LISEZMOI.txt`) :
  `Move-Item -LiteralPath C:\Archives-Git\profil-epicure-2026-12-06.git -Destination C:\Users\Administrateur\.git`.
  L'archive est conservée intégralement ; sa suppression éventuelle est votre décision.
