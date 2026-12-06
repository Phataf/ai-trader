# S2 — coffre-fort, poste du propriétaire, compte interactif (2026-12-06)

**Origine des données :** `LOCAL_EXPERIMENT` (essai local, sans courtier ni compte XM). Aucune valeur secrète :
une valeur factice aléatoire `traderia-s2-canary-…` est écrite, relue puis effacée ; elle n'apparaît dans aucune
preuve.

**Commande :** `uv run python scripts/s2_vault_probe.py --out docs/reports/experiences/2026-12-06-S2-poste-proprietaire.json`
(code de sortie 0). Preuve brute : `2026-12-06-S2-poste-proprietaire.json` (nom de machine haché).

## Conditions

- Windows 10 Pro 10.0.19045, Python 3.13.18, poste de développement du propriétaire.
- Compte **interactif** du propriétaire (`Administrateur`), session Windows 1. **Ce n'est pas la condition cible de
  S2** (compte de service dédié, session 0) : la création de ce compte et d'une tâche planifiée est une modification
  du système qui attend l'accord du propriétaire.

## Résultats

| Étape du runbook | Résultat |
| --- | --- |
| 1. Système de stockage `keyring` | `keyring.backends.Windows.WinVaultKeyring` (attendu) |
| 2. Écriture, relecture, effacement par `keyring` | Relecture identique ; effacement constaté |
| 3. DPAPI direct, portée utilisateur, fichier | Clair absent du fichier ; relecture identique par une nouvelle instance ; effacement constaté |
| 3. Droits NTFS du fichier | **Écart trouvé puis corrigé** (voir ci-dessous) : après correction, une seule entrée, le compte courant, contrôle total |
| 4. Lecture depuis un autre compte | Non faite : exige un second compte Windows (accord requis) |
| 5. Redémarrage puis relecture en session 0 | Non faite : exige l'accord du propriétaire |
| 6. Changement et réinitialisation du mot de passe | Non faite : exige un compte de test jetable (accord requis) |
| 7. Effacement de la valeur factice | Absence constatée (`keyring` et DPAPI) |

## Écart trouvé et corrigé

Au premier passage, le fichier DPAPI héritait des droits du répertoire temporaire : `AUTORITE NT\Système`,
`BUILTIN\Administrateurs` et le propriétaire, en contrôle total. DPAPI protège déjà le contenu par compte, mais le
runbook exige des droits limités au compte. Correction dans `traderia.vault` : à sa création, le répertoire du coffre
perd l'héritage et ne garde que le SID du compte courant (`icacls /inheritance:r /grant:r *SID:(OI)(CI)F`), sinon
`DpapiUnavailableError`. Test Windows `test_vault_directory_is_reserved_to_current_account` : une seule entrée dans
la liste de contrôle d'accès. Second passage : `<machine>\Administrateur:(I)(F)` seulement.

Limite : un administrateur local peut toujours prendre possession du fichier ; c'est le chiffrement DPAPI par compte
qui protège alors le contenu.

## Conclusion

H-VAULT-01 est **partiellement vérifiée** : sous un compte interactif, `keyring` (Gestionnaire d'identification) et le
repli DPAPI direct fonctionnent. Le point décisif de S2, le fonctionnement **sans session interactive sous un compte
de service**, reste à vérifier.

## Suite (sur accord du propriétaire)

1. Créer un compte Windows local dédié, non administrateur, mot de passe saisi par le propriétaire.
2. Créer une tâche planifiée « exécuter même si l'utilisateur n'est pas connecté » sous ce compte, qui lance la
   sonde avec `--out` vers un répertoire du compte.
3. Lire la preuve ; tenter la lecture depuis le compte du propriétaire (étape 4) ; redémarrage (étape 5) ; mot de
   passe sur un compte jetable (étape 6).
4. Supprimer la tâche et le compte de test à la fin, sur accord.

## Mise à jour du 2026-12-06 (finalisation du jalon 1.1)

- Les droits du coffre ne passent plus par `icacls` : ils sont posés par l'API Windows native et relus (liste
  protégée, seul le compte courant), avec échec fermé. Sur le runner Windows de la CI, `icacls` rendait 0 sans
  retirer l'héritage. La sonde partielle ci-dessus consignait encore la sortie d'`icacls`.
- La suite de S2, sous un compte dédié en session 0, est outillée (`ops/s2/s2.ps1`) et attend l'accord du
  propriétaire étape par étape. Ses preuves iront dans `docs/reports/experiences/s2-complete/`.

