"""Exécution simulée de bout en bout dans les bancs existants, et sa trace (preuve ``SIMULATED``, sans PostgreSQL).

La séance simulée (``tests.simulated_session_support``) déroule le vrai chemin : stratégies de la bibliothèque, Risk
Engine, Compliance Engine, commande signée, contrôle d'entrée ``EntryGate``, préparation, passerelle, courtier factice.
Ce module y ajoute trois gestes de scénario et écrit tout ce qui se passe, dans l'ordre :

- la ``LOST_ENTRY``-ième entrée signée est exécutée, mais sa réponse se perd : issue inconnue, entrées bloquées, puis
  réconciliation sur l'historique du courtier, sans aucun renvoi ;
- la ``CLOSED_ENTRY``-ième est fermée par une commande signée, au pas suivant ;
- au moment d'envoyer la ``SILENT_ENTRY``-ième, le gardien simulé ne répond plus : elle est annulée avant tout envoi.

La première ligne de la trace dit ce que le banc remplace. Les identifiants tirés au hasard deviennent des numéros
(``I-01``, ``C-01``, ``P-01``) : deux exécutions donnent les mêmes octets, sous Windows comme sous Linux.

Refaire les fichiers gardés, après une modification voulue du chemin :
``uv run python -m tests.end_to_end_trace_support``.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path as Folder
from typing import Any, Final
from uuid import UUID, uuid5

from tests.control_path_support import Journal
from tests.fake_broker_support import START
from tests.simulated_session_support import (
    EURUSD,
    SEED,
    SESSION_BARS,
    STEP,
    TICK_OFFSETS,
    TIMEFRAME,
    Book,
    SimPath,
    SimulatedSession,
    View,
    Walk,
)
from traderia.control.commands import CommandRefusedError
from traderia.control_service.outcomes import Judged, NotJudged
from traderia.core.contracts import CheckResult, ManagementCommand, OrderCommand, TradeIntent
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerDeal, BrokerTradeResult, DealEntryRaw, DealReasonRaw, FixedClock
from traderia.mt5.fake_broker import LoseResponse
from traderia.mt5.reconcile import ReconcileQuery, reconcile

Event = dict[str, Any]

FOLDER: Final = Folder(__file__).parent / "fixtures" / "end_to_end"
TRACE: Final = "trace.jsonl"
SUMMARY: Final = "resume.md"
LOST_ENTRY: Final = 3
CLOSED_ENTRY: Final = 5
SILENT_ENTRY: Final = 7
REASONS: Final = {DealReasonRaw.SL: "STOP", DealReasonRaw.TP: "OBJECTIF"}

REPLACED: Final = (
    ("statut de la stratégie", "statut fourni par le banc, aucune admission : aucune stratégie n'est admise en démo"),
    ("horizon enregistré", "« intrajournalier », fourni par le banc : aucun registre n'est lu"),
    ("mandat", "un mandat de test, jamais signé par le propriétaire ; son empreinte est fictive"),
    ("clé de signature des commandes", "une clé de test des bancs, sans usage ailleurs"),
    ("intégrité", "« nouvelle prise de risque permise » à chaque lecture : aucune vérification n'est faite"),
    ("calendrier", "un seul événement fictif, toujours six heures plus tard"),
    ("mesures de coût et de spread", "des valeurs fixes de test"),
    ("arrêt d'urgence", "« aucun », répondu par le banc"),
    ("budget de requêtes", "un budget toujours suffisant"),
    ("gardien", "des fichiers écrits juste avant chaque lecture : rien ne vient du vrai gardien MQL5"),
    ("journal des commandes", "en mémoire : le journal durable en base n'est pas utilisé ici"),
    ("registre du mandat", "en mémoire"),
    ("courtier et prix", "FakeBroker et une marche pseudo-aléatoire en EURUSD : aucun prix XM"),
    ("sortie signée", "décidée par le scénario, pas par une règle de sortie"),
    ("horloge", "avancée par le banc"),
)
REAL: Final = (
    "stratégies de la bibliothèque",
    "Risk Engine",
    "Compliance Engine",
    "signature et vérification des commandes",
    "contrôle d'entrée EntryGate",
    "préparation et passerelle (Dispatcher)",
    "réconciliation",
)
WARNING: Final = (
    "Exécution simulée dans les bancs de test. Ce n'est ni une mesure XM, ni une qualification d'une stratégie, ni un "
    "service en marche."
)


class TracedJournal(Journal):
    """Le journal du banc, qui dit chaque changement d'état."""

    def __init__(self, clock: FixedClock, tell: Callable[[UUID, CommandStatus, str], None]) -> None:
        super().__init__(clock)
        self._tell = tell

    def add(self, command: OrderCommand | ManagementCommand) -> None:
        super().add(command)
        self._tell(command.command_id, CommandStatus.PENDING, "signée")

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        super().move(command_id, before, after, reason)
        self._tell(command_id, after, reason)


