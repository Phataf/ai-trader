# Horaires de XM : quand un symbole est « fermé à coup sûr »

Sert à une seule chose : ne pas renvoyer sans cesse une sortie que le courtier a refusée parce que le marché est fermé
(ADR 0058, § 8). Le premier essai part toujours. Au moindre doute, les essais espacés continuent.

## D'où viennent les horaires

Le paquet Python MetaTrader5 ne les donne pas (H-SYM-01). Le gardien les exportera. En attendant, le propriétaire les
relève à l'écran et ils s'écrivent dans `config/demo/market_sessions.yaml`, compte par compte, avec la date du relevé
et sa date de fin (92 jours calendaires au plus). Sans ce fichier, aucun marché n'est jamais tenu pour fermé.

## Relever, dans MetaTrader 5

1. « Observation du marché » (Ctrl+M), clic droit sur le symbole, « Spécification ».
2. Tout en bas, les séances : pour chaque jour, la colonne des cotations et celle de la négociation.
3. Noter les heures **telles qu'affichées** (heure du serveur), les sept jours, « aucune » pour un jour vide.
4. Pas de capture d'écran : le titre de la fenêtre porte des identifiants.

## Forme du fichier

Valeurs d'exemple, inventées : elles ne sont pas un relevé.

```yaml
version: 1
accounts:
  xm-demo-a:
    "EURUSD#":
      observed_on: "2027-03-01"
      valid_until: "2027-04-30"
      evidence: "constat visuel du propriétaire (« Spécification »)"
      days:
        sunday: {quote: [], trade: []}
        monday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        tuesday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        wednesday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        thursday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        friday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        saturday: {quote: [], trade: []}
```

## La règle

Fermé à coup sûr, seulement si **tout** est vrai :

| Condition | Sinon, par exemple |
| --- | --- |
| Le symbole est dans le fichier du compte, et la date du jour est entre le relevé et sa fin | liste absente ou périmée |
| Le même prix a été lu deux fois à au moins 120 s d'écart, la dernière fois il y a au plus 120 s | prix neuf, prix en pause, service tout juste démarré |
| Un écart de l'heure du serveur a été mesuré (ADR 0055) | redémarrage pendant un marché fermé, convention contredite |
| Aucune séance sur toute la plage possible de l'heure du serveur, une heure de marge de chaque côté | première et dernière heure du week-end, séance courte |

Un jour férié semble ouvert : les essais continuent.

## Limites

- Après un redémarrage pendant un marché fermé, aucun écart n'est mesuré avant la réouverture : les essais espacés
  continuent jusque-là.
- Un relevé faux ne retient jamais un premier essai, et un prix neuf le fait repartir.
- L'horaire change : XM l'annonce, le relevé se refait.
