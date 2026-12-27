# ADR 0049 — amendement 2

**Statut.** Approuvé par le propriétaire le 2026-12-25, texte approuvé SHA-256
`4555cb782ff93e825977284ff64ae84d4ffbdd90da7c3fce89d3e19e99ffa0f6`. Il prévaut sur l'ADR 0049 et sur l'amendement 1 pour
les points ci-dessous.

Le propriétaire a accepté le 2026-12-25 les règles suivantes : une distance de stop et un risque estimé au stop au lieu
d'un prix exact, et une sortie prévue, refusée tant que le programme ne sait pas l'exécuter. **Six points sont nouveaux
et s'acceptent avec ce texte** : l'horizon signé par le plan ; l'objectif signé lui aussi en distance ; la tolérance et
son sens ; deux rangs de même symbole et de même sens sans instant partagé ; la marge ajoutée à la détention minimale ;
la durée comptée depuis l'inscription « envoyée ».

## Précisions

1. **Horizon.** Le plan porte l'horizon de sa phase, `SCALP` ou `INTRADAY`. Une nouvelle version le garde ; la phase
   suivante peut en changer.
2. **Des distances, aucun prix.** Un rang signe, en points du symbole, la distance du stop et, s'il en a un, celle de
   l'objectif, avec une tolérance vers le plus court seulement, d'au moins un point et inférieure à ces distances. Il
   signe le **risque estimé au stop, coûts compris** : une estimation, pas une perte maximale garantie, car un stop peut
   être franchi.
3. **Appariement.** Une intention correspond au rang par le symbole, le sens, le type et la taille, et par ses distances
   au prix de référence, `ask` à l'achat et `bid` à la vente : jamais plus longues que celles du rang, plus courtes de la
   tolérance au plus. Le prix de référence et le point du symbole sont lus par le contrôle au moment de juger, jamais
   fournis par l'intention. La perte au stop, calculée au pire prix permis, ne dépasse pas le risque estimé du rang. La
   règle du pire prix reste entière : mode d'exécution sans borne de prix, coût inconnu ou valeur du point absente
   refusent l'ordre.
4. **Un rang à la fois.** Deux rangs de même symbole et de même sens ne partagent aucun instant.
5. **Sortie prévue.** Un rang peut signer une durée avant fermeture, et un stop resserré, toujours plus proche que le
   stop. Tant qu'aucune pièce n'exécute la sortie, un plan qui la signe est refusé avant la phrase de passe, à
   l'enregistrement et à l'usage. Chaque refus tombe avec la pièce qui exécute sa sortie, jamais avant.
6. **Quand la pièce de fermeture existera** : une fermeture due part même si le plan a expiré. Elle est due à la plus
   longue de deux durées, celle du rang et la détention minimale du mandat en vigueur plus une marge au moins égale au
   délai d'envoi permis, comptées depuis l'inscription « envoyée » de l'ordre d'entrée. Programme arrêté ou base coupée
   à ce moment : la sortie prévue attend, et seul le stop protège.

## Ce que cet amendement remplace

ADR 0049 : « le stop » dans la liste d'un rang (§ 1), l'égalité sur le stop dans l'appariement (§ 2) et son essai 20.
Amendement 1 : le point 2 pour l'objectif et la perte maximale, et son essai « objectif différent ».

## Tests, en échec d'abord

Refus : distance un point trop longue, ou un point sous la tolérance, pour le stop et pour l'objectif ; stop du mauvais
côté ; objectif présent ou absent à tort ; prix de référence ou point absent ; tolérance nulle ou qui atteint une
distance ; deux rangs de même symbole et de même sens à un même instant ; horizon absent ou autre ; horizon changé par
une version ; plan qui signe une sortie prévue, aux trois endroits. Admis : distance égale, et distance plus courte dans
la tolérance, à l'achat et à la vente.

## Hors de cet amendement

Le statut de stratégie d'un ordre technique et la règle d'horizon (ADR 0059) ; le prix de référence dans les bornes
signées de la commande (ADR 0050, phrase à soumettre avant les contrats de cette version) ; la pièce qui propose l'ordre
d'un rang et celles qui exécutent les sorties.
