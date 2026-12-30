"""Quota de requêtes du gardien, variante S (k = 0), sous forme exécutable.

``quota_start`` et ``quota_take`` sont les règles pures prévues pour ``mql5/Include/TraderIA/QuotaRule.mqh`` ;
``GuardianQuota`` transcrit les passages de ``Guardian.mq5`` qui les utilisent : décision à chaque prise de bail,
journal écrit avant chaque envoi, battement du détenteur, constat des fermetures et des suppressions. Ce n'est **pas**
l'Expert Advisor : rien ici ne prouve le code MQL5 ni le comportement du terminal (hypothèses H-TESTER-NOWMS,
H-GUARD-QUOTA-FILE et H-GUARD-TICK, à éprouver aux étapes du protocole de qualification).

Règles :

- Hors blocage, au plus 9 requêtes par minute glissante, 0,15 par seconde, rafale 1 : la part D4 du gardien.
- Le journal ``tia_quota_<24 hex de l'empreinte>.json`` est écrit (fichier temporaire, puis renommage) **avant** chaque
  envoi ; s'il ne s'écrit pas, rien ne part et le compteur ne change pas. Une intention écrite compte, même si l'envoi
  échoue ensuite. Il ne contient ni login ni serveur.
- À chaque prise de bail par une instance nouvelle, l'état est **repris** seulement si le journal existe, se lit, porte
  la même version et la même empreinte, et si le poste n'a pas redémarré ni son horloge sauté (démarrage du poste
  estimé à 2 s près, horloge monotone non reculée). Les intentions reprises sont rajeunies de 2 s.
- Sinon, **blocage** : la fenêtre reçoit 9 requêtes fictives à l'instant de la prise de bail, inscrites au journal.
  Pendant 60 s monotones, rien ne part, fermetures comprises : la fenêtre pleine suffit, sans aucune exception.
- Le seau de jetons repart vide à chaque départ : aucune rafale n'est offerte. À lui seul, il espace déjà deux envois
  de 6,667 s au moins, d'une instance à l'autre : le journal et le blocage sont une seconde barrière, indépendante,
  que ``tokens_at_start = 1`` permet d'éprouver seule (Q25-S).
- Une intention reprise porte l'heure monotone de son écriture : la reprise exige le même démarrage du poste, donc la
  même horloge monotone. L'heure murale ne sert qu'à reconnaître ce démarrage et à compter les départs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from tests.guardian_lease_support import LEASE_NAME_HEX

EA_VERSION = "0.3.0"
QUOTA_WINDOW_MS = 60_000
TRADES_PER_MINUTE = 9
TRADES_PER_SECOND = 0.15
TRADES_BURST = 1
CLOCK_TOLERANCE_S = 2
REJUVENATE_MS = CLOCK_TOLERANCE_S * 1000
RESTARTS_ALERT = 3  # au-delà, en 10 min : GUARDIAN_RESTART_LOOP
RESTARTS_WINDOW_S = 600
MISSING_STOP_MS = 5_000
QUOTA_NAME_PREFIX = "tia_quota_"
JOURNAL_FIELDS = (
    "ea_version",
    "empreinte",
    "alive_tick_ms",
    "alive_utc_s",
    "intent_tick_ms",
    "intent_utc_s",
    "start_utc_s",
    "start_tick_ms",
)
QUOTA_REASONS = ("ABSENT", "UNREADABLE", "OTHER_ACCOUNT", "VERSION", "CLOCK_STEP", "HOST_RESTART")
QUOTA_EVENTS = (
    "QUOTA_RESUMED",
    "QUOTA_STATE_UNKNOWN",
    "QUOTA_JOURNAL_WRITE_FAILED",
    "CLOCK_STEP",
    "GUARDIAN_RESTART_LOOP",
    "CLOSE_SENT",
    "UNPROTECTED_CLOSE_SENT",
    "CLOSE_CONFIRMED",
    "ORDER_DELETE_SENT",
    "ORDER_DELETE_CONFIRMED",
)


class QuotaStart(Enum):
    RESUMED = "QUOTA_START_RESUMED"
    BLACKOUT = "QUOTA_START_BLACKOUT"


def quota_name(fingerprint: str) -> str:
    """Nom du journal : l'empreinte du bail seule, jamais le login ni le serveur."""
    return QUOTA_NAME_PREFIX + fingerprint[:LEASE_NAME_HEX] + ".json"


