"""Lit les lignes critiques du journal d'un service et en fait des incidents (règle v12).

**Toute ligne critique alerte, même si personne ne l'a prévue.** ``KNOWN`` donne une phrase claire aux lignes connues ;
les autres partent avec une phrase générale. Une ligne illisible alerte aussi : on ne sait pas si elle était critique.

- Une ligne répétée ne fait qu'un message. Un cas de plus se compte par position ou par symbole ; par commande pour la
  seule ligne qui finit commande par commande (``by_command``).
- Une ligne de ``URGENT_UNDER_STOP`` devient urgente dès qu'un arrêt d'urgence « tout fermer » est demandé, même après
  elle, et sans attendre qu'elle se répète.
- Une fin ne s'invente pas : « terminé » demande la ligne qui le dit. Le silence se dit « ne se répète plus ».
- Un message de fin rappelle le fait, jamais le geste : sinon « Fermez vos positions » partirait quand tout va bien.
- Aucun champ de la ligne n'entre dans un message ni dans le journal des incidents.
- **Une phrase ne promet rien que le code ne fasse toujours** : ni qu'une fermeture part, ni qu'un stop est en place.

``exit_alert.*`` a son propre lecteur (``exit_alert_reader``)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

from traderia.core.ids import uuid7

from .grouping import Notice
from .incidents import AlertJournal, Event, Incident, Place
from .log_tail import LogTail

QUIET_AFTER: Final = timedelta(hours=1)
"""Sans la ligne, avant « ne se répète plus ». Valeur acceptée par le propriétaire."""
CUT_AFTER: Final = timedelta(minutes=1)
"""Attente d'une ligne sans fin. Valeur acceptée par le propriétaire."""
UNREADABLE: Final = "UNREADABLE"
STARTED: Final = "xm_service.started"
_UNLISTED: Final = "unlisted"
_OTHER_READER: Final = "exit_alert."
_EVENT_NAME: Final = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*")
_CASE_FIELDS: Final = {"position_ticket": "position", "position_tickets": "position", "symbol": "symbol"}
_COMMAND_FIELD: Final = {"command_id": "command"}
_ORDER_FIELD: Final = {"order_ticket": "order"}

_BETWEEN_SENTENCES: Final = re.compile(r"(?<=\.) ")
_ASKS: Final = (
    "Regardez",
    "Fermez",
    "Vérifiez",
    "Posez",
    "Retirez",
    "Redémarrez",
    "Signez",
    "Ne comptez",
    "Une personne",
    "Vous seul",
    "Son numéro",
    "Ne corrigez",
)
"""Les débuts de phrase qui demandent un geste."""

_WRONG_ACCOUNT: Final = "wrong_account"
_OUTCOME: Final = "unproven_outcomes.entries_held"
_NUMBER: Final = "missing_numbers.entries_held"
_NO_LINK: Final = "xm_connection.unproven"
_BARE: Final = "stop_exits.missing"
_BOOK_UNREADABLE: Final = "exit_journal_unreadable"
_BOOK_NOT_READ: Final = "xm_exits.none_can_leave"
_NAME_WHAT_ENDS: Final = frozenset({"emergency_exits.cleared", "resting_orders.cleared", "xm_cancels.cleared"})
"""Ces fins nomment, dans la liste ``ended``, ce qui a cessé : les autres alertes restent en cours."""


@dataclass(frozen=True, slots=True)
class Known:
    text: str
    fact: str = ""  # plusieurs lignes, un même fait : un seul incident. Vide : la ligne est son propre fait
    lasting: bool = False  # le service est arrêté : son silence ne dit rien
    said_by: str = ""  # se tait tant que ce fait-là est ouvert : il la dit déjà
    by_command: bool = False  # sa fin ne parle que d'une commande : les autres restent en cours
    by_order: bool = False  # un fait arrivé une fois pour chaque ordre, sans fin : un autre ordre se dit aussi


