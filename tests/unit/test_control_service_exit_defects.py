"""Une sortie qui pose problème n'en cache pas une autre, et ne se dit jamais faite.

Deux règles de la boucle simulée, avec les vraies pièces autour :

- **un défaut sur une sortie n'empêche pas d'inscrire celles que le mandat exige** (week-end, durée maximale). Vrais :
  la boucle, le carnet des sorties et la règle du mandat ; le courtier est une liste de tickets ;
- **une sortie due qui n'est pas partie rend le passage dégradé** : attente avant un nouvel essai, envoi refusé, envoi
  annulé, issue inconnue. Vrais, en plus : l'émetteur, le répartiteur et ``FakeBroker``.

Une fermeture exécutée reste due jusqu'à ce que deux lectures, à 10 s au moins, prouvent l'absence de la position : les
passages entre les deux sont dégradés, et c'est la vérité. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path as FsPath

import pytest
from structlog.testing import capture_logs

from tests.factories import mandate
from tests.unit.test_control_service_weekend_close import CUTOFF, MAGIC, Market, loop_of
from tests.unit.test_control_service_weekend_close import PASS as MARKET_PASS
from tests.unit.test_control_service_weekend_fake_broker import CUTOFF as FAKE_CUTOFF
from tests.unit.test_control_service_weekend_fake_broker import PASS, Weekend
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.loop import DueExit, LoopStoppedError, PassHealth, Step
from traderia.control_service.mandate_exits import MandateExits
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.cycles import HoldingRules
from traderia.core.contracts.enums import CommandStatus, ManagementReason
from traderia.mt5.fake_broker import ForceRetcode, Timeout

pytestmark = pytest.mark.unit

A = "xm-demo-a"
FAULTY, REQUIRED = 2, 1
REJECTED = 10006  # refus du serveur, rien n'est exécuté
DAY = timedelta(days=1)


# --- un défaut sur une sortie, et le mandat ---------------------------------------------------------------------------


class FaultyExit(Market):
    """Deux positions : la fermeture de ``FAULTY``, déjà due pour une autre raison, lève à chaque essai."""

    def __init__(self, now: datetime, holding: HoldingRules) -> None:
        super().__init__(now)
        self.tickets = {REQUIRED, FAULTY}
        self.left: list[int] = []
        self.exits = MandateExits(
            self.recovery,
            account_ref=A,
            magic=MAGIC,
            mandate=lambda: mandate(holding=holding),
            settings=RiskSettings(),
            clock=self.clock,
        )

    def act_on_exit(self, due: DueExit) -> bool:
        if due.position_ticket == FAULTY:
            raise LookupError("défaut du banc")
        assert due.position_ticket is not None
        self.left.append(due.position_ticket)
        return True


@pytest.mark.parametrize(
    ("now", "holding"),
    [
        (CUTOFF, HoldingRules()),
        (CUTOFF + DAY, HoldingRules(max_holding_days=2, weekend_positions_allowed=True)),
    ],
    ids=["weekend", "maximum-holding"],
)
def test_a_defect_on_another_exit_never_hides_the_one_the_mandate_requires(
    now: datetime, holding: HoldingRules
) -> None:
    market = FaultyExit(now, holding)
    assert market.rebuild()
    market.recovery.exit_decided(A, FAULTY, ManagementReason.MISSING_STOP)
    loop = loop_of(market)
    with capture_logs() as logs:
        report = loop.run_once()

    book = market.recovery.book
    assert book is not None
    assert book.due_since(A, REQUIRED) == now  # inscrite au carnet, donc retrouvée après un redémarrage
    assert ManagementReason.HOLDING_RULE in book.reasons(A, REQUIRED)
    assert market.left == [REQUIRED]
    assert report.health is PassHealth.STOPPED
    (stopped,) = [e for e in logs if e["event"] == "loop.account_stopped"]
    assert (stopped["error"], stopped["position_tickets"]) == ("LookupError", [FAULTY, REQUIRED])
    market.clock.advance(MARKET_PASS)
    with pytest.raises(LoopStoppedError):
        loop.run_once()


# --- une sortie due qui n'est pas partie ------------------------------------------------------------------------------


class OpenWeekend(Weekend):
    """Les entrées sont ouvertes : la santé du passage ne dépend que des sorties. ``cancelled`` : ce nombre d'envois
    est annulé avant tout appel, comme le ferait la passerelle sur un contrôle illisible."""

    cancelled = 0

    def entries_open(self) -> bool:
        return self.exits_open()

    def _send(self, command: ManagementCommand) -> None:
        if self.cancelled:
            self.cancelled -= 1
            self.path.journal.add(command)
            self.sent.append(command)
            self.path.journal.move(
                command.command_id, CommandStatus.PENDING, CommandStatus.CANCELLED, "contrôle illisible"
            )
            return
        super()._send(command)

    def statuses(self) -> list[CommandStatus | None]:
        return [self.path.journal.status(command.command_id) for command in self.sent]


@pytest.fixture
def weekend(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> OpenWeekend:
    bench = OpenWeekend(monkeypatch, tmp_path)
    bench.to(FAKE_CUTOFF - timedelta(seconds=PASS))
    (before,) = bench.run(1)
    assert before.health is PassHealth.HEALTHY
    return bench


def due_tickets(due: tuple[DueExit, ...]) -> list[int | None]:
    return [item.position_ticket for item in due]


@pytest.mark.parametrize("why", ["rejected", "cancelled"])
def test_a_close_that_came_back_refused_is_still_due_and_the_pass_says_so(weekend: OpenWeekend, why: str) -> None:
    if why == "rejected":
        weekend.path.broker.script_send(ForceRetcode(REJECTED))
    else:
        weekend.cancelled = 1
    (report,) = weekend.run(1)
    expected = CommandStatus.REJECTED if why == "rejected" else CommandStatus.CANCELLED
    assert weekend.statuses() == [expected]
    assert (report.health, due_tickets(report.still_due)) == (PassHealth.DEGRADED, [weekend.ticket])
    assert Step.EXITS not in report.failed


def test_a_close_waiting_for_its_next_try_is_still_due_and_the_pass_says_so(weekend: OpenWeekend) -> None:
    for _ in range(6):  # un refus par envoi
        weekend.path.broker.script_send(ForceRetcode(REJECTED))
    signed, waited = 0, 0
    for _ in range(6):
        (report,) = weekend.run(1)
        assert (report.health, due_tickets(report.still_due)) == (PassHealth.DEGRADED, [weekend.ticket])
        waited += len(weekend.sent) == signed  # rien de signé à ce passage : la sortie attend son prochain essai
        signed = len(weekend.sent)
    assert waited > 0


def test_a_close_of_unknown_outcome_never_looks_done(weekend: OpenWeekend) -> None:
    weekend.path.broker.script_send(Timeout(executed=False))
    for report in weekend.run(40):
        assert (report.health, due_tickets(report.still_due)) == (PassHealth.DEGRADED, [weekend.ticket])
    assert weekend.statuses() == [CommandStatus.UNKNOWN]


def test_the_pass_is_healthy_again_once_the_absence_is_proven(weekend: OpenWeekend) -> None:
    """La fermeture s'exécute au premier passage ; la preuve demande deux lectures sans la position, à 10 s."""
    reports = weekend.run(12)
    assert weekend.statuses() == [CommandStatus.FILLED] and weekend.held() == frozenset()
    healthy = [report.health is PassHealth.HEALTHY for report in reports]
    first = healthy.index(True)
    assert first * PASS >= 10 and all(healthy[first:])
    assert [bool(report.still_due) for report in reports] == [not good for good in healthy]
