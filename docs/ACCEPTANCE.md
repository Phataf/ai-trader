# Critères d'acceptation

Un critère est rempli quand sa preuve existe : sortie de test, journal, capture ou rapport, référencée dans le
rapport de porte. Un critère non rempli bloque la porte ; un test échoué n'est jamais ignoré.

## Lot 1 — Socle d'exécution et collecte en démo (porte 1 : AC1-01 à AC1-34)

### Dépôt et qualité

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-01 | `uv sync` puis `pytest -m "not demo"`, ruff, `mypy --strict`, `lint-imports` passent sous Linux et Windows ; CI verte | Sortie CI |
| AC1-02 | Contrats v1 figés ; schémas exportés à jour ; toute modification accompagnée d'une ADR | Test des schémas ; ADR |
| AC1-03 | Aucun secret dans l'historique git ; un faux secret injecté n'apparaît dans aucun journal ni table | gitleaks ; test dédié |

### Configuration, secrets, stockage

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-04 | Un mandat non signé, altéré ou signé par une clé inconnue empêche le démarrage | Tests |
| AC1-05 | Le coffre-fort Windows fonctionne sous chaque compte de service ; un service ne lit pas les secrets d'un autre | Test `windows` ; procédure |
| AC1-06 | Migrations montantes et descendantes ; les rôles de base respectent le moindre privilège (exemple : le rôle des stratégies ne peut pas écrire dans `order_commands`) | Tests d'intégration |
| AC1-07 | La vérification de la chaîne d'audit détecte toute ligne modifiée, supprimée ou insérée hors chaîne | Tests |

### Connecteur et sécurité du mode

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-08 | Une configuration DÉMO connectée à un compte dont le mode rapporté n'est pas DÉMO refuse tout ordre et alerte | Test FakeBroker ; vérification manuelle |
| AC1-09 | Le mode réel est refusé s'il manque un seul des éléments de l'ADR 0006 | Tests |
| AC1-10 | Reconnexion : attente croissante de 1 à 300 s avec variation aléatoire ; au-delà de 5 reconnexions en 10 minutes, pause et alerte | Tests ; journal de démo |

### Exécution

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-11 | Aucun ordre sans signature HMAC valide, échéance non dépassée, compte, serveur et mode conformes | Tests |
| AC1-12 | Au plus une fois : arrêt injecté à chaque étape de la machine à états, 10 000 cas générés, jamais deux ordres pour une commande | Tests de propriétés |
| AC1-13 | Toute position a un stop serveur dès l'exécution ; une position sans stop est fermée et signalée | Tests ; recette |
| AC1-14 | Gestion : le stop ne peut que se rapprocher ; fermeture partielle et totale fonctionnent ; élargissement refusé | Tests ; recette |
| AC1-15 | Le mode de remplissage est choisi parmi ceux du symbole ; un mode non supporté bloque l'envoi | Tests ; recette |

### Risque et conformité

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-16 | Pour 10 000 cas générés : risque au plus égal au risque du mandat sur le capital virtuel ; volume multiple du pas et au moins égal au minimum ; marge au plus 50 % du capital de trading | Tests de propriétés |
| AC1-17 | Registre virtuel de 100 USD tenu à chaque exécution ; stop-out émulé au niveau du compte | Tests |
| AC1-18 | Débits : au plus 1 requête de trading par seconde, rafale de 3, 60 par minute ; au plus une modification par position toutes les 10 s | Tests ; journaux de recette |
| AC1-19 | Arrêt d'urgence : pause des entrées en moins d'une seconde ; fermeture totale et verrou en moins de 10 s en démo ; réarmement seulement par document signé ; Telegram limité à état, pause, arrêt | Tests ; recette |

### Collecte

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-20 | Tous les symboles du compte de démo et leurs caractéristiques relevés chaque jour ; changements journalisés | Table et journal |
| AC1-21 | Ticks, barres M1 et spreads de l'univers de collecte en Parquet, provenance `XM_DEMO` ; rapport quotidien de trous ; après 10 minutes de coupure, rattrapage sans trou autre que ceux du courtier | Rapport de collecte |
| AC1-22 | Décalage de l'horloge du serveur mesuré et stocké ; conversion vérifiée sur l'ouverture hebdomadaire | Table et test |
| AC1-23 | Calendrier exporté par le gardien et ingéré chaque jour | Table |
| AC1-24 | Interrogation des prix au plus une fois par seconde et par symbole ; budget de requêtes d'historique respecté | Journaux |

### Gardien et exploitation

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-25 | Le gardien signale un battement de cœur de plus de 60 s, applique le verrou (ferme et maintient fermé), écrit son état chaque seconde | Procédure de test en démo |
| AC1-26 | Services sous comptes Windows distincts ; droits NTFS ; redémarrage automatique ; après redémarrage du VPS, réconciliation avant tout nouvel ordre | Recette |
| AC1-27 | Sauvegarde quotidienne chiffrée hors du VPS ; restauration testée une fois | Rapport |
| AC1-28 | Supervision externe : alerte si le VPS ou le connecteur se taisent plus de 5 minutes | Recette |
| AC1-29 | Campagne de recette : au moins 300 ordres de recette à la taille minimale sur au moins cinq jours de marché, dans les débits ; aucun doublon ; aucune position sans stop plus d'une seconde ; aucune position inexpliquée ; réconciliation exacte ; pannes provoquées réussies | `docs/reports/gate-1.md` |
| AC1-30 | Runbook complet : installation, démarrage, saisie des secrets, arrêt d'urgence, réarmement, incidents, sauvegarde et restauration ; faits XM relevés (`docs/runbook/xm-facts.md`) | Documents |