_JOURNAL: Final = "Le journal des ordres est abîmé ou incohérent. Aucune entrée ne doit partir avant une vérification."
_NOT_LEFT: Final = (
    "Une fermeture décidée ne part pas pour l'instant. Regardez la position et son stop dans le terminal."
)
_PERHAPS_LEFT: Final = (
    "Le programme ne sait pas si une fermeture est déjà partie : il n'en envoie pas d'autre. Regardez la position."
)
_ACCOUNT: Final = (
    "Le compte ouvert dans le terminal, ou l'un de ses réglages, n'est pas celui attendu. "
    "Le service n'y fait plus rien."
)
_LEASE: Final = "Le service a perdu son droit exclusif sur le compte. Il doit redémarrer."
_ENTRIES: Final = "Le compte n'ouvre plus aucune position"
_LOST_OUTCOME: Final = (
    f"{_ENTRIES} : l'issue d'un ordre reste inconnue. Si c'est une fermeture, la suivante attend sur sa position."
)
_LOST_NUMBER: Final = f"{_ENTRIES} : le numéro d'un ordre exécuté reste introuvable."
_BASE_TOO_LONG: Final = "La base ne permet plus de fermer depuis trop longtemps"
_BOOK_UNWRITTEN: Final = "Le carnet des fermetures n'a pas pu s'écrire. Le service réessaie. Regardez vos positions."
_GATEWAY: Final = "Aucun ordre ne part tant qu'elle reste fermée."
_DISAGREE: Final = "Le journal et le courtier ne s'accordent pas sur l'issue d'un ordre. Vérifiez-le dans le terminal."
_UNSURE_POSITION: Final = "Une position ne se reconnaît pas avec certitude. Vérifiez-la dans le terminal."
_REPORT: Final = "Le compte rendu d'un ordre est incomplet ou contradictoire. Vérifiez l'ordre dans le terminal."
_NOT_WRITTEN: Final = (
    "La réponse du courtier à un ordre d'entrée n'a pas pu être enregistrée. Aucune nouvelle entrée ne part. "
    "Le service réessaie."
)
_STOP_MOVE: Final = (
    "L'issue d'un déplacement de stop n'est pas enregistrée. Vérifiez vos positions et leurs stops dans le terminal."
)
_ORDER_UNSURE: Final = (
    "L'état d'un ordre en attente n'est pas certain : aucune nouvelle annulation ne part pour lui tant que cela dure. "
    "Regardez-le dans le terminal."
)
_CANCEL_NOT_SIGNED: Final = (
    "Une annulation n'a pas pu être signée. L'ordre en attente peut encore s'exécuter. Regardez-le dans le terminal."
)

