# Runbook

Rédigé au jalon 1.10 : installation du VPS, comptes de service, terminaux, saisie des secrets, démarrage et arrêt,
arrêt d'urgence et réarmement, incidents, sauvegarde et restauration. `xm-facts.md` consigne les faits XM vérifiés
en démo (section 5 du prompt du lot 1).

Déjà disponibles :

- `install-poste-dev.md` : prérequis du poste de développement Windows (MT5 et MetaEditor en démo, GitHub CLI,
  Gitleaks, PostgreSQL 16 dans Docker à côté de PostgreSQL 18), procédures proposées, rien installé sans accord ;
- `xm-facts.md` : hypothèses nommées dans le code (H-ACC-01, H-ACC-02, H-SYM-01, H-SYM-02, H-RATE-01, H-VAULT-01)
  et questions à vérifier en démo ;
- `protection-branche-main.md` : protection proposée de `main` (ensemble de règles : PR obligatoire, contrôles CI
  requis sur le dernier commit, pas de force-push ni de suppression) ; appliquée le 2026-12-06.
- `experiences-s1-s3.md` : procédures et critères des expériences S1 (session 0, compte de service, déconnexion RDP),
  S2 (`keyring` et DPAPI sous un compte de service) et S3 (plusieurs processus sur un terminal), plus les
  vérifications complémentaires V1 à V3 (non exécutées) ; S2 partielle le 2026-12-06 ;
- `cli-administration.md` : CLI `traderia` (clés du propriétaire, documents signés, registre anti-rejeu, coffre-fort,
  audit, contrôle de configuration), jalon 1.1.
- `cle-proprietaire.md` : clé Ed25519 du propriétaire (espace `C:\TraderIA-Secure`, génération par le
  propriétaire, sauvegarde chiffrée hors ligne, restauration, perte), constat sur le dépôt git du dossier de profil.
- `postgresql.md` : PostgreSQL 16 dans Docker (démarrage, arrêt, rôles, sauvegarde, points de contrôle, vérification,
  restauration, import des chaînes du 1.1, tests), jalon 1.2.
- `points-de-controle.md` : points de contrôle signés (dépôts local et indépendant, clé, fréquence, fraîcheur,
  vérification au démarrage et à la restauration, rotation, reprise après incident), jalon 1.2.
- `arret-urgence.md` : arrêt d'urgence (arrêter, lire l'état, réarmer, fichiers perdus), jalon 1.8 ; outillage hors
  ligne, fermeture réelle non prouvée tant que le gardien MQL5 n'est pas recetté en démo.
- `demarrage-interface.md` : démarrage de l'interface en lecture seule (base, API de lecture, interface), ports,
  prérequis, refus au démarrage et affichage quand un élément manque ; le démarrage réel de l'API reste un geste du
  propriétaire, jalon 4.2.
- `demonstration-lecture-seule.md` : démonstration réelle jouée par le propriétaire (origine, fraîcheur et limites
  de chaque écran) et captures de référence `SIMULATED` de l'API factice, aux heures fictives, jalon 4.2.
- `journal-des-sorties.md` : journal des sorties (tables, écriture par une fonction réservée à `tia_control`, écriture
  idempotente, refus à la relecture, verrou par compte, délais qui bornent une attente), jalon 1.7.3, lots S4 et S5 ;
  migration 0017 testée sur les bases jetables de la CI seulement.
- `journal-des-commandes.md` : journal durable des commandes (états, écriture sous le bail et retentée sans jamais
  renvoyer d'ordre, refus de la base, balayage des échéances, ce que la passerelle laisse partir, alertes), jalon 1.7.3 ;
  migration 0018 testée sur les bases jetables de la CI seulement.
- `levee-deplacement-de-stop.md` : levée d'un déplacement de stop sans issue dont la position a disparu (ADR 0048,
  amendement 1) : ce qu'un service doit brancher, lectures en plus, journaux ; migration 0022 testée sur les bases
  jetables de la CI seulement.
- `faits-simules.md` : intégrité, calendrier et coûts du service de contrôle en simulation (ce qui est vérifié et ce qui
  ne l'est pas, déclaration du calendrier d'une session, commission commune au courtier factice et au contrôle).
- `boucle-simulee.md` : ordre d'un passage de la boucle du service de contrôle en simulation, alertes et limites.
- `service-simule.md` : le service de contrôle en simulation (`traderia-runtime`) : mandat d'une session, démarrage,
  arrêt normal, coupure, codes de sortie, limites.
- `service-xm.md` : le service de contrôle d'un compte XM, en développement et jamais démarré : démarrage, arrêt, chaque
  ligne critique avec son sens et le geste à faire, limites.
- `producteur-simulation.md` : producteur de stratégie en simulation (`traderia-strategy-sim`) : prérequis, contrôles
  avant la première passe, écriture, arrêt et reprise, refus au démarrage ; il lui faut les séries M15 et D1.
- `demarrage-arret-reprise.md` : ordre de démarrage, d'arrêt et de reprise de la première plateforme (observation de A
  ou simulation, jamais les deux), garde du compte affiché avant chaque séance ; partie générale, pas encore éprouvée.
- `file-de-fusion.md` : file de fusion des PR (liste approuvée, gel, réglages GitHub, arrêt, limites) ; inerte tant que
  le propriétaire ne l'a pas réglée et ouverte.
