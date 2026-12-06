"""Passerelle de modèles agnostique (lot 3).

Registre des modèles, adaptateurs (Anthropic, compatibles OpenAI : OpenAI, DeepSeek, Qwen, modèles locaux ; Google),
routage par rôle selon les performances mesurées, budgets, journal des coûts. Seule détentrice des clés des
fournisseurs d'IA.
"""