KNOWN: Final[Mapping[str, Known]] = {
    # le compte et le service
    "account_reads.account_changed": Known(_ACCOUNT, fact=_WRONG_ACCOUNT, lasting=True),
    "xm_connection.account_refused": Known(_ACCOUNT, fact=_WRONG_ACCOUNT, lasting=True),
    "xm_loop.halted": Known(
        "Le service s'est arrêté sur une faute. Il ne ferme plus rien. Regardez vos positions.",
        lasting=True,
        said_by=_WRONG_ACCOUNT,
    ),
    "runtime.unexpected_error": Known("Le programme s'est arrêté sur une erreur imprévue.", lasting=True),
    "loop.account_stopped": Known("Le service a arrêté de gérer le compte après une faute.", lasting=True),
    "xm_loop.entries_locked": Known(
        f"{_ENTRIES} jusqu'au prochain démarrage du service, après une erreur imprévue. Regardez vos positions."
    ),
    "runtime.xm_base_unread": Known("Le service ne démarre pas : sa base ne se lit pas."),
    "runtime.simulation_base_unread": Known("La simulation ne démarre pas : sa base ne se lit pas."),
    "xm_service.start_refused": Known(
        "Le service refuse de démarrer : le programme refusé ne surveille rien et ne ferme rien. Regardez le "
        "terminal : si une position y est ouverte, seul son stop la protège peut-être. La raison est au "
        "journal du service."
    ),
    "xm_service.mandate_before_clock": Known(
        "Le mandat commence avant la première mesure de l'heure : aucune entrée ne partira. Il faut un autre mandat."
    ),
    "connector_lease_call_refused_excluded": Known(_LEASE),
    "simulated_steps.lease_lost": Known("La simulation ne prouve plus son droit exclusif sur le compte."),
    "simulated_session.lock_lost": Known("La séance simulée a perdu son verrou. Elle ne fait plus rien."),
    # l'arrêt d'urgence, les stops et la base
    "emergency_exits.closing": Known(
        "L'arrêt d'urgence demande la fermeture de positions. Vérifiez dans le terminal qu'elles sont fermées."
    ),
    "emergency_exits.stop_unread": Known(
        "L'arrêt d'urgence ne se lit plus en entier : le service ne sait pas s'il doit tout fermer. Regardez vos "
        "positions."
    ),
    "emergency_exits.stop_not_copied": Known(
        "L'arrêt d'urgence n'est pas encore enregistré en base : il ne ferme aucune position. Regardez vos positions."
    ),
    "emergency_exits.not_hedging": Known("L'arrêt d'urgence ne peut pas fermer : le mode du compte ne convient pas."),
    "emergency_exits.close_by_ticket_unproven": Known(
        "L'arrêt d'urgence ne ferme aucune position : la fermeture par numéro n'est pas encore prouvée. "
        "Fermez vous-même vos positions."
    ),
    "kill_switch_copy_conflict": Known("L'arrêt d'urgence est mal recopié. Ne comptez pas sur lui avant vérification."),
    _BARE: Known(
        "Une position du programme est sans stop. Le service demandera sa fermeture dès qu'il en sera sûr. Regardez-la."
    ),
    "stop_exits.closing": Known(
        "Une position est sans stop. Le service demande sa fermeture. Vérifiez dans le terminal qu'elle est fermée.",
        fact=_BARE,
    ),
    "stop_exits.unexplained": Known(
        "Une position sans stop porte la marque du programme, mais aucune entrée connue ne l'explique. Le service ne "
        "la ferme pas. Posez un stop ou fermez-la vous-même."
    ),
    "stop_exits.foreign_missing": Known(
        "Une position qui n'est pas au programme est sans stop. Le service ne la ferme pas. Posez un stop ou fermez-la "
        "vous-même."
    ),
    "stop_exits.wider": Known("Un stop est plus large que le dernier confirmé par le courtier. Regardez la position."),
    "stop_exits.unjudged": Known(
        "Une position est sans stop, et le service ne peut pas savoir s'il doit la fermer. Regardez-la."
    ),
    "base_outage.lasting": Known(
        "La base est coupée : aucune fermeture ne part. Seul le stop du courtier protège vos positions."
    ),
    "base_outage.limit_reached": Known(f"{_BASE_TOO_LONG}. Fermez vous-même vos positions."),
    "base_outage.stop_not_in_place": Known(
        f"{_BASE_TOO_LONG}, et l'arrêt d'urgence n'a pas pu se poser. Fermez vous-même vos positions."
    ),
    # le service XM
    _NO_LINK: Known(
        "Le terminal ne répond plus, ou n'est plus relié au courtier. Aucun ordre ne part, même une fermeture. "
        "Seul le stop du courtier protège vos positions."
    ),
    "xm_prices.lasting": Known("Le service ne lit plus un prix sûr. Aucune entrée ne part sur ce symbole."),
    "xm_pulse.loop_frozen": Known(
        "Le service semble figé depuis deux minutes. Plus aucune fermeture n'est assurée. Regardez vos positions."
    ),
    "xm_pulse.broken": Known("Le signe de vie du service est en panne. Le gardien peut le croire arrêté."),
    "xm_pulse.failing": Known(
        "Le signe de vie du service, ou l'arrêt d'urgence, ne passe plus entre le service et le gardien. Le gardien "
        "peut finir par tout fermer."
    ),
    "xm_snapshots.late": Known(f"L'écran est en retard sur le compte. {_ENTRIES}.", said_by=_NO_LINK),
    "xm_alerts.still_closed": Known(f"{_ENTRIES} : le service n'a pas la preuve que les alertes marchent."),
    "xm_alerts.reader_dead": Known(f"{_ENTRIES} : la lecture des alertes s'est arrêtée. Redémarrez le service."),
    "xm_mandate.unread": Known(
        "Le mandat signé ne se lit plus. Les entrées sont arrêtées, et les fermetures que le mandat demande ne se "
        "décident plus. Regardez vos positions."
    ),
    "position_ceiling.mandate_above": Known(
        f"{_ENTRIES} : le mandat signé en permet plus que le plafond du compte (six au plus, ordres en attente "
        "compris). Ce plafond ne retient aucune fermeture. Signez un mandat qui le respecte."
    ),
    "xm_reading.entries_unread": Known(
        "La liste des entrées signées ne se lit plus. Le service ne sait plus dire si une position sans stop est à "
        "fermer."
    ),
    "xm_reading.orders_unknown": Known(
        "Un ordre que le programme ne connaît pas est sur le compte. Les entrées sont arrêtées. Retirez cet ordre "
        "dans MetaTrader 5."
    ),
    "xm_reading.orders_unread": Known("La liste des ordres en attente reste incomplète. Les entrées sont arrêtées."),
    "undated_price.still": Known("Une fermeture attend : son symbole n'a plus de prix sûr. Regardez la position."),
    # les issues et les numéros
    _OUTCOME: Known(_LOST_OUTCOME),
    "xm_settling.not_reconcilable": Known(_LOST_OUTCOME, fact=_OUTCOME),
    "simulation_settling.command_not_reconcilable": Known(_LOST_OUTCOME, fact=_OUTCOME),
    _NUMBER: Known(_LOST_NUMBER),
    "missing_numbers.not_found": Known(_LOST_NUMBER, fact=_NUMBER),
    "xm_settling.proofs_disagree": Known(_DISAGREE),
    "simulation_settling.proofs_disagree": Known(_DISAGREE),
    "outcome_report.not_written": Known(_NOT_WRITTEN, by_command=True),
    "outcome_report.malformed": Known(_REPORT),
    "outcome_report.number_missing": Known(_REPORT),
    "outcome_report.number_refused": Known(_REPORT),
    "outcome_report.stop_missing": Known(
        "Un ordre du programme, retrouvé chez le courtier, n'a pas de stop. Regardez vos positions maintenant."
    ),
    "stop_move_release.not_in_book": Known(_STOP_MOVE),
    "stop_move_release.not_written": Known(_STOP_MOVE),
    "stop_move_release.position_back": Known(f"Une position crue fermée est revenue. {_ENTRIES}."),
    "stop_move_release.position_unrecognised": Known(_UNSURE_POSITION),
    "stop_move_release.refused": Known(_STOP_MOVE),
    # les journaux
    "command_journal.integrity_broken": Known(_JOURNAL),
    "command_journal.expiry_refused": Known(
        "Une fermeture signée n'est pas partie à temps, et le journal refuse de le noter. Regardez la position."
    ),
    "command_journal.sending_written_not_sent": Known(
        "Un ordre n'est pas parti, mais le journal l'a peut-être noté comme envoyé. Vérifiez-le dans le terminal."
    ),
    "command_journal.write_unconfirmed": Known(
        "L'écriture d'un ordre au journal n'est pas confirmée. Vérifiez-le dans le terminal."
    ),
    "command_journal.exit_expiry_late": Known(
        "Une fermeture signée n'est pas partie à temps, et le service l'a vu en retard. Regardez la position."
    ),
    "runtime.integrity_broken": Known(
        "Les journaux de la base sont abîmés ou incohérents. Aucune entrée ne part avant une vérification."
    ),
    _BOOK_UNREADABLE: Known(
        "Le carnet des fermetures ne se lit pas : le programme n'envoie aucune fermeture ni aucune annulation, même "
        "sous « tout fermer ». Regardez dans le terminal vos positions et vos ordres en attente : fermez ou retirez "
        "vous-même ceux qui doivent l'être."
    ),
    _BOOK_NOT_READ: Known(
        "Le carnet des fermetures n'est toujours pas lu depuis le démarrage du service : aucune fermeture ni aucune "
        "annulation ne part, même sous « tout fermer ». Regardez dans le terminal vos positions et vos ordres en "
        "attente : fermez ou retirez vous-même ceux qui doivent l'être.",
        said_by=_BOOK_UNREADABLE,
    ),
    "exit_journal_line_ignored": Known(
        "Une ligne du carnet des fermetures, arrivée trop tard, a été ignorée. Deux programmes ont pu tourner en même "
        "temps. Vérifiez qu'un seul tourne."
    ),
    "exit_duty_not_written": Known(
        "Une fermeture décidée n'a pas pu s'écrire au carnet. Elle ne part pas pour l'instant. Regardez la position."
    ),
    "exit_duty_not_tracked": Known("Une fermeture demandée par une stratégie n'est pas suivie par le service."),
    "exit_duty_foreign_account": Known(
        "Une fermeture décidée vise un compte que le carnet ne tient pas. Elle ne partira pas. Fermez-la vous-même."
    ),
    "gateway.closed": Known(f"La passerelle d'ordres s'est fermée après une écriture incertaine. {_GATEWAY}"),
    "gateway.command_set_aside": Known(
        "Un ordre resté sans réponse n'a pas pu être noté comme tel. Vérifiez-le dans le terminal."
    ),
    "gateway.rebuild_failed": Known(f"La passerelle d'ordres n'a pas pu se reconstruire. {_GATEWAY}"),
    "order_command_issue_audit_failed": Known("La trace d'une entrée signée n'a pas pu s'écrire. Elle ne part pas."),
    "runtime.entry_outcome_unread": Known("L'issue d'une entrée ne se lit pas en base. Le service réessaie."),
    "runtime.entry_signing_failed": Known("Une entrée n'a pas pu être signée. Elle n'est pas partie."),
    "runtime.entry_proof_not_written": Known(
        "La trace d'une entrée sans suite n'a pas pu s'écrire. Le service réessaie."
    ),
    "runtime.lost_intents_not_recorded": Known("Des entrées abandonnées n'ont pas pu être notées."),
    # les fermetures qui ne partent pas
    "runtime.exit_advice_alert": Known("Une fermeture demande votre attention. Regardez la position dans le terminal."),
    "runtime.exit_command_unread": Known(_PERHAPS_LEFT),
    "runtime.exit_expiry_unwritten": Known(_NOT_LEFT),
    "runtime.exit_journal_write_failed": Known(_BOOK_UNWRITTEN),
    "runtime.exit_signing_failed": Known(_NOT_LEFT),
    "runtime.exit_target_ambiguous": Known(_UNSURE_POSITION),
    "runtime.exit_waits_for_the_stop": Known(
        "Une fermeture demandée par l'arrêt d'urgence ne part pas : cet arrêt est levé, remplacé, illisible ou pas "
        "encore enregistré. Regardez la position."
    ),
    "management_command_book_failed": Known(
        "Une fermeture est signée, mais sa note au carnet a échoué. Vérifiez la position dans le terminal."
    ),
    "management_command_previous_unreadable": Known(_PERHAPS_LEFT),
    "management_command_record_damaged": Known(
        "Une ancienne fermeture a changé ou ne se lit plus dans la base. Le programme n'ouvre plus de position, et une "
        "fermeture peut attendre. Regardez vos positions et leurs stops."
    ),
    "damaged_close.position_held": Known(
        "Le programme ne peut plus fermer une position ouverte : une demande de fermeture, peut-être la sienne, est "
        "abîmée dans la base, et XM n'en donne pas l'issue. Regardez son stop. Vous seul pouvez la fermer, dans "
        "MetaTrader 5, onglet « Trade ». Son numéro est au journal du service. Ne corrigez rien dans la base."
    ),
    "management_command_signing_failed": Known(_NOT_LEFT),
    "management_command_ticket_of_another_position": Known(_UNSURE_POSITION),
    "exit_position_unrecognised": Known(_UNSURE_POSITION),
    "exit_positions_account_mismatch": Known("Des positions lues viennent d'un autre compte."),
    "xm_exits.not_decided": Known(
        "Le programme ne décide plus toutes les fermetures sur ce compte depuis plus d'une minute. Regardez vos "
        "positions et leurs stops."
    ),
    "xm_exits.not_sent": Known("Une fermeture n'a pas abouti à cause d'une erreur. Regardez la position."),
    "xm_exits.end_not_written": Known(_BOOK_UNWRITTEN),
    "xm_sending.interrupted": Known("L'envoi d'un ordre a été interrompu. Son issue reste à vérifier."),
    "simulated_steps.sending_interrupted": Known("L'envoi d'un ordre simulé a été interrompu."),
    # les annulations
    "resting_orders.foreign": Known(
        "Un arrêt est demandé, mais un ordre en attente n'est pas au programme, qui ne l'annule pas. Regardez-le dans "
        "le terminal."
    ),
    "resting_orders.uncertain": Known(_ORDER_UNSURE),
    "xm_cancels.uncertain": Known(_ORDER_UNSURE, fact="resting_orders.uncertain"),
    "xm_cancels.advice_alert": Known(
        "Une annulation déjà signée n'a pas abouti, ou son issue reste inconnue. L'ordre en attente peut encore "
        "s'exécuter. Regardez-le dans le terminal."
    ),
    "xm_cancels.no_room": Known(
        "Une annulation attend : aucune place d'envoi n'est libre pour l'instant. L'ordre en attente peut encore "
        "s'exécuter. Regardez-le dans le terminal."
    ),
    "xm_cancels.waits_for_the_stop": Known(
        "Une annulation voulue par l'arrêt d'urgence ne part pas : le programme ne peut pas confirmer cet arrêt. "
        "L'ordre en attente peut encore s'exécuter. Regardez-le dans le terminal."
    ),
    "xm_cancels.orders_unread": Known(
        "La liste des ordres en attente ne se relit pas en entier avant une annulation. "
        "Un ordre peut encore s'exécuter. Regardez vos ordres dans le terminal."
    ),
    "xm_cancels.not_signed": Known(_CANCEL_NOT_SIGNED),
    "xm_cancels.signing_failed": Known(_CANCEL_NOT_SIGNED),
    "xm_cancels.history_unread": Known(
        "L'historique du compte n'a pas été lu : le programme ne sait pas ce qu'est devenu un ordre qui ne figure plus "
        "dans sa liste. Regardez vos positions et vos ordres dans le terminal."
    ),
    "xm_cancels.fate_unproven": Known(
        "Un ordre en attente ne figure plus dans la liste du programme, qui ne sait pas s'il s'est exécuté. "
        "Regardez vos positions et vos ordres dans le terminal."
    ),
    "xm_cancels.order_filled": Known(
        "Après une demande d'arrêt ou une annulation, le programme constate qu'un ordre en attente s'est exécuté, en "
        "tout ou en partie. Regardez vos positions.",
        by_order=True,
    ),
    # les mandats
    "mandate_exits.foreign_position": Known(
        "Une position du compte n'a pas été ouverte par le programme. Il ne lui applique pas les règles du mandat."
    ),
    "mandate_exits.no_mandate": Known(
        "Le programme ne trouve pas de mandat unique et lisible pour ses positions. Les fermetures que le mandat "
        "demande ne se décident plus. Regardez vos positions."
    ),
    "mandate_exits.holding_unknown": Known(
        "Le service ne sait pas depuis quand une position est ouverte. Il ne la fermera pas à la durée fixée par le "
        "mandat."
    ),
    # l'heure
    "clock_memory.unreadable": Known("La mémoire de l'heure du serveur ne se lit pas."),
    "clock_memory.contradicted": Known("La mémoire de l'heure du serveur se contredit. Une personne doit la vérifier."),
    "clock_memory.not_written": Known("L'heure mesurée du serveur n'a pas pu être gardée."),
    "clock_watch.clock_stepped_back": Known("L'heure du poste a reculé. Les fermetures concernées deviennent dues."),
    # la simulation
    "simulated_session.end_not_constated": Known("Une séance simulée précédente s'est finie sans être constatée."),
    "simulated_session.stop_not_recorded": Known("La demande d'arrêt de la séance simulée n'a pas pu s'écrire."),
    "simulation_lock.unreadable": Known("Le verrou de la simulation ne se lit pas."),
}
"""Les lignes connues. En ajouter une demande sa phrase, et sa fin si elle en a une."""

