# ADR 0041 (numéro provisoire) — Autorisation de dépense d'IA signée par le propriétaire

Statut : **proposée** le 2026-12-08 par le chantier 3, soumise à la coordination puis au propriétaire. Aucun code ne
dépend de cette ADR avant son acceptation. Le numéro est fixé à l'arrivée sur `main` (0039 et 0040 sont réservés
au chantier 1). Ajouter un type de document signé et monter la version de `SignedEnvelope` change un contrat figé :
la décision revient au propriétaire.

Complète les ADR 0019 (frugalité), 0023 (documents signés), 0036 (décisions de statut signées) et 0037 (contrats des
modèles).

## Contexte

L'autorisation de dépense d'IA payante (`config/models/authorization.yaml`) vaut 0, par décision du propriétaire du
2026-12-07. Chaque plafond effectif vaut `min(politique, autorisation)`. Le propriétaire a fixé, le 2026-12-08, la
limite de confiance à respecter avant toute activation :
- un lien vérifiable doit exister entre l'autorisation approuvée, la configuration déployée et l'identité du service ;
- modifier le YAML seul ne doit jamais suffire.

La phase 1, sans changement de contrat, est en place sur la branche `lot3/integrite-autorisation` :
- le chargement est fermé : une autorisation absente, illisible, non conforme, datée dans le futur, modifiée pendant
  la vérification ou **positive** est refusée ;
- le déploiement des plafonds (`deploy_caps`) vérifie avant toute écriture ;
- le rapport compare l'empreinte à celle du dernier déploiement.

Une empreinte acceptée localement ne protège pas d'un administrateur du poste. Elle rend le changement détectable,
sans l'empêcher. Seule une signature dont la clé privée reste hors du poste ferme ce cas.

## Décision proposée

1. **Document signé.** L'autorisation positive devient un document signé Ed25519 par le propriétaire : nouveau type
   `ModelSpendAuthorization` dans `SignedDocumentType`, contrat figé v1, enveloppe `SignedEnvelope` inchangée
   (`envelope_version` 1), vérifié par `traderia.config.signed` avec les clés `owner-*` de `config/keys/`, comme les
   mandats et les décisions de statut (ADR 0036).
2. **Contenu signé.** Au minimum :
   - le montant journalier autorisé ;
   - la date de décision ;
   - une période de validité (début, fin), au-delà de laquelle l'autorisation vaut 0. Sa durée est bornée :
     au plus `max_validity_calendar_days` jours calendaires (30 proposés), borne lue dans la configuration du
     contrôle, jamais dans le document signé ; une période plus longue est refusée ;
   - l'empreinte SHA-256 de la politique de budgets (`config/models/budget.yaml`) à laquelle elle s'applique ;
   - l'identité du service autorisé à dépenser : la référence de passerelle (`gateway_ref`) et le rôle de base
     (`tia_models`) ;
   - un identifiant unique (`uuid7`) et un numéro de séquence croissant, contre le rejeu d'une autorisation plus
     ancienne.
3. **Chaîne de vérification, fermée.** IA payante refusée si l'un des points suivants échoue :
   - signature absente ou invalide, ou clé qui n'est pas `owner-*` ;
   - empreinte de la politique déployée différente de celle signée ;
   - service ou rôle différent de celui signé ;
   - période échue, ou numéro de séquence inférieur ou égal au dernier inscrit en base.
4. **Trace en base.** `record_model_budget_caps` inscrit l'empreinte **du document signé**, et non celle du YAML nu,
   ainsi que son identifiant et son numéro de séquence. Cela demande un complément DDL soumis à la coordination avec
   son propre numéro de migration.
5. **Autorisation nulle et révocation.** Une autorisation nulle reste admise sans signature, puisqu'elle ne permet
   aucune dépense : un fichier nul coupe toute dépense immédiatement. La **révocation explicite** est une autorisation
   nulle signée, de numéro de séquence supérieur : inscrite en base, elle rend inutilisable toute autorisation positive
   de séquence inférieure, même si un fichier ancien réapparaît sur le poste.
6. **Tests.** Clés éphémères générées dans les tests ; jamais la clé du propriétaire, et aucune clé privée dans le
   dépôt.

## Conséquences

- Relever la dépense d'IA exige la clé privée du propriétaire, qui reste hors du poste de déploiement. Un
  administrateur du poste peut toujours écrire en base avec les droits de `tia_ops`. L'historique en garde la trace
  (empreinte, séquence), et la passerelle qui revérifie la signature au démarrage refuse un plafond sans document
  valide.
- Un nouveau type signé suppose une montée de version de `SignedEnvelope` (liste fermée des types, comme l'ADR
  0036), l'export des schémas et la mise à jour du runbook de signature.
- Aucune autorisation positive n'est prévue : les budgets payants restent à zéro.

## Alternatives écartées

- **Empreinte acceptée en ligne de commande** (`--accept-authorization <sha256>`) : elle confirme une intention locale
  mais ne prouve pas l'origine. Elle est écartée au profit du refus pur et simple de toute autorisation positive en
  phase 1.
- **Signature par une clé de service sur le poste** : elle ne protège pas d'un administrateur du poste.
- **Plafond inscrit en dur dans la migration** : il rendrait toute décision du propriétaire dépendante d'une
  migration, sans preuve d'origine pour autant.
