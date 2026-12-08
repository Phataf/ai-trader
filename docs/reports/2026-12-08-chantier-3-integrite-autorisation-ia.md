# Proposition : contrôle d'intégrité de l'autorisation de dépense d'IA au déploiement (chantier 3)

Date : 2026-12-08. Statut : **phase 1 écrite** sur `lot3/integrite-autorisation` (locale, non publiée), sous une
forme plus stricte que la proposition : toute autorisation positive est refusée au chargement, sans confirmation
`--accept-authorization` possible, tant que la signature de la phase 2 n'existe pas (exigence du propriétaire, relayée
par la coordination le 2026-12-08 : « une modification du YAML seule ne doit jamais suffire »). Phase 2 : ADR 0041
(numéro provisoire) proposée (`docs/adr/0041-autorisation-de-depense-ia-signee.md`). Demande du propriétaire du
2026-12-08 : refuser le déploiement si l'autorisation est absente, altérée ou incohérente, sans changement de contrat
sans ADR, sans dépense ni souscription.

## Ce qui existe

- `config/models/authorization.yaml` vaut `0` (décision du propriétaire du 2026-12-07). Le modèle de lecture
  (`ModelSpendAuthorization`) est fermé : champs inconnus refusés, `decided_by` vaut toujours `OWNER`.
- Les plafonds écrits en base valent `min(politique, autorisation)`. Ils sont écrits en ajout seul, avec l'empreinte
  SHA-256 de la politique et de l'autorisation (`tia.record_model_budget_caps`, migration 0008).
- La passerelle refuse une clé sans plafond. Avec un plafond nul, seul un modèle qui reste sur le poste passe à prix
  nul. Un modèle distant sans prix déclaré (entrée, sortie, cache annoncé) est refusé au démarrage.

## Limite à dire clairement

Une PR fusionnée par le propriétaire n'empêche pas une modification locale du fichier sur le poste de déploiement. Une
empreinte non plus. Elles rendent le changement **détectable**, et le contrôle ci-dessous le rend **refusé au
déploiement**. Elles ne l'empêchent pas pour quelqu'un qui détient les droits d'administration du poste ou le mot de
passe de `tia_ops`. Dans ce cas, l'historique des plafonds garde la trace, mais rien ne bloque l'écriture. Seule une
signature du propriétaire, dont la clé privée reste hors du poste, fermerait ce cas (phase 2).

## Phase 1 : sans changement de contrat (proposée pour la PR des budgets ou la suivante)

La commande de déploiement des plafonds (`traderia models caps deploy`, à écrire) refuse, avec un motif nommé :

1. **Absente ou illisible** : fichier manquant, YAML invalide, champ inconnu, `schema_version` différent de 1.
2. **Incohérente** :
   - `decided_on` postérieur à la date de l'horloge injectée ;
   - montant négatif ou non décimal ;
   - plafond calculé supérieur à l'autorisation sur une clé de trading (garde redondante avec le `min`) ;
   - politique invalide au regard du contrat figé.
3. **Altérée depuis le dernier déploiement** :
   - l'empreinte du fichier diffère de la dernière empreinte inscrite en base **et** le montant augmente ;
   - le déploiement exige alors la saisie par le propriétaire de l'empreinte attendue (`--accept-authorization
     <sha256>`), comparée au fichier ;
   - une baisse, ou un fichier identique, passe sans confirmation, car baisser ne fait jamais dépenser davantage.
4. **Rapport** : montant, empreinte, date de décision et écart avec le déploiement précédent. Le rapport ne contient
   ni secret ni contenu de modèle.

Complément DDL possible, à valider par la coordination avant écriture : `record_model_budget_caps` recevrait le
montant autorisé et l'inscrirait dans l'historique. Un `CHECK` refuserait un plafond `global`, `role:`,
`experiment:` ou `shadow` supérieur à ce montant. Le montant reste fourni par l'appelant, donc ce n'est pas une
preuve. C'est une seconde barrière contre une erreur du calcul et une trace lisible en base.

## Phase 2 : avec ADR (plus tard, avant toute autorisation non nulle)

Direction retenue par le propriétaire le 2026-12-08 (à ne pas mettre en œuvre maintenant) : avant toute activation,
un lien vérifiable entre l'autorisation approuvée, la configuration déployée et l'identité du service. Modifier le
fichier seul ne suffit pas. L'empreinte inscrite en base sera celle du document signé, non celle du YAML nu.


- L'autorisation devient un document signé Ed25519 par le propriétaire (`SignedEnvelope`, clé `config/keys/`). Elle
  est vérifiée par `traderia.config.signed`, comme les mandats.
- Cela exige un contrat figé `ModelSpendAuthorization` v1, donc un ADR, une montée de version et l'export des
  schémas.
- Une autorisation **nulle** resterait admise sans signature, puisqu'elle ne permet aucune dépense. Une autorisation
  **positive** sans signature valide serait refusée.
- Aucune autorisation positive n'est prévue : les budgets payants restent à zéro.

## Ce qui n'est pas proposé

- Aucun appel payant.
- Aucune souscription.
- Aucun changement de `ModelBudgetPolicy`.
- Aucune modification du fichier d'autorisation, qui reste à `0`.
- Aucun secret dans les journaux ni dans les appels de modèle : le rapport ne porte que des montants et des
  empreintes.
