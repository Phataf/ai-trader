# Jalon 4.7 : préparation de l'accès authentifié

**Statut : préparation (2026-12-13). Aucun code, aucune dépendance ajoutée, aucun réseau ouvert.** Cadre : ADR 0015
(VPN et passkeys). Dépend des jalons 1.9 et 1.10. Le téléphone attend ce jalon.

## Principes

1. **Deux barrières** : réseau privé, puis passkey. Aucune des deux ne remplace l'autre.
2. **L'API de lecture reste sur `127.0.0.1`.** Seul un relais local authentifié lui parle.
3. **`tia_ui` reste en lecture seule.** Sessions, passkeys et audit des connexions n'utilisent jamais ce rôle.
4. **La signature reste hors du navigateur.** L'interface prépare un brouillon de mandat ; le propriétaire le signe avec
   sa clé, en dehors.
5. **Aucun secret ne revient au navigateur.** Une saisie masquée part vers l'API d'exploitation, qui la range au
   coffre ; elle n'est jamais réaffichée.
6. **Le mode réel reste inaccessible** (ADR 0006).

## Architecture

```
téléphone ══ réseau privé ══> relais HTTPS local ──> passkey, session, CSRF, audit
                                    ├─> fichiers statiques de l'interface
                                    ├─> API de lecture 127.0.0.1:8765 (rôle tia_ui)
                                    └─> API d'exploitation, jalon 1.9 (opérations sensibles)
```

Le relais écoute sur l'adresse du réseau privé seulement. Toute autre adresse l'empêche de démarrer.

## Exigences vérifiables

| Sujet | Exigence | Test de refus |
| --- | --- | --- |
| Passkey | WebAuthn, vérification de l'utilisateur obligatoire, origine et `rpId` exacts | mauvaise origine, défi rejoué, compteur en recul |
| Enrôlement | première passkey créée sur le poste seulement, avec un code à usage unique | enrôlement à distance, code réutilisé |
| Perte d'appareil | deux passkeys au moins ; révocation depuis le poste | appareil révoqué |
| Session | cookie `HttpOnly`, `Secure`, `SameSite=Strict`, préfixe `__Host-` ; 12 h au plus, 30 min d'inactivité | session expirée, révoquée, copiée |
| Réauthentification | passkey redemandée pour chaque opération sensible, valable pour elle seule | jeton d'une autre opération |
| CSRF | jeton lié à la session **et** contrôle d'`Origin` et de `Sec-Fetch-Site` | jeton absent ou étranger |
| Hôtes et origines | liste fermée dans la configuration | `Host` étranger : `400` |
| Essais répétés | ralentissement, puis blocage temporaire et alerte | rafale d'essais |
| Audit | chaque connexion, refus et action, dans le journal chaîné, sans jeton ni adresse complète | audit indisponible : action refusée |
| En-têtes | CSP sans script en ligne, `frame-ancestors 'none'`, `no-store` sur `/api/` | page encadrée refusée |

## Ce qui n'existera pas

Ordre de marché, retrait, dépôt, modification du compte XM, activation du réel, opération sensible depuis la
conversation ou Telegram. L'arrêt d'urgence à distance demande sa propre décision du propriétaire.

## Décisions à prendre avant de coder

1. **Réseau privé** : WireGuard ou Tailscale. Tailscale est plus simple sur téléphone ; WireGuard évite un tiers.
2. **Certificat HTTPS** : WebAuthn exige un nom et un certificat reconnus par le téléphone.
3. **Bibliothèque WebAuthn** : dépendance de sécurité, donc accord du propriétaire, version épinglée et revue.
4. **Où ranger sessions et passkeys** : tables et rôle dédiés, par migration réservée auprès de la coordination.
5. **Nouvelle ADR** : elle complète l'ADR 0015 sur les points 1 à 4.

## Ce qui peut avancer hors ligne

- L'ADR en brouillon, avec un modèle de menaces.
- Les écrans de connexion et de réauthentification en maquette marquée, sans aucun appel réseau.
- La matrice des tests de refus ci-dessus.

Ordre proposé : recette locale réelle, puis 4.3a, puis l'ADR du 4.7. Le tunnel privé depuis un ordinateur
(`acces-distant.md`) couvre le besoin intermédiaire, après validation.
