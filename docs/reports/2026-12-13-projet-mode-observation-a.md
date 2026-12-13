# Projet : mode observation du compte de démo A avec le mot de passe principal

Statut : **proposition, non approuvée**, chantier 1, 2026-12-13. Branche locale `lot1/mode-observation`, jamais poussée,
jamais lancée sur un terminal. La règle en place ne change pas : des droits de négociation actifs arrêtent la lecture.

## Ce que le diff ajoute

| Fichier | Contenu |
| --- | --- |
| `src/traderia/mt5/observation.py` | Le mode. Aucun code du projet ne l'appelle ; un test le vérifie |
| `tests/unit/test_mt5_observation.py` | Les preuves hors ligne, sur le module simulé |

Rien d'autre ne change : ni contrat, ni port, ni connecteur, ni test existant. `BrokerTerminalInfo` n'a pas besoin du
champ `tradeapi_disabled` : le mode le lit directement dans la réponse du terminal. Ce port n'est pas un contrat de
données exporté, mais il est documenté comme interface ; mieux valait ne pas y toucher.

## Se rattacher ou se connecter avec le mot de passe

| | Se rattacher à un terminal déjà connecté | `initialize` avec le mot de passe |
| --- | --- | --- |
| Mot de passe | Tapé par le propriétaire dans MetaTrader, jamais vu par Python | Lu au coffre, en clair dans la mémoire de Python, remis au terminal |
| Coffre-fort | Pas ouvert | Ouvert |
| Compte | Celui que le propriétaire a ouvert, vérifié ensuite | Imposé par la configuration, vérifié ensuite |
| Reconnexion sans surveillance | Impossible | Possible |
| Danger propre | Lance le terminal s'il est fermé : le mode vérifie donc avant qu'il est ouvert | Une erreur de mot de passe répétée peut gêner le compte |

**Retenu : le rattachement.** Il expose moins, et une lecture courte n'a pas besoin de se reconnecter seule.

## Les contrôles

Au rattachement, puis avant et après chaque lot de lecture. Un écart jette le lot et ferme la session, sans reprise. Il
en va de même de toute panne imprévue : Python se détache une fois pour toutes, avec un code et sans le message d'origine.

1. **Compte** : `xm-demo-a` seulement. B, C et le laboratoire sont refusés même s'ils sont configurés. Numéro, serveur,
   devise, levier, couverture et type démo conformes à la configuration.
2. **Terminal réservé** : instance portable, dans un dossier au nom du compte ; le terminal rattaché déclare ce même
   dossier, pour le programme et pour ses données (H-MT5-08). Le terminal générique de Program Files est refusé.
3. **Verrou du terminal** : `trade_allowed` vaut exactement faux et `tradeapi_disabled` exactement vrai. Absent, vide ou
   d'un autre type : refus.
4. **Ports 22345 et 22346 fermés.**
5. **Rien d'ouvert, rien de nouveau** : aucune position, aucun ordre en attente, aucun nouvel ordre ni transaction dans
   l'historique. Une lecture en échec n'est jamais prise pour une liste vide.
6. **Liste fermée** : douze fonctions du paquet (trois de session, six d'état, trois de marché) ; ni
   `order_check`, ni `order_send`, ni `login`, ni `symbol_select`. L'objet remis au lecteur a trois méthodes de lecture
   et meurt avec son lot.

Le rapport dit les faits tels quels : « droits de négociation présents », « mot de passe principal déclaré par le
propriétaire, non prouvé par l'API ».

## Prouvé hors ligne, et non prouvé

Prouvé sur le module simulé : chaque contrôle ci-dessus, par un refus au rattachement et un arrêt pendant un lot ; aucune
autre fonction demandée au module ; module inatteignable par attribut, y compris avec le vrai paquet, importé sans
connexion ; toute panne imprévue dans un contrôle, dans le lecteur ou au détachement met fin à l'observation.

**Non prouvé** :

- que le terminal refuse vraiment un ordre quand l'option « désactiver le trading par l'API Python » est cochée. Seul un
  envoi le prouverait : cet essai n'est pas demandé. On s'appuie sur la documentation de l'option et sur le champ relu ;
- que `positions_get` rend une liste vide, et non rien, sur un compte vide ; sinon le mode refusera à tort ;
- que l'historique d'un compte réel arrive complet et sans retard.

## Risques qui restent

- **Le compte peut négocier.** Le propriétaire, ou toute personne devant le poste, peut passer un ordre à la main. Le
  mode le verra après coup et s'arrêtera ; il ne l'empêche pas.
- **Les options du terminal se changent d'un clic.** Elles sont relues avant et après un lot, pas pendant.
- **Un programme (EA) chargé dans le terminal ne se voit pas par l'API.** « Algo Trading » coupé l'empêche de négocier ;
  le propriétaire doit vérifier lui-même qu'aucun n'est chargé.
- **Python n'est pas une prison.** Un code hostile du même processus pourrait réimporter le paquet. La liste fermée
  protège d'une erreur, pas d'une attaque ; le vrai verrou est dans le terminal.
- Le terminal garde le compte ouvert après la lecture. Le propriétaire le ferme.

## Critères d'arrêt

Tout écart ci-dessus ; un identifiant dans une sortie ; une deuxième tentative de rattachement nécessaire ; un doute du
propriétaire. Après un arrêt, aucune nouvelle lecture sans son accord.

## Si l'isolement ne peut pas être montré

1. Un mot de passe investisseur, déjà admis par la règle actuelle : le plus sûr.
2. Attendre. Les travaux hors ligne n'ont pas besoin de cette lecture.

## Avant une première lecture

1. Accord du propriétaire sur ce texte, puis revue de la coordination. Le module d'observation du poste (ports et
   terminaux ouverts) et le lanceur ne seront écrits qu'ensuite.
2. Le propriétaire installe un terminal portable dans `C:\TraderIA\terminals\xm-demo-a`, y ouvre le compte A, coupe
   « Algo Trading », coche l'option de l'API Python, éteint les serveurs internes et ne charge aucun programme.
3. Configuration : le propriétaire déclare un levier de 1:100 et le type Ultra Low Standard pour A, B et C.
   `config/demo/accounts.example.yaml` dit 1:1000 et `STANDARD` pour B et C. Les valeurs sont à relever dans le
   terminal ; tant que la configuration dit 1:1000, le mode refusera.
4. Feu vert distinct pour la lecture elle-même.
