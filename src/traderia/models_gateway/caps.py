"""Plafonds effectifs des budgets d'IA : politique de budgets bornée par l'autorisation explicite du propriétaire.

Décision de la coordination du 2026-12-07 (DDL des budgets d'IA, point 1) :

- l'autorisation de dépense payante est une **valeur explicite** du propriétaire (``config/models/authorization.yaml``),
  jamais un défaut du code ; seul un changement relu dans une PR fusionnée par le propriétaire la relève ;
- chaque plafond effectif vaut ``min(plafond de la politique, autorisation)`` ; tant que l'autorisation vaut 0, tous
  les plafonds valent 0 et seul un modèle dont le prix déclaré est nul (factice ou local) peut être appelé, car le
  montant réservé est toujours le coût maximal tiré du catalogue des modèles, jamais une valeur de l'appelant ;
- une clé sans plafond est refusée (point 3) ; chaque rôle de ``ModelRole`` reçoit une ligne, le plafond global quand
  la politique n'en fixe pas ; une expérience de trading sans plafond configuré est refusée ;
- l'empreinte des deux fichiers est consignée avec chaque jeu de plafonds écrit en base.

Contrôle d'intégrité, phase 1 (demande du propriétaire du 2026-12-08 ; ``docs/reports/2026-12-08-chantier-3-integrite-
autorisation-ia.md``) : le chargement d'un fichier d'autorisation est **fermé**. Une autorisation absente, illisible,
non conforme, datée dans le futur ou **positive** est refusée (``AuthorizationRefusedError``) : modifier le YAML seul
ne suffit jamais à autoriser une dépense. Une autorisation positive exigera une signature du propriétaire vérifiée
(phase 2, ADR proposée) ; tant qu'elle n'existe pas, toute IA payante est refusée. Limite : ce contrôle ne protège pas
d'un administrateur du poste qui modifierait le code ou écrirait en base avec les droits de ``tia_ops`` ; l'historique
des plafonds en garde la trace (empreintes), sans l'empêcher.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from traderia.config.loading import ConfigError, parse_yaml
from traderia.core.contracts.base import NonNegativeDecimal, ShortText
from traderia.core.contracts.models import ALL_ROLES, ModelBudgetPolicy
from traderia.core.ports import Clock

CapKey = str
"""Nom d'une clé de plafond en base : ``global``, ``shadow``, ``role:<ROLE>``, ``experiment:<id>``, ``lab:<uuid>``."""


class ModelSpendAuthorization(BaseModel):
    """Autorisation de dépense d'IA payante, décidée par le propriétaire. Fichier de configuration, pas un contrat
    d'échange : il ne passe pas dans les registres de contrats."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paid_daily_usd_authorized: NonNegativeDecimal  # 0 tant que le propriétaire n'autorise aucun appel payant
    decided_on: date
    decided_by: Literal["OWNER"]
    note: ShortText = ""
    schema_version: Annotated[int, Field(ge=1, le=1)] = 1


UNSIGNED_POSITIVE: Final = (
    "autorisation positive sans signature vérifiée du propriétaire (phase 2, ADR proposée) : IA payante refusée"
)


class AuthorizationRefusedError(ConfigError):
    """Autorisation de dépense d'IA refusée au chargement : échec fermé, aucune dépense payante possible."""


def _read_authorization(path: Path, clock: Clock | None) -> tuple[ModelSpendAuthorization, str]:
    """Une seule lecture : l'empreinte et l'analyse portent sur les mêmes octets, sans seconde ouverture."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise AuthorizationRefusedError(f"{path} : autorisation absente, IA payante refusée") from None
    except OSError as exc:
        raise AuthorizationRefusedError(f"{path} : illisible ({exc.strerror}), IA payante refusée") from None
    digest = hashlib.sha256(raw).hexdigest()
    try:
        data = parse_yaml(raw.decode("utf-8"), origin=str(path))
        authorization = ModelSpendAuthorization.model_validate(data)
    except UnicodeDecodeError:
        raise AuthorizationRefusedError(f"{path} : encodage non UTF-8, IA payante refusée") from None
    except ConfigError as exc:
        raise AuthorizationRefusedError(f"{exc} ; IA payante refusée") from exc
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in err["loc"]) or "<racine>" for err in exc.errors())
        raise AuthorizationRefusedError(
            f"{path} : non conforme à ModelSpendAuthorization ({fields}) ; IA payante refusée"
        ) from None
    if clock is not None:
        today = clock.now().astimezone(UTC).date()
        if authorization.decided_on > today:
            raise AuthorizationRefusedError(
                f"{path} : décision datée du {authorization.decided_on}, postérieure à {today} (UTC)"
            )
    if authorization.paid_daily_usd_authorized > 0:
        raise AuthorizationRefusedError(f"{path} : {UNSIGNED_POSITIVE}")
    return authorization, digest


def read_policy(path: Path) -> tuple[ModelBudgetPolicy, str]:
    """Politique de budgets et empreinte des mêmes octets, en une seule lecture (déploiement des plafonds)."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"{path} : illisible ({exc.strerror})") from None
    try:
        data = parse_yaml(raw.decode("utf-8"), origin=str(path))
        return ModelBudgetPolicy.model_validate(data), hashlib.sha256(raw).hexdigest()
    except UnicodeDecodeError:
        raise ConfigError(f"{path} : encodage non UTF-8") from None
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in err["loc"]) or "<racine>" for err in exc.errors())
        raise ConfigError(f"{path} : non conforme à ModelBudgetPolicy ({fields})") from None


