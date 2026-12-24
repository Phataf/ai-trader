"""Portée du service XM **en développement** : ce qui doit être vrai avant toute lecture du compte (ADR 0058, § 3).

Elle ne s'ouvre que si quatre faits sont vrais ensemble : le port des ordres est le faux courtier, les lectures
viennent du même objet, le compte est un compte de session ``sim-sNN``, et la base est celle d'un essai. Un fait
illisible refuse comme un fait faux.

Elle est distincte de ``SimulationScope`` : elle ne donne droit ni au statut de simulation, ni à la clé éphémère.
Aucune option, aucun réglage et aucune signature ne l'ouvre sur XM : ce passage demande un autre texte.
"""

from __future__ import annotations

from dataclasses import dataclass

from traderia.config.accounts import SimulatedAccountConfig
from traderia.core.contracts import DataOrigin


class XmDevelopmentError(RuntimeError):
    """Démarrage refusé, avec toutes ses raisons. Le message nomme les faits, jamais les valeurs lues."""

    def __init__(self, *refusals: str) -> None:
        self.refusals = refusals
        super().__init__("service XM en développement refusé : " + " ; ".join(refusals))


@dataclass(frozen=True, slots=True)
class XmDevelopmentScope:
    """``None`` pour un fait qui n'a pas pu être lu.

    ``broker_origin`` : provenance du port des ordres, seulement s'il est exactement le faux courtier.
    ``same_broker`` : les lectures viennent de cet objet-là, pour ce compte, et non d'un autre qui lui ressemble.
    ``database_refusals`` : raisons de la garde des bases d'essai, vides si la base convient."""

    broker_origin: DataOrigin | None
    same_broker: bool
    account: SimulatedAccountConfig | None
    database_refusals: tuple[str, ...] | None

    def __post_init__(self) -> None:
        checks = (
            (self.broker_origin is DataOrigin.SIMULATED, "port des ordres autre que le faux courtier"),
            (
                self.same_broker is True,
                "lectures et ordres ne passent pas par le même objet, ou pas pour le même compte",
            ),
            (type(self.account) is SimulatedAccountConfig, "compte autre qu'un compte de session"),
            (self.database_refusals is not None, "base illisible"),
        )
        refusals = [reason for passed, reason in checks if not passed]
        if refusals := [*refusals, *(self.database_refusals or ())]:
            raise XmDevelopmentError(*refusals)

    @property
    def account_ref(self) -> str:
        if self.account is None:  # impossible après la construction
            raise XmDevelopmentError("compte non lu")
        return self.account.account_ref


def require_development(scope: object) -> XmDevelopmentScope:
    if type(scope) is not XmDevelopmentScope:
        raise XmDevelopmentError("aucune portée de développement ouverte")
    return scope


__all__ = ["XmDevelopmentError", "XmDevelopmentScope", "require_development"]
