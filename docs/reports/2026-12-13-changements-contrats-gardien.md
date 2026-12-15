# Changements à prévoir aux contrats du gardien

Statut : **liste à décider**, chantier 1, 2026-12-13. Rien n'est appliqué. `Heartbeat` et `GuardianStatus` sont figés :
chaque ligne demande votre accord, une ADR, une montée de version et l'export des schémas. Les regrouper évite de changer
deux fois le protocole entre Python et le gardien.

| Contrat | Champ à ajouter | Pourquoi | Sans lui |
| --- | --- | --- | --- |
| `Heartbeat` v2 | Identité du verrou reconnu | Le battement publie un niveau, pas le verrou concerné | Deux arrêts de même niveau peuvent être confondus : la levée de l'un entraîne celle de l'autre (`mql5/README.md`, limites) |
| `GuardianStatus` v2 | Numéro magique utilisé par le gardien | Le connecteur ne connaît que le numéro écrit dans sa propre configuration | Les entrées sont refusées si ce numéro manque, vaut 0 ou se confond avec celui d'une stratégie. Rien ne prouve que le gardien en marche l'utilise : ses fermetures pourraient être attribuées à un autre auteur |

Le partage du quota de requêtes (`2026-12-13-projet-partage-quota-fermeture.md`) demanderait un troisième changement si
vous voulez un compteur publié par le gardien dans `GuardianStatus`. Les options A et B n'en demandent pas.
