"""Mode du compte vu par le gardien, sous forme exécutable, sur le modèle du quota.

Une fermeture désigne sa position par son ticket : cela suppose un compte en couverture (« Hedge »). Hors de ce mode, ou
si le mode ne se lit pas, le gardien n'envoie rien et n'écrit pas son état ; le connecteur refuse alors toute entrée.
Les deux cas s'annoncent par des mots différents : « pas en couverture » et « mode illisible ». Rien n'est définitif :
dès qu'une lecture montre de nouveau la couverture, une fermeture due part au même passage.

``HedgeGuardian`` transcrit ``ReadHedging``, ``WatchHedging``, le refus de ``SendOnce`` et celui de ``WriteStatus`` dans
``mql5/Experts/TraderIA/Guardian.mq5``. Ce n'est **pas** l'Expert Advisor : rien ici ne prouve le code MQL5 ni le
comportement du terminal (hypothèse H-GUARD-10).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tests.guardian_quota_support import GuardianQuota, Terminal, World

NETTING = 0  # aussi la valeur que rend une lecture échouée, parfois sans erreur
EXCHANGE = 1
HEDGING = 2
EVENT_REPEAT_MS = 60_000
NOT_HEDGING = "ACCOUNT_NOT_HEDGING"
UNREADABLE = "ACCOUNT_MODE_UNREADABLE"
BACK = "ACCOUNT_HEDGING"


class HedgeTerminal(Terminal):
    """Le terminal du modèle du quota, et le mode de son compte. ``None`` : la lecture échoue en posant une erreur.
    ``loaded`` faux : le login n'est plus le même autour de la lecture, qui rend zéro sans rien dire."""

    def __init__(self) -> None:
        super().__init__()
        self.margin_mode: int | None = HEDGING
        self.loaded = True
        self.next_readings: list[int | None] = []  # servies avant ``margin_mode``, une par lecture

    def read_margin_mode(self) -> int | None:
        return self.next_readings.pop(0) if self.next_readings else self.margin_mode


@dataclass
class HedgeGuardian(GuardianQuota):
    terminal: HedgeTerminal
    hedging: str | None = None  # ``g_hedging`` : le mot de la lecture de ce passage ; ``None`` avant la première
    statuses: list[int] = field(default_factory=list)  # instants où l'état est écrit
    told: dict[str, int] = field(default_factory=dict)
    alerts: list[str] = field(default_factory=list)  # fenêtres du terminal, à chaque changement

    def _read_hedging(self) -> str:
        mode = self.terminal.read_margin_mode()
        if mode is None or not self.terminal.loaded:
            return UNREADABLE
        return BACK if mode == HEDGING else NOT_HEDGING

    def _report(self, code: str) -> None:
        """``Report`` : le même événement au plus une fois par minute, même après un changement."""
        last = self.told.get(code)
        if last is not None and self.host.tick_ms - last < EVENT_REPEAT_MS:
            return
        self.told[code] = self.host.tick_ms
        self.events.append(code)

    def _watch_hedging(self) -> None:
        last, self.hedging = self.hedging, self._read_hedging()
        changed = self.hedging != last
        if self.hedging == BACK:
            if changed:
                self._report(BACK)
            return
        self._report(self.hedging)
        if changed:
            self.alerts.append(self.hedging)

    def send_once(self, kind: str, ticket: int) -> bool:
        """Le mode est relu juste avant la demande : la lecture du passage ne suffit pas."""
        if not self.owner or not self.started or self._read_hedging() != BACK:
            return False
        return super().send_once(kind, ticket)

    def _protect(self) -> None:
        self._watch_hedging()  # comme ``WatchTrading``, juste avant ``Protect``
        super()._protect()

    def on_timer(self) -> None:
        super().on_timer()
        if self.owner and self.started and self.hedging == BACK:
            self.statuses.append(self.host.tick_ms)


class HedgeWorld(World):
    terminal: HedgeTerminal

    def __init__(self, fingerprint: str) -> None:
        super().__init__(fingerprint)
        self.terminal = HedgeTerminal()

    def guardian(self, fingerprint: str | None = None, *, tokens_at_start: float = 0.0) -> HedgeGuardian:
        return HedgeGuardian(
            self.files,
            self.host,
            self.terminal,
            fingerprint or self.fingerprint,
            self.real,
            tokens_at_start=tokens_at_start,
        )
