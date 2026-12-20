"""Règle T1 sur le parcours de la recette : taille au volume minimal du symbole, en démo et sur le terminal R seulement.

Accordée par le propriétaire (V25), codée par le chantier 1 dans le Risk Engine. Ces tests la prennent du côté de la
recette, par le banc du chantier 1 : le volume envoyé est le minimum du symbole, jamais au-dessus, jamais arrondi ; un
minimum qui dépasse le risque ou la marge du mandat est refusé, ni signé ni envoyé ; depuis le terminal A, refus.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.control_path_support import COMMISSION, PathSettings, path_mandate
from tests.control_service_support import A
from tests.fake_broker_support import account, fx_symbol
from tests.unit.test_strategies_acceptance_path import EURUSD, R, RecettePath, Session, plan
from traderia.control.risk.sizing import (
    ACCEPTANCE_ACCOUNT,
    RULE_ACCEPTANCE_OVER_MARGIN,
    RULE_ACCEPTANCE_OVER_RISK,
    RULE_ACCEPTANCE_SCOPE,
)
from traderia.core.contracts import Approach, AssetClass, DataOrigin, RiskDecisionStatus, TradingMode
from traderia.strategies import AcceptanceOrders, IntentContext

pytestmark = pytest.mark.unit

D = Decimal


def session_with(**symbol: object) -> Session:
    """Une séance de recette sur R, avec un EURUSD fictif aux caractéristiques changées."""
    session = Session()
    session.path.broker.set_symbol(fx_symbol(name=EURUSD, commission_per_lot=COMMISSION, **symbol))
    return session.run()


def failed_rules(session: Session) -> set[str]:
    return {
        check.rule_id
        for wanted in session.intents
        for check in session.judged[wanted.intent_id].risk.checks
        if not check.passed
    }


def assert_nothing_sent(session: Session) -> None:
    assert session.intents, "le plan doit proposer des entrées"
    assert session.signed == []
    assert session.refused == session.intents
    assert session.path.broker.send_count == 0
    assert session.path.requests == []
    assert {session.judged[i.intent_id].risk.status for i in session.intents} == {RiskDecisionStatus.REJECTED}


def test_the_recette_sends_from_the_terminal_the_rule_names() -> None:
    assert R == ACCEPTANCE_ACCOUNT


def test_every_entry_sent_is_at_the_symbol_minimum() -> None:
    session = Session().run()
    minimum = session.path.broker.symbol_info(EURUSD).volume_min
    assert session.signed, "la séance doit envoyer au moins une entrée"
    for command, request in zip(session.signed, session.path.requests, strict=True):
        assert request.volume == command.volume_lots == session.judged[command.intent_id].risk.volume_lots == minimum


@pytest.mark.parametrize("minimum", ["0.01", "0.02", "0.05"])
def test_never_above_the_minimum_nor_rounded_even_when_the_risk_would_allow_more(minimum: str) -> None:
    # Contrat de 1 000 unités : le risque au minimum reste sous la moitié de ce que le mandat permet par trade ;
    # le double du minimum tiendrait encore, et rien ne part au-dessus du minimum.
    session = session_with(contract_size=D(1000), tick_value=D("0.01"), volume_min=D(minimum), margin_per_lot=D(100))
    allowed = session.path.settings.mandate.limits.risk_per_trade * account().balance
    assert session.signed, "la séance doit envoyer au moins une entrée"
    for command, request in zip(session.signed, session.path.requests, strict=True):
        risk = session.judged[command.intent_id].risk
        assert request.volume == command.volume_lots == risk.volume_lots == D(minimum)
        assert risk.risk_amount is not None and 2 * risk.risk_amount <= allowed


def test_a_minimum_over_the_mandate_risk_is_refused_never_signed_nor_sent() -> None:
    # 0,20 lot au minimum : plusieurs USD au stop, au-delà des 2 USD permis par trade ; la marge, elle, tient.
    session = session_with(volume_min=D("0.20"), margin_per_lot=D(100))
    assert_nothing_sent(session)
    assert RULE_ACCEPTANCE_OVER_RISK in failed_rules(session)


def test_a_minimum_over_the_permitted_margin_is_refused_never_signed_nor_sent() -> None:
    # 60 USD de marge au minimum, pour 50 USD permis (la moitié du capital de 100 USD).
    session = session_with(margin_per_lot=D(6000))
    assert_nothing_sent(session)
    assert RULE_ACCEPTANCE_OVER_MARGIN in failed_rules(session)


def test_from_terminal_a_every_acceptance_order_is_refused() -> None:
    """A observe et ne trade jamais : la même recette, lancée depuis A, n'envoie rien."""
    mandate = path_mandate(
        allowed_approaches=(Approach.ACCEPTANCE_TEST,),
        allowed_asset_classes=(AssetClass.FX_MAJOR,),
        allowed_symbols=(EURUSD,),
    )
    path = RecettePath(PathSettings(mandate=mandate))
    assert path.account_ref == A
    context = IntentContext(A, TradingMode.DEMO, DataOrigin.SIMULATED)
    session = Session(path=path, orders=AcceptanceOrders(plan(), context)).run()
    assert_nothing_sent(session)
    assert failed_rules(session) == {RULE_ACCEPTANCE_SCOPE}
