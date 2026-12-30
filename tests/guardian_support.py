"""Gardien de référence : la spécification de ``mql5/README.md`` (verrou) sous forme exécutable, sur FakeBroker.

Ce n'est **pas** l'Expert Advisor : il ne prouve rien du code MQL5. Il fixe le comportement que celui-ci devra
reproduire, et ne connaît comme lui que les fichiers du protocole et le courtier.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta

from tests.fake_broker_support import close
from traderia.core.contracts import GuardianStatus, GuardianTradeFlags, Heartbeat, LockFile
from traderia.core.contracts.enums import KillSwitchLevel, Side
from traderia.core.ports import BrokerOrderType, Clock
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.guardian_bridge import LEVEL_RANK, GuardianFiles

REWRITE_AFTER = timedelta(seconds=15)  # H-GUARD-03
EA_VERSION = "simulateur"  # la version que publie le simulateur ; un mandat de banc la qualifie (ADR 0051)
CONFIRMING_BEATS = 2


def write_as_guardian(files: GuardianFiles, lock: LockFile) -> None:
    """Écriture du gardien : temporaire puis renommage qui remplace, sans verrou commun avec Python."""
    temporary = files.directory / "guardian.tmp"
    temporary.write_bytes(lock.model_dump_json().encode("utf-8"))
    os.replace(temporary, files.lock_path)


class FileGuardian:
    def __init__(
        self,
        files: GuardianFiles,
        broker: FakeBroker,
        clock: Clock,
        *,
        guardian_magic: int = 1,
        mql_trade_allowed: bool = True,
    ) -> None:
        self._files = files
        self._guardian_magic = guardian_magic  # celui que le gardien publie dans son état (ADR 0051)
        # Quatre indicateurs viennent du courtier factice à chaque publication. Le cinquième, l'autorisation de ce
        # programme (``MQL_TRADE_ALLOWED``), n'existe pas chez lui : hypothèse du banc, fixée ici, vraie par défaut.
        self.mql_trade_allowed = mql_trade_allowed
        self._broker = broker
        self._clock = clock
        self.held: LockFile | None = None
        self._held_since: datetime | None = None
        self._acknowledged = False  # le connecteur a publié un niveau au moins égal depuis la prise du verrou
        self._weaker_since: datetime | None = None
        self._beats: set[int] = set()

    def set_lock(self, reason: str = "marge") -> LockFile:
        """Verrou propre du gardien (marge, battement périmé) : toujours au niveau le plus fort."""
        lock = LockFile(
            login=self._files.login,
            level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
            since_utc=self._clock.now(),
            origin="GUARDIAN",
            reason=reason,
        )
        self._hold(lock)
        write_as_guardian(self._files, lock)
        return lock

    def tick(self) -> None:
        self._follow_lock()
        if self.held is not None and self.held.level is KillSwitchLevel.CLOSE_ALL_AND_LOCK:
            for position in self._broker.positions():
                side = BrokerOrderType.SELL if position.side is Side.BUY else BrokerOrderType.BUY
                self._broker.send(close(position.ticket, side, str(position.volume)))

    def _hold(self, lock: LockFile | None) -> None:
        self._weaker_since = None
        self._beats.clear()
        if lock != self.held:
            self.held = lock
            self._held_since = self._clock.now()
            self._acknowledged = False

    def _follow_lock(self) -> None:
        beat = self._read_beat()
        held = self.held
        if held is not None and beat is not None and self._held_since is not None:
            fresh = beat.written_at_utc > self._held_since
            self._acknowledged |= fresh and LEVEL_RANK[beat.kill_level] >= LEVEL_RANK[held.level]
        try:
            found = LockFile.model_validate_json(self._files.lock_path.read_bytes())
        except FileNotFoundError:
            found = None
        except (OSError, ValueError):
            return  # illisible : la mémoire tient
        if found is not None and (found.level is KillSwitchLevel.NONE or found.login != self._files.login):
            return  # hors protocole : comme illisible
        if held is None or (found is not None and LEVEL_RANK[found.level] >= LEVEL_RANK[held.level]):
            self._hold(found)
            return
        if not self._acknowledged:
            self._rewrite(held)
            return
        now = self._clock.now()
        if self._weaker_since is None:
            self._weaker_since = now
        if beat is not None and beat.written_at_utc > self._weaker_since:
            if LEVEL_RANK[beat.kill_level] <= (LEVEL_RANK[found.level] if found else 0):
                self._beats.add(beat.seq)
            else:
                self._beats.clear()
        if len(self._beats) >= CONFIRMING_BEATS:
            self._hold(found)
        elif now - self._weaker_since >= REWRITE_AFTER:
            self._rewrite(held)

    def publish_status(self) -> GuardianStatus:
        """L'état que le gardien écrit chaque seconde (``mql5/README.md``, ligne « État ») : l'empreinte des octets de
        la configuration qu'il lit (``None`` sans fichier lisible ; la règle « garder la dernière valide » n'est pas
        jouée ici), le verrou qu'il tient, le compte et les positions vus du courtier. Écrit comme le gardien
        (temporaire puis renommage), daté de son horloge. ``tick`` ne l'appelle pas : le banc qui s'en sert décide
        quand il écrit."""
        now = self._clock.now()
        try:
            applied: str | None = hashlib.sha256(self._files.config_path.read_bytes()).hexdigest()
        except OSError:
            applied = None
        beat = self._read_beat()
        account = self._broker.account_info()
        terminal = self._broker.terminal_info()
        flags = GuardianTradeFlags(
            terminal_connected=terminal.connected,
            terminal_trade_allowed=terminal.trade_allowed,
            mql_trade_allowed=self.mql_trade_allowed,
            account_trade_allowed=account.trade_allowed,
            account_trade_expert=account.trade_expert,
        )
        positions = self._broker.positions()
        status = GuardianStatus(
            login=self._files.login,
            written_at_server=now.strftime("%Y.%m.%d %H:%M:%S"),
            ea_version=EA_VERSION,
            can_close=flags.all_set(),
            trade_flags=flags,
            guardian_magic=self._guardian_magic,
            balance=account.balance,
            equity=account.equity,
            lock_state=self.held.level if self.held is not None else KillSwitchLevel.NONE,
            heartbeat_age_seconds=0 if beat is None else max(0, int((now - beat.written_at_utc).total_seconds())),
            positions_open=len(positions),
            positions_without_stop=sum(1 for p in positions if p.stop_loss is None),
            config_sha256=applied,
        )
        temporary = self._files.directory / "guardian-status.tmp"
        temporary.write_bytes(status.model_dump_json().encode("utf-8"))
        os.replace(temporary, self._files.status_path)
        at = now.timestamp()
        os.utime(self._files.status_path, (at, at))
        return status

    def _rewrite(self, held: LockFile) -> None:
        """À l'identique : un verrou déjà levé reste reconnaissable, il est publié puis levé de nouveau."""
        write_as_guardian(self._files, held)
        self._hold(held)

    def _read_beat(self) -> Heartbeat | None:
        try:
            return Heartbeat.model_validate_json(self._files.heartbeat_path.read_bytes())
        except (OSError, ValueError):
            return None