URGENT: Final[frozenset[str]] = frozenset(
    {
        "account_reads.account_changed",
        "xm_connection.account_refused",
        "xm_loop.halted",
        "xm_service.start_refused",
        "runtime.unexpected_error",
        "kill_switch_copy_conflict",
        "command_journal.integrity_broken",
        "emergency_exits.closing",
        "emergency_exits.stop_unread",
        "emergency_exits.stop_not_copied",
        "emergency_exits.not_hedging",
        "emergency_exits.close_by_ticket_unproven",
        _BARE,
        "stop_exits.closing",
        "stop_exits.unexplained",
        "stop_exits.foreign_missing",
        "stop_exits.unjudged",
        "damaged_close.position_held",
        "base_outage.limit_reached",
        "base_outage.stop_not_in_place",
        _BOOK_UNREADABLE,
        _BOOK_NOT_READ,
        "xm_exits.not_decided",
        _NO_LINK,
        "xm_pulse.failing",
        "xm_pulse.loop_frozen",
        "xm_pulse.broken",
    }
)
"""Liste fermée : ce qui part seul et tout de suite. Trop longue, elle ne voudrait plus rien dire."""

URGENT_UNDER_STOP: Final[frozenset[str]] = frozenset({"xm_reading.orders_unknown"})
"""Urgent seulement si un arrêt d'urgence est demandé : l'ordre inconnu peut encore ouvrir une position."""

