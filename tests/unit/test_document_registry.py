"""Registres anti-rejeu des mandats et des budgets globaux (jalon 1.1, étape 5 ; ADR 0023 et 0030)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import NOW, mandate
from tests.pg_support import Streams
from traderia.config import DocumentRefusedError
from traderia.control.registry import (
    RegistryRefusedError,
    activation,
    global_budget_registry,
    mandate_registry,
)
from traderia.core.contracts import (
    GlobalLossBudget,
    LossBudget,
    Mandate,
    RiskLimits,
    SignedEnvelope,
    TradingMode,
    mandate_change_is_tightening,
)
from traderia.core.ports import ClockRegressionError
from traderia.core.safety import RealTradingLockedError
from traderia.core.signing import SignatureError, seal
from traderia.storage.chained_log import ChainIntegrityError

OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}
DAY = timedelta(hours=24)


def signed(doc: Mandate | GlobalLossBudget, signed_at_offset: timedelta = timedelta(0)) -> SignedEnvelope:
    return seal(doc, OWNER, "owner-2026", NOW - timedelta(hours=1) + signed_at_offset)


def register(registry: Any, doc: Mandate | GlobalLossBudget, now: Any = NOW, **kw: Any) -> Any:
    return registry.register(signed(doc, **kw), KEYS, now=now)


def v(version: int, **over: Any) -> Mandate:
    base: dict[str, Any] = {"version": version, "supersedes_version": version - 1 if version > 1 else None}
    base.update(over)
    return mandate(**base)


def tighter(version: int) -> Mandate:
    return v(version, limits=RiskLimits(risk_per_trade=Decimal("0.01")))


def looser(version: int) -> Mandate:
    return v(version, limits=RiskLimits(risk_per_trade=Decimal("0.03")))


def real(version: int, risk: str, **over: Any) -> Mandate:
    """Mandat réel construit comme objet de contrat seulement : jamais signé, jamais enregistré (réel verrouillé)."""
    base: dict[str, Any] = {
        "mode": TradingMode.REAL,
        "mandate_id": "m1-real",
        "account_refs": ("xm-real-test",),
        "loss_budget": LossBudget(total_usd=Decimal(100)),
        "limits": RiskLimits(risk_per_trade=Decimal(risk)),
    }
    base.update(over)
    return v(version, **base)


def act(previous: list[Mandate], new: Mandate, now: Any = NOW, in_force: Mandate | None = None) -> Any:
    return activation(
        previous=previous, in_force=in_force, new=new, now=now, delay=DAY, is_tightening=mandate_change_is_tightening
    )


# --- démonstration : prise d'effet immédiate, contrôles intacts (ADR 0032) -----------------------------------------


def test_demo_first_mandate_takes_effect_on_receipt(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-mandates"))
    entry = register(reg, v(1))
    assert entry.effective_at == NOW and entry.immediate
    active = reg.active("m1-demo", NOW)
    assert active is not None and active.version == 1


def test_demo_new_version_takes_effect_without_artificial_delay(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1))
    entry = register(reg, looser(2), now=NOW + timedelta(hours=1))
    assert entry.effective_at == NOW + timedelta(hours=1)
    assert reg.active("m1-demo", NOW + timedelta(hours=1)).version == 2  # type: ignore[union-attr]


def test_demo_mandate_starts_no_earlier_than_valid_from(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    entry = register(reg, v(1, valid_from=NOW + timedelta(days=2)))
    assert entry.effective_at == NOW + timedelta(days=2)
    assert reg.active("m1-demo", NOW + timedelta(days=1)) is None


# --- réel : délai de 24 heures pour la première version et toute hausse, resserrement immédiat ---------------------


def test_real_first_mandate_waits_for_the_delay_on_service_clock() -> None:
    assert act([], real(1, "0.01")) == (NOW + DAY, False)  # reçu à NOW : jamais compté depuis signed_at


def test_real_tightening_is_immediate_increase_is_delayed() -> None:
    v1 = real(1, "0.02")
    assert act([v1], real(2, "0.01"), in_force=v1) == (NOW, True)
    v2 = real(2, "0.01")
    assert act([v1, v2], real(3, "0.02"), in_force=v2) == (NOW + DAY, False)


def test_real_tightening_of_a_pending_increase_is_not_immediate() -> None:
    """v2 (hausse) en attente ; v3 resserre v2 mais reste au-dessus de v1 en vigueur : délai."""
    v1, v2 = real(1, "0.005"), real(2, "0.02")
    assert act([v1, v2], real(3, "0.01"), in_force=v1) == (NOW + DAY, False)


def test_mode_never_changes_within_a_mandate() -> None:
    with pytest.raises(RegistryRefusedError, match="mode"):
        act([v(1, mandate_id="m1-real", account_refs=("xm-demo-a",))], real(2, "0.01"))
    with pytest.raises(RegistryRefusedError, match="mode"):
        act([real(1, "0.01")], v(2, mandate_id="m1-real"))


def test_real_mandate_cannot_be_registered_while_real_is_locked(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    with pytest.raises(RealTradingLockedError):
        register(reg, real(1, "0.01"))
    assert reg.entries() == []


def test_increase_delay_cannot_go_below_its_floor(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="plancher"):
        mandate_registry(tmp_path / "m.jsonl", increase_delay_hours=23)


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        (lambda: v(1), "déjà enregistrée"),
        (lambda: v(4), "succède"),
        (lambda: v(2, mandate_id="other-demo"), "version 1"),
    ],
)
def test_replays_old_versions_and_gaps_are_refused(streams: Streams, second: Any, reason: str) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1))
    register(reg, looser(2), now=NOW + timedelta(hours=1))
    with pytest.raises(RegistryRefusedError, match=reason):
        register(reg, second(), now=NOW + timedelta(hours=2))


def test_same_envelope_twice_is_a_replay(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    envelope = signed(v(1))
    reg.register(envelope, KEYS, now=NOW)
    with pytest.raises(RegistryRefusedError, match="rejeu"):
        reg.register(envelope, KEYS, now=NOW + timedelta(minutes=1))


def test_old_mandate_is_refused_after_restart(streams: Streams) -> None:
    path = streams("registry-m")
    register(mandate_registry(path), v(1))
    register(mandate_registry(path), looser(2), now=NOW + timedelta(hours=1))
    restarted = mandate_registry(path)  # redémarrage du service
    with pytest.raises(RegistryRefusedError):
        register(restarted, v(1), now=NOW + timedelta(hours=2), signed_at_offset=timedelta(minutes=5))
    assert restarted.latest("m1-demo").version == 2  # type: ignore[union-attr]


def test_expired_registered_mandate_is_never_active_and_no_fallback(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1, valid_until=NOW + timedelta(days=3)))
    assert reg.active("m1-demo", NOW + timedelta(days=2)) is not None
    assert reg.active("m1-demo", NOW + timedelta(days=3)) is None


def test_expired_document_cannot_be_registered(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    with pytest.raises(DocumentRefusedError, match="expiré"):
        register(reg, v(1, valid_until=NOW + timedelta(days=1)), now=NOW + timedelta(days=2))


def test_unsigned_or_foreign_document_is_never_registered(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    foreign = seal(v(1), Ed25519PrivateKey.generate(), "owner-2026", NOW)
    with pytest.raises(SignatureError):
        reg.register(foreign, KEYS, now=NOW)
    assert reg.entries() == []


def test_service_clock_regression_is_refused(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, v(1), now=NOW + timedelta(hours=5))
    with pytest.raises(ClockRegressionError):
        register(reg, looser(2), now=NOW)


def test_tampered_registry_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "m.jsonl"
    reg = mandate_registry(path)
    register(reg, v(1))
    path.write_text(path.read_text(encoding="utf-8").replace('"version":1', '"version":7'), encoding="utf-8")
    with pytest.raises(ChainIntegrityError):
        reg.active("m1-demo", NOW + DAY)


def test_global_budget_decrease_is_immediate_increase_delayed(streams: Streams) -> None:
    reg = global_budget_registry(streams("registry-budgets"))

    def budget(version: int, total: int) -> GlobalLossBudget:
        return GlobalLossBudget(
            budget_id="owner-real",
            version=version,
            supersedes_version=version - 1 if version > 1 else None,
            issued_at=NOW - timedelta(days=1),
            valid_from=NOW,
            total_usd=Decimal(total),
        )

    register(reg, budget(1, 100))
    t1 = NOW + DAY
    assert register(reg, budget(2, 80), now=t1).effective_at == t1
    entry = register(reg, budget(3, 150), now=t1 + timedelta(hours=1))
    assert entry.effective_at == t1 + timedelta(hours=1) + DAY
    assert reg.active("owner-real", t1 + timedelta(hours=2)).total_usd == 80  # type: ignore[union-attr]


def test_registration_survives_an_anchor_write_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "m.jsonl"

    def refuse(src: str, dst: object) -> None:
        raise PermissionError(13, "Accès refusé", str(dst))

    with monkeypatch.context() as patch:
        patch.setattr("traderia.storage.chained_log.os.replace", refuse)
        patch.setattr("traderia.storage.chained_log.time.sleep", lambda _s: None)
        envelope = signed(v(1))
        mandate_registry(path).register(envelope, KEYS, now=NOW)
    restarted = mandate_registry(path)  # redémarrage
    assert restarted.latest("m1-demo").version == 1  # type: ignore[union-attr]
    with pytest.raises(RegistryRefusedError, match="rejeu"):
        restarted.register(envelope, KEYS, now=NOW + timedelta(minutes=1))


def test_concurrent_processes_register_a_replayed_envelope_only_once(tmp_path: Path) -> None:
    import base64  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: PLC0415

    keys = tmp_path / "keys"
    keys.mkdir()
    raw = OWNER.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    (keys / "owner-2026.pub").write_text(base64.b64encode(raw).decode(), encoding="ascii")
    (tmp_path / "m.json").write_text(signed(v(1)).model_dump_json(), encoding="utf-8")
    script = (
        "import sys; from pathlib import Path; from datetime import datetime\n"
        "from traderia.config import load_envelope, load_public_keys\n"
        "from traderia.control.registry import mandate_registry, RegistryRefusedError\n"
        "d = Path(sys.argv[1]); now = datetime.fromisoformat(sys.argv[2])\n"
        "try:\n"
        "    reg = mandate_registry(d / 'reg.jsonl')\n"
        "    reg.register(load_envelope(d / 'm.json'), load_public_keys(d / 'keys'), now=now)\n"
        "    print('ACCEPTED')\n"
        "except RegistryRefusedError as exc:\n"
        "    print('REFUSED', exc)\n"
    )
    repo = Path(__file__).resolve().parents[2]
    procs = [
        subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", script, str(tmp_path), NOW.isoformat()], cwd=repo, stdout=subprocess.PIPE, text=True
        )
        for _ in range(4)
    ]
    outputs = [p.communicate(timeout=120)[0].strip() for p in procs]
    assert all(p.returncode == 0 for p in procs), outputs
    assert sorted(o.split()[0] for o in outputs) == ["ACCEPTED", "REFUSED", "REFUSED", "REFUSED"], outputs
    assert len(mandate_registry(tmp_path / "reg.jsonl").entries()) == 1