def boot_s(tick_ms: int, utc_s: int) -> float:
    """Démarrage du poste estimé : heure murale moins l'âge de l'horloge monotone."""
    return utc_s - tick_ms / 1000.0


def quota_start(
    *,
    present: bool,
    readable: bool,
    same_account: bool,
    version_ok: bool,
    alive_tick_ms: int,
    alive_utc_s: int,
    now_tick_ms: int,
    now_utc_s: int,
    intent_tick_ms: tuple[int, ...],
    intent_utc_s: tuple[int, ...],
    start_utc_s: tuple[int, ...],
    start_tick_ms: tuple[int, ...],
) -> tuple[QuotaStart, list[int], str]:
    """Décision d'une prise de bail : fenêtre de départ et motif (vide si reprise). Pure : ni fichier ni horloge.

    Seul juge de la cohérence du journal : des tableaux appariés de longueurs différentes, une valeur négative ou une
    intention postérieure au battement le rendent illisible, jamais tronqué."""
    shaped = len(intent_tick_ms) == len(intent_utc_s) and len(start_utc_s) == len(start_tick_ms)
    signed = all(v >= 0 for v in (*intent_utc_s, *start_utc_s, *start_tick_ms))
    reason = ""
    if not present:
        reason = "ABSENT"
    elif not readable or not shaped or not signed or any(t < 0 or t > alive_tick_ms for t in intent_tick_ms):
        reason = "UNREADABLE"
    elif not version_ok:
        reason = "VERSION"
    elif not same_account:
        reason = "OTHER_ACCOUNT"
    elif now_tick_ms < alive_tick_ms:
        reason = "HOST_RESTART"  # l'horloge monotone repart de zéro au démarrage du poste
    elif abs(boot_s(now_tick_ms, now_utc_s) - boot_s(alive_tick_ms, alive_utc_s)) > CLOCK_TOLERANCE_S:
        reason = "CLOCK_STEP"  # ou un poste redémarré qui a déjà tourné plus longtemps : blocage de même
    if reason:
        return QuotaStart.BLACKOUT, [now_tick_ms] * TRADES_PER_MINUTE, reason
    window = sorted(t + REJUVENATE_MS for t in intent_tick_ms if now_tick_ms - (t + REJUVENATE_MS) < QUOTA_WINDOW_MS)
    return QuotaStart.RESUMED, window, ""


@dataclass
class Bucket:
    tokens: float = 0.0
    tokens_tick: int = 0
    window: list[int] = field(default_factory=list)


def quota_take(now_tick_ms: int, bucket: Bucket) -> bool:
    """Un jeton du seau et une place dans la minute glissante, ou rien. Pure : ne touche que ``bucket``."""
    elapsed = max(0, now_tick_ms - bucket.tokens_tick)
    bucket.tokens = min(float(TRADES_BURST), bucket.tokens + elapsed / 1000.0 * TRADES_PER_SECOND)
    bucket.tokens_tick = max(bucket.tokens_tick, now_tick_ms)
    bucket.window = [t for t in bucket.window if now_tick_ms - t < QUOTA_WINDOW_MS]
    if bucket.tokens < 1.0 or len(bucket.window) >= TRADES_PER_MINUTE:
        return False
    bucket.tokens -= 1.0
    bucket.window.append(now_tick_ms)
    return True


# --- le poste et le terminal simulés ---------------------------------------------------------------------------------