ENDS: Final[Mapping[str, tuple[str, ...]]] = {
    "base_outage.ended": ("base_outage.lasting", "base_outage.limit_reached", "base_outage.stop_not_in_place"),
    "emergency_exits.cleared": (
        "emergency_exits.stop_unread",
        "emergency_exits.stop_not_copied",
        "emergency_exits.not_hedging",
        "emergency_exits.close_by_ticket_unproven",
    ),
    "stop_exits.cleared": (
        _BARE,
        "stop_exits.unexplained",
        "stop_exits.foreign_missing",
        "stop_exits.wider",
        "stop_exits.unjudged",
    ),
    "stop_exits.judged_again": ("stop_exits.unjudged",),
    "resting_orders.cleared": ("resting_orders.foreign", "resting_orders.uncertain"),
    "xm_cancels.cleared": (
        "resting_orders.uncertain",
        "xm_cancels.advice_alert",
        "xm_cancels.no_room",
        "xm_cancels.waits_for_the_stop",
        "xm_cancels.orders_unread",
        "xm_cancels.not_signed",
        "xm_cancels.signing_failed",
        "xm_cancels.history_unread",
        "xm_cancels.fate_unproven",
    ),
    "management_command_record_restored": ("management_command_record_damaged",),
    "damaged_close.position_free": ("damaged_close.position_held",),
    "kill_switch_copy_agreed": ("kill_switch_copy_conflict",),
    "mandate_exits.cleared": (
        "mandate_exits.foreign_position",
        "mandate_exits.no_mandate",
        "mandate_exits.holding_unknown",
    ),
    "xm_connection.proven_again": (_NO_LINK,),
    "xm_prices.back": ("xm_prices.lasting",),
    "xm_pulse.loop_back": ("xm_pulse.loop_frozen",),
    "xm_pulse.whole_again": ("xm_pulse.broken",),
    "xm_pulse.signs_back": ("xm_pulse.failing",),
    "xm_snapshots.written_again": ("xm_snapshots.late",),
    "xm_alerts.proven": ("xm_alerts.still_closed",),
    "xm_mandate.read_again": ("xm_mandate.unread",),
    "position_ceiling.mandate_within": ("position_ceiling.mandate_above",),
    "xm_reading.entries_read_again": ("xm_reading.entries_unread",),
    "xm_reading.orders_read_again": ("xm_reading.orders_unknown", "xm_reading.orders_unread"),
    "undated_price.alive": ("undated_price.still",),
    "exit_journal_rebuilt": (_BOOK_UNREADABLE, _BOOK_NOT_READ),
    "xm_exits.can_leave_again": (_BOOK_NOT_READ,),
    "xm_exits.end_written_again": ("xm_exits.end_not_written",),
    "xm_exits.decided_again": ("xm_exits.not_decided",),
    "outcome_report.written_at_last": ("outcome_report.not_written",),
    "xm_settling.settled": ("xm_settling.proofs_disagree",),
    "clock_memory.written_again": ("clock_memory.not_written",),
    "unproven_outcomes.over": (_OUTCOME,),
    "missing_numbers.over": (_NUMBER,),
    STARTED: ("xm_service.start_refused",),  # le démarrage est accepté ; il ne prouve rien du mandat, relu ensuite
}

