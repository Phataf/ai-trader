"""Une lecture d'entrée bloquée, en panne ou gourmande ne retarde aucune fermeture (jalon 1.7, incrément 3).

Deux endroits où une entrée pourrait retenir une sortie :

- **le service de contrôle** : un jugement bloqué à n'importe quelle étape ne tient rien dont une sortie ait besoin ;
- **le fil unique du terminal** : les lectures d'entrée y passent après la sortie. Un appel déjà lancé ne s'interrompt
  pas : la sortie attend sa fin, puis passe la première. C'est la limite de toute cette preuve, et la raison d'être des
  stops au serveur et du gardien.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

import pytest

from tests.control_path_support import CONFIG, REFRESH_STEPS, STEPS, Path
from tests.control_service_support import A
from tests.fake_broker_support import LOGIN, PASSWORD, SERVER
from tests.mt5_support import FakeTime, TickingTime, make_adapter
from traderia.control.exits import ExitStep
from traderia.control_service.outcomes import Judged, Judgement, NotJudged, Refreshed
from traderia.core.contracts.enums import CommandStatus, RequestCategory
from traderia.core.ports import BrokerPort
from traderia.mt5.scheduler import CallPriority, CommandKind, PriorityCallScheduler

pytestmark = pytest.mark.fault

PATIENCE = 10.0  # secondes réelles : au-delà, quelque chose attend quelque chose


def in_background[T](work: Callable[[], T]) -> Future[T]:
    future: Future[T] = Future()

    def run() -> None:
        try:
            future.set_result(work())
        except BaseException as error:  # rendue à qui attend le résultat
            future.set_exception(error)

    threading.Thread(target=run, daemon=True).start()
    return future


def holding() -> Path:
    """Une position ouverte par le système, déjà inscrite au registre."""
    path = Path()
    path.enter()
    path.quote("2000.50", after=31)
    assert isinstance(path.judge(), Judged)
    path.quote("2000.50")
    return path


def close_everything(path: Path) -> ExitStep:
    """Le suivi complet de la sortie : lire, signer, envoyer, constater la position fermée."""
    (held,) = path.broker.positions()
    duty, first = path.exit_step(path.duty(held.ticket))
    assert first.step is ExitStep.ISSUE
    return path.exit_step(duty)[1].step


# --- dans le service de contrôle --------------------------------------------------------------------------------------


@pytest.mark.parametrize("step", STEPS)
def test_a_close_is_done_while_a_judgement_is_stuck(step: str) -> None:
    path = holding()
    stuck, release = threading.Event(), threading.Event()

    def hang(name: str) -> None:
        if name == step:
            stuck.set()
            assert release.wait(PATIENCE)

    path.hook = hang
    judgement = in_background(path.judge)
    try:
        assert stuck.wait(PATIENCE)
        at = path.clock.now()
        assert in_background(lambda: close_everything(path)).result(PATIENCE) is ExitStep.DONE
        assert path.broker.positions() == () and path.clock.now() == at
        assert not judgement.done()  # la fermeture a abouti pendant le blocage, pas après
    finally:
        release.set()
    assert isinstance(judgement.result(PATIENCE), Judged | NotJudged)
    path.hook = lambda name: None
    path.quote("2000.50")
    assert isinstance(path.judge(), Judged)  # le jugement tardif n'a rien abîmé
    assert path.state.equity == path.broker.account_info().equity


@pytest.mark.parametrize("step", STEPS)
def test_a_close_is_done_when_every_judgement_fails(step: str) -> None:
    path = holding()

    def fail(name: str) -> None:
        if name == step:
            raise RuntimeError("lecture impossible")

    path.hook = fail
    results: list[Judgement] = [path.judge()]
    assert close_everything(path) is ExitStep.DONE
    results.append(path.judge())
    for result in results:  # jamais une entrée permise sur une lecture en panne
        if isinstance(result, Judged):
            assert not all(c.passed for d in (result.risk, result.compliance) for c in d.checks)


@pytest.mark.parametrize("step", REFRESH_STEPS)
def test_a_close_and_a_judgement_are_done_while_a_refresh_is_stuck(step: str) -> None:
    """Personne ne réserve le registre : ni une fermeture ni un jugement n'attendent la mise à jour."""
    path = holding()
    path.quote("2000.50", after=60)
    stuck, release = threading.Event(), threading.Event()

    def hang(name: str) -> None:
        if name == step and not stuck.is_set():
            stuck.set()
            assert release.wait(PATIENCE)

    path.hook = hang
    refresh = in_background(lambda: path.refresher.refresh(A))
    try:
        assert stuck.wait(PATIENCE)
        assert in_background(lambda: close_everything(path)).result(PATIENCE) is ExitStep.DONE
        path.quote("2000.50")
        assert isinstance(in_background(path.judge).result(PATIENCE), Judged)
        assert not refresh.done()
    finally:
        release.set()
    refresh.result(PATIENCE)
    path.quote("2000.50")
    assert isinstance(path.refresher.refresh(A), Refreshed)
    assert path.state.equity == path.broker.account_info().equity


