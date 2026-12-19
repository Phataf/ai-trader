# Horloge de WSL2 : mesure, essai de correction et plan

Statut : **les deux essais autorisés ont échoué, tout est remis en place (§ 6). Le propriétaire ne veut pas d'un nouvel essai, ni de
redémarrage, sans son accord.** Diagnostic en lecture seule et remède proposé : § 8, qui remplace les options 2 et 3 du § 7. D'ici là, aucune
suite PostgreSQL locale.

## 1. Mesure, avant toute modification

Le 2026-12-13, de 22:58:52 à 23:00:32 UTC, en lecture seule, contre l'horloge monotone de Windows :

| Horloge | Vitesse entre deux sauts | Sauts en arrière en 100 s | Écart final avec l'UTC de Windows |
| --- | --- | --- | --- |
| UTC de Windows | 0,00 % | 0 | — |
| UTC de WSL2 (Ubuntu) | +0,81 % | 3, d'environ 0,2 s | +103 ms |
| PostgreSQL (conteneur jetable) | +0,81 % | 3, aux mêmes instants | +103 ms |
| Monotone de WSL2 | +0,82 % | 0 | — |
| Matérielle de WSL2 (`MONOTONIC_RAW`) | 0,00 % | 0 | — |

Le compteur matériel est juste : seul son **réglage par logiciel** est faux. `traderia-pg16` partage le même noyau. Le
2026-12-13 à 11:20 UTC, la dérive mesurée était de +2,6 % : elle varie.

## 2. Essai autorisé

À 23:03:59 UTC, aucune session PostgreSQL ouverte, `tick` remis une fois à `10000` par `adjtimex`. **En 5 secondes, il était
réécrit à `10198`**, et les sauts ont continué pendant les 150 s de suivi. Rien n'est resté de l'essai : il n'y a rien à
annuler. Aucun service arrêté, aucun fichier modifié.

## 3. Cause

**Établi.** Deux mécanismes corrigent la même horloge :

- `systemd-timesyncd`, dans Ubuntu-22.04, interroge `ntp.ubuntu.com` toutes les 32 s. Les sauts en arrière suivent
  ce rythme, et celui relevé à 23:00:38 tombe à la seconde près sur une de ses réponses ;
- un second réécrit `tick` environ toutes les 8 s. Il reste actif quand on lui impose une autre valeur.

**Probable, non prouvé.** Le second est la synchronisation propre à WSL2 avec Windows : elle n'est pas visible depuis la
distribution. Chacun prend les corrections de l'autre pour une dérive, et en rajoute. Canonical recommande de désactiver
`systemd-timesyncd` sous WSL quand la synchronisation avec Windows suffit, pour éviter ce conflit :
<https://documentation.ubuntu.com/wsl/stable/explanation/time-sync/>.

## 4. Plan proposé le 2026-12-14, essayé puis abandonné (§ 6)

| Étape | Action | Retour arrière |
| --- | --- | --- |
| 1 | Vérifier qu'aucun test ni client PostgreSQL ne tourne | — |
| 2 | `systemctl stop systemd-timesyncd` dans Ubuntu-22.04 | `systemctl start systemd-timesyncd` |
| 3 | Laisser 3 min de stabilisation, puis mesurer 5 min avec le même outil | — |
| 4 | Réussite : aucun saut en arrière, dérive sous 0,01 %, écart avec Windows sous 100 ms | Sinon : redémarrer le service et s'arrêter |
| 5 | Mesurer encore pendant la première suite PostgreSQL | Arrêt de la suite au premier saut |

- **Effet** : toutes les distributions et tous les conteneurs de ce poste partagent cette horloge. Aucun ne s'arrête.
- **Durée** : l'arrêt ne survit pas à un redémarrage de WSL2. La désactivation durable (`systemctl disable`) serait une
  demande séparée, après quelques jours de mesures.
- **Pourquoi un accord** : l'autorisation portait sur une correction sans arrêt ; celle-ci arrête un service du système.
- **Si cela échoue** : il reste le redémarrage de WSL2, qui arrête `traderia-pg16` et demande un accord distinct.

## 5. Suites touchées

| Suite | État |
| --- | --- |
| `coord/pg-tests-protection` `b043d58` | interrompue par les sauts : à refaire |
| `coord/db-login-cible` `2d51fad` | jamais lancée à ce commit : à faire |
| `lot1/arret-urgence` `43a43b4`, `lot1/gardien-passerelle` `fbdb94a` | jamais lancées : à faire |
| PR n°48, n°49, n°50 | `integration-pg` verte sur GitHub, dont l'horloge n'est pas concernée : rien à refaire |
| Suites locales vertes antérieures au 2026-12-13, 08:35 UTC | horloge non mesurée à ce moment ; les têtes publiées sont couvertes par la CI |

À prévoir au 1.10 : contrôle de l'horloge de la base au démarrage et après chaque sortie de veille.