_GENERAL: Final = "Le service signale un problème grave qui n'a pas encore sa phrase. Regardez son journal."
_UNREADABLE_TEXT: Final = "Le journal du service contient une ligne illisible ou coupée. Le service a pu s'arrêter."
_ONGOING: Final = frozenset({Event.OPENED, Event.TO_CHECK})


class CriticalLines:
    """Un journal de service, un compte. ``read`` rend les phrases nouvelles, déjà écrites au journal des incidents.
    Il lève ``OSError`` si le journal du service ne se lit pas.

    ``stop_asked`` : un arrêt d'urgence « tout fermer » est-il demandé ? Dans le doute, ``True``. Sans valeur par
    défaut : chaque composition doit le dire."""

    def __init__(
        self,
        path: Path,
        *,
        account_ref: str,
        monotonic: Callable[[], float],
        journal: AlertJournal,
        stop_asked: Callable[[], bool],
        quiet_after: timedelta = QUIET_AFTER,
        cut_after: timedelta = CUT_AFTER,
    ) -> None:
        self._ref, self._monotonic, self._journal = account_ref, monotonic, journal
        self._stop_asked = stop_asked
        self._quiet, self._cut = quiet_after, cut_after
        self._tail = LogTail(path, journal.place)
        self._new: list[Notice] = []
        self._seen = {one.incident_id: monotonic() for one in self.open()}
        self._unfinished: tuple[int, int, float] | None = None  # début, longueur, depuis quand elle ne grandit plus
        self._told_unfinished: int | None = None

    def open(self) -> tuple[Incident, ...]:
        """Les incidents en cours, « à revérifier » compris."""
        return tuple(one for one in self._mine() if one.state in _ONGOING)

    def read(self) -> list[Notice]:
        self._new = []
        for line in self._tail.lines():
            self._line(line.data, line.place)
        self._watch_unfinished()
        self._watch_stop()
        self._watch_silence()
        return self._new

    # --- une ligne ----------------------------------------------------------------------------------------------------

    def _line(self, data: bytes, place: Place) -> None:
        fields = _parsed(data)
        if fields is None:
            return
        if not fields:
            self._raise(UNREADABLE, None, {}, place)
            return
        account = fields.get("account_ref")
        if isinstance(account, str) and account != self._ref:
            return
        event, level = fields["event"], fields["level"].lower()
        if event.startswith(_OTHER_READER):
            return
        known = KNOWN.get(event)
        if event in ENDS:
            self._end(event, fields, place)
        elif known is None:
            if level == "critical":
                self._raise(_unlisted(event), None, fields, place)
        elif level == "critical" or self._ongoing(known.fact or event) is not None:
            if known.said_by and (said := self._ongoing(known.said_by)) is not None:
                self._seen[said.incident_id] = self._monotonic()
                return
            self._raise(known.fact or event, event, fields, place)

    def _raise(self, kind: str, event: str | None, fields: Mapping[str, Any], place: Place) -> None:
        now, current = self._monotonic(), self._ongoing(kind)
        if current is None:
            incident_id = str(uuid7())
            counted, urgent = _cases(incident_id, kind, fields), self._urgent(event)
            text = _sentence(kind, event) + _count(len(counted))
            notice = Notice(kind=kind, text=_headed(text, urgent), urgent=urgent)
            line = UNREADABLE if kind == UNREADABLE else event
            self._journal.open(notice, incident_id=incident_id, line=line, counted=counted, place=place)
            self._seen[incident_id] = now
            self._new.append(notice)
            return
        self._seen[current.incident_id] = now
        counted = current.counted | _cases(current.incident_id, kind, fields)
        most = max(current.most, len(counted))
        sentence = _sentence(kind, current.line)
        if current.state is Event.TO_CHECK:
            text = f"C'est toujours là après le redémarrage du service : {sentence}{_count(len(counted))}"
            self._change([current], Event.OPENED, text, place, counted=counted, most=most)
        elif len(counted) > current.most:
            text = f"Cela s'étend : {sentence}{_count(len(counted))}"
            self._change([current], Event.UPDATED, text, place, counted=counted, most=most)
        elif counted != current.counted:
            self._change([current], Event.UPDATED, None, place, counted=counted)

    def _end(self, event: str, fields: Mapping[str, Any], place: Place) -> None:
        over: list[Incident] = []
        for kind in ENDS[event]:
            if event in _NAME_WHAT_ENDS and kind not in _ended(fields):
                continue
            incident = self._latest(kind)
            if incident is None or incident.state is Event.CLOSED:
                continue
            told = _cases(incident.incident_id, kind, fields)
            left = incident.counted - told
            if left and left != incident.counted:  # une position ou un symbole sur plusieurs
                self._change([incident], Event.UPDATED, None, place, counted=left)
            elif not left or not told:
                over.append(incident)
        if over:
            text = "C'est terminé : " + " ".join(dict.fromkeys(_fact(one.kind, one.line) for one in over))
            self._change(over, Event.CLOSED, text, place)
        if event == STARTED and (still := self.open()):
            for one in still:
                self._seen[one.incident_id] = self._monotonic()
            names = " ".join(dict.fromkeys(_fact(one.kind, one.line) for one in still))
            text = f"Le service a redémarré. Reste à revérifier : {names} Regardez le terminal."
            self._change(still, Event.TO_CHECK, text, place)

    def _urgent(self, event: str | None) -> bool:
        return event in URGENT or (event in URGENT_UNDER_STOP and self._stop_asked())

    def _watch_stop(self) -> None:
        """L'arrêt vient parfois après la ligne : l'incident devient urgent tout de suite, une seule fois."""
        late = [one for one in self.open() if one.line in URGENT_UNDER_STOP and not one.urgent]
        if not late or not self._stop_asked():
            return
        for one in late:
            text = f"Un arrêt d'urgence est demandé, et ce problème n'est pas terminé : {_sentence(one.kind, one.line)}"
            self._change([one], Event.UPDATED, text, self._tail.here(), urgent=True)

    # --- ce que dit le temps ------------------------------------------------------------------------------------------

    def _watch_unfinished(self) -> None:
        """Une dernière ligne sans fin : le service l'écrit encore, ou il est mort en l'écrivant."""
        start, size, now = self._tail.offset, len(self._tail.unfinished), self._monotonic()
        if size == 0:
            self._unfinished = None
            return
        if self._unfinished is None or self._unfinished[:2] != (start, size):
            self._unfinished = (start, size, now)
        place = self._tail.here()
        if now - self._unfinished[2] >= self._cut.total_seconds() and self._told_unfinished != start and place:
            self._told_unfinished = start
            self._raise(UNREADABLE, None, {}, place)

    def _watch_silence(self) -> None:
        now, minutes = self._monotonic(), int(self._quiet.total_seconds()) // 60
        for one in self.open():
            known = KNOWN.get(one.line or "")
            if one.state is Event.OPENED and known is not None and known.lasting:
                continue
            if now - self._seen.setdefault(one.incident_id, now) >= self._quiet.total_seconds():
                text = (
                    f"Cette alerte ne se répète plus depuis {minutes} minutes. Rien ne prouve que le problème a "
                    f"disparu : {_sentence(one.kind, one.line)}"
                )
                self._change([one], Event.QUIET, text, self._tail.here())

    # --- communs ------------------------------------------------------------------------------------------------------

    def _change(
        self, incidents: Iterable[Incident], event: Event, text: str | None, place: Place | None, **fields: Any
    ) -> None:
        listed = list(incidents)
        urgent = bool(fields.get("urgent")) or any(one.urgent for one in listed)
        headed = None if text is None else _headed(text, urgent and event is Event.UPDATED)
        self._journal.change(listed, event, headed, place=place, **fields)
        if headed is not None:
            self._new.append(Notice(kind=listed[0].kind, text=headed, urgent=urgent))

    def _mine(self) -> list[Incident]:
        return [one for one in self._journal.incidents() if one.line is not None or one.kind.startswith(_UNLISTED)]

    def _ongoing(self, kind: str) -> Incident | None:
        return next((one for one in reversed(self.open()) if one.kind == kind), None)

    def _latest(self, kind: str) -> Incident | None:
        return next((one for one in reversed(self._mine()) if one.kind == kind), None)


