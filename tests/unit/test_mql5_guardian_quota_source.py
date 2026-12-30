"""Analyse de la source du quota de la variante S (T4 v2 § 3, note v2 E8, addendum 2).

Ces tests lisent le texte MQL5 ; ils ne le compilent ni ne l'exécutent. Ils vérifient que la règle pure
``QuotaRule.mqh`` reste pure, que ses constantes sont celles du modèle Python et de l'Expert Advisor, et que les cas
de ``GuardianSelfTest.mq5`` attendent ce que la forme Python rend.
"""

from __future__ import annotations

import math
import re

import pytest

from tests.guardian_quota_support import (
    CLOCK_TOLERANCE_S,
    JOURNAL_FIELDS,
    QUOTA_EVENTS,
    QUOTA_REASONS,
    QUOTA_WINDOW_MS,
    REJUVENATE_MS,
    RESTARTS_ALERT,
    RESTARTS_WINDOW_S,
    TRADES_BURST,
    TRADES_PER_MINUTE,
    TRADES_PER_SECOND,
    Bucket,
    QuotaStart,
    boot_s,
    quota_start,
    quota_take,
)
from tests.unit.test_mql5_guardian_source import EXPERT, PROTOCOL, QUOTA_RULE, SELF_TEST, SOURCES, code, function
from traderia.core.contracts import GuardianEvent

pytestmark = pytest.mark.unit


def defines(path_text: str) -> dict[str, str]:
    return dict(re.findall(r"#define (\w+) ([\w.]+)", path_text))


def longs(text: str) -> tuple[int, ...]:
    return tuple(int(v) for v in text.split(",")) if text else ()


def flag(text: str) -> bool:
    assert text in ("true", "false"), text
    return text == "true"


def python_quota_case(arguments: list[str]) -> str:
    present, readable, same, version, alive_tick, alive_utc, now_tick, now_utc = arguments[:8]
    intents, intents_utc, starts_utc, starts_tick = (a.strip('"') for a in arguments[8:])
    decision, window, reason = quota_start(
        present=flag(present),
        readable=flag(readable),
        same_account=flag(same),
        version_ok=flag(version),
        alive_tick_ms=int(alive_tick),
        alive_utc_s=int(alive_utc),
        now_tick_ms=int(now_tick),
        now_utc_s=int(now_utc),
        intent_tick_ms=longs(intents),
        intent_utc_s=longs(intents_utc),
        start_utc_s=longs(starts_utc),
        start_tick_ms=longs(starts_tick),
    )
    if decision is QuotaStart.BLACKOUT:
        return reason if len(window) == TRADES_PER_MINUTE else "BAD_BLACKOUT_WINDOW"
    return "RESUMED:" + ",".join(str(t) for t in window)


def python_take_case(arguments: list[str]) -> str:
    tokens, tick, window, now = arguments
    bucket = Bucket(tokens=float(tokens), tokens_tick=int(tick), window=list(longs(window.strip('"'))))
    taken = quota_take(int(now), bucket)
    left = math.floor(bucket.tokens * 1000.0)
    return f"{'TAKEN' if taken else 'REFUSED'}:{left}:" + ",".join(str(t) for t in bucket.window)


# --- la règle pure ---------------------------------------------------------------------------------------------------


def test_the_quota_rule_is_pure() -> None:
    forbidden = (
        r"\bFile\w*\(|GetTickCount\w*|TimeCurrent|TimeLocal|TimeGMT|TimeTradeServer|\bPrint\w*\(|\bComment\(|\bAlert\("
        r"|OrderSend|GlobalVariable\w*|MQLInfo\w*|AccountInfo\w*|Position\w+\(|Order\w+\("
    )
    assert re.findall(forbidden, code(QUOTA_RULE)) == []


def test_the_quota_constants_are_those_of_the_model_and_of_the_expert() -> None:
    rule, expert = defines(code(QUOTA_RULE)), defines(code(EXPERT))
    assert int(rule["QUOTA_WINDOW_MS"]) == QUOTA_WINDOW_MS
    assert int(rule["QUOTA_PER_MINUTE"]) == TRADES_PER_MINUTE == int(expert["TRADES_PER_MINUTE"])
    assert float(rule["QUOTA_PER_SECOND"]) == TRADES_PER_SECOND == float(expert["TRADES_PER_SECOND"])
    assert int(rule["QUOTA_BURST"]) == TRADES_BURST == int(expert["TRADES_BURST"])
    assert int(rule["CLOCK_TOLERANCE_S"]) == CLOCK_TOLERANCE_S
    assert int(rule["REJUVENATE_MS"]) == REJUVENATE_MS == CLOCK_TOLERANCE_S * 1000
    assert int(rule["RESTARTS_ALERT"]) == RESTARTS_ALERT
    assert int(rule["RESTARTS_WINDOW_S"]) == RESTARTS_WINDOW_S


