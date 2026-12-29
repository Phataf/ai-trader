"""Deux affirmations que seul le courtier factice permet : le gardien est qualifié, fermer par le numéro est prouvé.

Elles viennent de l'appelant, et tout le service les croit. Sur un autre courtier, rien ne les établit encore : le
démarrage est donc refusé si l'une est affirmée. ``XmGround`` refuse déjà tout autre courtier ; ce second verrou ne
dépend pas du premier, et restera quand le premier s'ouvrira. Il ne s'ouvrira que par un document signé, à concevoir.
"""

from __future__ import annotations

from traderia.mt5.fake_broker import FakeBroker


class UnprovenClaimError(ValueError):
    """Une affirmation sans preuve pour ce courtier."""


def refuse_unproven_claims(broker: object, **claims: bool) -> None:
    """``claims`` : nom de l'affirmation, et sa valeur. Le type du courtier est comparé **exactement**. Tout ce qui
    n'est pas ``False`` compte comme affirmé."""
    if type(broker) is FakeBroker:
        return
    claimed = sorted(name for name, value in claims.items() if value is not False)
    if claimed:
        raise UnprovenClaimError(f"affirmé sans preuve hors du courtier factice : {', '.join(claimed)}")


__all__ = ["UnprovenClaimError", "refuse_unproven_claims"]
