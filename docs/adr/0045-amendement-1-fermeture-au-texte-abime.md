# ADR 0045 — amendement 1 : fermeture dont le texte signé est abîmé

**Statut.** Proposé le 2026-12-27. Il complète l'ADR 0045, règle 8, pour le seul cas ci-dessous. Aucun code n'est
enregistré avant l'accord du propriétaire.

## Le cas

Une fermeture est partie, son issue est inconnue, et son texte signé ne se lit plus en base. Le volume signé n'est
gardé nulle part ailleurs : la comparaison du volume, demandée par la règle 8, est impossible.

## Précision

1. **Quand le volume signé est perdu, le volume demandé que montre l'ordre du courtier décide de l'issue : « entière »
   s'il est exécuté en totalité, « en partie » sinon. L'issue écrite dit que le volume signé était perdu et n'a pas été
   comparé. Toutes les autres conditions restent exigées.**
2. Ces conditions sont toutes nécessaires :
   - le numéro de la commande se trouve aussi au journal des commandes et à l'audit, comme une fermeture envoyée de ce
     compte, sans issue ;
   - un seul ordre du courtier porte notre commentaire entier ; coupé ou effacé, il ne suffit pas ;
   - le numéro magique est le nôtre ; le symbole est celui de la ligne et de la position notée au carnet ou à l'audit ;
   - la recherche part de l'ouverture de la position ou de la date de l'audit, et va jusqu'à maintenant ; aucune date de
     la ligne abîmée ne la réduit ;
   - toutes les transactions de l'ordre sortent de cette position, aucune n'en ouvre une ;
   - l'ordre est clos, et ses transactions font exactement le volume qu'il dit exécuté.
3. **« Refusée » demande un ordre vu**, à notre commentaire entier, dans l'état refusé, annulé ou expiré, et dont rien
   n'a été exécuté : ni volume selon l'ordre, ni transaction. Exécuté en partie, il suit le point 1. L'absence de trace
   ne conclut rien ici, même si l'historique couvre la période.
4. Au moindre doute, rien ne change : la commande reste sans issue, et aucune autre fermeture ne se prépare pour cette
   position (ADR 0048, amendement 2, partie B, § 2).

La preuve est un peu moins forte que pour une fermeture intacte. Ce qui la porte est le commentaire entier, tiré du
numéro de la commande.

## Ce qui ne change pas

Le volume tenu reste celui de l'historique (règle 1). Jamais de renvoi (règle 3). Une commande jamais partie n'a rien
à chercher chez le courtier : elle ne part jamais et échoit au journal. Une fermeture au texte intact compare toujours
son volume signé. Une entrée au texte abîmé n'est pas concernée : elle reste sans issue.

## Tests, en échec d'abord

Un essai et un défaut volontaire pour chaque condition des points 2 et 3 ; issue « entière », « en partie » et
« refusée » ; ordre annulé après une exécution partielle ; mention du volume perdu dans l'issue écrite ; aucune
trace ; deux ordres au même commentaire, dont un hors des dates de la ligne abîmée ; commande jamais partie.
