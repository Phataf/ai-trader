"""« Rien transmis » ne naît qu'avant ``order_send`` (constat P1-2 du 2026-12-15).

``BrokerDisconnectedError`` promet une non-transmission certaine : la passerelle en fait un refus, et une nouvelle
tentative devient possible. Levée après ``order_send``, elle masquerait une exécution. Ces tests fixent que rien de ce
qui survient pendant ou après l'appel ne prend cette forme, et que la liste des erreurs qui la portent ne s'allonge
pas sans revue.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, make_broker, market, quote
from tests.mt5_support import make_adapter
from traderia.core.ports import BrokerDisconnectedError, BrokerOrderType, BrokerOutcomeUnknownError
from traderia.mt5.adapter import Mt5OutcomeUnknownError

pytestmark = pytest.mark.fault

SOURCES = Path(__file__).resolve().parents[2] / "src" / "traderia"

NOT_TRANSMITTED: dict[str, str] = {
    "BrokerDisconnectedError": "core/ports.py",
    "BudgetJournalError": "mt5/rate_limit.py",
    "SchedulerClosedError": "mt5/scheduler.py",
    "EntriesBlockedError": "mt5/scheduler.py",
    "ReconciliationRequiredError": "mt5/service.py",
    "SharedBudgetUnavailableError": "storage/db/budget.py",
}
"""Chaque erreur qui promet « rien transmis », et son fichier. Toutes sont levées avant que le travail ne commence :
quota ou journal des budgets refusé, ordonnanceur fermé ou entrées bloquées avant le lancement, réconciliation due
avant une entrée. En ajouter une demande de montrer où elle naît."""


def test_a_disconnection_raised_inside_order_send_is_unknown_never_not_transmitted() -> None:
    broker = make_broker(connect=False)
    adapter, sim, _ = make_adapter(broker, trading_enabled=True)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    sim.raise_on_send = BrokerDisconnectedError("perdu dans le paquet")
    with pytest.raises(Mt5OutcomeUnknownError) as info:
        adapter.send(market(BrokerOrderType.BUY))
    assert not isinstance(info.value, BrokerDisconnectedError)
    assert isinstance(info.value.__cause__, BrokerDisconnectedError)


@pytest.mark.parametrize(
    "answer",
    [
        SimpleNamespace(retcode="illisible", comment="", order=0, deal=0, volume=0, price=0, bid=0, ask=0),
        SimpleNamespace(comment="sans code"),
    ],
)
def test_an_unreadable_answer_after_order_send_is_never_a_non_transmission(
    answer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = make_broker(connect=False)
    adapter, sim, _ = make_adapter(broker, trading_enabled=True)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    monkeypatch.setattr(sim, "order_send", lambda payload: answer)
    with pytest.raises(Mt5OutcomeUnknownError) as info:  # texte n° 11 § 4 : issue inconnue typée
        adapter.send(market(BrokerOrderType.BUY))
    assert not isinstance(info.value, BrokerDisconnectedError)


def test_the_outcome_unknown_family_never_promises_non_transmission() -> None:
    assert not issubclass(BrokerOutcomeUnknownError, BrokerDisconnectedError)
    assert not issubclass(Mt5OutcomeUnknownError, BrokerDisconnectedError)


def _not_transmitted_classes() -> dict[str, str]:
    """Classes de ``src/traderia`` qui héritent, même de loin, de ``BrokerDisconnectedError`` (lecture du source)."""
    bases: dict[str, tuple[str, set[str]]] = {}
    for path in SOURCES.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef):
                names = {b.id if isinstance(b, ast.Name) else getattr(b, "attr", "") for b in node.bases}
                bases[node.name] = (path.relative_to(SOURCES).as_posix(), names)
    found = {"BrokerDisconnectedError": bases["BrokerDisconnectedError"][0]}
    grew = True
    while grew:
        grew = False
        for name, (where, parents) in bases.items():
            if name not in found and parents & found.keys():
                found[name] = where
                grew = True
    return found


def test_the_errors_that_promise_non_transmission_are_a_closed_list() -> None:
    assert _not_transmitted_classes() == NOT_TRANSMITTED
