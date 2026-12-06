# Mode réel

Ce dossier reste vide jusqu'au lot 6. Le mode réel exige, ensemble (ADR 0006) :
1. un document de déverrouillage signé par la clé du propriétaire, qui nomme le compte, le serveur et une fenêtre de
   validité de 30 jours au plus ;
2. une instance de service distincte `traderia-connector@xm-real-...` avec sa propre configuration ;
3. le mot de passe du compte réel saisi par le propriétaire dans le coffre-fort du compte d'exécution ;
4. la variable d'environnement TRADERIA_MODE=REAL sur cette seule instance ;
5. un mandat REAL valide ; au-delà du mandat de mesure, un certificat de la porte statistique.
Aucun code, script, test ou prompt ne crée ces éléments à la place du propriétaire.