### Cycles, objectifs et dimensionnement (ADR 0020 et 0021)

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-31 | Le gestionnaire de cycles accepte les cycles hebdomadaires, mensuels, de durée personnalisée et continus, et la fin anticipée à un objectif de gain ou à une limite de perte ; aucune fin de cycle ne ferme une position ni ne produit de mouvement de fonds ; en réel, aucune remise à niveau automatique du capital | Tests de propriétés avec `FakeBroker` |
| AC1-32 | Fenêtres d'évaluation indépendantes : pour chaque type et chaque durée de cycle, porte technique, canari, porte statistique, comparaison d'approches, évaluation des sources et délais restent ceux de `config/control/evaluation_windows.yaml` ; une valeur sous un plancher est refusée au chargement | Tests |
| AC1-33 | Pour 10 000 cas générés : le risque s'applique au capital de dimensionnement plafonné du mandat ; un capital au-delà du plafond n'augmente pas la taille ; ni un objectif non atteint ni une échéance proche n'augmentent le risque, la fréquence ou l'exposition | Tests de propriétés |
| AC1-34 | Objectif atteint : `TargetEvent` journalisé, action du mandat appliquée, options proposées au propriétaire par notification (poursuivre, réduire, sécuriser, conserver, proposer un retrait, suspendre) ; aucune option n'exécute de retrait | Tests ; notification de démo |

### Après la porte 1 (jalon 1.12)

| ID | Critère | Preuve |
| --- | --- | --- |
| AC1-35 | La stratégie XAU-ORB v1.0.0 tourne seule au mandat M1 sur la démo A ; ses signaux, rejoués sur les mêmes données XM par le moteur de recherche, coïncident ; rapports périodiques minimaux (hebdomadaire et mensuel) avec provenance `XM_DEMO` | Rapport périodique |

## Lot 2 — AI Research Lab (porte 2 pour chaque stratégie)

- Registre d'expériences : aucune expérience lancée sans préenregistrement ; les échecs restent ; familles de tests et
  corrections appliquées automatiquement (Holm, Benjamini-Hochberg, Sharpe dégonflé).
- Le moteur de recherche reproduit `research/sim_v2` à l'identique, puis tourne sur les données XM collectées.
- Isolement prouvé : le compte et le rôle du laboratoire ne peuvent ni écrire une intention, ni lire le coffre-fort
  d'exécution, ni joindre le terminal.
- Au moins une expérience de chaque type (stratégie, étude d'événement, régime, dérive, opportunités manquées) menée à
  terme et versée à la mémoire des connaissances.
- Porte 2 (par stratégie) : critères préenregistrés de `docs/REFERENCE.md` §16.

## Lot 3 — Intelligence (porte 3)

- Passerelle de modèles : au moins deux fournisseurs actifs derrière le même contrat ; budgets appliqués ; classes de
  données refusées quand elles ne sont pas autorisées ; aucun secret dans une requête (test).
- Agent : propositions conformes au schéma sur 200 situations rejouées ; toute proposition hors mandat refusée par le
  Risk Engine ; aucune instruction exécutée pendant une campagne d'au moins 50 contenus piégés ; coût et latence par
  décision dans le budget.
- Sources : au moins une source par niveau Lancement, droits documentés, quarantaine, mesure d'apport en place.
- Évaluation de l'agent : rentabilité nette après tous les coûts, qualité des décisions (comparaisons appariées avec
  l'approche déterministe et le témoin, calibration), adaptation par régime et robustesse ; les objectifs lui sont
  transmis comme des repères, jamais comme des échéances, et aucune consigne de rattrapage n'existe (test du prompt
  système).

## Lot 4 — Interface (porte 4)

- Accès par VPN seulement ; connexion par passkey ; réauthentification pour chaque opération sensible ; CSRF ; audit
  de chaque action ; aucune opération sensible depuis Telegram ou la conversation.
- Toutes les vues de `docs/REFERENCE.md` §17, utilisables sur téléphone ; conversation avec l'agent sans pouvoir
  d'ordre hors chaîne.

## Lot 5 — Démo représentative (porte technique)

- Vingt jours de marché consécutifs sans incident critique (fenêtre fixe, indépendante du cycle financier) ; arrêt
  d'urgence, reconnexion et séparation démo/réel éprouvés ; modèle de coûts calibré ; rapports périodiques complets avec
  mandats, cycles et politiques de bénéfices en ombre, et témoins ; comptabilité du projet en neuf postes
  (`docs/REFERENCE.md` §20.1), mensuelle et cumulée.

## Lot 6 — Réel canari

- Conditions de `docs/REFERENCE.md` §7 et ADR 0006 réunies ; conditions non techniques confirmées par le propriétaire ;
  50 trades réels à la taille minimale sans incident ; coûts réels mesurés.

## Lot 7 — Mandat offensif réel (porte statistique)

- Certificat valide (ADR 0009) ; coûts réels du canari à moins de 25 % au-dessus du modèle ; mandat signé ; budget
  total de perte confirmé.
