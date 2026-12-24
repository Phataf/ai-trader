"""Positions perdues avec la session simulée.

Le courtier simulé disparaît avec le programme : une position sans fermeture écrite, dans une session qui a une fin, est
perdue avec elle. Sans fin écrite, elle n'est dite ouverte que si le service de contrôle bat en ordre, et ce battement
ne parle que de la session commencée la dernière. Le nombre donné est un minimum : une transaction peut n'avoir jamais
été écrite, et un minimum nul n'est pas « aucune ».

Le relevé du compte s'écrit avant les transactions d'un même passage, sans transaction commune : postérieur à toutes les
transactions écrites, il fait foi, plus les exécutions rapportées après lui. La fin constatée après coup recopie le
nombre d'un ancien relevé sous l'heure du constat : elle n'est pas un relevé.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal
from uuid import UUID

from traderia.api.schemas import LostSessionView
from traderia.core.simulated_sessions import EndKind, Session

Row = Mapping[str, Any]
Standing = Literal["RUNNING", "LOST", "UNCONFIRMED"]

_FILLED: Final = frozenset({"FILLED", "PARTIALLY_FILLED"})
_NEVER_FILLED: Final = frozenset({"REJECTED", "FAILED", "CANCELLED", "EXPIRED"})


@dataclass(frozen=True, slots=True)
class Reading:
    """Un nombre de positions connu d'un compte, et sa date."""

    at: datetime
    open_positions: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionContext:
    """Ce qui dit si une position sans fermeture écrite est encore ouverte."""

    sessions: tuple[Session, ...] | None  # journal vérifié, dans l'ordre des débuts ; ``None`` : illisible
    control_ok: bool  # le service de contrôle bat à temps et se déclare en ordre
    readings: Mapping[str, Reading] = field(default_factory=dict)  # dernier relevé de chaque compte

    def standing(self, account_ref: str) -> Standing:
        if not self.sessions:  # journal illisible, ou sans aucune session : rien ne confirme
            return "UNCONFIRMED"
        if any(item.account_ref == account_ref and item.end is not None for item in self.sessions):
            return "LOST"
        return "RUNNING" if self.control_ok and self.sessions[-1].account_ref == account_ref else "UNCONFIRMED"


def _outcomes(
    intents: Sequence[Row], commands: Sequence[Row], executions: Mapping[UUID, Row]
) -> dict[str, list[tuple[str | None, datetime | None]]]:
    """Issue et heure de chaque commande d'ouverture, par compte ; ``None`` : aucune issue lue."""
    owner = {row["intent_id"]: row["account_ref"] for row in intents}
    found: dict[str, list[tuple[str | None, datetime | None]]] = {}
    for command in commands:
        account = owner.get(command["intent_id"])
        if account is None:
            continue
        row = executions.get(command["command_id"])
        outcome = (None, None) if row is None else (row["status"], row["reported_at"])
        found.setdefault(account, []).append(outcome)
    return found


def _readings(account_ref: str, context: SessionContext) -> list[Reading]:
    """Le dernier relevé du compte et le compte de positions lu chez le courtier à la fin de sa session."""
    found = [context.readings[account_ref]] if account_ref in context.readings else []
    for session in context.sessions or ():
        end = session.end
        if session.account_ref == account_ref and end is not None and end.kind is not EndKind.NOT_CONSTATED:
            found.append(Reading(end.at, end.open_positions))
    return [item for item in found if item.open_positions is not None]


def _minimum(
    written: Sequence[Row], unrecorded: int, filled_at: Sequence[datetime | None], latest: Reading | None
) -> tuple[int, bool]:
    """Positions restées au moins, et discordance entre le relevé et les transactions. Un relevé antérieur à une
    transaction écrite ne la compte pas : il est diminué des fermetures écrites après lui, sans descendre sous ce que
    montrent les transactions, et ne dit aucune discordance."""
    unclosed = [row for row in written if row["closed_at"] is None]
    shown = sum(1 for row in unclosed if row["volume_lots"] is not None) + unrecorded
    count = None if latest is None else latest.open_positions
    if latest is None or count is None:
        return shown, False
    closed_after = sum(1 for row in written if row["closed_at"] is not None and row["closed_at"] > latest.at)
    opened_before = all(row["opened_at"] is not None and row["opened_at"] <= latest.at for row in written)
    if not closed_after and opened_before:
        later = sum(1 for at in filled_at if at is not None and at > latest.at)
        return count + later, count != len(unclosed)
    return max(shown, count - closed_after), False


def lost_sessions(
    context: SessionContext,
    *,
    intents: Sequence[Row],
    commands: Sequence[Row],
    executions: Mapping[UUID, Row],
    positions: Sequence[Row],
) -> tuple[LostSessionView, ...]:
    """Une ligne par compte dont la session n'est plus confirmée et où une position a pu rester : ouverte au dernier
    écrit, comptée par le dernier relevé, exécutée sans transaction écrite, ou commandée sans issue."""
    accounts = {str(item.account_ref) for item in context.sessions or ()}
    accounts |= {str(row["account_ref"]) for row in (*positions, *intents)}
    outcomes = _outcomes(intents, commands, executions)
    views: list[LostSessionView] = []
    for account in sorted(accounts):
        standing = context.standing(account)
        if standing == "RUNNING":
            continue
        written = [row for row in positions if row["account_ref"] == account]
        found = outcomes.get(account, [])
        unsettled = sum(1 for status, _ in found if status not in _FILLED | _NEVER_FILLED)
        filled_at = [at for status, at in found if status in _FILLED]
        unrecorded = max(0, len(filled_at) - len(written))
        latest = max(_readings(account, context), key=lambda item: item.at, default=None)
        at_least, mismatch = _minimum(written, unrecorded, filled_at, latest)
        still_open = any(row["closed_at"] is None for row in written)
        if not (still_open or at_least or unsettled or unrecorded or mismatch):
            continue
        views.append(
            LostSessionView(
                session_ref=account,
                standing=standing,
                positions_at_least=at_least or None,
                last_reading_at=None if latest is None else latest.at,
                unsettled_openings=unsettled,
                unrecorded_fills=unrecorded,
                reading_mismatch=mismatch,
            )
        )
    return tuple(views)


__all__ = ["Reading", "SessionContext", "Standing", "lost_sessions"]
