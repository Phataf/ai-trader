# CLI d'administration `traderia` (jalon 1.1)

Commande : `uv run traderia …` (ajoutez `--help` à chaque niveau). Toutes les commandes fonctionnent sans réseau.
Aucune n'affiche, ne prend en argument ni ne journalise un secret : les valeurs se saisissent au clavier, masquées,
deux fois.

## Ce que la CLI refuse toujours

- Signer un `RealUnlockDocument` ou un mandat `REAL` : le mode réel est verrouillé (ADR 0006 et 0026, règle absolue 7).
- Écrire une clé privée dans un arbre de travail git. Sur le poste du propriétaire, le dossier de profil
  `C:\Users\Administrateur` est lui-même un dépôt git avec un dépôt distant : la clé privée va dans
  `C:\TraderIA-Secure` (procédure complète : `cle-proprietaire.md`).
- Réécrire une clé ou une enveloppe signée qui existe déjà.

## Clés Ed25519 du propriétaire (poste du propriétaire seulement)

```powershell
uv run traderia keys generate --key-id owner-2026 --private-dir C:\TraderIA-Secure --public-dir config\keys
uv run traderia keys check --key C:\TraderIA-Secure\owner-2026.key.pem --public config\keys\owner-2026.pub
```

- La clé privée `owner-2026.key.pem` est chiffrée par une phrase de passe (12 caractères au moins), saisie deux fois.
  Elle ne va jamais sur le VPS ni dans le dépôt.
- La clé publique `config\keys\owner-2026.pub` (base64 de 32 octets) entre dans le dépôt **par revue de code**. Le
  préfixe du nom (`owner-`, `gate-`) est le rôle du signataire ; un document est refusé s'il est signé par un autre
  rôle.
- Rotation (ADR 0023) : nouvelle paire datée, ajout de la clé publique, re-signature des documents en vigueur, puis
  retrait de l'ancienne clé publique.

## Documents signés

```powershell
uv run traderia doc sign --type Mandate --in mandat.yaml --out mandat.signed.json --key C:\TraderIA-Secure\owner-2026.key.pem
uv run traderia doc verify --type Mandate --in mandat.signed.json
uv run traderia doc register --type Mandate --in mandat.signed.json --registry state\mandates.jsonl
```

- Types : `Mandate`, `GlobalLossBudget`, `RearmDocument`. Un document expiré n'est pas signé ; un mandat de démo ne
  vise que des comptes `xm-demo-*`.
- `register` tient le registre anti-rejeu. Il refuse, y compris après un redémarrage :
  - une version déjà vue, plus ancienne ou qui saute une version ;
  - une enveloppe rejouée ;
  - un changement de mode.
- Prise d'effet (ADR 0032) :
  - un mandat de **démo**, première version comprise, s'active dès son enregistrement (au plus tôt à `valid_from`) ;
  - en **réel**, la première version et toute hausse de risque s'activent 24 heures après leur réception, comptées
    sur l'horloge du service ; un resserrement s'active immédiatement.

## Coffre-fort

```powershell
uv run traderia vault set hmac.order-hmac-2026-12
uv run traderia vault check hmac.order-hmac-2026-12
```

- `--store auto` (par défaut) prend le Gestionnaire d'identification Windows s'il est utilisable sous le compte,
  sinon le repli DPAPI (`--dir`, répertoire créé avec des droits réservés au compte). `check` dit seulement si le
  secret existe.
- Clé HMAC des commandes : 32 octets au moins, en base64. Les identifiants acceptés et la clé active se règlent dans
  `config/control/hmac_keys.yaml` (exemple : `hmac_keys.example.yaml`) ; rotation avec chevauchement, ADR 0023.

## Audit et configuration

```powershell
uv run traderia audit verify state\audit.jsonl
uv run traderia audit verify state\audit.jsonl --checkpoint 128:<empreinte notée la veille>
uv run traderia config check
```

- `audit verify` contrôle la chaîne des événements (`AuditEvent`, contrat v1) et celle du fichier ; code de sortie 1
  à la moindre ligne modifiée, supprimée, déplacée ou insérée. Il affiche le point de contrôle courant
  (`seq:empreinte`) à conserver **hors du poste** (papier, sauvegarde, rapport quotidien).
- `--checkpoint` compare le journal à un point de contrôle conservé ailleurs : seul ce contrôle détecte la
  restauration d'un état ancien ou une réécriture cohérente du journal et de son ancre (ADR 0033). Sans lui, la chaîne
  ne prouve que la cohérence interne.
- `keys check` vérifie qu'une clé privée restaurée correspond à la clé publique publiée et affiche l'empreinte
  SHA-256 à comparer au papier (`cle-proprietaire.md`).
- `config check` charge les fenêtres d'évaluation (refus sous un plancher), `compliance.yaml`, les mandats de démo
  d'exemple et les clés publiques, et refuse toute configuration dans `config/real`.

## Base de données (jalon 1.2)

Commandes `traderia db` (`secrets-init`, `up`, `stop`, `status`, `migrate`, `backup`, `restore`, `verify`, `checkpoint`,
`ckpt-keygen`, `import-chain`) : voir `postgresql.md`. Aucun mot de passe en argument ni dans git.
