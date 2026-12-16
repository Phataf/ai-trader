"""Une donnée simulée ne peut pas contaminer les données opérationnelles XM (règle absolue 8).

Cinq barrières :

1. la source déclare sa provenance et le faux terminal ne peut pas se dire XM ;
2. le connecteur refuse de tirer une donnée opérationnelle XM d'une source non XM (``operational_origin``) ;
3. les contrats v2 (ADR 0034) étiquettent honnêtement le simulé (``SIMULATED``, démo seulement) et refusent
   l'historique externe ; la qualification refuse toute preuve ``SIMULATED`` ;
4. le magasin de marché range le simulé à part et n'en rend jamais sans qu'on le nomme ;
5. la préparation d'un envoi (jalon 1.7) refuse tout ce qui n'est pas ``SIMULATED``.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests import factories
from tests.fake_broker_support import FX, START, make_broker, quote
from traderia.core.contracts import DataOrigin, ManagementCommand, OrderCommand, TradingMode
from traderia.core.contracts.market import Tick
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind, ProvenanceError, environment_refusal, operational_origin
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.prepare import PreparationLimits, PreparationRefusedError, Readings, prepare_request
from traderia.storage.market import MarketStore, initialize_root

pytestmark = pytest.mark.unit


class _DeclaredSource:
    """Source minimale qui déclare une provenance (tient lieu d'adaptateur vérifié)."""

    def __init__(self, origin: DataOrigin) -> None:
        self._origin = origin

    @property
    def data_origin(self) -> DataOrigin:
        return self._origin


# --- 1. la source déclare sa provenance --------------------------------------------------------------------------


def test_fake_broker_cannot_claim_to_be_xm() -> None:
    broker = make_broker()
    assert broker.data_origin is DataOrigin.SIMULATED
    with pytest.raises(AttributeError):
        broker.data_origin = DataOrigin.XM_DEMO  # type: ignore[misc]
    assert not any("origin" in name for name in inspect.signature(FakeBroker).parameters)


# --- 2. le connecteur refuse une source non XM -------------------------------------------------------------------


@pytest.mark.parametrize("mode", list(TradingMode))
def test_operational_origin_refuses_the_fake_broker(mode: TradingMode) -> None:
    with pytest.raises(ProvenanceError, match="SIMULATED"):
        operational_origin(make_broker(), mode)


@pytest.mark.parametrize(
    ("declared", "mode", "accepted"),
    [
        (DataOrigin.XM_DEMO, TradingMode.DEMO, True),
        (DataOrigin.XM_DEMO, TradingMode.REAL, False),
        (DataOrigin.XM_REAL, TradingMode.DEMO, False),
        (DataOrigin.EXTERNAL_HISTORICAL, TradingMode.DEMO, False),
        (DataOrigin.SIMULATED, TradingMode.DEMO, False),
    ],
)
def test_operational_origin_follows_the_declared_source(
    declared: DataOrigin, mode: TradingMode, accepted: bool
) -> None:
    source = _DeclaredSource(declared)
    if accepted:
        assert operational_origin(source, mode) is declared
    else:
        with pytest.raises(ProvenanceError):
            operational_origin(source, mode)


# --- 3. les contrats étiquettent honnêtement le simulé -----------------------------------------------------------


def test_operational_contracts_label_simulated_data_honestly() -> None:
    """Le simulé reste SIMULATED (jamais XM_DEMO) ; l'historique externe n'entre pas dans la chaîne opérationnelle."""
    assert factories.symbol_spec(data_origin=DataOrigin.SIMULATED).data_origin is DataOrigin.SIMULATED
    assert factories.account(data_origin=DataOrigin.SIMULATED).data_origin is DataOrigin.SIMULATED
    with pytest.raises(ValidationError, match="historique externe"):
        factories.symbol_spec(data_origin=DataOrigin.EXTERNAL_HISTORICAL)
    with pytest.raises(ValidationError, match="data_origin"):
        factories.account(data_origin=DataOrigin.EXTERNAL_HISTORICAL)


def test_qualification_refuses_simulated_evidence() -> None:
    with pytest.raises(ValidationError):
        factories.certificate(data_origins=(DataOrigin.SIMULATED,))
    with pytest.raises(ValidationError):
        factories.certificate(data_origins=(DataOrigin.XM_DEMO, DataOrigin.SIMULATED))


# --- 4. le magasin de marché sépare les provenances --------------------------------------------------------------


def test_fake_broker_ticks_never_reach_xm_reads(tmp_path: Path) -> None:
    """Chemin complet : ticks du faux terminal -> contrats portant la provenance du port -> magasin -> lecture XM."""
    clock = FixedClock(START)
    broker = make_broker(clock)
    quote(broker, "1.08000", "1.08010")
    quote(broker, "1.08002", "1.08012")
    first = broker.ticks_range(FX, 0, 2**50)
    ticks = [
        Tick(
            account_ref="sim-fake-a",
            symbol=FX,
            time_msc=t,
            time_utc=datetime.fromtimestamp(t / 1000, UTC) - timedelta(hours=2),
            bid=bid,
            ask=ask,
            flags=flags,
            data_origin=broker.data_origin,
        )
        for t, bid, ask, flags in zip(first.time_msc, first.bid, first.ask, first.flags, strict=True)
    ]
    clock = FixedClock(START + timedelta(hours=1))
    initialize_root(tmp_path / "market", EnvironmentKind.SIMULATION, clock)
    store = MarketStore(tmp_path / "market", clock, kind=EnvironmentKind.SIMULATION)
    written = store.write("ticks", ticks).files
    assert written and all("origin=SIMULATED" in p.as_posix() for p in written)
    later = START + timedelta(hours=1)
    assert store.as_of("ticks", later, origins=[DataOrigin.XM_DEMO]).num_rows == 0
    simulated = store.as_of("ticks", later, origins=[DataOrigin.SIMULATED])
    assert simulated.num_rows == 2
    assert set(simulated.column("data_origin").to_pylist()) == {"SIMULATED"}
    assert simulated.column("bid").to_pylist()[0] == Decimal("1.08000")


# --- 5. un service refuse de démarrer sur une base d'un autre type (ADR 0034 §3) -----------------------------------


@pytest.mark.parametrize("origin", list(DataOrigin))
@pytest.mark.parametrize("kind", list(EnvironmentKind))
def test_a_service_starts_only_on_a_matching_database(origin: DataOrigin, kind: EnvironmentKind) -> None:
    compatible = (kind is EnvironmentKind.OPERATIONAL and origin in (DataOrigin.XM_DEMO, DataOrigin.XM_REAL)) or (
        kind is EnvironmentKind.SIMULATION and origin is DataOrigin.SIMULATED
    )
    refusal = environment_refusal(origin, kind)
    assert (refusal is None) is compatible
    if not compatible:
        assert origin.value in str(refusal) and kind.value in str(refusal)


def test_the_fake_broker_never_starts_on_an_operational_database() -> None:
    assert environment_refusal(make_broker().data_origin, EnvironmentKind.OPERATIONAL) is not None


def test_a_ledger_mixing_simulated_and_xm_entries_gives_no_state() -> None:
    """Registre virtuel (jalon 1.6, cycles) : une écriture SIMULATED et une écriture XM dans le même registre ne
    produisent aucun état ; une donnée simulée n'entre jamais dans un registre XM, ni l'inverse."""
    from uuid import uuid4  # noqa: PLC0415

    from tests.unit.test_cycles_ledger_view import Chain, state  # noqa: PLC0415
    from traderia.core.contracts import LedgerEntryKind  # noqa: PLC0415
    from traderia.cycles.ledger_view import LedgerViewError  # noqa: PLC0415

    chain = Chain()  # capital d'ouverture SIMULATED
    chain.origin = DataOrigin.XM_DEMO
    chain.add(LedgerEntryKind.REALIZED_PNL, "1", trade=uuid4())
    with pytest.raises(LedgerViewError, match="provenance"):
        state(chain)


@pytest.mark.parametrize("origin", [DataOrigin.XM_DEMO, DataOrigin.XM_REAL])
def test_only_simulated_deals_feed_the_ledger(origin: DataOrigin) -> None:
    """La lecture d'un compte XM n'est pas autorisée : ses transactions ne produisent aucune écriture."""
    from tests.unit.test_cycles_deals import book, deal  # noqa: PLC0415
    from traderia.core.contracts.enums import TradingMode  # noqa: PLC0415
    from traderia.cycles.deals import DealCode, DealLedgerError  # noqa: PLC0415

    mode = TradingMode.REAL if origin is DataOrigin.XM_REAL else TradingMode.DEMO
    with pytest.raises(DealLedgerError) as caught:
        book(deal(data_origin=origin, mode=mode))
    assert caught.value.code is DealCode.ORIGIN


# --- 5. rien n'est préparé pour un envoi hors simulation -----------------------------------------------------------


@pytest.mark.parametrize("origin", [DataOrigin.XM_DEMO, DataOrigin.XM_REAL, DataOrigin.EXTERNAL_HISTORICAL])
@pytest.mark.parametrize("build", [factories.command, factories.management])
def test_no_request_is_prepared_from_other_than_simulated_readings(
    build: Callable[[], OrderCommand | ManagementCommand], origin: DataOrigin
) -> None:
    command = build()
    readings = Readings(
        now=START,
        read_at=START,
        account_ref=command.account_ref,
        login=command.expected_login,
        server=command.expected_server,
        data_origin=origin,
        spec=None,
        tick=None,
        positions=(),
        orders=(),
    )
    limits = PreparationLimits(
        read_max_age_seconds=3, quote_max_age_seconds=5, spec_max_age_seconds=60, clock_skew_seconds=2
    )
    with pytest.raises(PreparationRefusedError) as refused:
        prepare_request(command, readings, limits)
    assert refused.value.code == "NOT_SIMULATED"