def load_authorization(path: Path, *, clock: Clock | None = None) -> ModelSpendAuthorization:
    """Charge l'autorisation, fermée : absente, illisible, non conforme, postérieure au jour UTC de ``clock`` ou
    positive → refus. Seule une autorisation nulle se charge aujourd'hui ; elle ne permet aucun appel payant."""
    return _read_authorization(path, clock)[0]


@dataclass(frozen=True, slots=True)
class AuthorizationReport:
    """Rapport de vérification au déploiement : montants, dates et empreintes seulement, jamais un secret."""

    authorized_usd: Decimal
    decided_on: date
    sha256: str
    previous_sha256: str | None
    authorization: ModelSpendAuthorization

    @property
    def changed_since_last_deployment(self) -> bool:
        return self.previous_sha256 is not None and self.previous_sha256 != self.sha256

    def lines(self) -> tuple[str, ...]:
        changed = (
            "modifiée depuis le dernier déploiement"
            if self.changed_since_last_deployment
            else ("premier déploiement" if self.previous_sha256 is None else "identique au dernier déploiement")
        )
        return (
            f"autorisation : {self.authorized_usd} USD par jour (décidée le {self.decided_on})",
            f"empreinte : {self.sha256} ({changed})",
            "IA payante : refusée (autorisation nulle ; une autorisation positive exige la signature, phase 2)",
        )


def verify_authorization(path: Path, *, clock: Clock, previous_sha256: str | None = None) -> AuthorizationReport:
    """Vérification fermée au déploiement (phase 1) ; ``previous_sha256`` est l'empreinte du dernier jeu de plafonds.
    Le jour de référence est le jour UTC de l'horloge injectée, jamais l'horloge locale du poste."""
    authorization, digest = _read_authorization(path, clock)
    return AuthorizationReport(
        authorized_usd=authorization.paid_daily_usd_authorized,
        decided_on=authorization.decided_on,
        sha256=digest,
        previous_sha256=previous_sha256,
        authorization=authorization,
    )


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def effective_caps(policy: ModelBudgetPolicy, authorization: ModelSpendAuthorization) -> dict[CapKey, Decimal]:
    """Jeu complet des plafonds journaliers : ``global``, ``shadow``, un par rôle, un par expérience configurée."""
    ceiling = authorization.paid_daily_usd_authorized
    roles = {str(role): cap for role, cap in policy.per_role_daily_usd.items()}
    caps: dict[CapKey, Decimal] = {
        "global": min(policy.global_daily_usd, ceiling),
        "shadow": min(policy.shadow_daily_usd, ceiling),
    }
    for role in ALL_ROLES:
        caps[f"role:{role}"] = min(roles.get(role, policy.global_daily_usd), ceiling)
    for experiment_id, cap in sorted(policy.per_experiment_daily_usd.items()):
        caps[f"experiment:{experiment_id}"] = min(cap, ceiling)
    return caps


def cap_key(key: tuple[str, ...]) -> CapKey:
    """Clé du grand livre en mémoire (``("role", r, jour)``) vers la clé de plafond (``role:r``), sans le jour."""
    kind = key[0]
    if kind in {"global", "shadow"}:
        return kind
    if kind in {"role", "experiment", "lab"}:
        return f"{kind}:{key[1]}"
    raise ValueError(f"clé de budget inconnue : {kind}")


def caps_digest(caps: Mapping[CapKey, Decimal]) -> str:
    """Empreinte stable d'un jeu de plafonds, pour les journaux et les tests."""
    text = "\n".join(f"{k}={caps[k].normalize()}" for k in sorted(caps))
    return hashlib.sha256(text.encode()).hexdigest()
