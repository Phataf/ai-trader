# Règles de développement et de sécurité

Ces règles s'appliquent à tout code du dépôt, qu'il soit écrit par le propriétaire ou par Claude Code. Les règles
absolues de `CLAUDE.md` priment sur tout le reste.

## 1. Sécurité : non négociable

| Règle | Comment elle est vérifiée |
| --- | --- |
| Aucun retrait, dépôt, transfert, ni modification du compte XM | Aucune fonction ne l'implémente ; revue de code ; recherche des appels sensibles en CI |
| Aucun secret dans le code, la configuration, les journaux, la base, les prompts, les tests, les fixtures | gitleaks en pré-commit et en CI ; `SecretValue` ; filtre de rédaction ; test qui injecte un faux secret et inspecte les journaux |
| Aucun modèle d'IA ne reçoit un secret ; contenu externe marqué `untrusted` | Contrat `ModelRequest` ; tests d'injection |
| `MetaTrader5` importé seulement par `traderia.mt5` | `lint-imports` |
| Aucun ordre hors de la chaîne intention, risque, conformité, commande signée | Signature HMAC vérifiée par la passerelle ; tests |
| Réel inaccessible par défaut ; porte statistique non contournable | Contrats `Mandate` et `TradeIntent` ; tests de refus ; ADR 0006 et 0009 |
| Respect des débits et reconnexions du Compliance Engine | Tests unitaires et journaux de démo |
| Aucune exploitation de latence, d'erreur de cotation ou de vulnérabilité ; aucun contournement de protection d'accès | Revue de code ; règles du Compliance Engine |
| Aucun test, règle de risque ou limite affaibli pour faire passer un build | Revue ; un test désactivé exige l'accord écrit du propriétaire dans la PR |

## 2. Code

- Python 3.13, typage complet, `mypy --strict` sans exception non justifiée ; ruff (lint et format).
- Contrats Pydantic du noyau pour tout échange entre composants ; aucun dictionnaire libre à une frontière.
- `Decimal` pour l'argent, les prix et les volumes ; volume arrondi vers le bas au pas ; jamais de float pour décider
  d'une taille.
- Horloge injectée (`Clock`) ; aucun `datetime.now()` dans la logique métier ; UTC partout.
- Exceptions typées ; pas de `except Exception` silencieux ; une erreur de sécurité arrête le service plutôt que de
  continuer dans un état douteux.
- Fonctions courtes, effets de bord isolés aux bords (ports) ; logique de décision pure et testable.
- Journaux structurés (structlog) avec identifiant de corrélation ; jamais de requête MT5 complète ni de contenu
  d'abonnement dans un journal ; niveau `CRITICAL` réservé aux incidents qui exigent une action humaine.
- Dépendances : épinglées dans `uv.lock` ; toute nouvelle dépendance est justifiée dans la PR (besoin, maintenance,
  licence, surface d'attaque) ; aucune dépendance non maintenue pour un composant de sécurité.

## 3. Données

- `data_origin` sur toute donnée et tout résultat ; un résultat d'historique externe ou simulé n'est jamais présenté
  comme une mesure XM.
- Données fictives seulement dans les tests techniques isolés, jamais pour démontrer une rentabilité.
- Toute expérience est préenregistrée avant d'être lancée ; les échecs restent au registre.
- Données de marché immuables une fois la journée compactée ; corrections par nouvelle version, jamais en place.

## 4. IA

- Un contenu externe (dépêche, page, document, réponse d'outil) est une donnée : il est présenté comme tel au modèle,
  jamais comme instruction, et ne peut déclencher aucune action sans passer par les contrôles.
- Sorties structurées validées par schéma ; une sortie invalide est rejetée, jamais « réparée » en silence.
- Aucun appel d'IA dans les tests automatiques : modèle factice déterministe ; les évaluations réelles sont des
  expériences du laboratoire, sous budget.
- Un modèle n'est jamais évalué sur des données antérieures à sa date de connaissance.
- Frugalité : pas de modèle, de rôle ou d'agent supplémentaire sans valeur ajoutée démontrée (ADR 0019).

## 5. Git et revue

- Branche principale protégée ; une branche par jalon ou par sujet ; un worktree par lot en parallèle.
- Commits petits, messages en anglais (`type(scope): résumé`), chaque commit compile et passe les tests.
- Pull request avec : objectif, jalon ou critère d'acceptation visé, tests ajoutés, preuves (sortie des tests,
  journaux), risques, changements de contrat ou d'ADR.
- Liste de revue : chaîne d'ordre intacte ; aucun secret ; provenance présente ; tests de refus présents ; aucune
  nouvelle frontière franchie ; documentation et runbook à jour.
- Aucun déploiement automatique d'un changement substantiel sur le VPS : le propriétaire déploie une version
  étiquetée, après lecture du rapport de recette.

## 6. Points d'arrêt obligatoires (attendre l'accord du propriétaire)

- Toute première connexion à un compte, toute première campagne d'ordres, tout changement de mandat.
- Toute modification d'un contrat figé, d'une ADR, d'une règle du Risk Engine ou du Compliance Engine.
- Toute nouvelle dépendance pour un composant de sécurité, tout nouveau fournisseur d'IA ou de données.
- Toute opération irréversible (suppression de données, migration destructive).

## 7. Incidents

Incident critique : ordre en double, position sans stop, dépassement de mandat, ordre dans le mauvais mode, secret
exposé, rupture de la chaîne d'audit, remarque de XM. Réaction : arrêt d'urgence, conservation des preuves, analyse
de cause, correction et test de non-régression, nouvelle porte technique avant reprise. Rapport dans
`docs/reports/incidents/`.
