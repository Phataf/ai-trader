# ADR 0015 — Interface web FastAPI + React, accès VPN et passkeys

Statut : acceptée, 2026-12-05.

## Contexte

L'interface doit être fluide sur ordinateur et téléphone, permettre la conversation avec l'agent et l'administration des modèles, sources et abonnements, sans exposition publique.

## Décision

- API FastAPI (REST et flux SSE) ; interface React + TypeScript (Vite), installable comme application (PWA).
- Accès uniquement par VPN (Tailscale ou WireGuard) ; aucune exposition publique.
- Connexion par passkey (WebAuthn) ; réauthentification pour toute opération sensible ; protection CSRF ; journal d'audit de chaque action.
- Saisie des secrets d'abonnement : champ masqué transmis au service qui détient le coffre-fort concerné, jamais réaffiché.

## Conséquences

L'interface complète arrive au lot 4 ; le lot 1 fournit une API minimale locale.

## Alternatives écartées

Streamlit ou équivalent (moins adapté au mobile et à une interface riche) ; exposition publique avec authentification seule (surface d'attaque inutile).
