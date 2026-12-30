# ADR 0051 — Protocole 2 entre le connecteur et le gardien — v2

- De : chantier 6, porteur du code du gardien (Principal, 23:30). À relire par le chantier 1, côté Python ; Principal
  le soumet ensuite au propriétaire. Texte seul : aucun code, aucune branche.
- Sources :
  - mon texte `c6-correction-gardien-peut-fermer-v1` (`e16f1275…`) ;
  - le texte du chantier 1 `c1-gardien-cote-python-v1` (`af8d8964…`), avec ses points T1 à T4, I1 et I2 ;
  - la liste du 13/12, `docs/reports/2026-12-13-changements-contrats-gardien.md` ;
  - `mql5/README.md` de la variante S, limite « le battement publie un niveau, pas l'identité du verrou ».
- Base lue : `main` 730dad9 ; `lot1/gardien-s` 6dee01c.
- Numéro : 0051, attribué à l'atterrissage.
- **v2** : elle remplace la v1 (`c6-projet-adr-gardien-protocole-2-v1-90bd42ab`, qui reste dans 03). Elle intègre la
  relecture du chantier 1 (reçue avant 23:34), vérifiée dans le code de `main` 730dad9 :
  - `kill_switch.py`, l. 518-527 (`_adopt`) et 576-578 (`_origin`) ;
  - `core/signing.py`, l. 270-276 (`open_envelope`, avec comparaison canonique) ;
  - `core/contracts/control.py`, l. 197-198 (`guardian` inchangé pour un resserrement).

  Changements :
  - point 2, deux conditions sur `lock_seen` ;
  - point 3, la montée du contrat `Mandate` et ses effets ;
  - point 4, le simulateur des tests ;
  - un point 7, le numéro magique attendu.

---

