# Projet : partager le quota de requêtes entre le gardien et le connecteur

Statut : **proposition révisée**, chantier 1, 2026-12-13, pour décision du propriétaire. Rien n'est appliqué. Le
propriétaire a refusé tout dépassement de 19 requêtes par minute et par compte, et de 60 pour le système. L'option A, qui
en demandait un, est donc **retirée**.

## Problème

Un compte a droit à 0,33 requête de trading par seconde, sans rafale, et 19 par minute (ADR 0024). Deux programmes
peuvent envoyer sur ce compte :

- le connecteur Python, qui compte ses requêtes dans un budget partagé entre connecteurs ;
- le gardien MQL5, qui compte les siennes seul, car il doit fonctionner sans Python ni base (ADR 0027).

Ils ne voient pas le compteur de l'autre. S'ils ferment en même temps, le compte peut recevoir jusqu'à deux fois sa part :
0,66 requête par seconde, 38 par minute. Ils risquent aussi de fermer la même position : la seconde requête est refusée
par le courtier, mais elle compte.

## Pourquoi un relais ne convient pas

Passer la main d'un expéditeur à l'autre suppose de connaître les envois de l'autre dans la minute écoulée. Or un état
périmé ne prouve pas que le gardien a cessé d'envoyer : il peut être figé, ou ne plus réussir à écrire son fichier.
Attendre 60 s de silence ne suffit donc pas non plus. Un compteur publié dans `GuardianStatus` aurait la même faiblesse,
au moment précis où l'on en a besoin.

## Solution proposée : deux parts fixes

Chacun garde sa part en tout temps, sans rien savoir de l'autre. C'est le principe déjà retenu par l'ADR 0024 entre
terminaux.

| Expéditeur | Par seconde | Rafale | Par minute | Pire cas sur 60 s |
| --- | --- | --- | --- | --- |
| Gardien | 0,15 | 1 | 9 | 10, si le terminal redémarre et oublie son compteur |
| Connecteur | 0,18 | 1 | 9 | 9 : son compteur est en base |
| **Compte** | **0,33** | 2 | 18 | **19** |
| **Système**, trois comptes | 0,99 | 6 | 54 | **57**, sous le plafond de 60 |

Ce que cela coûte :

- **Dix positions fermées par le gardien seul : environ 65 s**, au lieu d'une quarantaine. C'est une estimation, refus
  non compris, jamais mesurée. Si le connecteur ferme aussi, l'ensemble irait plus vite, sans garantie.
- **Aucune fermeture en 10 s n'est promise.** Les stops serveur restent en place pendant ce temps.
- En temps normal, le connecteur n'a plus que 9 requêtes de trading par minute et par compte.

Deux points que cette solution ne règle pas seule :

1. **Rafale.** Deux requêtes peuvent partir dans la même seconde, une de chaque côté, alors que la rafale admise est de 1
   par compte. Aucun partage sans communication ne l'évite. Il faut accepter une rafale de 2 par compte (6 pour le
   système, au-dessus des 3 admises), ou réserver au gardien le droit d'envoyer sous verrou total : le connecteur, qui
   lit le verrou avant chaque envoi, se tait. Je recommande le second choix. Reste alors un chevauchement : une requête du
   connecteur déjà en route à la pose du verrou, ou un verrou posé par le gardien et pas encore lu. Le plafond par minute
   tient dans tous les cas. **Ce chevauchement dépasse une limite écrite** (rafale de 1, ADR 0024), même s'il est rare et
   borné à deux requêtes par compte. Votre refus de tout dépassement portait sur 19 et 60 par minute : cette limite-ci
   demande votre accord explicite. Sans lui, un seul des deux programmes doit avoir le droit d'envoyer.
2. **Deux gardiens sur un même terminal** auraient chacun leur part. Rien dans la source actuelle ne l'empêche. Il faut
   un verrou d'exclusivité (variable globale du terminal posée de façon atomique), et un second gardien qui alerte sans
   rien envoyer. **Ce verrou n'est pas écrit. Le gardien ne doit être chargé nulle part avant qu'il le soit et soit
   éprouvé.**

Les demandes faites à la main par le propriétaire dans le terminal ne sont comptées par personne.

## Si le gardien ne ferme pas

Sous verrou total, gardien périmé, illisible ou incapable de fermer : le connecteur ferme lui-même par ses commandes
signées, **dans sa propre part**, sans attendre. Le plafond tient même si le gardien envoyait encore. Deux demandes sur
la même position restent possibles ; la seconde devrait être refusée par le courtier (non prouvé sur XM).

## Preuves exigées

- Hors ligne : les deux compteurs, envois simultanés, gardien figé puis revenu, redémarrage du terminal, trois comptes ;
  jamais plus de 19 ni de 60 sur aucune fenêtre de 60 s.
- Plus tard, en démo et avec un accord distinct : durée réelle de fermeture, refus de la seconde demande.

## Décisions demandées

1. Acceptez-vous ces deux parts fixes, donc une fermeture totale plus lente ?
2. Sous verrou total, le gardien envoie-t-il seul tant que son état est frais (recommandé) ?
3. Acceptez-vous que deux requêtes puissent partir dans la même seconde sur un compte, au moment où le verrou se pose ?
   C'est un dépassement de la rafale de 1. Le plafond de 19 par minute tient.
4. Après décision : amendement des ADR 0024 et 0027, puis tests et code des deux côtés.
