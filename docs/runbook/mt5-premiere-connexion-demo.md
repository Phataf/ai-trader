# Première connexion du connecteur MT5 au compte de démo (lecture seule)

Procédure du jalon 1.4. **Elle n'est lancée qu'avec l'accord explicite du propriétaire.** Elle ne transmet aucun
ordre : l'adaptateur est construit en lecture seule (`trading_enabled=False`), `order_check` et `order_send` sont
refusés avant tout appel, et une garde statique (`tests/unit/test_mt5_demo_guard.py`) interdit tout appel d'envoi dans
les tests en démo. Aucun compte réel n'est visé : la configuration n'admet que `mode: DEMO` et des `account_ref`
`xm-demo-*`, et l'adaptateur ferme la session si le compte rapporté n'est pas un compte de démo.

## Préalables (propriétaire)

1. Terminal MT5 du compte installé à l'emplacement de la configuration, connecté une première fois à la main au compte
   de démo, bouton « Algo Trading » indifférent (aucun ordre n'est envoyé). Seule une **instance portable dédiée au
   compte** est admise (`C:\TraderIA\terminals\xm-demo-a\terminal64.exe`, `portable: true`), avec ce seul compte dans
   sa liste : une installation partagée peut en contenir d'autres. Le mot de passe investisseur (lecture seule)
   suffit : la vérification de session ne contrôle pas `trade_allowed`.
2. **Serveurs MCP intégrés éteints** dans le terminal **et** dans MetaEditor (Outils > Options > MCP : décocher
   « Enable internal server » ; assistant IA : « Trading » désactivé). Ils exposeraient le passage d'ordres hors de la
   chaîne de contrôle. Tout test en démo échoue si quelque chose écoute sur `127.0.0.1:22345` ou `127.0.0.1:22346`
   (précondition de `tests/demo/conftest.py`). Vérification manuelle :

   ```powershell
   Get-NetTCPConnection -State Listen -LocalPort 22345,22346 -ErrorAction SilentlyContinue
   ```
3. `config/demo/accounts.yaml` copié de `accounts.example.yaml`, avec le numéro (`login`) et le nom exact du serveur
   (`server`) du compte de démo, la devise et le levier attendus. Aucun mot de passe dans ce fichier.
   **Ce fichier est local au poste et au VPS, saisi par le propriétaire, et jamais commité** : le dépôt est public et
   un numéro de compte avec son serveur identifie le propriétaire, même sans secret. Il figure dans `.gitignore`
   (vérifié par `tests/unit/test_mt5_accounts_official.py`) ; seul `accounts.example.yaml`, aux valeurs fictives, est
   suivi. Ne recopier le numéro du compte dans aucun document, message ni journal.
4. Mot de passe saisi par le propriétaire lui-même, saisie masquée :

   ```powershell
   uv run traderia vault set xm-demo-a.password
   ```

## Lancement (après un accord du propriétaire pour cet essai-là)

```powershell
uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_readonly.py -p no:cacheprovider --no-cov
```

Commandes à lancer depuis la racine du dépôt, sur le poste où le terminal est installé. Si le terminal est ensuite
basculé à la main sur un autre compte, l'attestation des lectures échoue et la session est fermée.

Le test : `initialize` sur le terminal du compte ; vérification (DÉMO, numéro, serveur, devise, levier, couverture,
stop-out en pourcentage) ; provenance `XM_DEMO` seulement avec le paquet officiel ; lecture du compte, du terminal, du
catalogue des symboles (50 premiers) et d'un dernier prix (dont rien n'est déduit : il peut être ancien) ; attestation
de la lecture (même session de bout en bout, compte relu et conforme) ; `shutdown`.

## Deuxième étape (accord distinct du propriétaire, marché ouvert) : convention des horodatages

**Jamais lancée sur un vrai terminal sans un accord du propriétaire donné pour cet essai-là.** L'accord de la première
étape ne suffit pas. Une commande `-m demo` sans nom de fichier lancerait aussi cet essai : toujours nommer le fichier
accordé.

En semaine, hors fermeture quotidienne, pour que des ticks arrivent pendant la mesure :

```powershell
uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_timestamps.py -p no:cacheprovider --no-cov
```

L'expérience relève le dernier prix de trois paires majeures, une fois par seconde et par symbole, et ne retient que
les ticks apparus entre deux relevés. Elle confronte chaque mesure à la convention documentée (heures en UTC, aucune
conversion), vérifie que `copy_ticks_range` et `copy_rates_range` emploient la même échelle, et écrit un rapport JSON
dans `var/experiments/` (hors dépôt ; référence du compte seulement). Variable facultative :
`TRADERIA_PROBE_SYMBOLS=EURUSD,GBPUSD` pour imposer les symboles (noms exacts du catalogue XM).

- Marché fermé : test ignoré, aucune conclusion.
- Mesure contradictoire : le test échoue, la normalisation est bloquée ; la décision revient au propriétaire.
- À rejouer de part et d'autre des changements d'heure de 2027 : 14 mars (États-Unis), 28 mars (Europe), 31 octobre
  (Europe), 7 novembre (États-Unis). Sous la convention UTC, l'écart mesuré reste nul ; seuls les horaires de séance,
  en heure du serveur, se déplacent (H-CLK-03).

## Résultats à consigner

Dans `docs/runbook/xm-facts.md` : H-ACC-01 (couverture), H-ACC-03 (stop-out en pourcentage), H-MT5-04 (codes
`last_error` observés), H-MT5-05 (même échelle de temps pour les trois fonctions), H-CLK-01 et H-CLK-02 (convention
des horodatages, sur ticks vivants), H-SYM-03 (chemins des symboles et classes d'actif). Ne jamais y recopier le
numéro du compte ni aucun identifiant.

## En cas d'échec

- `Mt5ConnectionError` permanent (identifiants refusés, code inconnu) : aucune nouvelle tentative automatique ;
  vérifier la saisie au coffre-fort et le nom du serveur.
- `AccountVerificationError` : la session a été fermée aussitôt ; la raison (`ACCOUNT_REAL_REFUSED`,
  `ACCOUNT_LEVERAGE_MISMATCH`...) dit quel champ diffère de la configuration.
