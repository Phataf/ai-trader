"""La cadence de la photographie du compte, ses refus, et quand son retard se dit (ADR 0058, § 8).

Rien ne se lit ni ne s'écrit ici : ``runtime.xm_snapshots`` lit le compte, le traduit et l'écrit en base.

- **Cadence.** À chaque changement des positions, vu à la lecture du passage ; sinon toutes les ``PERIOD_SECONDS``.
  Après un échec, un nouvel essai toutes les ``RETRY_SECONDS`` au plus.
- **Un essai se note avant sa lecture** (``begins``), et l'écriture après la base (``written``). Une erreur qui remonte
  entre les deux laisse donc la photographie due, et le repos tient.
- **Deux heures sans lesquelles rien ne s'écrit** : celle du serveur, donnée par le dernier prix lu, et l'heure
  d'ouverture de chaque position.

**En retard, elle ferme les entrées, par ``doubts``.** Les sorties continuent.

**Ce qui se dit au propriétaire.** Un refus est ordinaire, par exemple au démarrage avant le premier prix : il s'écrit,
sans alerte. ``xm_snapshots.late`` est critique : ``LATE_SECONDS`` de retard, quelle que soit la cause. Elle porte le
refus du dernier essai, ou rien si une erreur l'a interrompu, et se répète toutes les cinq minutes.
``xm_snapshots.written_again`` en dit la fin. Une seule exception : aucun prix lu depuis le démarrage, et aucun marché
ouvert à coup sûr. Un service démarré le week-end attend l'ouverture ; les entrées restent fermées.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from decimal import Decimal
from enum import Enum, StrEnum
from typing import Final

from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.ports import BrokerPosition
from traderia.observability.logging import get_logger

PERIOD_SECONDS: Final = 60
RETRY_SECONDS: Final = 10
LATE_SECONDS: Final = 120  # l'écran juge la photographie périmée au même âge
LATE: Final = "SNAPSHOT_LATE"

type _Marks = frozenset[tuple[int, Decimal, Decimal | None, Decimal | None]]

_log = get_logger(__name__)


class SnapshotRefusal(StrEnum):
    NO_SERVER_HOUR = "NO_SERVER_HOUR"  # aucun prix lu depuis le démarrage
    POSITION_HOUR_MISSING = "POSITION_HOUR_MISSING"
    UNUSABLE = "UNUSABLE"  # heure refusée par la convention du compte, ou valeur refusée par le contrat


class Turn(Enum):
    """Ce que fait la photographie à ce passage."""

    NOT_DUE = "NOT_DUE"
    RESTING = "RESTING"  # due, mais le dernier essai vient d'échouer
    TRYING = "TRYING"  # l'essai est déjà noté : lire maintenant


class SnapshotPace:
    """Un seul fil. ``monotonic`` : une horloge sans recul."""

    def __init__(
        self,
        *,
        account_ref: str,
        seen: Callable[[], Iterable[BrokerPosition] | None],
        markets_closed: Callable[[], bool],
        monotonic: Callable[[], float],
    ) -> None:
        """``seen`` : les positions lues à ce passage, ``None`` si elles ne l'ont pas été. ``markets_closed`` : aucun
        symbole du service ne cote, **à coup sûr** ; au moindre doute, ``False``."""
        self._ref = account_ref
        self._seen = seen
        self._markets_closed = markets_closed
        self._monotonic = monotonic
        self._late_since: float | None = monotonic()  # une photographie est due et n'est pas écrite
        self._alerts = RepeatedAlerts(monotonic)
        self._cause: SnapshotRefusal | None = None  # refus du dernier essai ; ``None`` : aucun, ou une erreur
        self._tried_at: float | None = None  # dernier essai sans succès
        self._begun_at = 0.0  # dernier essai, réussi ou non
        self._written_at = 0.0  # début de l'essai qui a écrit la dernière
        self._marks: _Marks = frozenset()
        self._refused: tuple[SnapshotRefusal, str | None] | None = None  # déjà dit

    def begins(self) -> Turn:
        """À chaque passage, avant toute lecture. Dit aussi le retard."""
        now = self._monotonic()
        if self._late_since is None:
            if not self._due(now):
                return Turn.NOT_DUE
            self._late_since = now
        self._tell_late(now, self._late_since)
        if self._tried_at is not None and now - self._tried_at < RETRY_SECONDS:
            return Turn.RESTING
        self._begun_at, self._tried_at, self._cause = now, now, None  # une erreur qui remonte la laisse due
        return Turn.TRYING

    def server_hour(self, newest_msc: int | None, positions: Iterable[BrokerPosition]) -> int | None:
        """L'heure brute à écrire, celle du plus récent prix lu ; ``None`` : refus, déjà dit."""
        if newest_msc is None:
            self._refuse(SnapshotRefusal.NO_SERVER_HOUR)
            return None
        if any(one.open_time_msc <= 0 for one in positions):  # se traduirait en 1970
            self._refuse(SnapshotRefusal.POSITION_HOUR_MISSING)
            return None
        return newest_msc

    def unusable(self, error_type: str) -> None:
        """La traduction a échoué. ``error_type`` : le type seul, jamais le texte, qui cite des valeurs."""
        self._refuse(SnapshotRefusal.UNUSABLE, error_type)

    def written(self, positions: Iterable[BrokerPosition]) -> None:
        """La base a pris la photographie de ces positions."""
        self._late_since, self._tried_at = None, None
        self._written_at, self._marks = self._begun_at, _marks(positions)
        late, refused = self._alerts.over("late"), self._refused is not None
        if late or refused:
            _log.info("xm_snapshots.written_again", account_ref=self._ref)
        self._refused = None

    def doubts(self) -> tuple[str, ...]:
        """À lire au jugement d'une entrée, puis juste avant son envoi."""
        return () if self._late_since is None else (LATE,)

    def _tell_late(self, now: float, since: float) -> None:
        if self._cause is SnapshotRefusal.NO_SERVER_HOUR and self._markets_closed():
            return
        if now - since >= LATE_SECONDS and self._alerts.due("late"):
            reason = None if self._cause is None else self._cause.value
            _log.critical("xm_snapshots.late", account_ref=self._ref, late_seconds=int(now - since), reason=reason)

    def _due(self, now: float) -> bool:
        if now - self._written_at >= PERIOD_SECONDS:
            return True
        seen = self._seen()
        return seen is not None and _marks(seen) != self._marks

    def _refuse(self, refusal: SnapshotRefusal, error_type: str | None = None) -> None:
        self._cause = refusal
        if self._refused != (refusal, error_type):
            self._refused = (refusal, error_type)
            _log.warning("xm_snapshots.refused", account_ref=self._ref, reason=refusal.value, error_type=error_type)


def _marks(positions: Iterable[BrokerPosition]) -> _Marks:
    """Ce dont le changement demande une photographie sans attendre. Le résultat bouge à chaque prix : il attend."""
    return frozenset((one.ticket, one.volume, one.stop_loss, one.take_profit) for one in positions)


__all__ = ["LATE", "LATE_SECONDS", "PERIOD_SECONDS", "RETRY_SECONDS", "SnapshotPace", "SnapshotRefusal", "Turn"]
