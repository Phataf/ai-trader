## [Non publié] — 2026-12-23, plan de phase de recette signé (ADR 0049 et ses amendements 1 et 2)

- Contrat `RecettePhasePlan` en version 1 ; `SignedEnvelope` passe en version 4 pour admettre ce type, format signé
  inchangé : rien n'est à resigner.
- `traderia doc sign --type RecettePhasePlan` montre l'horizon, les plafonds, les rangs, la somme des risques estimés
  au stop et la date de fin de campagne avant la phrase de passe.
- Un rang signe des distances en points depuis le prix de référence et un risque estimé au stop, coûts compris, jamais
  un prix. Un plan qui signe une sortie prévue est refusé tant qu'aucune pièce ne l'exécute.
- Règles pures d'enregistrement et d'usage dans `control.phase_plan`. Aucune n'est encore branchée : le registre et la
  passerelle viennent ensuite, et aucune entrée de recette n'est possible avec ce seul changement.