def _parsed(data: bytes) -> dict[str, Any] | None:
    """Les champs d'une ligne ; un dictionnaire vide si elle est illisible ; ``None`` pour un texte ordinaire."""
    try:
        found = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        return {}
    except (ValueError, RecursionError):
        return {} if data.lstrip().startswith(b"{") or b"critical" in data.lower() else None
    if not isinstance(found, dict):
        return {} if b"critical" in data.lower() else None
    if not isinstance(found.get("event"), str) or not isinstance(found.get("level"), str):
        return {}
    return found


def _ended(fields: Mapping[str, Any]) -> list[object]:
    """Les alertes que la ligne dit finies ; aucune si elle ne les nomme pas : rien ne se devine."""
    named = fields.get("ended")
    return named if isinstance(named, list) else []


def _unlisted(event: str) -> str:
    """Distingue deux lignes inconnues sans jamais recopier leur nom."""
    if _EVENT_NAME.fullmatch(event) is None:
        return f"{_UNLISTED}:unnamed"
    return f"{_UNLISTED}:{hashlib.sha256(event.encode()).hexdigest()[:16]}"


def _cases(incident_id: str, kind: str, fields: Mapping[str, Any]) -> frozenset[str]:
    """Empreintes des positions, symboles, commandes ou ordres de la ligne, salées par l'incident : rien n'est nommé."""
    known, names = KNOWN.get(kind), _CASE_FIELDS
    if known is not None and known.by_command:
        names = _COMMAND_FIELD
    elif known is not None and known.by_order:
        names = _ORDER_FIELD
    found: set[str] = set()
    for name, what in names.items():
        value = fields.get(name)
        for one in value if isinstance(value, list) else [value]:
            if one is not None:
                found.add(hashlib.sha256(f"{incident_id}:{what}:{one}".encode()).hexdigest()[:16])
    return frozenset(found)


def _sentence(kind: str, line: str | None) -> str:
    if kind == UNREADABLE:
        return _UNREADABLE_TEXT
    known = KNOWN.get(line or "")
    return _GENERAL if known is None else known.text


def _fact(kind: str, line: str | None) -> str:
    """La phrase sans ce qu'elle demande de faire : « terminé » ne doit jamais faire fermer une position."""
    return " ".join(one for one in _BETWEEN_SENTENCES.split(_sentence(kind, line)) if not one.startswith(_ASKS))


def _count(cases: int) -> str:
    return f" ({cases} cas)" if cases > 1 else ""


def _headed(text: str, urgent: bool) -> str:
    return f"{'ALERTE – ' if urgent else ''}Trader IA – {text}"


__all__ = [
    "CUT_AFTER",
    "ENDS",
    "KNOWN",
    "QUIET_AFTER",
    "STARTED",
    "UNREADABLE",
    "URGENT",
    "URGENT_UNDER_STOP",
    "CriticalLines",
    "Known",
    "Notice",
]
