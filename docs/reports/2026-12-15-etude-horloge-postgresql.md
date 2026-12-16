# Horloge et PostgreSQL : étude comparative de trois hébergements

Statut : **étude, sans aucune opération** (prompt V12, P0-4). Rien n'est installé, arrêté, redémarré ni réglé. Toute option
demande ensuite un accord distinct du propriétaire. Contexte et mesures : `2026-12-14-horloge-wsl2.md`.

## 1. Le problème à résoudre

La base `traderia_dev` tourne dans le conteneur `traderia-pg16` (127.0.0.1:5434), sur le noyau de WSL2. Ce noyau partage
une horloge réglée par jusqu'à quatre mécanismes (WSL 3.0.5) : elle **recule** de quelques millisecondes à 1,36 s,
toutes les 30 à 40 s. PostgreSQL lit cette horloge pour `now()` et `clock_timestamp()`. Plusieurs protections du projet
refusent alors d'avancer (« horloge de la base reculée »). C'est voulu, et cela rend toute suite PostgreSQL locale
inexploitable. **La CI GitHub sert de preuve PostgreSQL du code** ; elle ne prouve rien sur le poste.

**Critère de stabilité, commun aux trois options**, à mesurer sur l'horloge réellement lue par PostgreSQL :

- 30 min au repos, 30 min sous charge, puis 10 min après une sortie de veille ;
- zéro recul ;
- dérive inférieure à 0,01 % ;
- écart inférieur à 100 ms avec une référence extérieure.

Le critère ne se relâche pas : si l'option retenue échoue, on en change.

## 2. Usage du temps dans le code

| Usage | Source | Où | Sensible à un recul de l'horloge système ? |
| --- | --- | --- | --- |
| Durées, délais, cadence des requêtes | Horloge monotone de Python | `mt5/rate_limit.py`, `mt5/scheduler.py`, `mt5/session.py`, `mt5/adapter.py`, `storage/chained_log.py` | Non, en principe. La monotone de WSL2 avance aussi trop vite (+0,8 %) : les délais y sont faux, mais ils ne reculent pas |
| Événements, signatures, échéances, fenêtres d'évaluation | `Clock` injectée (UTC), `SystemClock` en service | Contrôle, cycles, commandes signées, passerelle de modèles, collecte, laboratoire, API | Oui : un recul peut rendre valable une commande déjà échue. Défenses : `ClockRegressionError` (`control/registry.py`), points de contrôle qui ne reculent jamais (`storage/checkpoints.py`), refus explicites |
| Identifiants `uuid7()` | `time.time()` direct (`core/ids.py`) | Partout | Oui, faiblement : un recul casse l'ordre chronologique des identifiants, pas leur unicité (74 bits aléatoires). À ne jamais utiliser comme preuve d'ordre |
| Barrières de visibilité | Horloge de la base, `clock_timestamp()` | `0006` (`lab.*_visibility`), hypothèse **H-LAB-VIS-01** : pas de recul au-delà de la marge de 5 s | Oui. La barrière par verrou est la preuve ; la marge ne couvre que les petits reculs |
| Budgets du courtier et des modèles, baux | Horloge de la base, `clock_timestamp()` | `0007`, `0008` : « seule référence commune : une horloge de poste reculée ne rend aucun budget » | Oui : un recul de la base réouvre une fenêtre de budget |
| Quarantaine des sources | `clock_timestamp()` | `0011`, `sources/pg_reader.py` | Oui |
| Horodatages par défaut | `now()` (heure de début de transaction) | `0001`, `0002`, `0009`, files | Oui, mais seulement pour l'ordre affiché |

**Un correctif côté Python ne règle pas les reculs de PostgreSQL.** `now()` et `clock_timestamp()` lisent l'horloge du
système qui héberge le serveur. Seul un serveur sur une horloge stable règle ce point. La monotone de Python ne peut pas
remplacer l'horloge de la base dans les barrières `0006`, `0007`, `0008` et `0011`, qui doivent être communes à tous les
processus.

## 3. Comparaison

