"""Exécution simulée de bout en bout dans les bancs, et sa trace conservée (``tests/fixtures/end_to_end``).

La trace gardée est une preuve ``SIMULATED`` : ces tests la refont et exigent les mêmes octets. Elle montre une entrée
acceptée jusqu'à sa sortie, des refus, et une issue inconnue réconciliée sans aucun renvoi. Elle dit, dans sa première
ligne, tout ce que le banc remplace.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest

from tests.end_to_end_trace_support import FOLDER, SUMMARY, TRACE, EndToEnd, summary, to_jsonl
from tests.factories import HMAC_KEY, HMAC_KEY_ID
from tests.fake_broker_support import LOGIN, SERVER
from traderia.core.contracts.enums import CommandStatus

pytestmark = pytest.mark.unit

S = CommandStatus
Event = dict[str, Any]


@pytest.fixture(scope="module")
def run() -> EndToEnd:
    return EndToEnd().run()


def of(run: EndToEnd, kind: str, ref: str | None = None) -> list[Event]:
    return [e for e in run.events if e["evenement"] == kind and (ref is None or e.get("commande") == ref)]


def states(run: EndToEnd, ref: str) -> list[str]:
    return [e["etat"] for e in of(run, "etat_commande", ref)]


# --- ce que la trace annonce ------------------------------------------------------------------------------------------


def test_the_first_line_says_it_is_simulated_and_what_the_bench_replaces(run: EndToEnd) -> None:
    head = run.events[0]
    assert (head["evenement"], head["data_origin"]) == ("entete", "SIMULATED")
    assert "ni une mesure XM, ni une qualification" in head["avertissement"]
    replaced = {item["fait"] for item in head["remplace"]}
    assert replaced >= {
        "statut de la stratégie",
        "horizon enregistré",
        "mandat",
        "clé de signature des commandes",
        "intégrité",
        "calendrier",
        "mesures de coût et de spread",
        "arrêt d'urgence",
        "gardien",
        "journal des commandes",
        "registre du mandat",
        "courtier et prix",
        "sortie signée",
    }
    assert all(item["par"].strip() for item in head["remplace"])
    (status,) = [item["par"] for item in head["remplace"] if item["fait"] == "statut de la stratégie"]
    assert status.startswith("statut fourni par le banc, aucune admission")


def test_the_trace_names_no_login_no_server_and_no_key(run: EndToEnd) -> None:
    text = to_jsonl(run.events) + summary(run.events)
    for hidden in (str(LOGIN), SERVER, HMAC_KEY_ID, HMAC_KEY.decode()):
        assert hidden not in text


# --- une entrée acceptée jusqu'à sa sortie ----------------------------------------------------------------------------


def test_an_accepted_entry_is_followed_to_its_signed_close(run: EndToEnd) -> None:
    (close,) = of(run, "fermeture_signee")
    entry, position = close["ferme"], close["position"]
    (signed,) = of(run, "entree_signee", entry)
    intent = signed["intention"]
    (risk,) = [e for e in run.events if e["evenement"] == "decision_risque" and e["intention"] == intent]
    (compliance,) = [e for e in run.events if e["evenement"] == "decision_conformite" and e["intention"] == intent]
    assert (risk["regles_refusees"], compliance["regles_refusees"]) == ([], [])
    assert states(run, entry) == states(run, close["commande"]) == [S.PENDING, S.SENDING, S.FILLED]
    moves = [e for e in of(run, "transaction") if e["position"] == position]
    assert [(e["sens_position"], e["commande"]) for e in moves] == [("ENTREE", entry), ("SORTIE", close["commande"])]
    order = [risk["n"], compliance["n"], signed["n"], moves[0]["n"], close["n"], moves[1]["n"]]
    assert order == sorted(order)
    assert close["volume"] == moves[0]["volume"] == moves[1]["volume"]  # ni reste, ni position inverse


def test_a_position_also_ends_at_the_stop_or_target_of_the_server(run: EndToEnd) -> None:
    ends = Counter(e["motif"] for e in of(run, "transaction") if e["sens_position"] == "SORTIE")
    assert ends["STOP"] and ends["OBJECTIF"]


# --- refus ------------------------------------------------------------------------------------------------------------


def test_what_an_engine_refuses_is_never_signed(run: EndToEnd) -> None:
    refused = {e["intention"] for e in of(run, "refus_moteur")}
    assert refused
    assert not refused & {e["intention"] for e in of(run, "entree_signee")}
    assert all(e["regles_refusees"] for e in of(run, "refus_moteur"))


def test_a_silent_guardian_cancels_a_signed_entry_before_any_send(run: EndToEnd) -> None:
    (silent,) = [e for e in of(run, "incident") if e["nature"] == "gardien muet"]
    ref = silent["commande"]
    assert states(run, ref) == [S.PENDING, S.CANCELLED]
    assert "gardien silencieux" in of(run, "etat_commande", ref)[-1]["motif"]
    assert of(run, "ordre_transmis", ref) == of(run, "transaction", ref) == []


# --- issue inconnue ---------------------------------------------------------------------------------------------------


def test_an_unknown_outcome_blocks_the_entries_then_is_reconciled_and_never_sent_again(run: EndToEnd) -> None:
    (lost,) = [e for e in of(run, "incident") if e["nature"] == "réponse perdue"]
    ref = lost["commande"]
    assert states(run, ref) == [S.PENDING, S.SENDING, S.UNKNOWN, S.FILLED]
    assert len(of(run, "ordre_transmis", ref)) == 1
    (blocked,) = of(run, "jugement_impossible")
    (settled,) = of(run, "reconciliation", ref)
    unknown, filled = of(run, "etat_commande", ref)[-2:]
    order = [unknown["n"], blocked["n"], settled["n"], filled["n"]]
    assert order == sorted(order)
    assert blocked["cause"] == "ENTRY_UNSETTLED"
    between = [e for e in run.events if unknown["n"] < e["n"] < filled["n"]]
    assert not [e for e in between if e["evenement"] in {"entree_signee", "ordre_transmis"}]


# --- ce qui vaut pour toute la trace ----------------------------------------------------------------------------------


def test_every_order_sent_carries_one_signed_command_and_no_command_is_sent_twice(run: EndToEnd) -> None:
    sent = [e["commande"] for e in of(run, "ordre_transmis")]
    signed = {e["commande"] for e in (*of(run, "entree_signee"), *of(run, "fermeture_signee"))}
    assert len(sent) == len(set(sent)) == run.path.broker.send_count
    assert set(sent) <= signed


def test_nothing_is_left_uncertain_nor_open_at_the_end(run: EndToEnd) -> None:
    last = {e["commande"]: e["etat"] for e in of(run, "etat_commande")}
    assert not set(last.values()) & {S.PENDING, S.SENDING, S.UNKNOWN}
    end = run.events[-1]
    assert end["evenement"] == "fin"
    assert end["positions_ouvertes"] == len(run.path.broker.positions())
    assert end["ordres_transmis"] == run.path.broker.send_count


def test_the_lines_are_numbered_and_dated_in_order(run: EndToEnd) -> None:
    assert [e["n"] for e in run.events] == list(range(1, len(run.events) + 1))
    assert [e["heure"] for e in run.events] == sorted(e["heure"] for e in run.events)


# --- la trace conservée -----------------------------------------------------------------------------------------------


def test_the_kept_trace_is_the_one_the_bench_gives_today(run: EndToEnd) -> None:
    assert (FOLDER / TRACE).read_bytes() == to_jsonl(run.events).encode("utf-8")
    assert (FOLDER / SUMMARY).read_bytes() == summary(run.events).encode("utf-8")


def test_two_runs_give_the_same_bytes(run: EndToEnd) -> None:
    assert to_jsonl(EndToEnd().run().events) == to_jsonl(run.events)


def test_the_trace_reads_back_line_by_line(run: EndToEnd) -> None:
    assert [json.loads(line) for line in to_jsonl(run.events).splitlines()] == run.events
