# Démarrer, arrêter, reprendre

Partie générale : dans quel ordre démarrer, arrêter et reprendre la première plateforme (observation de A, simulation).
**État au 2026-12-22 : pas encore éprouvée.** Une étape dont le programme n'existe pas est marquée « à venir », sans
commande. Les commandes de l'interface et de son API sont dans [`demarrage-interface.md`](demarrage-interface.md),
celles de la boucle sur A dans [`observation-periodique.md`](observation-periodique.md), celles du service simulé dans
[`service-simule.md`](service-simule.md), celles du producteur dans
[`producteur-simulation.md`](producteur-simulation.md).

Cette page n'autorise aucun lancement. Une séance sur A et la première exécution en simulation demandent chacune
l'accord du propriétaire.

## 1. Choisir un mode, jamais les deux

| Mode | Ce qui tourne | Provenance affichée |
| --- | --- | --- |
| **Observation de A** | terminal A, API du propriétaire (port 8765), interface, boucle | `XM_DEMO` |
| **Simulation** | base DEV-SIM, service et producteur sur FakeBroker, API de simulation (port 8766), interface | `SIMULATED` |

La boucle s'arrête définitivement si un autre programme Python du projet tourne sur le poste, sauf l'API lancée depuis
son propre arbre.

## 2. Avant toute séance sur un terminal du projet

Le propriétaire constate, dans le terminal :

1. que le compte affiché est le compte de démo attendu ;
2. que son compte réel ne figure pas dans la liste des comptes de ce terminal ;
3. que le trading algorithmique est désactivé.

Si un seul point manque, rien n'est lancé.

## 3. Mode simulation

| Ordre | Démarrer | État |
| --- | --- | --- |
| 1 | Base DEV-SIM (`127.0.0.1:5436`, base `traderia_sim`, type `SIMULATION`) | créée en `0018` ; à migrer en `0019` |
| 2 | API de simulation, port 8766 | sur `main` |
| 3 | Interface | sur `main` ; lit cette API quand `TRADERIA_UI_API_PORT` vaut 8766 |
| 4 | Service en simulation : contrôles, passerelle, FakeBroker | sur `main` |
| 5 | Producteur de stratégie, après la ligne « Session … commencée » du service | sur `main` |

- L'API et l'interface démarrent avant le service et s'arrêtent après lui : l'écran lit ainsi l'état des services
  pendant toute la session.
- Le service et le producteur veulent chacun les deux séries, M15 et D1, dans `data/sim`. S'il en manque une, ils
  refusent de démarrer.
- **Avant de démarrer** : aucun processus Python du projet, ports 8765 et 8766 libres. Une console fermée peut laisser
  un programme vivant.
- Chaque programme refuse de démarrer si l'hôte, le port, la base, le type, le rôle ou la révision diffère. On ne
  modifie jamais une valeur pour passer un refus.
- **Arrêter** : dans l'ordre inverse, la base en dernier. Le producteur, l'interface et l'API s'arrêtent par Ctrl+C. Le
  service, jamais : `traderia-runtime stop`, puis attendre sa ligne de fin. Seul le conteneur `traderia-sim-pg16`
  s'arrête. Celui du propriétaire, `traderia-pg16`, porte un nom proche : il n'est ni arrêté ni redémarré.
- **Reprendre** : une session finie ou coupée ne reprend pas. La suivante a son propre compte et son propre mandat
  signé. Le faux courtier vit en mémoire : après une coupure, la base garde des positions qu'il ne connaît plus, et la
  fin se constate d'abord ([`service-simule.md`](service-simule.md)). Le propriétaire a décidé qu'une fin non constatée
  demande une nouvelle décision, que les pertes et résultats des anciennes sessions sont conservés et qu'aucune ancienne
  commande n'est renvoyée. La base n'est jamais effacée pour repartir.

## 4. Mode observation de A

Suivre `observation-periodique.md`. La boucle se lance dans une console ordinaire, non élevée, et s'arrête par Ctrl+C.
Une fin en erreur ou un arrêt définitif ne se relance pas : c'est une nouvelle décision du propriétaire.

## 5. Changer de mode

1. Arrêter tous les programmes du mode en cours et vérifier que leurs consoles sont revenues.
2. De l'observation vers la simulation : la boucle est finie ou arrêtée.
3. De la simulation vers l'observation : service, producteur et API de simulation arrêtés, puis confirmation du
   propriétaire pour la boucle.

## 6. Arrêt d'urgence

Fermer les programmes n'est pas un arrêt d'urgence. Un arrêt posé survit au redémarrage ; seul un réarmement signé par
le propriétaire le lève ([`arret-urgence.md`](arret-urgence.md)). Aujourd'hui, aucun programme n'écrit cet état dans la
base et l'interface affiche « Non déployée ». En simulation, aucun gardien ne tourne.

## 7. Après un arrêt subi (panne, veille, plantage)

1. Ne rien relancer tout de suite.
2. Comparer l'heure de la base à celle du poste : l'horloge de la base peut reculer sous WSL2.
3. Relever les commandes dont l'issue est inconnue. Elles se réconcilient, jamais ne se renvoient.
4. Au moindre doute sur l'une ou l'autre, s'arrêter là et le signaler.

Une reprise est réussie quand l'interface montre : la provenance attendue, une mise à jour récente, aucun arrêt actif,
aucune commande à l'issue inconnue, et des compteurs de perte du jour repris, jamais remis à zéro. Une partie de cet
affichage est à venir.

## 8. En cas de doute

Ne rien relancer. Noter l'heure et le message affiché, sans aucun identifiant de compte.