def test_the_quota_rule_names_exactly_the_six_closed_reasons() -> None:
    assert set(re.findall(r'reason="(\w+)"', code(QUOTA_RULE))) == set(QUOTA_REASONS)
    enums = dict(re.findall(r"enum (\w+)\s*\{([^}]*)\}", code(QUOTA_RULE)))
    assert re.findall(r"\w+", enums["QUOTA_START"]) == [s.value for s in QuotaStart]


def test_no_symbol_of_the_bounded_blackout_remains() -> None:
    """B(1) n'est pas retenue : aucune fermeture ni aucun passe-droit pendant le blocage."""
    for path in SOURCES:
        assert re.findall(r"BLACKOUT_EXITS_K|QuotaBlackoutBudget|QuotaTakeBlackoutExit", code(path)) == [], path.name


# --- l'auto-test ------------------------------------------------------------------------------------------------------


def calls(name: str) -> list[tuple[str, list[str], str]]:
    """``Check(<négation>name(arguments)==<attendu>`` ou ``Check(<négation>name(arguments),`` dans l'auto-test."""
    source = code(SELF_TEST)
    found = []
    for match in re.finditer(rf"Check\((!?){name}\(([^()]*)\)\s*(?:==\s*\"([^\"]*)\")?\s*,", source):
        arguments = [a.strip() for a in re.findall(r'"[^"]*"|[^,]+', match[2])]
        found.append((match[1], arguments, match[3] if match[3] is not None else ""))
    return found


def test_the_quota_rule_refuses_paired_arrays_of_unequal_length() -> None:
    """Un journal dont les tableaux appariés diffèrent en longueur est illisible, jamais tronqué."""
    start = code(QUOTA_RULE)[code(QUOTA_RULE).index("QUOTA_START QuotaStart(") :]
    assert "ArraySize(intent_tick_ms)!=ArraySize(intent_utc_s)" in start
    assert "ArraySize(start_utc_s)!=ArraySize(start_tick_ms)" in start


def test_the_self_test_start_cases_agree_with_the_python_rule() -> None:
    cases = calls("QuotaCase")
    assert len(cases) >= 14
    unequal = 0
    for _, arguments, expected in cases:
        assert len(arguments) == 12, arguments
        assert python_quota_case(arguments) == expected, arguments
        tick, utc, start_utc, start_tick = (longs(a.strip('"')) for a in arguments[8:])
        unequal += len(tick) != len(utc) or len(start_utc) != len(start_tick)
    assert unequal >= 2  # intentions et départs, chacun au moins une fois
    outcomes = {expected.split(":", 1)[0] for _, _, expected in cases}
    assert outcomes == set(QUOTA_REASONS) | {"RESUMED"}


def test_the_self_test_take_cases_agree_with_the_python_rule() -> None:
    cases = calls("QuotaTakeCase")
    assert len(cases) >= 5
    for _, arguments, expected in cases:
        assert python_take_case(arguments) == expected, arguments
    assert {expected.split(":", 1)[0] for _, _, expected in cases} == {"TAKEN", "REFUSED"}


def test_the_self_test_clock_step_cases_agree_with_the_python_rule() -> None:
    cases = calls("QuotaClockStepped")
    assert {negated for negated, _, _ in cases} == {"", "!"}
    for negated, arguments, _ in cases:
        before_tick, before_utc, now_tick, now_utc = (int(a) for a in arguments)
        stepped = abs(boot_s(now_tick, now_utc) - boot_s(before_tick, before_utc)) > CLOCK_TOLERANCE_S
        assert stepped is (negated == ""), arguments


def test_the_self_test_runs_the_quota_cases() -> None:
    on_start = re.search(r"(?s)void OnStart\(\)\s*\{(.*?)\n  \}", code(SELF_TEST))
    assert on_start
    assert "TestQuotaRule();" in on_start[1]


# --- l'Expert Advisor (incrément 4) -----------------------------------------------------------------------------------


def in_order(text: str, *steps: str) -> bool:
    places = [text.index(step) for step in steps]
    return places == sorted(places)


def test_the_expert_includes_the_quota_rule_and_is_version_0_4_0() -> None:
    assert "#include <TraderIA/QuotaRule.mqh>" in code(EXPERT)
    assert '#define EA_VERSION "0.4.0"' in code(EXPERT)


def test_the_monotonic_clock_is_read_in_now_ms_only() -> None:
    assert len(re.findall(r"GetTickCount\w*", code(EXPERT))) == 1
    now = function("NowMs")
    assert "GetTickCount64()" in now
    assert "MQLInfoInteger(MQL_TESTER)" in now and "time_msc" in now  # temps simulé sous le testeur (H-TESTER-NOWMS)
    for path in SOURCES:
        if path != EXPERT:
            assert "GetTickCount" not in code(path), path.name