## 6. Arrêt temporaire de `systemd-timesyncd`, le 2026-12-14 : échec

Journal : `Documents\tia-journaux\coord\horloge-arret-timesyncd-2026-12-14.log`. Aucun client PostgreSQL connecté, aucun autre
conteneur du projet actif.

| Moment (UTC) | Mesure | Sauts en arrière | Vitesse |
| --- | --- | --- | --- |
| 19:54:56, avant | 75 s | 6, jusqu'à 1,36 s | +5,2 % |
| 19:56:19 | Service arrêté, 3 min d'attente | — | — |
| 19:59:10, après | 300 s | **10, de 0,30 à 0,45 s**, toutes les 30 s environ | +1,12 % |
| 20:04:27 | **Service relancé** : actif, activé au démarrage | — | — |

Mieux, mais loin du critère (aucun saut). WSL2, Docker et les conteneurs n'ont pas été arrêtés ; rien de permanent n'a changé.
L'horloge étant commune à tout WSL2, on ne peut pas affirmer que les autres projets n'ont rien vu.

**Second constat : Windows a 1,08 s d'avance** sur l'heure vraie (trois serveurs d'accord à 10 ms près) et se dit non synchronisé.
WSL2 suivait donc Windows, en avance, pendant que `systemd-timesyncd` suivait l'heure vraie.

**Cause.** Défaut public de WSL, avec la même version que ce poste (WSL 3.0.5, noyau 6.18.58.1) : signalements
[42334](https://github.com/microsoft/WSL/issues/42334), [42426](https://github.com/microsoft/WSL/issues/42426) et
[42429](https://github.com/microsoft/WSL/issues/42429). Jusqu'à quatre mécanismes règlent la même horloge : `systemd-timesyncd`, le
service propre à WSL, la synchronisation implicite du noyau (`timesync_implicit`) et Docker Desktop, toutes les 30 secondes. En
arrêter un seul ne suffit pas. D'après ces signalements, arrêter le premier **et** le troisième ramène les sauts à 2 ms au plus.

Microsoft a fusionné le 2026-12-07 une correction qui désactive `systemd-timesyncd`
([42427](https://github.com/microsoft/WSL/pull/42427)). La version stable est encore la 3.0.5, du 2026-11-03. La 3.1.0, du
2026-12-11, est une préversion ; son contenu n'a pas été vérifié.

## 7. Nouveau plan, à autoriser

**Option 1, recommandée : ne plus dépendre de cette horloge pour publier.** Ouvrir en **brouillon** les PR des quatre branches déjà
autorisées. GitHub y lance la même suite PostgreSQL complète, sur une horloge saine. Rien ne change sur le poste. Une PR ne sort du
brouillon qu'avec ses cinq contrôles verts et la revue. Ordre : `coord/pg-tests-protection`, `coord/db-login-cible`,
`lot1/arret-urgence`, `lot1/gardien-passerelle`.

**Option 2, pour réparer le poste : second essai temporaire.**

| Étape | Action | Retour arrière |
| --- | --- | --- |
| 1 | Mêmes vérifications : aucun client, aucun test | — |
| 2 | Arrêter `systemd-timesyncd` | Le relancer |
| 3 | Écrire `N` dans `/sys/module/hv_utils/parameters/timesync_implicit` | Y écrire `Y` |
| 4 | Attendre 15 min, puis mesurer 5 min | — |
| 5 | Réussite : aucun saut de plus de 20 ms, vitesse sous 0,01 % | Sinon : tout remettre et s'arrêter |

Effet sur tout WSL2, sans arrêt. Les deux réglages disparaissent au prochain redémarrage de WSL2. Le seuil de 20 ms est moins strict
que « aucun saut », car Docker Desktop continue de régler l'heure. **Les tests qui exigent une horloge qui ne recule jamais peuvent
donc encore échouer.**

**Option 3, plus tard :** mise à jour de WSL quand une version stable contient la correction. Elle redémarre WSL2 : accord distinct.

**À part :** remettre Windows à l'heure (`w32tm /resync`, console élevée, par le propriétaire). Utile aux horodatages de trading, sans
effet sur les sauts.

**Contrôle préalable, quelle que soit l'option.** Avant toute suite PostgreSQL locale : mesurer l'horloge 60 s. Un saut en arrière ou
une dérive au-dessus de 0,1 % interdit la suite. Un arrêt temporaire ne survit pas à un redémarrage : ce contrôle est à refaire
chaque fois.

## 8. Diagnostic en lecture seule et remède proposé, le 2026-12-14 à 23:30 UTC

Rien n'a été arrêté, écrit ni réglé.

### Inventaire

| Élément | Constat |
| --- | --- |
| Windows | 10.0.19045.6466 ; service de temps actif, source `time.windows.com` |
| WSL | 3.0.5.0, noyau 6.18.58.1-1 ; `Ubuntu-22.04` et `docker-desktop` partagent ce noyau, donc cette horloge |
| Docker | Moteur 29.2.1 |
| Réglages simultanés | `systemd-timesyncd` actif (interrogation toutes les 32 s), `timesync_implicit` à `Y`, `/dev/ptp_hyperv` présent |
| Source matérielle | `hyperv_clocksource_tsc_page` |
| Événements Windows du jour | 8 reprises après une veille ou un arrêt, d'où des sauts en avant de quelques minutes à 3 h ; au moins 9 échecs DNS du client de temps |

### Windows s'est remis à l'heure

À 23:07:28 UTC, le service de temps de Windows a reculé l'horloge d'environ **1,06 s**. À 23:20, écart de +4 à +9 ms avec
`time.windows.com`, et de −15 à −36 ms avec `pool.ntp.org`. `w32tm /resync` n'est donc plus nécessaire aujourd'hui. Windows se déclare encore
« non synchronisé », et peut dériver de nouveau pendant une coupure réseau.

### Mesure de WSL2, 10 minutes, contre son horloge matérielle monotone

| Moment (UTC) | Sauts en arrière de plus de 2 ms | Le plus grand | Dérive en 5 min |
| --- | --- | --- | --- |
| 23:21:12 à 23:26:12, charge légère non contrôlée | 10 | 135 ms | −89 ms |
| 23:26:12 à 23:31:12, deux processeurs occupés en plus | 7 | 22 ms | −11 ms |

Vers 19:55, les sauts allaient jusqu'à 1,36 s. Ils diminuent depuis que Windows et les serveurs de temps donnent la même heure : c'est cohérent
avec deux correcteurs qui se disputaient 1,08 s d'écart. Ce n'est pas une preuve. **L'horloge recule encore environ toutes les 30 à 40 s. Elle
n'est pas stable.** Des contrôles de code tournaient pendant ces mesures : elles ne disent rien de l'effet propre de la charge.

### La correction officielle, et sa limite

- La correction [42427](https://github.com/microsoft/WSL/pull/42427) est dans la **3.1.0**, vérifié dans l'historique et la note de version.
  Cette 3.1.0 est une **préversion** du 2026-12-11. La dernière version stable, 3.0.5, ne la contient pas.
- Elle masque `systemd-timesyncd`, et rien d'autre. Dans un [essai publié](https://github.com/microsoft/WSL/issues/42334) sur la même version de
  WSL, ce service désactivé, il restait des reculs de 1 à 4 ms toutes les 30 s. Ils cessaient quand Docker Desktop était arrêté. La mise à jour
  devrait donc réduire fortement les sauts, **sans les supprimer** tant que Docker Desktop tourne.

### Recommandation

| Besoin | Réponse | Accord demandé |
| --- | --- | --- |
| **Prouver le code maintenant** | Les machines de GitHub : horloge indépendante, PostgreSQL 16.15, aucun changement sur le poste | Publication en brouillon, branche par branche |
| **Réparer le poste** | Attendre une version **stable** de WSL qui contient la correction, puis la procédure ci-dessous | Oui, le jour venu |
| **Base persistante et recette opérationnelle sur le poste** | Attendre la preuve de stabilité. Si la mise à jour ne suffit pas : PostgreSQL 16 installé directement sous Windows, ou une machine indépendante | Oui, installation distincte |

Non recommandé : la préversion, sur un poste qui porte d'autres projets.

**Procédure pour la mise à jour, à ne lancer qu'après accord :**
1. Prévenir : elle arrête **toutes** les distributions et tous les conteneurs du poste, ceux des autres projets compris. Choisir l'heure.
2. Relever la version, les conteneurs actifs et les réglages. Garder une copie de `.wslconfig` et l'installateur officiel de la 3.0.5.
3. Sauvegarder `traderia_dev` et vérifier la restauration. Arrêter les conteneurs proprement, puis exporter `Ubuntu-22.04` (`wsl --export`) et
   garder l'export. Les volumes de Docker ne sont pas dans cet export : chaque base des autres projets demande sa propre sauvegarde.
4. `wsl --shutdown`, puis installation de la version stable.
5. Relancer, comparer les données de `traderia_dev`, puis mesurer.
6. Retour arrière : réinstaller la 3.0.5. Importer l'export seulement si la distribution est abîmée.

**Preuve de stabilité exigée**, sur Windows, WSL2 et PostgreSQL en même temps : 30 minutes au repos, 30 minutes sous charge, puis 10 minutes
après une sortie de veille. Aucun recul de l'heure de PostgreSQL, dérive sous 0,01 %, écart avec une référence extérieure sous 100 ms. Si seuls
restent des reculs de quelques millisecondes dus à Docker Desktop, la preuve **échoue** ; on choisit alors PostgreSQL hors de WSL2, sans relâcher
le critère ni les tests.
