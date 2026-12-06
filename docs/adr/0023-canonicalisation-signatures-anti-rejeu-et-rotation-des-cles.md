# ADR 0023 — Forme canonique, signatures, anti-rejeu et rotation des clés

> Précisée par l'ADR 0032 (2026-12-06) : le délai de 24 heures s'applique aux mandats réels et au budget global ; un
> mandat de démo prend effet dès sa réception, contrôles et anti-rejeu inchangés.

Statut : acceptée, 2026-12-06 (gel des contrats v1 validé par le propriétaire, version 0.3.0).

Complète l'ADR 0005 (HMAC des commandes) et l'ADR 0008 (documents Ed25519).

## Contexte

L'audit a relevé que la signature portait sur une sérialisation non entièrement définie (décimaux, dates, unicode),
que le type et la version du document n'étaient pas signés, qu'un ancien mandat valide pouvait être rejoué, que le
délai de 24 heures avant une hausse de risque reposait sur l'horloge du poste du propriétaire et que rien ne prévoyait
la rotation des clés. Un essai de propriété (Hypothesis) a en outre montré que `Decimal.normalize()` arrondit à
28 chiffres : deux montants différents pouvaient avoir la même forme signée.

## Décision

**Forme canonique** (`traderia.core.signing.canonical_json`) : JSON à clés triées, séparateurs compacts, UTF-8 ;
décimal en écriture positionnelle exacte sans zéro final ni exposant, calculée depuis `as_tuple()` ; date UTC
`AAAA-MM-JJTHH:MM:SS.ffffffZ`, date sans fuseau refusée ; chaînes normalisées NFC ; UUID en texte ; énumération par
sa valeur. Sont refusés : flottant, ensemble, octets, durée, clé non textuelle, décimal non fini. Toute donnée signée
est préfixée par le séparateur de domaine `traderia.signature.v1\n`.

**En-tête signé** : algorithme, type de document (nom du contrat), version du contrat (`CONTRACT_VERSION`),
identifiant de clé, et pour les enveloppes la version d'enveloppe et l'instant de signature. Un document d'un autre
type ou d'une autre version de contrat est refusé avant toute lecture.

**Commandes (HMAC-SHA256)** : clé d'au moins 32 octets ; `hmac_verify` reçoit l'ensemble des clés actives indexées
par `key_id` ; une commande dont la clé est inconnue ou retirée est refusée.

**Documents du propriétaire (Ed25519)** : `SignedEnvelope` (en-tête, charge JSON, signature). Chaque type de
document a un rôle de signataire (`SIGNER_ROLE_BY_DOC_TYPE`) que l'identifiant de clé doit porter : `owner-*` pour le
mandat, le réarmement et le déverrouillage du réel, `gate-*` pour le certificat ; ainsi, même un trousseau mal
composé ne permet pas à la clé de la porte de signer un mandat. `open_envelope` vérifie dans cet ordre : type, version
et clé connue ; charge **déjà** sous forme canonique (sinon deux charges différentes, par exemple un « é » composé ou
décomposé, porteraient la même signature) ; signature sur l'en-tête et la charge **avant** toute interprétation ; validation du contrat ; égalité exacte entre la forme canonique du document validé et celle de la
charge (aucune valeur ajoutée par défaut, convertie ou ignorée). Le résultat `Verified` porte le document, la clé et
l'empreinte SHA-256 de l'enveloppe.

**Anti-rejeu des mandats** (registre au jalon 1.1) : chaque mandat porte `version` et `supersedes_version` ; le
service tient un registre des versions acceptées (empreinte d'enveloppe, instant de réception) et refuse une version
inférieure ou égale à la version en vigueur, une version qui ne succède pas à la version en vigueur, et une
enveloppe déjà vue. Un mandat porte une échéance obligatoire (`valid_until`, au plus 366 jours).

**Délai de 24 heures** : un changement qui n'est pas un resserrement strict (`mandate_change_is_tightening`, conservateur :
tout champ non comparé compte comme une hausse) ne prend effet que 24 heures après sa **réception par le service**,
mesurée sur l'horloge du VPS contrôlée contre l'heure du serveur MT5 (`ServerClockSample`). `signed_at` et
`issued_at`, fournis par le poste du propriétaire, sont journalisés mais ne servent jamais seuls à compter le délai.
Un écart d'horloge au-delà du seuil de surveillance suspend l'application de tout nouveau mandat.

**Rotation des clés** : chaque clé a un `key_id` daté (`order-hmac-2026-12`, `owner-2026`). Ed25519 : la nouvelle
clé publique est ajoutée à `config/keys/` par revue de code, l'ancienne retirée une fois les documents en vigueur
re-signés. HMAC : procédure ci-dessous.

**Partage sécurisé de la clé HMAC entre services** : la clé n'existe que dans les coffres DPAPI (ADR 0007) du service
de contrôle (qui signe) et de la passerelle (qui vérifie), chacun sous son compte de service. Le propriétaire la
génère et la dépose lui-même par la CLI d'administration, sur le VPS, dans les deux coffres ; elle ne transite ni par
PostgreSQL, ni par un fichier, ni par un journal, ni par une variable d'environnement, ni par l'IA. Rotation : dépôt
de la nouvelle clé dans le coffre de la passerelle (vérifie avec l'ancienne et la nouvelle), puis dans celui du
contrôle (signe avec la nouvelle), puis retrait de l'ancienne après au moins `MAX_COMMAND_TTL` (5 minutes) : aucune
commande valide n'est rejetée pendant le chevauchement. Un soupçon de fuite déclenche l'arrêt d'urgence avant la
rotation.

## Conséquences

- Une signature ne couvre qu'un seul texte possible ; un document altéré, réinterprété ou d'un autre type est refusé.
- Le registre des versions de mandat et le contrôle d'horloge sont réalisés au jalon 1.1 (chargement des mandats) ;
  la vérification de la forme et des signatures est réalisée et testée au jalon 1.0 (`tests/contract/test_signing.py`).

## Alternatives écartées

JSON canonique RFC 8785 (représente les nombres en flottants, incompatible avec les décimaux exacts) ; confiance dans
l'horodatage du poste du propriétaire ; clé HMAC unique sans identifiant (rotation impossible sans interruption) ;
stockage de la clé HMAC en base (un accès en lecture à la base suffirait à forger des ordres).