@dataclass
class EndToEnd:
    session: SimulatedSession = field(default_factory=SimulatedSession)
    events: list[Event] = field(default_factory=list)
    entries: list[OrderCommand] = field(default_factory=list)
    _refs: dict[str, dict[object, str]] = field(default_factory=dict)
    _deals: int = 0
    _to_close: OrderCommand | None = None
    _lost: OrderCommand | None = None

    def __post_init__(self) -> None:
        self.path.journal = TracedJournal(self.path.clock, self._state)
        send = self.path.broker.send

        def traced(request: Any) -> BrokerTradeResult:
            command = self.path.comments.get(request.comment)
            self._tell("ordre_transmis", commande=self._ref("C", command), volume=str(request.volume))
            return send(request)

        self.path.broker.send = traced  # type: ignore[method-assign]

    @property
    def path(self) -> SimPath:
        return self.session.path

    # --- écrire -------------------------------------------------------------------------------------------------------

    def _ref(self, letter: str, key: object) -> str:
        known = self._refs.setdefault(letter, {})
        return known.setdefault(key, f"{letter}-{len(known) + 1:02}")

    def _tell(self, kind: str, **fields: Any) -> None:
        heure = self.path.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ")
        self.events.append({"n": len(self.events) + 1, "heure": heure, "evenement": kind, **fields})

    def _state(self, command_id: UUID, status: CommandStatus, reason: str) -> None:
        self._tell("etat_commande", commande=self._ref("C", command_id), etat=status.value, motif=reason)

    def _new_deals(self) -> None:
        """Transactions apparues chez le courtier depuis la dernière lecture."""
        deals = self.session.deals()
        for deal in deals[self._deals :]:
            self._tell_deal(deal)
        self._deals = len(deals)

    def _tell_deal(self, deal: BrokerDeal) -> None:
        leaving = deal.entry_raw == DealEntryRaw.OUT
        by_server = REASONS.get(DealReasonRaw(deal.reason_raw)) if leaving else None
        command = self.path.comments.get(deal.comment)
        self._tell(
            "transaction",
            position=self._ref("P", deal.position_ticket),
            sens_position="SORTIE" if leaving else "ENTREE",
            commande=None if by_server else self._ref("C", command),
            motif=by_server or "COMMANDE",
            volume=str(deal.volume),
            prix=str(deal.price),
            resultat=str(deal.profit),
        )

    # --- dérouler -----------------------------------------------------------------------------------------------------

    def run(self) -> EndToEnd:
        self._tell(
            "entete",
            data_origin=self.path.broker.data_origin.value,
            avertissement=WARNING,
            symbole=EURUSD,
            periode=TIMEFRAME,
            barres=SESSION_BARS,
            graine=SEED,
            strategies=[f"{s.ref.strategy_id} {s.ref.strategy_version}" for s in self.session.strategies],
            remplace=[{"fait": fact, "par": by} for fact, by in REPLACED],
            reel=list(REAL),
        )
        walk, first = Walk(self.session.seed), START + STEP
        self.session.history(walk, first)
        for k in range(SESSION_BARS):
            opened = first + k * STEP
            self._tick(opened, walk)
            self._scenario()
            self._decide()
            for offset in TICK_OFFSETS[1:]:
                self._tick(opened + offset, walk)
        self._tell(
            "fin",
            intentions=len(self._refs["I"]),
            entrees_signees=len(self.entries),
            ordres_transmis=self.path.broker.send_count,
            positions_ouvertes=len(self.path.broker.positions()),
        )
        return self

    def _tick(self, at: Any, walk: Walk) -> None:
        self.session.tick(at, walk.step())
        self._new_deals()

    def _decide(self) -> None:
        for strategy in self.session.strategies:
            view = View(self.path, self.path.clock.now())
            for wanted in strategy.on_bar(view, Book(self.path)):
                self._enter(wanted)

    def _enter(self, wanted: TradeIntent) -> None:
        judged = self._judge(wanted)
        if judged is None:
            return
        intent = self._ref("I", wanted.intent_id)
        try:
            command = self.path.sign(wanted, judged)
        except CommandRefusedError:
            self._tell(
                "refus_moteur",
                intention=intent,
                regles_refusees=[*_failed(judged.risk.checks), *_failed(judged.compliance.checks)],
            )
            return
        self.entries.append(command)
        self._tell(
            "entree_signee",
            commande=self._ref("C", command.command_id),
            intention=intent,
            sens=command.side.value,
            volume=str(command.volume_lots),
            stop=str(command.stop_loss),
            objectif=str(command.take_profit),
        )
        self._send(command)

    def _judge(self, wanted: TradeIntent) -> Judged | None:
        intent = self._ref("I", wanted.intent_id)
        self._tell(
            "intention",
            intention=intent,
            strategie=wanted.source.strategy_id,
            sens=wanted.side.value,
            stop=str(wanted.stop_loss),
            objectif=str(wanted.take_profit),
        )
        judged = self.path.judge(wanted)
        if isinstance(judged, NotJudged):
            cause = None if judged.cause is None else judged.cause.value
            self._tell("jugement_impossible", intention=intent, code=judged.code.value, cause=cause)
            return None
        risk, compliance = judged.risk, judged.compliance
        self._tell(
            "decision_risque",
            intention=intent,
            statut=risk.status.value,
            volume=None if risk.volume_lots is None else str(risk.volume_lots),
            risque_usd=None if risk.risk_amount is None else str(risk.risk_amount),
            regles_refusees=_failed(risk.checks),
        )
        self._tell(
            "decision_conformite",
            intention=intent,
            statut=compliance.status.value,
            regles_refusees=_failed(compliance.checks),
        )
        return judged

    def _send(self, command: OrderCommand) -> None:
        rank, ref = len(self.entries), self._ref("C", command.command_id)
        if rank == LOST_ENTRY:
            self._tell("incident", nature="réponse perdue", commande=ref, effet="le courtier exécute sans répondre")
            self.path.broker.script_send(LoseResponse())
            self._lost = command
        if rank == SILENT_ENTRY:
            self._tell("incident", nature="gardien muet", commande=ref, effet="état du gardien trop ancien")
            self.path.guardian_alive = False
        self.path.dispatcher().dispatch(command)
        self.path.guardian_alive = True
        if rank == CLOSED_ENTRY:
            self._to_close = command
        self._new_deals()

    # --- gestes du scénario -------------------------------------------------------------------------------------------

    def _scenario(self) -> None:
        if self._lost is not None:
            self._settle(self._lost)
            self._lost = None
        if self._to_close is not None:
            self._close(self._to_close)
            self._to_close = None

    def _settle(self, command: OrderCommand) -> None:
        """Une intention proposée pendant l'incertitude n'est pas jugée ; puis l'historique du courtier conclut."""
        before = next(i for i in self.path.intents if i.intent_id == command.intent_id)
        now = self.path.clock.now()
        again = before.model_copy(
            update={
                "intent_id": uuid5(before.intent_id, "pendant l'incertitude"),
                "created_at": now,
                "expires_at": now + timedelta(seconds=60),
            }
        )
        assert self._judge(again) is None
        sent_at = int(command.created_at.timestamp())
        found = reconcile(
            self.path.broker,
            ReconcileQuery(
                comment=command.comment,
                magic=command.magic,
                symbol=command.symbol,
                volume=command.volume_lots,
                window_start=sent_at,
                window_end=sent_at + 3600,
            ),
        )
        self._tell("reconciliation", commande=self._ref("C", command.command_id), trouve=found.status.value)
        self.path.dispatcher().settle(command, found)

    def _close(self, entry: OrderCommand) -> None:
        """La position de cette entrée, relue chez le courtier : son ticket et son volume, jamais ceux de l'ordre."""
        (held,) = [p for p in self.path.broker.positions() if p.comment == entry.comment]
        command = self.path.closing(held)
        self.path.comments[command.comment] = command.command_id
        self._tell(
            "fermeture_signee",
            commande=self._ref("C", command.command_id),
            ferme=self._ref("C", entry.command_id),
            position=self._ref("P", held.ticket),
            volume=str(held.volume),
        )
        self.path.dispatcher().dispatch(command)
        self._new_deals()


