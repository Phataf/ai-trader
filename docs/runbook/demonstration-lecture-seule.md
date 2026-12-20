# Démonstration de bout en bout, en lecture seule

Deux parties :

1. **la démonstration réelle**, jouée par le propriétaire seul, sur la base `OPERATIONAL` et l'API qu'il a démarrée
   (`demarrage-interface.md`) ;
2. **les captures de référence `SIMULATED`**, produites par le contrôle automatique sur une API factice, pour la revue
   et la comparaison. Elles ne montrent jamais une mesure XM.

Pour chaque écran, trois vérifications, toujours les mêmes :

- **origine** de la donnée (`data_origin`) : `XM_DEMO`, `SIMULATED`, ou « Aucune (état d'exploitation) » pour un état
  interne (services, registres signés, arrêt d'urgence) ;
- **fraîcheur** : l'heure de lecture de l'API (« Lu à … UTC ») et, quand la donnée en porte une, son âge ou son heure ;
- **limites** : le bandeau « Horloge non qualifiée », « aucune donnée XM » tant que rien n'est lu, et `SIMULATED` jamais
  présenté comme une mesure XM.

Une valeur absente n'est jamais zéro ni une maquette. L'interface ne montre aucune identité de compte et n'a aucune
action financière active.

## Partie 1 — Démonstration réelle (propriétaire)

Le propriétaire démarre l'API (`traderia api serve`, rôle `tia_ui` en lecture ; le mot de passe est lu dans le coffre
par le service, jamais par une session), ouvre l'interface en mode opérationnel et parcourt les écrans ci-dessous. Il
n'écrit ni ne modifie rien. Aucune session de développement ne joue cette partie.

### En-tête, sur tous les écrans

- Puce d'environnement lue sur `/environment` : « Opérationnel (démo XM) ». « Inconnu » si l'API ne répond pas.
- Bandeau « Horloge non qualifiée » : âges et instants ne sont jamais présentés comme frais ; « Lecture seule : aucune
  action financière n'est possible depuis l'interface ».
- Aucun bandeau « Maquette — données fictives » : s'il apparaît, l'interface n'est pas en mode opérationnel.

### 1. Vue d'ensemble (`/`)

- En tête, « À surveiller en premier » : incidents critiques, protections, fraîcheur.
- Protections : état de l'arrêt d'urgence et « depuis » une heure UTC ; origine « Aucune (état d'exploitation) ».
- Environnement, services, intégrité des journaux, files : source et « Lu à … UTC » par bloc.
- Comptes de démo : référence et type seulement, aucun identifiant de compte.
  - Tant qu'aucun relevé n'a été enregistré : « Aucune donnée : aucun relevé du compte n'a encore été enregistré. »
    et « Aucune donnée XM n'est lue pour ce compte. », sans chiffre.
  - Avec un relevé : origine `XM_DEMO`, âge du relevé ; `STALE` au-delà du seuil de `config/ui/freshness.yaml`.

### 2. Système (`/system`)

- Services : battement (heure UTC), âge, colonne de fraîcheur ; « Aucun battement » quand un service n'a rien écrit.
- Intégrité : chaque chaîne d'audit recalculée par l'API (vérifiée, rompue ou non démontrée) ; jamais vert sans
  démonstration.
- Origine « Aucune (état d'exploitation) » ; heure de lecture par bloc.

### 3. Mandats (`/mandates`)

- Mandats signés lus dans le registre expurgé : statut, dates d'enregistrement et de prise d'effet, `key_id`, empreinte
  de l'enveloppe ; aucun corps ni signature.
- Un mandat réel est « Réel verrouillé », jamais « En vigueur » ; un mandat expiré est « Expiré ».
- « Statuts calculés sur l'horloge de l'API, non qualifiée (D3). » ; « En vigueur » n'est pas vert.
- Registre non vérifié : « Registre non démontré … Aucun mandat n'est affiché en vigueur. », statut « Non démontré ».
- Brouillons : « aucune source opérationnelle ».

### 4. Risques (`/risk`)

- Limites signées des mandats de démo en vigueur ; utilisation « Non lue » (ces tables ne sont pas accordées à
  l'interface), jamais 0.
- Budget global de perte du réel : consommation lue seulement sur un journal vérifié, sinon inconnue.
- Arrêt d'urgence : état et « depuis », sans bouton actif.
- Incidents : « aucune source opérationnelle ».

### 5. Laboratoire (`/lab`)

- Mention permanente : « Séance simulée — aucune mesure XM : résultats en R, jamais un montant ni une
  qualification. »
- Répertoire des séances (`config/ui/simulations.yaml`, par défaut `var/simulated-sessions`) absent ou vide :
  « Aucune séance simulée. ». `research/sim_v3` n'est jamais lu.
- Séances présentes : origine `SIMULATED` par séance, marché, stratégies, trades et R, et « Dernière clôture (heure
  simulée) » en UTC, ou « aucun trade fermé ». Cette heure appartient à la simulation : ce n'est jamais la fraîcheur
  du rapport.
- Fraîcheur : « Lu à … UTC » est l'heure de lecture de l'API ; l'écran dit « Fraîcheur du rapport inconnue », car un
  fichier de séance ne porte pas l'heure de sa production.
- Fichiers refusés : nom et raison seulement, sans chiffre. Au-delà du maximum : « N fichiers non lus : au-delà de la
  limite de 50 fichiers. ».
- Expériences, stratégies et connaissances : « Non disponible : aucune source opérationnelle … » et « Aucune donnée XM
  n'est lue par cette vue. ».

### 6. Écrans sans source opérationnelle

`/traders`, `/trading`, `/decisions`, `/audit`, `/conversation`, `/intelligence`, `/models`, `/costs` : « Non
disponible : aucune source opérationnelle pour cette vue au jalon 4.2. » et « Aucune donnée XM n'est lue par cette
vue. ». Aucun chiffre, aucune maquette. `/settings` et `/design-system` n'affichent aucune donnée.

### 7. Panne à constater

Arrêter l'API (Ctrl+C) : à la lecture suivante, chaque section passe à « API locale injoignable », sans garder
l'ancienne valeur ; l'environnement redevient « Inconnu ». La base n'est jamais arrêtée pour la démonstration.

## Partie 2 — Captures de référence `SIMULATED`

Produites par le contrôle automatique, depuis `ui/`, dans un dossier hors du dépôt :

```powershell
npm run check:browser:operational -- --captures <dossier hors du dépôt>
```

- Le contrôle sert lui-même les réponses fictives de `ui/scripts/api-sample.json` (environnement `SIMULATION`,
  provenance `SIMULATED`) sur `127.0.0.1:8765`, le temps du contrôle. L'interface ne les sert jamais.
- Seuls les fichiers `simulated-*.png` sont des captures de référence : chacun porte, en bas, le bandeau « Capture de
  référence — API factice SIMULATED — aucune mesure XM ». Les autres images du dossier ne sont pas des références.
- 21 captures : `/`, `/system`, `/mandates`, `/risk` et `/lab`, en thème clair et sombre, à 1440 et 375 px, plus
  une vue sans source (`/traders`).
- **Les heures y sont fictives.** Le contrôle décale toutes les heures de l'échantillon vers l'heure de la prise : un
  battement, une lecture ou la dernière clôture d'une séance (qui paraît 30 min dans le futur) ne correspondent à
  rien. Ne pas les comparer à un relevé du compte.
- Les montants, mandats, séances et comptes des captures sont ceux de l'échantillon de test, jamais ceux du compte.
