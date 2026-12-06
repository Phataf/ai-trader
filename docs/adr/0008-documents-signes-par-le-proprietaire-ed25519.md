# ADR 0008 — Documents signés par le propriétaire (Ed25519)

Statut : acceptée, 2026-12-05.

## Contexte

Mandats, réarmement après arrêt d'urgence et déverrouillage du réel doivent provenir du propriétaire seul, même si le VPS ou un service est compromis.

## Décision

- Signature Ed25519 sur le JSON canonique du document ; la clé privée reste sur le poste du propriétaire (idéalement chiffrée), le VPS ne détient que la clé publique (`config/keys/`).
- Signature par la CLI sur le poste du propriétaire ; vérification au chargement par chaque service concerné.
- Hausse de risque : application 24 heures après la signature ; baisse : immédiate.
- Au lot 4, l'interface prépare les brouillons ; la signature reste un acte du propriétaire (clé locale ou passkey, à trancher par ADR au lot 4).

## Conséquences

Un attaquant qui contrôle le VPS ne peut ni augmenter le risque ni réarmer après un arrêt.

## Alternatives écartées

Signature HMAC partagée (secret présent sur le VPS) ; validation par simple clic dans l'interface (insuffisante si l'interface est compromise).
