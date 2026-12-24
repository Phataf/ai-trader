## [Non publié] — 2026-12-23, plan de phase de recette signé (ADR 0049 et son amendement 1)

- Contrat `RecettePhasePlan` en version 1 ; `SignedEnvelope` passe en version 4 pour admettre ce type, format signé
  inchangé : rien n'est à resigner.
- `traderia doc sign --type RecettePhasePlan` montre les plafonds, les rangs, la somme des pertes maximales et la date
  de fin de campagne avant la phrase de passe.
- Règles pures d'enregistrement et d'usage dans `control.phase_plan`. Aucune n'est encore branchée : le registre et la
  passerelle viennent ensuite, et aucune entrée de recette n'est possible avec ce seul changement.