# --- sur le fil unique du terminal ------------------------------------------------------------------------------------


def test_a_close_waits_for_the_call_in_progress_then_goes_before_every_entry_reading() -> None:
    """La limite est dans le test : tant que le terminal ne rend pas la main, la fermeture ne part pas."""
    path = holding()
    (held,) = path.broker.positions()
    command = path.closing(held)
    time = TickingTime()
    adapter, _, _ = make_adapter(path.broker, config=CONFIG, trading_enabled=True, time=time)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    scheduler = PriorityCallScheduler(adapter._limiter, monotonic=time.monotonic)
    time.now += 120  # les quotas partent vides : on les laisse se remplir
    ran: list[str] = []
    stuck, release, stop = threading.Event(), threading.Event(), threading.Event()

    def reading(fn: Callable[[BrokerPort], Any]) -> Any:
        if not ran:
            ran.append("stuck")
            stuck.set()
            assert release.wait(PATIENCE)
        else:
            ran.append("reading")
        return fn(adapter)

    def read(fn: Callable[[BrokerPort], Any]) -> Future[Any]:
        return scheduler.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: reading(fn))

    def exit_now() -> CommandStatus:
        ran.append("exit")
        return path.dispatcher(adapter).dispatch(command)

    def serve() -> None:
        adapter.bind_call_thread()
        scheduler.serve(stop)

    path.ask = lambda fn: read(fn).result(PATIENCE)
    served = in_background(serve)
    judgement = in_background(path.judge)
    try:
        assert stuck.wait(PATIENCE)
        waiting = [read(lambda b: b.positions()) for _ in range(20)]
        closing = scheduler.submit(
            CallPriority.COMMAND, RequestCategory.TRADE, exit_now, command_kind=CommandKind.RISK_REDUCING
        )
        assert not closing.done() and ran == ["stuck"]
        release.set()
        assert closing.result(PATIENCE) is CommandStatus.FILLED
        assert ran[:2] == ["stuck", "exit"]
        assert all(w.result(PATIENCE) == () for w in waiting)
        assert isinstance(judgement.result(PATIENCE), Judged | NotJudged)
    finally:
        release.set()
        stop.set()
        scheduler.close()
    served.result(PATIENCE)


def seconds_to_close(readings: int) -> float:
    """Durée simulée d'une fermeture, attentes de quota comprises, juste après ``readings`` lectures du compte."""
    path = holding()
    (held,) = path.broker.positions()
    command = path.closing(held)
    time = FakeTime()
    adapter, _, _ = make_adapter(path.broker, config=CONFIG, trading_enabled=True, time=time)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    time.sleep(120)
    for _ in range(readings):
        adapter.positions()
    started = time.now
    assert path.dispatcher(adapter).dispatch(command) is CommandStatus.FILLED
    return time.now - started


@pytest.mark.parametrize("readings", [1, 3, 50, 195, 199, 394])
def test_entry_readings_that_empty_the_shared_quota_delay_a_close_by_little(readings: int) -> None:
    """Une fermeture relit le compte, la liaison, la position et le symbole avant l'envoi : elle partage donc le quota
    ``INFO`` avec les lectures d'entrée, sans part réservée. Une lecture ne prend jamais le quota des ordres. Pire cas
    mesuré, pour 195 lectures : 1,74 s de plus.

    Un seul terminal, sans le budget commun aux trois comptes."""
    assert seconds_to_close(readings) <= seconds_to_close(0) + 1.75


def test_what_a_close_takes_from_each_quota() -> None:
    """À relire avec la réserve proposée au propriétaire : c'est ce nombre qui la dimensionne."""
    path = holding()
    (held,) = path.broker.positions()
    command = path.closing(held)
    adapter, _, time = make_adapter(path.broker, config=CONFIG, trading_enabled=True)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    time.sleep(120)
    taken: Counter[RequestCategory] = Counter()
    acquire = adapter._limiter.acquire

    def counted(category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        taken[category] += 1
        return acquire(category, symbol, for_exit=for_exit)

    adapter._limiter.acquire = counted  # type: ignore[method-assign]
    assert path.dispatcher(adapter).dispatch(command) is CommandStatus.FILLED
    assert taken == {RequestCategory.INFO: 8, RequestCategory.PRICE_POLL: 1, RequestCategory.TRADE: 1}
