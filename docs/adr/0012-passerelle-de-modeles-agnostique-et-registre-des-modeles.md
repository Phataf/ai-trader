# ADR 0012 — Passerelle de modèles agnostique et registre des modèles

Statut : acceptée, 2026-12-05.

## Contexte

Le propriétaire ne veut pas dépendre d'un seul fournisseur d'IA et veut choisir les modèles selon leurs performances mesurées, leur latence, leur fiabilité et leur coût.

## Décision

- Service `traderia-models` : seul détenteur des clés des fournisseurs ; contrat `ModelRequest` / `ModelResponse` en HTTP local.
- Adaptateurs : Anthropic natif ; compatible OpenAI (OpenAI, DeepSeek, Qwen, serveurs locaux comme Ollama ou vLLM, à vérifier pour chaque fournisseur) ; Google. Modèles statistiques et ML internes dans le même registre.
- Registre administrable : rôles et classes de données autorisés, prix, budgets, date de connaissance, statut.
- Routage par rôle selon les mesures du laboratoire ; requêtes en ombre pour les comparaisons, sous budget ; journal des coûts par rôle et par décision.
- Les requêtes ne contiennent jamais de secret ; un contenu externe est marqué `untrusted` et ne peut être un message système.

## Conséquences

Changer de modèle ne change pas le code de l'agent. Le coût de chaque décision est connu.

## Alternatives écartées

Proxy tiers (LiteLLM ou équivalent) en première intention : possible plus tard derrière le même contrat, mais moins maîtrisé pour la rédaction et la journalisation.
