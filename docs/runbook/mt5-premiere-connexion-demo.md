# Première connexion du connecteur MT5 au compte de démo (lecture seule)

Procédure du jalon 1.4. **Elle n'est lancée qu'avec l'accord explicite du propriétaire.** Elle ne transmet aucun
ordre : l'adaptateur est construit en lecture seule (`trading_enabled=False`), `order_check` et `order_send` sont
refusés avant tout appel, et une garde statique (`tests/unit/test_mt5_demo_guard.py`) interdit tout appel d'envoi dans
les tests en démo. Aucun compte réel n'est visé : la configuration n'admet que `mode: DEMO` et des `account_ref`
`xm-demo-*`, et l'adaptateur ferme la session si le compte rapporté n'est pas un compte de démo.

## Préalables (propriétaire)

1. Terminal MT5 portable du compte installé à l'emplacement de la configuration
   (`C:\TraderIA\terminals\xm-demo-a\terminal64.exe` dans l'exemple), connecté une première fois à la main au compte
   de démo, bouton « Algo Trading » indifférent (aucun ordre n'est envoyé).
2. `config/demo/accounts.yaml` copié de `accounts.example.yaml`, avec le numéro (`login`) et le nom exact du serveur
   (`server`) du compte de démo, la devise et le levier attendus. Aucun mot de passe dans ce fichier.
   **Ce fichier est local au poste et au VPS, saisi par le propriétaire, et jamais commité** : le dépôt est public et
   un numéro de compte avec son serveur identifie le propriétaire, même sans secret. Il figure dans `.gitignore`
   (vérifié par `tests/unit/test_mt5_accounts_official.py`) ; seul `accounts.example.yaml`, aux valeurs fictives, est
   suivi. Ne recopier le numéro du compte dans aucun document, message ni journal.
3. Mot de passe saisi par le propriétaire lui-même, saisie masquée :

   ```powershell
   uv run traderia vault set xm-demo-a.password
   ```

## Lancement (après accord)

```powershell
uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_readonly.py -p no:cacheprovider --no-cov
```

Le test : `initialize` sur le terminal du compte ; vérification (DÉMO, numéro, serveur, devise, levier, couverture,
stop-out en pourcentage) ; provenance `XM_DEMO` seulement avec le paquet officiel ; lecture du compte, du terminal, du
catalogue des symboles (50 premiers), d'un dernier prix, mesure du décalage de l'horloge du serveur ; `shutdown`.

## Résultats à consigner

Dans `docs/runbook/xm-facts.md` : H-ACC-01 (couverture), H-ACC-03 (stop-out en pourcentage), H-MT5-04 (codes
`last_error` observés), H-MT5-05 (heures des historiques), H-CLK-01 (décalage, en séance), H-SYM-03 (chemins des
symboles et classes d'actif). Ne jamais y recopier le numéro du compte ni aucun identifiant.

## En cas d'échec

- `Mt5ConnectionError` permanent (identifiants refusés, code inconnu) : aucune nouvelle tentative automatique ;
  vérifier la saisie au coffre-fort et le nom du serveur.
- `AccountVerificationError` : la session a été fermée aussitôt ; la raison (`ACCOUNT_REAL_REFUSED`,
  `ACCOUNT_LEVERAGE_MISMATCH`...) dit quel champ diffère de la configuration.