> # ADR 00xx — Protocole 2 entre le connecteur et le gardien MQL5
>
> Statut : Approuvée le 2026-12-21, texte-proprietaire-1135.txt (proposée le 2026-12-20).
>
> ## Contexte
>
> Les ADR 0011 (protocole de fichiers) et 0027 (gardien rattaché au mandat signé) exigent un gardien vivant et
> conforme avant toute entrée. `EntryGate` refuse déjà l'entrée dans plusieurs cas : état du gardien absent, illisible,
> périmé ou daté du futur ; configuration absente ou différente de celle du mandat en vigueur ; verrou actif ; numéro
> magique du connecteur absent, nul ou confondu avec une stratégie ; issue inconnue.
>
> Quatre trous restent :
> 1. **Capacité de fermer.** Le gardien n'évalue ses autorisations de trading (`TradingAllowed()`) qu'au moment de
>    fermer. Un gardien chargé avec le trading algorithmique coupé passe le contrôle d'entrée.
> 2. **Numéro magique.** Le gardien ne publie pas celui avec lequel il ferme. Le contrôle ne connaît que celui de sa
>    propre configuration.
> 3. **Version.** Un gardien d'une autre version, avec la bonne configuration, passe le contrôle. Or la qualification
>    (AC1-25) porte sur une source et des empreintes précises.
> 4. **Identité du verrou reconnu.** Le battement publie un niveau, pas le verrou vu par le connecteur. Supposons
>    qu'un verrou du gardien soit effacé avant d'avoir été vu, pendant qu'un autre arrêt de même niveau est actif. Il
>    est alors pris pour reconnu, et sa levée suit celle de l'autre arrêt.
>
> `GuardianStatus`, `Heartbeat` et `GuardianRules` sont figés depuis le 2026-12-06. Toute modification de
> `Guardian.mq5` annule la qualification. Les changements sont donc groupés en **une seule montée**, faite avant toute
> qualification.
>
> ## Décision
>
> 1. **`GuardianStatus` v2** (`protocol` = 2), trois champs obligatoires :
>    - `can_close: bool`, recalculé à **chaque** cycle à partir de cinq indicateurs : terminal connecté, trading
>      algorithmique du terminal, case du programme, trading du compte, trading des experts sur le compte ;
>    - `trade_flags`, ces cinq booléens nommés, pour le diagnostic, sans aucune donnée de compte ;
>    - `guardian_magic: int` (≥ 1), la valeur du paramètre en vigueur dans le gardien.
>
>    Le gardien publie `TRADE_DISABLED` ou `TRADE_ENABLED` à chaque changement de `can_close`.
> 2. **`Heartbeat` v2** (`protocol` = 2), un champ obligatoire, `lock_seen` :
>    - c'est l'identité du verrou lu par le connecteur, (`origin`, `since_utc`) de `LockFile`, ou nul ;
>    - le gardien ne tient son propre verrou pour reconnu que si `lock_seen` désigne ce verrou, et non un autre de même
>      niveau ;
>    - la règle reste celle de `LockRule.mqh` et de son modèle exécutable, complétés de cette égalité ;
>    - **source durable** : `lock_seen` est tiré du journal durable de l'arrêt d'urgence, jamais d'une mémoire du
>      processus. Il survit ainsi au redémarrage du connecteur ;
>    - **couple brut** : quand un verrou du fichier est adopté, le journal garde, en plus de l'origine convertie, le
>      couple tel que lu, octet pour octet : `origin` et `since_utc`. Aujourd'hui, `_origin()` change tout texte
>      inconnu en `GUARDIAN`. `lock_seen` reprend ce couple brut ; sinon le gardien ne reconnaîtrait jamais son
>      verrou, qui resterait bloquant à vie ;
>    - **forme canonique** de `since_utc`, fixée par le contrat : UTC, ISO 8601, à la seconde, suffixe `Z`. Python et
>      MQL5 comparent des chaînes, jamais des dates reconverties ;
>    - hors de ces cas, `lock_seen` est nul et le verrou reste tenu : c'est le sens sûr.
> 3. **Version qualifiée** : `GuardianRules` gagne `qualified_ea_version`, une chaîne, nulle par défaut.
>    - Elle est signée avec le mandat, donc transmise par `GuardianConfig`.
>    - Nulle, aucune entrée n'est permise. Le contrôle compare `ea_version` publiée à cette valeur, jamais à une valeur
>      écrite en dur côté Python.
>    - Le gardien refuse une configuration dont la valeur diffère de sa propre `EA_VERSION` : il publie un événement,
>      garde la dernière configuration valide et laisse `config_sha256` refléter ce refus.
>    - C'est une **montée du contrat `Mandate`**, par son champ imbriqué `guardian`. `open_envelope` compare la forme
>      canonique du document validé à la charge signée, et la forme validée porte le nouveau champ, même nul. Un
>      mandat signé avant cette ADR **ne repasse donc plus la vérification** à son enregistrement.
>    - Le changement de `qualified_ea_version` n'est jamais un resserrement (`mandate_change_is_tightening` exige
>      `guardian` inchangé). Il prend donc effet tout de suite en démo, et après le délai de 24 h en réel.
> 4. **Contrôle d'entrée.** `assess_guardian` ajoute quatre refus, et `EntryGate` passe le numéro attendu :
>    - `can_close` faux ;
>    - `guardian_magic` différent du numéro attendu ou confondu avec une stratégie ;
>    - `ea_version` différente de `qualified_ea_version`, ou celle-ci nulle ;
>    - un état de protocole 1.
>
>    Le simulateur des tests (`tests/guardian_support.py`) écrit le protocole 2 **dès la montée**, dans le même
>    changement ; sinon les bancs `FakeBroker` qui branchent `EntryGate` refuseraient tout.
> 5. **Sorties.** Rien ne change : réductions et fermetures ne passent jamais par le contrôle d'entrée.
> 6. **Une seule source qualifiée** : variante S, protocole 2 et règle du programme silencieux ensemble, `EA_VERSION`
>    0.4.0, sur une branche neuve issue de `lot1/gardien-s` 6dee01c, tests d'abord. La 0.3.0, compilée à l'essai le
>    2026-12-22, n'est ni qualifiée ni chargée. Une source modifiée après une compilation prend un nouveau numéro avant
>    la suivante.
> 7. **Numéro magique attendu** : il reste dans la configuration du connecteur (`EntryGate.guardian_magic`). Il n'entre
>    pas dans le mandat : on ne le signe pas deux fois.
>
> ## Conséquences
>
> - Montée de version des trois contrats. Export de `schemas/`, puis `npm run contracts:gen` et `npm run check` dans
>   `ui/` (le fichier `ui/src/contracts/generated.ts` porte ces contrats).
> - Un mandat signé avant cette ADR n'a pas de `qualified_ea_version`. Il ne repasse plus la vérification à son
>   enregistrement et ne permet aucune entrée tant qu'un nouveau mandat n'est pas signé. C'est le cas de R1, à signer
>   en v3 après cette ADR. Deux tests l'accompagnent :
>   - les registres existants se relisent : le registre relit par `model_validate`, sans contrôle canonique ;
>   - les sorties sous l'ancien mandat continuent de fonctionner : dernier mandat signé et registre virtuel.
> - Le journal de l'arrêt d'urgence gagne le couple brut du verrou adopté. Cela vaut pour tout journal durable déjà
>   écrit : un ancien enregistrement sans couple donne `lock_seen` nul, ce qui est le sens sûr.
> - Le simulateur de gardien des tests écrit le protocole 2. Aucun banc ne fixe d'avance un état « capable ».
> - La suite complète sur jeton est exigée au SHA fusionné : `mql5/`, `mt5/entry_gate.py`, contrats figés.
> - La qualification (compilation, auto-test, testeur, AC1-25) part de cette source, et d'aucune autre.
>
> Limites :
> - `can_close` vrai ne promet pas qu'une fermeture sera exécutée : marché fermé, prix absent, quota épuisé.
> - `guardian_magic` est déclaré par le gardien lui-même. L'attribution réelle se vérifie dans l'historique des
>   transactions.
> - Jusqu'à 10 s séparent une coupure de son constat (tolérance de lecture de l'état, H-GUARD-02).
> - La règle du verrou change de forme. Son modèle exécutable et l'auto-test MQL5 doivent rester égaux.
>
> ## Alternatives écartées
>
> - **Événements seuls, sans champ** : un événement `TRADE_DISABLED` lu dans l'historique de l'état. Il est fragile
>   (événement ancien, déduplication) et ne permet aucun refus sûr.
> - **Lecture par le connecteur seul** (mesure provisoire I2 du chantier 1) : elle couvre trois des cinq indicateurs,
>   ni la case du programme ni un gardien sur un autre terminal. Elle reste possible en attendant, mais ne remplace
>   pas le protocole 2.
> - **Deux montées** (statut maintenant, battement plus tard) : chaque montée touche `Guardian.mq5` et oblige à tout
>   requalifier. Écartée.
> - **Version écrite en dur côté Python** : elle couple le code au résultat d'une qualification. Écartée au profit du
>   mandat signé.

---

## Relecture du chantier 1 : intégrée

| Point de la v1 | Réponse du chantier 1 | Dans la v2 |
| --- | --- | --- |
| 1, `lock_seen` après redémarrage | Oui, à deux conditions : journal durable et couple brut ; forme canonique de `since_utc` | Point 2 |
| 2, porteur de la version | `GuardianRules`, avec trois conséquences : montée de `Mandate`, resserrement, numéro magique hors du mandat | Point 3, point 7 et conséquences |
| 3, T4 | Hors de l'ADR : d'accord | Inchangé |
| Ajout | Simulateur des tests au protocole 2 dès la montée | Point 4 |

Rien ici ne réduit les 300 ordres d'AC1-29, n'abaisse une fenêtre ni n'accélère les transactions : quatre refus
d'entrée s'ajoutent, aucun n'est retiré.

Aucun secret, mot de passe, clé, jeton, login, numéro de compte, serveur, solde, équité ni chemin du coffre dans ce
texte.
