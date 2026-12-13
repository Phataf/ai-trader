# Projet : partager le quota de requêtes entre le gardien et le connecteur

Statut : **proposition**, chantier 1, 2026-12-13, pour décision du propriétaire. Rien n'est appliqué. Aucune valeur de
`config/compliance.yaml` ne change dans ce projet.

## Problème

Un compte a droit à 0,33 requête de trading par seconde, sans rafale, et 19 par minute (ADR 0024). Deux programmes
peuvent envoyer sur ce compte :

- le connecteur Python, qui compte ses requêtes dans un budget partagé entre connecteurs ;
- le gardien MQL5, qui compte les siennes seul, car il doit fonctionner sans Python ni base (ADR 0027).

Ils ne voient pas le compteur de l'autre. S'ils ferment en même temps, le compte peut recevoir jusqu'à deux fois sa part :
0,66 requête par seconde, 38 par minute. Ils risquent aussi de fermer la même position : la seconde requête est refusée
par le courtier, mais elle compte.

## Options

| Option | Effet | Limite |
| --- | --- | --- |
| A. Un seul expéditeur | Pendant `CLOSE_ALL_AND_LOCK`, seul le gardien envoie tant que son état est frais. Le connecteur prend le relais si cet état se périme | Le plafond n'est pas garanti au changement d'expéditeur (voir plus bas) |
| B. Deux moitiés fixes | Gardien et connecteur reçoivent chacun la moitié de la part du compte, en tout temps | Plafond toujours tenu, mais fermeture et trading deux fois plus lents : plus de 6 s par requête |
| C. Exception d'urgence | Les fermetures d'urgence sortent du quota | Relâche une limite ; non recommandée |

## Recommandation : option A

Règle proposée :

1. Verrou `CLOSE_ALL_AND_LOCK` tenu et état du gardien frais (moins de 10 s, H-GUARD-02) : le connecteur n'envoie
   **aucune** requête de trading. Il surveille et alerte.
2. État du gardien périmé, illisible, ou gardien qui déclare ne pas pouvoir fermer (`TRADE_DISABLED`) : le connecteur
   ferme lui-même, par ses commandes signées, dans son propre quota.
3. Hors verrou total, le connecteur envoie. Le gardien n'intervient que sur une position gérée restée sans stop au-delà
   du délai signé.
4. Dans le doute sur l'expéditeur, une fermeture n'est jamais bloquée : mieux vaut deux demandes qu'aucune.

## Ce que cette règle ne garantit pas

- **Au passage de relais**, les requêtes de la minute écoulée chez l'un sont inconnues de l'autre. Sur la minute qui
  entoure le changement, le plafond de 19 peut être dépassé, au pire jusqu'à 38.
  L'exception touche alors aussi le niveau du système : avec deux autres terminaux à 19 chacun, 38 + 19 + 19 = 76
  requêtes par minute, au-dessus du plafond de 60. Ce cas existe dès que trois terminaux tournent.
- Un gardien figé puis revenu peut envoyer en même temps que le connecteur pendant quelques secondes.
- Le point 3 laisse un recouvrement possible sur une position sans stop.

Pour un plafond tenu en toute circonstance, il faut l'option B, ou un compteur publié par le gardien dans son état, donc
un champ de plus au contrat `GuardianStatus`.

## Décisions demandées

1. Option A, B ou autre ?
2. Si A : acceptez-vous par écrit le dépassement possible au passage de relais, comme exception à l'ADR 0024, au niveau
   du compte et à celui du système ? Sans cet accord, l'option B est la seule des trois qui respecte le plafond tel
   quel.
3. Après décision : amendement de l'ADR 0024 et de l'ADR 0027, puis code et tests. Le connecteur n'a aujourd'hui aucune
   voie d'envoi branchée : rien ne presse avant le jalon 1.7.2.