def test_the_journal_is_written_before_the_only_send_and_a_failure_sends_nothing() -> None:
    send = function("SendOnce")
    assert in_order(send, "ClaimLease()", "TakeTradeToken()", "QuotaJournalWrite(true)", "OrderSend(")
    assert re.search(r"if\(!QuotaJournalWrite\(true\)\)\s*return", send)
    assert len(re.findall(r"QuotaJournalWrite\(true\)", code(EXPERT))) == 1


def test_every_request_goes_through_quota_take_on_trial_copies() -> None:
    take = function("TakeTradeToken")
    assert len(re.findall(r"\bQuotaTake\(", code(EXPERT))) == 1 and "QuotaTake(" in take
    assert re.search(r"if\(!g_quota_started \|\| g_quota_failed\)\s*return false;", take)
    assert not re.search(r"(?<!\w)g_(?:tokens|tokens_tick|sent)\s*=", take)  # rien n'est retenu avant le journal
    write = function("QuotaJournalWrite")
    assert in_order(write, "WriteCommonFile(g_quota_name,", "g_tokens=g_trial_tokens;")
    assert 'Report("QUOTA_JOURNAL_WRITE_FAILED")' in write
    assert re.search(r"g_quota_failed=true;", write) and re.search(r"g_quota_failed=false;", write)


def test_nothing_resets_the_window_but_the_decision() -> None:
    """Aucune exception pendant le blocage : la fenêtre ne change que par la décision, la prise et le journal."""
    source = code(EXPERT)
    assert "ArrayResize(g_sent,0)" not in source and "ArrayFree(g_sent)" not in source
    assert len(re.findall(r"\bQuotaStart\(", source)) == 1
    assert re.findall(r"ArrayCopy\(g_sent,", source) == ["ArrayCopy(g_sent,"]


def test_the_decision_follows_every_lease_acquisition() -> None:
    claim = function("ClaimLease")
    assert in_order(claim, 'Report("LEASE_ACQUIRED")', "g_lease_state=LEASE_OWNER;", "QuotaDecide();")
    assert "QuotaDecide" not in function("Start") and "QuotaStart(" not in function("Start")
    decide = function("QuotaDecide")
    assert in_order(decide, "ReadCommonFile(g_quota_name,", "QuotaStart(", "g_tokens=0.0;", "QuotaJournalWrite(false)")
    for event in ("QUOTA_RESUMED", "QUOTA_STATE_UNKNOWN", "GUARDIAN_RESTART_LOOP"):
        assert f'Report("{event}"' in decide


def test_the_beat_is_written_by_the_holder_only_after_the_claim() -> None:
    timer = function("OnTimer")
    claimed = re.search(r"if\(!ClaimLease\(\)\)\s*return;", timer)
    assert claimed and timer.index("QuotaJournalAlive();") > claimed.end()
    alive = function("QuotaJournalAlive")
    assert "QuotaClockStepped(" in alive and 'Report("CLOCK_STEP"' in alive
    assert "QuotaJournalWrite(false)" in alive


def test_the_journal_is_named_by_the_fingerprint_only() -> None:
    assert '#define QUOTA_NAME_PREFIX "tia_quota_"' in code(EXPERT)
    named = re.findall(r"g_quota_name=([^;]*);", code(EXPERT))
    assert named == ['QUOTA_NAME_PREFIX+StringSubstr(g_account_key,0,LEASE_NAME_HEX)+".json"']
    assert "g_quota_name=" in function("Start")


def test_the_journal_holds_the_model_fields_and_no_identity() -> None:
    text = function("QuotaJournalText")
    assert set(re.findall(r'\\"(\w+)\\":', text)) == set(JOURNAL_FIELDS)
    lowered = re.sub(r'"(?:[^"\\]|\\.)*"', '""', text).lower()
    for word in ("login", "prefix", "server", "account_", "accountinfo"):
        assert word not in lowered, word


def test_closes_and_deletes_are_sent_then_confirmed() -> None:
    source = code(EXPERT)
    for old in ('"POSITION_CLOSED"', '"UNPROTECTED_CLOSED"', '"ORDER_DELETED"'):
        assert old not in source, old
    assert '"CLOSE_SENT"' in function("Protect") and '"UNPROTECTED_CLOSE_SENT"' in function("Protect")
    assert '"ORDER_DELETE_SENT"' in function("DeletePendingOrders")
    gone = function("ForgetGone")
    for confirmed in ('"CLOSE_CONFIRMED"', '"ORDER_DELETE_CONFIRMED"'):
        assert source.count(confirmed) == gone.count(confirmed) == 1, confirmed
    assert in_order(gone, "PositionSelectByTicket(", 'Report("CLOSE_CONFIRMED")')
    assert in_order(gone, "OrderSelect(", 'Report("ORDER_DELETE_CONFIRMED")')


