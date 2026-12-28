"""Photographie du compte du service XM, écrite en base pour l'écran (ADR 0058, § 8). Elle ne décide de rien.

- **Entière, ou rien.** Le contrat exige l'heure d'ouverture de chaque position. Si une seule est refusée, rien ne
  s'écrit : une liste plus courte passerait pour une position fermée. L'écran garde la photographie d'avant, avec son
  heure.
- **Une lecture neuve et prouvée** (``mt5.attested_positions.prove_read``) : liaison, session, compte, bail, aucun
  ticket en double, aucune liste vide avec une marge utilisée. Jamais la lecture du début du passage : une fermeture a
  pu la démentir depuis.
- **« Compte vide » se dément ici aussi** (``not_empty``) : cette lecture est la dernière du passage. Une position vue
  se dit aussitôt, même si la suite échoue ; une liste vide que rien ne prouve, avant que l'erreur remonte. Une
  écriture refusée, un prix absent, un quota refusé ou une liaison coupée d'avance ne disent rien du compte.
- **Aucun prix demandé ici.** L'heure du serveur est celle du dernier prix déjà lu par le service. En demander un
  passerait outre la pause de prix.
- **Quand la prendre, quoi refuser, et quand dire son retard** : ``control_service.xm_snapshot_pace``. Chaque essai
  coûte cinq lectures, dans un bloc bref : quota occupé, la boucle n'attend pas, car une sortie peut être due au passage
  suivant.

**En retard, elle ferme les entrées, par ``doubts``.** Le ``False`` de ``write`` n'y suffit pas : la boucle écrit après
les intentions et oublie ses échecs au passage suivant. Les sorties continuent. Une erreur du courtier ou de la base
remonte telle quelle : la boucle la classe.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol

from traderia.control_service.xm_snapshot_pace import SnapshotPace, Turn
from traderia.core.contracts import AccountSnapshot, TradingMode
from traderia.core.contracts.base import ContractModel
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerAccountInfo, BrokerPosition, BrokerTerminalInfo, Clock
from traderia.mt5 import translate
from traderia.mt5.account_reads import AccountReads, ReadAttestation
from traderia.mt5.attested_positions import UnprovenReadingError, prove_read
from traderia.mt5.timestamps import TimestampNormalizer

from .xm_scope import XmGround


class SnapshotStore(Protocol):
    def put(self, model: ContractModel) -> object: ...


class _Kept:
    """Garde ce que la preuve lit déjà : la marge est lue juste après les positions, le terminal juste après elle. Une
    position vue se dit aussitôt : la suite peut échouer pour toute autre raison, elle a quand même été vue."""

    terminal: BrokerTerminalInfo
    account: BrokerAccountInfo

    def __init__(self, reads: AccountReads, *, not_empty: Callable[[], None]) -> None:
        self._reads = reads
        self._not_empty = not_empty
        self.said_empty = False  # le courtier a rendu une liste vide, que la suite peut démentir

    @property
    def session_epoch(self) -> int:
        return self._reads.session_epoch

    def terminal_info(self) -> BrokerTerminalInfo:
        self.terminal = self._reads.terminal_info()
        return self.terminal

    def positions(self) -> tuple[BrokerPosition, ...]:
        found = self._reads.positions()
        self.said_empty = not found
        if found:
            self._not_empty()
        return found

    def account_info(self) -> BrokerAccountInfo:
        self.account = self._reads.account_info()
        return self.account

    def attest(self, epoch: int) -> ReadAttestation:
        return self._reads.attest(epoch)


class XmSnapshots:
    def __init__(
        self,
        ground: XmGround,
        *,
        store: SnapshotStore,
        lease: Callable[[], int],
        brief: Callable[[], AbstractContextManager[None]],
        seen: Callable[[], tuple[BrokerPosition, ...] | None],
        not_empty: Callable[[], None],
        newest_price_msc: Callable[[], int | None],
        markets_closed: Callable[[], bool],
        normalizer: TimestampNormalizer,
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        """``ground`` : le courtier factice et ses lectures, déjà vérifiés ; aucune autre provenance n'entre ici.
        ``seen`` : les positions lues à ce passage, ``None`` si elles ne l'ont pas été. ``not_empty`` : le compte ne
        peut plus être cru vide ; peut se dire plusieurs fois. ``newest_price_msc`` : heure brute du plus récent prix
        que le service a lu. ``markets_closed`` : aucun symbole du service ne cote, **à coup sûr** ; au moindre doute,
        ``False``. ``brief`` : ``QuotaPatience.brief``."""
        self._reads = ground.reads
        self._ref = ground.scope.account_ref
        self._store = store
        self._lease = lease
        self._brief = brief
        self._not_empty = not_empty
        self._newest = newest_price_msc
        self._normalizer = normalizer
        self._clock = clock
        self._pace = SnapshotPace(account_ref=self._ref, seen=seen, markets_closed=markets_closed, monotonic=monotonic)

    def write(self) -> bool:
        turn = self._pace.begins()
        if turn is not Turn.TRYING:
            return turn is Turn.NOT_DUE
        kept = _Kept(self._reads, not_empty=self._not_empty)
        try:
            with self._brief():
                positions, _ = prove_read(kept, lease=self._lease, read=kept.positions, positions=lambda one: one)
        except UnprovenReadingError:
            if kept.said_empty:
                self._not_empty()
            raise
        snapshot = self._translated(kept, positions)
        if snapshot is None:
            return False
        self._store.put(snapshot)
        self._pace.written(positions)
        return True

    def doubts(self) -> tuple[str, ...]:
        """À lire au jugement d'une entrée, puis juste avant son envoi."""
        return self._pace.doubts()

    def _translated(self, kept: _Kept, positions: tuple[BrokerPosition, ...]) -> AccountSnapshot | None:
        hour = self._pace.server_hour(self._newest(), positions)
        if hour is None:
            return None
        try:
            return translate.account_snapshot(
                kept.account,
                kept.terminal,
                positions,
                source=self._reads,
                mode=TradingMode.DEMO,
                account_ref=self._ref,
                snapshot_id=uuid7(),
                captured_at=self._clock.now(),
                server_time_raw_msc=hour,
                normalizer=self._normalizer,
            )
        # ``ClockError`` et ``ValidationError`` sont des ``ValueError``. ``OverflowError`` : heure brute hors de tout
        # calendrier. Leur texte cite des valeurs : seul leur type se dit.
        except (ValueError, OverflowError) as error:
            self._pace.unusable(type(error).__name__)
            return None


__all__ = ["SnapshotStore", "XmSnapshots"]
