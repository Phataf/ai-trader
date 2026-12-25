"""Mode d'exécution du courtier factice d'une session : au marché par défaut, instantané si la configuration le dit.

Aucun résultat n'est une mesure XM, et ce mode n'autorise aucune entrée que les règles de contrôle refusent."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path as Folder
from typing import Any

import pytest
import yaml

from tests.control_path_support import Path, PathSettings
from tests.simulated_service_support import ROOT, Bench
from tests.simulation_support import SESSION
from traderia.config.loading import ConfigError
from traderia.config.simulation_control import load_simulation_control
from traderia.config.simulation_market import load_simulation_market
from traderia.config.simulation_service import SimulationService, load_simulation_service
from traderia.control.exits import ExitStep
from traderia.core.contracts.enums import CommandStatus, ExecutionMode
from traderia.mt5.fake_broker import FakeSymbol, Slippage
from traderia.runtime.simulated_broker import fake_symbols

pytestmark = pytest.mark.unit

OPS = ROOT / "config/ops"
SHIPPED = OPS / "simulation-service.yaml"


def service(folder: Folder, **symbol: Any) -> SimulationService:
    """La configuration livrée, sans son mode d'exécution s'il y en a un, puis les valeurs données."""
    values = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    values["broker"]["symbols"][0].pop("execution_mode", None)
    values["broker"]["symbols"][0].update(symbol)
    path = folder / "service.yaml"
    path.write_text(yaml.safe_dump(values), encoding="utf-8")
    return load_simulation_service(path)


def opened(declared: SimulationService) -> FakeSymbol:
    market = load_simulation_market(OPS / "simulation-market.yaml")
    control = load_simulation_control(OPS / "simulation-control.yaml")
    (symbol,) = fake_symbols(declared.broker, points=market.points, control=control)
    return symbol


# --- le choix du mode -------------------------------------------------------------------------------------------------


def test_the_shipped_service_runs_in_instant_execution() -> None:
    """Garde : changer le mode de la simulation est une décision à part, visible ici."""
    assert load_simulation_service(SHIPPED).broker.symbols[0].execution_mode is ExecutionMode.INSTANT


def test_a_symbol_without_a_declared_mode_runs_at_market(tmp_path: Folder) -> None:
    symbol = opened(service(tmp_path))
    assert (symbol.info.execution_mode_raw, symbol.price_required) == (2, False)


def test_an_instant_symbol_also_requires_a_price(tmp_path: Folder) -> None:
    at_market = opened(service(tmp_path, execution_mode="MARKET"))
    symbol = opened(service(tmp_path, execution_mode="INSTANT"))
    assert (symbol.info.execution_mode_raw, symbol.price_required) == (1, True)
    assert replace(symbol, info=at_market.info, price_required=False) == at_market
    assert replace(symbol.info, execution_mode_raw=2) == at_market.info  # rien d'autre ne change


@pytest.mark.parametrize("mode", ["REQUEST", "EXCHANGE", "UNKNOWN", "instant", "", 1, None])
def test_any_other_mode_refuses_the_configuration(tmp_path: Folder, mode: object) -> None:
    with pytest.raises(ConfigError):
        service(tmp_path, execution_mode=mode)


# --- une session simulée ----------------------------------------------------------------------------------------------


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Folder) -> Bench:
    made = Bench(monkeypatch, tmp_path)
    made.settings = replace(made.settings, service=service(tmp_path, execution_mode="INSTANT"))
    return made


def test_an_instant_session_sends_the_price_it_read_and_trades(bench: Bench) -> None:
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 2)
    assert bench.statuses(SESSION) == [("order", CommandStatus.FILLED)]
    running.account.stop.ask()
    bench.run(running, 6)
    assert running.account.broker.positions() == ()
    assert bench.statuses(SESSION) == [("order", CommandStatus.FILLED), ("management", CommandStatus.FILLED)]
    running.close()


def test_a_requoted_entry_is_sent_once_and_never_again(bench: Bench) -> None:
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    broker = running.account.broker
    broker.script_send(Slippage(points=21))  # l'écart signé est de 20 points
    bench.publish(SESSION)
    bench.run(running, 6)
    assert bench.statuses(SESSION) == [("order", CommandStatus.REJECTED)]
    assert (broker.send_count, broker.positions()) == (1, ())
    running.close()


# --- le chemin de contrôle --------------------------------------------------------------------------------------------


def test_the_request_carries_the_quote_and_the_signed_gap() -> None:
    path = Path(PathSettings(gold={"execution_mode_raw": 1}))
    command = path.enter()
    (asked,) = path.requests
    assert (asked.price, asked.deviation_points) == (Decimal("2000.20"), command.max_deviation_points)
    assert path.journal.status(command.command_id) is CommandStatus.FILLED


def test_a_requoted_close_is_asked_again_until_the_position_is_gone() -> None:
    """Les demandes répétées s'espacent, mais la sortie n'est jamais abandonnée et le stop ne bouge pas."""
    path = Path(PathSettings(gold={"execution_mode_raw": 1}))
    path.enter()
    path.quote("2001.00")
    (held,) = path.broker.positions()
    duty = path.duty(held.ticket)
    for _ in range(2):
        path.broker.script_send(Slippage(points=21))
        duty, advice = path.exit_step(duty)
        assert advice.step is ExitStep.ISSUE
        (still,) = path.broker.positions()
        assert (still.volume, still.stop_loss) == (held.volume, held.stop_loss)
        path.quote("2001.00", after=60)
    duty, advice = path.exit_step(duty)
    assert advice.step is ExitStep.ISSUE and path.broker.positions() == ()
    assert [path.journal.status(c.command_id) for c in duty.commands] == [
        CommandStatus.REJECTED,
        CommandStatus.REJECTED,
        CommandStatus.FILLED,
    ]