def test_orders_are_watched_every_pass_before_the_forgetting() -> None:
    timer = function("OnTimer")
    assert in_order(timer, "WatchStops()", "WatchOrders();", "Protect(", "ForgetClosedTickets();")
    assert re.search(r"\n   WatchOrders\(\);", timer)  # sans condition
    orders = function("WatchOrders")
    assert "OrdersTotal()" in orders and "OrderGetTicket(i)" in orders
    assert re.search(r"if\(ticket==0\)\s*\{\s*g_orders_read=false;", orders)


def test_no_ticket_is_forgotten_nor_confirmed_in_a_pass_with_a_failed_read() -> None:
    assert re.search(r"if\(ticket==0\)\s*\{\s*g_positions_read=false;", function("WatchStops"))
    gone = function("ForgetGone")
    assert re.search(r"bool keep=list\[i\]\.seen \|\| !read;", gone)
    assert in_order(gone, "bool keep=list[i].seen || !read;", "if(!keep && list[i].sent)")
    forget = function("ForgetClosedTickets")
    assert "ForgetGone(g_tickets,g_positions_read,true);" in forget
    assert "ForgetGone(g_orders,g_orders_read,false);" in forget


def test_positions_and_orders_are_tracked_apart() -> None:
    assert re.search(r"TicketState\s+g_orders\[\];", code(EXPERT))
    assert "TicketIndex(" not in function("DeletePendingOrders") and "OrderIndex(ticket)" in function(
        "DeletePendingOrders"
    )
    assert "g_orders" in function("OrderIndex") and "g_tickets" not in function("OrderIndex")


def test_every_quota_event_is_reported_and_valid() -> None:
    reported = set(re.findall(r'Report\("([A-Z_]+)"', code(EXPERT)))
    # les codes d'envoi et d'échec sont publiés par SendOnce : Report(done,...) et Report(failed,...)
    passed = re.findall(r'(?:CloseSelectedPosition|SendOnce)\([^;"]*"([A-Z_]+)","([A-Z_]+)"\);', code(EXPERT))
    assert len(passed) == 3
    reported |= {value for pair in passed for value in pair}
    assert set(QUOTA_EVENTS) <= reported
    for value in reported:
        GuardianEvent(at_server="2026.12.18 00:00:00", code=value)


# --- choix d'implémentation hors de T4 (addendum 3) -------------------------------------------------------------------


def test_a_decides_at_every_acquisition_without_a_guard() -> None:
    """(a) Pas de garde « déjà décidé » : une instance revenue au bail relit ce qu'un autre gardien a envoyé."""
    decide = function("QuotaDecide")
    assert "g_quota_started" not in decide.split("QuotaStart(")[0]
    assert re.search(r"if\(acquired\)\s*QuotaDecide\(\);", function("ClaimLease"))


def test_b_starts_are_capped_far_above_the_alert_and_within_the_reader() -> None:
    """(b) Au plus QUOTA_MAX_STARTS départs : l'alerte au-delà de RESTARTS_ALERT ne change pas, et le journal entier
    reste sous les 200 entrées du lecteur JSON (CJsonReader.Store)."""
    defined = re.search(r"#define QUOTA_MAX_STARTS (\d+)", code(EXPERT))
    assert defined
    cap = int(defined[1])
    assert cap > RESTARTS_ALERT
    assert 4 + 2 * TRADES_PER_MINUTE + 2 * cap <= 200
    assert "used>=200" in code(PROTOCOL)
    keep = function("QuotaKeepStarts")
    assert "now_utc-g_start_utc_s[i]<RESTARTS_WINDOW_S && count-i<=QUOTA_MAX_STARTS" in keep
    assert "QuotaKeepStarts(now_utc);" in function("QuotaJournalWrite")


def test_c_every_array_key_is_required_and_every_entry_counted() -> None:
    """(c) Un tableau absent ne se distingue pas d'un tableau vide pour le lecteur : la clé est exigée dans le texte,
    et le nombre d'entrées lues doit égaler 4 plus la somme des tailles."""
    reads = function("QuotaReadLongs")
    assert re.search(r'if\(StringFind\(text,"\\""\+name\+"\\":\["\)<0\)\s*return false;', reads)
    decide = function("QuotaDecide")
    for name in ("intent_tick_ms", "intent_utc_s", "start_utc_s", "start_tick_ms"):
        assert f'QuotaReadLongs(json,text,"{name}",' in decide, name
    assert (
        "int fields=4+ArraySize(intent_tick)+ArraySize(intent_utc)+ArraySize(start_utc)+ArraySize(start_tick);"
        in decide
    )
    assert re.search(r"if\(readable && json\.Count\(\)!=fields\)\s*readable=false;", decide)