def _failed(checks: Sequence[CheckResult]) -> list[str]:
    return [check.rule_id for check in checks if not check.passed]


# --- fichiers gardés --------------------------------------------------------------------------------------------------


def to_jsonl(events: Sequence[Event]) -> str:
    return "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events)


def _table(rows: Sequence[Sequence[object]], *head: str) -> list[str]:
    return [
        "| " + " | ".join(head) + " |",
        "| " + " | ".join("---" for _ in head) + " |",
        *("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows),
    ]


def _story(events: Sequence[Event], ref: str) -> list[str]:
    """Tout ce que la trace dit d'une commande, dans l'ordre."""
    rows = []
    for event in events:
        if ref not in (event.get("commande"), event.get("ferme")):
            continue
        said = [f"{k} {v}" for k, v in event.items() if k not in {"n", "heure", "evenement", "commande"} and v]
        rows.append((event["n"], event["heure"], event["evenement"], ", ".join(said)))
    return _table(rows, "Ligne", "Heure", "Événement", "Détail")


def summary(events: Sequence[Event]) -> str:
    head, end = events[0], events[-1]
    refused = Counter(rule for e in events if e["evenement"] == "refus_moteur" for rule in e["regles_refusees"])
    ends = Counter(e["motif"] for e in events if e.get("sens_position") == "SORTIE")
    close = next(e for e in events if e["evenement"] == "fermeture_signee")
    sent, entries, closes = (
        {e["commande"] for e in events if e["evenement"] == kind}
        for kind in ("ordre_transmis", "entree_signee", "fermeture_signee")
    )
    incidents = {e["nature"]: e["commande"] for e in events if e["evenement"] == "incident"}
    lines = [
        f"# Exécution simulée de bout en bout ({head['data_origin']})",
        "",
        head["avertissement"],
        "",
        f"Trace complète : `{TRACE}`, {len(events)} lignes. Refaite et comparée à chaque passage des tests.",
        "",
        "## Ce que le banc remplace",
        "",
        *_table([(item["fait"], item["par"]) for item in head["remplace"]], "Fait", "Remplacé par"),
        "",
        "## Ce qui est le vrai code",
        "",
        *(f"- {name}" for name in head["reel"]),
        "",
        "## Bilan",
        "",
        f"- {head['barres']} barres {head['periode']} de {head['symbole']}, graine {head['graine']}.",
        f"- {end['intentions']} intentions, {end['entrees_signees']} entrées signées, "
        f"{end['ordres_transmis']} ordres transmis au courtier factice.",
        f"- Ces ordres : entrées {len(sent & entries)}, fermetures signées {len(sent & closes)}. "
        f"Entrées signées jamais transmises : {len(entries - sent)}.",
        f"- Sorties : {', '.join(f'{count} par {name}' for name, count in sorted(ends.items()))}.",
        f"- Positions ouvertes à la fin : {end['positions_ouvertes']}.",
        "",
        "Règles qui ont refusé une intention :",
        "",
        *_table(sorted(refused.items()), "Règle", "Refus"),
        "",
        f"## Une entrée acceptée jusqu'à sa sortie ({close['ferme']}, fermée par {close['commande']})",
        "",
        *_story(events, close["ferme"]),
        "",
        *_story(events, close["commande"]),
        "",
        f"## Une issue inconnue, réconciliée sans renvoi ({incidents['réponse perdue']})",
        "",
        *_story(events, incidents["réponse perdue"]),
        "",
        f"## Une entrée signée, arrêtée par le contrôle d'entrée ({incidents['gardien muet']})",
        "",
        *_story(events, incidents["gardien muet"]),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    run = EndToEnd().run()
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / TRACE).write_bytes(to_jsonl(run.events).encode("utf-8"))
    (FOLDER / SUMMARY).write_bytes(summary(run.events).encode("utf-8"))


if __name__ == "__main__":
    main()
