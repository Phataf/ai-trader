# Accès distant à l'interface : préparation

**Statut : préparation seulement (2026-12-12, confirmée par le propriétaire le 2026-12-13 : tunnel privé après
validation, téléphone après l'authentification du 4.7, `plan-jalon-4.7.md`).** Rien n'est installé, ouvert ni configuré. Chaque étape sur le poste
demande l'accord du propriétaire.

Règles fixes :

- l'API et l'interface n'écoutent que sur `127.0.0.1` ;
- aucune écoute publique, aucune redirection de port sur la box, aucun service de publication (Tailscale Funnel,
  Cloudflare Tunnel, ngrok) ;
- jusqu'au jalon 4.7, **il n'y a pas d'authentification** : toute personne qui entre dans le tunnel lit tout.

## Option A : tunnel privé, avant le 4.7

Un réseau privé (WireGuard ou Tailscale, ADR 0015) relie l'ordinateur distant au poste. Dans ce réseau, SSH relaie un
seul port vers la boucle locale du poste.

```
navigateur distant → 127.0.0.1:4173 (distant) ══ SSH dans le réseau privé ══> 127.0.0.1:4173 (poste)
                                                                             └ /api → 127.0.0.1:8765
```

Sur l'ordinateur distant, avec un nom d'hôte du réseau privé :

```powershell
ssh -N -L 127.0.0.1:4173:127.0.0.1:4173 traderia-tunnel@poste-prive
```

Puis `http://127.0.0.1:4173`. **Aucun code ne change** : l'en-tête `Host` reste `127.0.0.1`, et l'API l'accepte. Les
protections contre les origines étrangères restent actives. Le port 8765 n'est pas relayé.

Réglages attendus du serveur SSH sur le poste :

| Réglage | Valeur |
| --- | --- |
| Adresse d'écoute | celle du réseau privé seulement, jamais `0.0.0.0` |
| Connexion | par clé ; mot de passe désactivé |
| Compte | dédié au tunnel, sans droit d'administration, sans console (`ForceCommand`, `PermitTTY no`) |
| Relais | `AllowTcpForwarding local`, `PermitOpen 127.0.0.1:4173`, `GatewayPorts no` |
| Pare-feu Windows | port SSH ouvert sur l'interface privée seulement |
| Réseau privé | appareils du propriétaire seulement, chacun approuvé |

Contrôles avant usage :

- depuis l'ordinateur distant, hors tunnel : `poste:4173` et `poste:8765` refusent la connexion ;
- depuis Internet, sans le réseau privé : aucun port ne répond ;
- sur le poste, `Get-NetTCPConnection -State Listen` ne montre que `127.0.0.1` pour 4173 et 8765 ;
- dans le tunnel, un relais vers un autre port est refusé.

Limites :

- **téléphone** : un relais SSH y est peu pratique ; l'usage mobile attend l'option B ;
- `tailscale serve` ne marche pas aujourd'hui, car il change l'en-tête `Host`, que l'API refuse (`400`). C'est voulu :
  je ne propose pas d'élargir cette liste avant l'authentification ;
- `vite preview` n'est pas un serveur de production : acceptable pour un essai, remplacé au 4.7.

## Option B : accès authentifié, jalon 4.7

Cible durable, y compris sur téléphone : réseau privé **et** connexion par passkey (ADR 0015). Elle comprend :

- HTTPS sur le nom du réseau privé, avec un relais local qui seul parle à la boucle locale ;
- sessions courtes, protection CSRF, journal d'audit des connexions ;
- une liste fermée d'hôtes et d'origines, sous revue ;
- un serveur de fichiers statiques à la place de `vite preview` ;
- toujours aucune écoute publique.

## Recommandation

Option A pour un besoin ponctuel depuis un ordinateur, après la recette locale réelle. Option B pour l'usage courant et
le téléphone. Décisions du propriétaire avant l'option A : WireGuard ou Tailscale, appareils autorisés, et activation
d'un serveur SSH sur le poste.
