# Tests

| Dossier | Marqueur | Contenu | Où |
| --- | --- | --- | --- |
| `tests/contract` | `contract` | Contrats, schémas publiés, signatures, exemples de configuration | Partout, CI |
| `tests/unit` | `unit`, `property` | Logique pure : taille, registre, débits, machines à états | Partout, CI |
| `tests/integration` | `integration` | Plusieurs composants avec le faux terminal et une base PostgreSQL de test | Partout, CI |
| `tests/fault` | `fault` | Injection de pannes : coupure, arrêt brutal, rejet, latence | Partout, CI |
| `tests/demo` | `demo` | Terminal MT5 réel connecté à un compte de DÉMO XM | VPS uniquement, jamais en CI |

Stratégie complète : `docs/TESTING.md`.