@dataclass
class Host:
    """Horloge monotone (ms depuis le démarrage) et horloge murale (s), qui peut sauter."""

    tick_ms: int = 3_600_000
    boot_utc_s: int = 1_800_000_000
    wall_step_s: int = 0

    @property
    def utc_s(self) -> int:
        return self.boot_utc_s + self.tick_ms // 1000 + self.wall_step_s

    def advance(self, ms: int) -> None:
        self.tick_ms += ms

    def step_wall(self, seconds: int) -> None:
        self.wall_step_s += seconds

    def restart(self, down_s: int = 120) -> None:
        self.boot_utc_s = self.utc_s + down_s
        self.wall_step_s = 0
        self.tick_ms = 30_000


class QuotaFiles:
    """Dossier commun des fichiers du terminal : écriture par fichier temporaire puis renommage, donc tout ou rien."""

    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.failing_writes = False
        self.unreadable: set[str] = set()

    def write(self, name: str, content: str) -> bool:
        if self.failing_writes:
            return False
        self.files[name] = content
        return True

    def read(self, name: str) -> tuple[bool, str | None]:
        """(présent, contenu) ; contenu None : présent mais illisible."""
        if name not in self.files:
            return False, None
        if name in self.unreadable:
            return True, None
        return True, self.files[name]

    def truncate(self, name: str) -> None:
        self.files[name] = self.files[name][: len(self.files[name]) // 2]


@dataclass
class Position:
    has_stop: bool = True
    unprotected_since_ms: int | None = None


class Terminal:
    """Positions et ordres d'un compte ; ``order_send`` sur une fermeture la fait aboutir si ``executes``."""

    def __init__(self) -> None:
        self.positions: dict[int, Position] = {}
        self.orders: set[int] = set()
        self.position_read_fails = False
        self.order_read_fails = False
        self.executes = True
        self.send_fails = False
        self.sent: list[tuple[int, str, int]] = []  # (heure réelle ms, nature, ticket)

    def order_send(self, real_ms: int, kind: str, ticket: int) -> bool:
        self.sent.append((real_ms, kind, ticket))
        if self.send_fails:
            return False
        if self.executes:
            if kind == "close":
                self.positions.pop(ticket, None)
            else:
                self.orders.discard(ticket)
        return True


@dataclass
class Due:
    sent: bool = False  # « fermeture envoyée » ou « suppression envoyée »
    seen: bool = True


# --- une instance du gardien -----------------------------------------------------------------------------------------


@dataclass
class GuardianQuota:
    """Une instance : décision au départ, journal, envois dans le quota, constat. Le bail est tenu par ``owner``."""

    files: QuotaFiles
    host: Host
    terminal: Terminal
    fingerprint: str
    real: list[int]  # horloge réelle partagée (ms), pour mesurer les envois à travers les redémarrages
    owner: bool = False
    started: bool = False
    tokens_at_start: float = 0.0  # 0 comme ``g_tokens=0.0`` ; 1 seulement pour éprouver le journal seul
    bucket: Bucket = field(default_factory=Bucket)
    journal_failed: bool = False
    starts: list[tuple[int, int]] = field(default_factory=list)  # (utc_s, tick_ms)
    locked: bool = False
    positions: dict[int, Due] = field(default_factory=dict)  # clé (nature, ticket) : deux dictionnaires distincts
    orders: dict[int, Due] = field(default_factory=dict)
    last_boot_s: float | None = None
    events: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return quota_name(self.fingerprint)

    # journal

    def _document(self) -> dict[str, Any]:
        return {
            "ea_version": EA_VERSION,
            "empreinte": self.fingerprint[:LEASE_NAME_HEX],
            "alive_tick_ms": self.host.tick_ms,
            "alive_utc_s": self.host.utc_s,
            "intent_tick_ms": list(self.bucket.window),
            "intent_utc_s": [self.host.utc_s - (self.host.tick_ms - t) // 1000 for t in self.bucket.window],
            "start_utc_s": [u for u, _ in self.starts],
            "start_tick_ms": [t for _, t in self.starts],
        }

    def _write(self, window: list[int] | None = None) -> bool:
        saved = self.bucket.window
        if window is not None:
            self.bucket.window = window
        ok = self.files.write(self.name, json.dumps(self._document(), sort_keys=True))
        self.bucket.window = saved
        if not ok:
            self.journal_failed = True
            self.events.append("QUOTA_JOURNAL_WRITE_FAILED")
        else:
            self.journal_failed = False
        return ok

    def _read(self) -> tuple[bool, dict[str, Any] | None]:
        present, content = self.files.read(self.name)
        if content is None:
            return present, None
        try:
            doc = json.loads(content)
            ints = [doc["alive_tick_ms"], doc["alive_utc_s"]]
            ints += doc["intent_tick_ms"] + doc["intent_utc_s"] + doc["start_utc_s"] + doc["start_tick_ms"]
            if not all(isinstance(v, int) and not isinstance(v, bool) for v in ints):
                return present, None
            return present, doc
        except (ValueError, KeyError, TypeError):
            return present, None

    # départ

    def acquire(self) -> None:
        """``LEASE_ACQUIRED`` d'une instance nouvelle : la décision se prend ici, à chaque prise de bail."""
        self.owner = True
        if self.started:
            return
        self.started = True
        present, doc = self._read()
        now_tick, now_utc = self.host.tick_ms, self.host.utc_s
        decision, window, reason = quota_start(
            present=present,
            readable=doc is not None,
            same_account=doc is not None and doc["empreinte"] == self.fingerprint[:LEASE_NAME_HEX],
            version_ok=doc is not None and doc["ea_version"] == EA_VERSION,
            alive_tick_ms=doc["alive_tick_ms"] if doc else 0,
            alive_utc_s=doc["alive_utc_s"] if doc else 0,
            now_tick_ms=now_tick,
            now_utc_s=now_utc,
            intent_tick_ms=tuple(doc["intent_tick_ms"]) if doc else (),
            intent_utc_s=tuple(doc["intent_utc_s"]) if doc else (),
            start_utc_s=tuple(doc["start_utc_s"]) if doc else (),
            start_tick_ms=tuple(doc["start_tick_ms"]) if doc else (),
        )
        self.bucket = Bucket(tokens=self.tokens_at_start, tokens_tick=now_tick, window=window)
        if doc is not None and reason in ("", "HOST_RESTART", "CLOCK_STEP"):  # journal cohérent et de ce compte
            starts = zip(doc["start_utc_s"], doc["start_tick_ms"], strict=True)
            self.starts = [(u, t) for u, t in starts if now_utc - u < RESTARTS_WINDOW_S]
        self.starts.append((now_utc, now_tick))
        if decision is QuotaStart.RESUMED:
            self.events.append(f"QUOTA_RESUMED:{len(window)}")
        else:
            self.events.append(f"QUOTA_STATE_UNKNOWN:{reason}")
        if len(self.starts) > RESTARTS_ALERT:
            self.events.append("GUARDIAN_RESTART_LOOP")
        self.last_boot_s = boot_s(now_tick, now_utc)
        self._write()

    def lose(self) -> None:
        self.owner = False

    # envoi

    def send_once(self, kind: str, ticket: int) -> bool:
        """Bail, jeton, journal, puis ``OrderSend`` : le journal en échec n'envoie rien et ne compte rien."""
        if not self.owner or not self.started:
            return False
        trial = Bucket(self.bucket.tokens, self.bucket.tokens_tick, list(self.bucket.window))
        if not quota_take(self.host.tick_ms, trial):
            return False
        if not self._write(trial.window):
            return False
        self.bucket = trial
        return self.terminal.order_send(self.real[0], kind, ticket)

    # passage du minuteur

    def on_timer(self) -> None:
        if not self.owner or not self.started:
            return  # sans le bail : aucune écriture, aucun envoi
        self._write()  # battement du détenteur ; un échec interdit les envois jusqu'à la prochaine réussite
        boot = boot_s(self.host.tick_ms, self.host.utc_s)
        if self.last_boot_s is not None and abs(boot - self.last_boot_s) > CLOCK_TOLERANCE_S:
            self.events.append("CLOCK_STEP")  # signal pour D3 ; le quota reste sur l'horloge monotone
        self.last_boot_s = boot
        positions_ok = self._watch_positions()
        orders_ok = self._watch_orders()
        self._protect()
        self._confirm(positions_ok, orders_ok)

    def _watch_positions(self) -> bool:
        for known in self.positions.values():
            known.seen = False
        if self.terminal.position_read_fails:
            return False
        for ticket, position in self.terminal.positions.items():
            due = self.positions.get(ticket)
            if due is not None:
                due.seen = True
            since = position.unprotected_since_ms
            overdue = not position.has_stop and since is not None and self.host.tick_ms - since >= MISSING_STOP_MS
            if due is None and (self.locked or overdue):
                self.positions[ticket] = Due()
        return True

    def _watch_orders(self) -> bool:
        for due in self.orders.values():
            due.seen = False
        if self.terminal.order_read_fails:
            return False
        for ticket in self.terminal.orders:
            if ticket in self.orders:
                self.orders[ticket].seen = True
            elif self.locked:
                self.orders[ticket] = Due()
        return True

    def _protect(self) -> None:
        if self.journal_failed:
            return
        for ticket, due in self.orders.items():
            if due.seen and self.send_once("delete", ticket):
                due.sent = True
                self.events.append("ORDER_DELETE_SENT")
        for ticket, due in self.positions.items():
            if due.seen and self.send_once("close", ticket):
                due.sent = True
                self.events.append("CLOSE_SENT" if self.locked else "UNPROTECTED_CLOSE_SENT")

    def _confirm(self, positions_ok: bool, orders_ok: bool) -> None:
        """Constat : seulement dans une passe sans lecture ratée, et après une sélection du ticket qui échoue."""
        if positions_ok:
            for ticket in [t for t, d in self.positions.items() if d.sent and not d.seen]:
                if ticket not in self.terminal.positions:  # PositionSelectByTicket échoue
                    del self.positions[ticket]
                    self.events.append("CLOSE_CONFIRMED")
        if orders_ok:
            for ticket in [t for t, d in self.orders.items() if d.sent and not d.seen]:
                if ticket not in self.terminal.orders:  # OrderSelect échoue
                    del self.orders[ticket]
                    self.events.append("ORDER_DELETE_CONFIRMED")


def most_in_window(times_ms: list[int], window_ms: int = QUOTA_WINDOW_MS) -> int:
    """Plus grand nombre d'envois dans une fenêtre glissante de ``window_ms``."""
    ordered = sorted(times_ms)
    best, start = 0, 0
    for end, t in enumerate(ordered):
        while t - ordered[start] >= window_ms:
            start += 1
        best = max(best, end - start + 1)
    return best


class World:
    """Un poste, un terminal, un dossier de fichiers et l'heure réelle, partagés par les instances successives."""

    def __init__(self, fingerprint: str) -> None:
        self.host = Host()
        self.files = QuotaFiles()
        self.terminal = Terminal()
        self.fingerprint = fingerprint
        self.real = [0]

    def guardian(self, fingerprint: str | None = None, *, tokens_at_start: float = 0.0) -> GuardianQuota:
        return GuardianQuota(
            self.files,
            self.host,
            self.terminal,
            fingerprint or self.fingerprint,
            self.real,
            tokens_at_start=tokens_at_start,
        )

    def advance(self, ms: int) -> None:
        self.host.advance(ms)
        self.real[0] += ms

    def restart_host(self, down_s: int = 120) -> None:
        self.host.restart(down_s)
        self.real[0] += down_s * 1000

    def sent_times(self) -> list[int]:
        return [t for t, _, _ in self.terminal.sent]