| Critère | 1. PostgreSQL 16 natif sous Windows | 2. PostgreSQL sous WSL2 corrigé | 3. Machine indépendante ou VPS |
| --- | --- | --- | --- |
| **Coût** | 0 USD : binaires officiels de PostgreSQL 16 | 0 USD | Abonnement mensuel, de l'ordre de quelques USD à une vingtaine par mois pour un petit VPS. **À chiffrer sur les offres du jour avant toute décision**. Budget actuel : 0 |
| **Horloge** | Celle de Windows. Le 14/12 : 1,08 s d'avance, « non synchronisé », sauts à chaque sortie de veille (8 reprises dans la journée). **Non qualifiée** | Celle de WSL2. La correction officielle (#42427) n'existe qu'en préversion (3.1.0 du 11/12). Elle ne masque que `systemd-timesyncd`, et Docker Desktop continue de régler l'heure (reculs de 1 à 4 ms constatés ailleurs). **Échec attendu au critère « zéro recul »** | Linux serveur avec `chrony` : glissement sans saut, pas de veille. **Probablement la meilleure**, mais à prouver comme les autres |
| **Isolement** | Service distinct (nom, compte de service, dossier de données propres), port distinct (5435 par exemple, sur 127.0.0.1 seulement). Le service PostgreSQL 18 existant et ses données ne sont pas touchés ; port du 18 à relever avant | Aucun changement d'isolement. Mais la **mise à jour de WSL arrête toutes les distributions et tous les conteneurs** du poste, ceux des autres projets compris | Complet. Accès par tunnel chiffré seulement (SSH ou WireGuard), **aucun port PostgreSQL public** |
| **Migrations 0001 à 0011** | Même version majeure (16) que la CI et le conteneur ; aucune extension requise. Rôles `tia_*` recréés par `0001`. À prouver par la suite d'intégration complète sur une base jetable de la nouvelle instance | Inchangé | Même chose que l'option 1 |
| **Transfert de `traderia_dev`** | `pg_dump` du conteneur, restauration dans la nouvelle instance, comparaison des empreintes du schéma et des données (outil de sauvegarde du projet). La base reste en `0009` : aucune application de `0010`/`0011` pendant le transfert | Aucun transfert, mais un export complet avant la mise à jour | Même chose que l'option 1, à travers le tunnel |
| **Sauvegarde chiffrée et restauration éprouvée** | **Le chiffrement des sauvegardes n'est pas encore écrit** (`storage/db/backup.py` n'en a pas). Préalable commun aux trois options | Idem | Idem, avec en plus une copie hors du VPS |
| **Retour arrière** | Le conteneur `traderia-pg16` reste arrêté et intact. Revenir = rétablir le port 5434 dans `config/storage/database.yaml` et relancer le conteneur. Désinstaller le service ne touche pas au 18 | Réinstaller la 3.0.5 ; importer l'export seulement si la distribution est abîmée | Garder le conteneur local intact ; résilier le VPS après l'effacement vérifié des données |
| **Effets sur le poste** | Installation d'un service Windows : accord distinct | Redémarrage de WSL2 et de Docker : accord distinct, heure choisie | Aucun sur le poste ; un abonnement : accord distinct |

## 4. Le point qui décide : l'horloge de Windows

Un PostgreSQL natif hérite de l'horloge de Windows. Elle s'est remise à l'heure seule le 14/12 à 23:07 UTC, par un recul
d'environ 1,06 s. **Un recul d'une seconde dans la base suffit à déclencher nos refus.** Le critère du § 1 s'applique donc
à Windows avant tout choix de l'option 1. Ce qui pourrait le faire passer, chaque point demandant un accord distinct
(modification du système) :

- un service de temps Windows réglé pour corriger par glissement, sans saut, avec des sources fiables. Les seuils de saut
  sont à relever sur le poste ;
- pas de mise en veille pendant que la base sert ;
- une mesure du critère complet, veille comprise.

Si Windows échoue, l'option 1 tombe aussi, et il reste l'option 3.

## 5. Recommandation

1. **D'abord, une mesure en lecture seule de l'horloge de Windows**, selon le critère du § 1, sans rien installer. C'est la
   seule étape qui coûte zéro et décide entre les options 1 et 3. Elle demande un feu vert, parce qu'elle occupe le poste
   70 minutes et exige une mise en veille.
2. Si Windows passe : option 1, PostgreSQL 16 natif, instance dédiée, port distinct, sur accord d'installation.
3. Si Windows échoue : option 3, après chiffrage et accord de dépense. L'option 2 reste en attente d'une version stable de
   WSL, avec un échec probable tant que Docker Desktop règle l'heure.
4. Préalable commun : la sauvegarde chiffrée et sa restauration éprouvée, à écrire et à tester hors ligne.
5. D'ici là : aucune suite PostgreSQL locale sans un contrôle de 60 s sans recul. La CI reste la preuve PostgreSQL.

## 6. Ce que cette étude ne prouve pas

- Aucun chiffre de coût d'un VPS n'est vérifié ici.
- La stabilité de l'horloge de Windows n'a pas été mesurée selon le critère complet.
- La compatibilité réelle d'une instance native n'est pas testée : aucune instance n'existe.
