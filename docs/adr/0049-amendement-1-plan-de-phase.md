# ADR 0049 — amendement 1

**Statut.** Approuvé par le propriétaire le 2026-12-23 (points 1 à 6 et point 7), texte approuvé SHA-256
`adef1e386be4b914e73e73e1446f8af17da0603048a866daafeedaa08ad3d00b`. Il prévaut sur l'ADR 0049 pour les points
ci-dessous. Les points 1 à 6 n'assouplissent rien. Le point 7 assouplit le point 5 dans un seul cas.

## Précisions

1. **Au marché seulement.** Un rang est de type `MARKET` (décision 1-a, ADR 0050 ; l'arrêt d'urgence n'annule pas encore
   un ordre d'ouverture en attente, ADR 0054, constaté sur la simulation).
2. **Objectif et perte par rang.** Le rang signe l'objectif, ou son absence, et sa perte maximale en USD, coûts compris.
   Une intention différente, ou une perte au stop au-dessus, est refusée. Un stop n'est pas garanti.
3. **Phases.** Un plan nomme la dernière phase qu'il suit ; une phase est unique dans sa campagne. Deux phases ne se
   chevauchent pas, et une phase déjà suivie ne reçoit plus de version.
4. **Cumul.** Demandes et tentatives ont toujours un plafond de campagne. Une phase suivante ne relève ni ne retire
   aucun plafond, budget ou durée de campagne ; des plafonds de campagne incohérents entre eux sont refusés. **En
   signant la phase 1, le propriétaire signe donc les plafonds et la durée de toute la campagne.**
5. **Clôture.** Une campagne est close quand sa date de fin calculée est passée, pas avant : début de la première phase
   plus la durée signée par le premier plan. Une durée abaissée ensuite n'avance pas cette date. Une seule campagne
   ouverte par compte : **après un arrêt, la suivante attend cette date.**
6. **Aucun plan réel.** Démo ou simulation seulement.

## Décision à part

7. **Une campagne restée sans aucune demande ne bloque pas la suivante.** Sinon une faute de date ou de durée (2036,
   140 jours) bloquerait le compte sans issue. Il faut une lecture complète du journal en base, sous le verrou de
   l'enregistrement du plan, qui prouve l'absence. Une commande signée, en cours d'envoi ou inconnue compte comme une
   demande ; une lecture manquante ou en échec bloque. L'ancienne campagne est alors close pour de bon. Refusé, ce point
   laisse le point 5 seul.

## Tests ajoutés aux vingt de l'ADR, en échec d'abord

Refus : type autre que `MARKET` ; objectif différent ; perte au-dessus du rang ; second plan « version 1 » ; mauvaise
phase précédente ; chevauchement ou version d'une phase suivie ; plafond de campagne relevé ou incohérent ; campagne
avant la clôture, même après un arrêt ou une durée abaissée (les compteurs restent) ; compte réel. Avec le point 7 : la
campagne vide est remplacée puis refusée ; commande signée, en cours ou inconnue, ou lecture en échec, bloque ; course
entre premier envoi et nouvelle campagne (PostgreSQL) : un seul passe.
